import json
import os
import uuid
import zipfile
from datetime import timedelta
from unittest.mock import patch
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from moyun.exceptions import MoyunBusinessException
from moyun.models import (
    AccountDeletionRequest,
    MagicLoginToken,
    MoyunMemberProfile,
    ReadingWork,
    SamplePackRequest,
    WorksheetRecord,
)
from moyun.services.crypto import hmac_token_hash
from moyun.services.deletion_service import (
    cancel_account_deletion,
    confirm_account_deletion,
    execute_deletion_record,
    reconcile_quarantine_dir,
    request_account_deletion,
)
from moyun.services.export_service import (
    build_export_zip,
    request_data_export,
    resolve_export_download,
    retry_data_export,
)
from moyun.services.sample_pack_service import confirm_sample_pack, request_sample_pack
from moyun.services.worksheet_service import (
    commit_session,
    create_or_get_session,
    delete_record,
    save_staged_file,
)
from tenants.models import Tenant
from users.models import Member


@pytest.mark.django_db
def test_sample_pack_confirm_valid_and_expired(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    work = ReadingWork.objects.create(tenant=tenant, channel="poetry", slug="s1", title_hans="静夜思", status="published")
    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path)):
        sp, raw_tok = request_sample_pack(tenant, work, "guest@example.com")
        with patch("moyun.services.sample_pack_service.render_sample_pack_pdf") as mock_pdf:
            mock_pdf.side_effect = lambda w, p: (os.makedirs(os.path.dirname(p), exist_ok=True), open(p, "wb").write(b"%PDF-1.7 sp"))
            res1 = confirm_sample_pack(tenant, raw_tok)
            assert res1["outcome"] == "confirmed"
            assert res1["scope"]
            assert "/sample-packs/download/" in res1["download_url"]

            res2 = confirm_sample_pack(tenant, raw_tok)
            assert res2["outcome"] == "ALREADY_CONFIRMED_VALID"
            assert res2["download_url"] == res1["download_url"]
            assert res2["download_expires_at"] == res1["download_expires_at"]
            assert res2["scope"] == res1["scope"]
            assert mock_pdf.call_count == 1

            SamplePackRequest.objects.filter(id=sp.id).update(download_expires_at=timezone.now() - timedelta(seconds=5))
            res3 = confirm_sample_pack(tenant, raw_tok)
            assert res3["outcome"] == "ALREADY_CONFIRMED_EXPIRED"
            assert res3["download_url"] is None
            assert res3["scope"] == res1["scope"]


@pytest.mark.django_db
def test_worksheet_staged_dedup_export_6_fields_and_deletion_lifecycle(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create(
        tenant=tenant,
        username=f"m_{uuid.uuid4().hex}",
        email="alice@example.com",
        phone="13800000000",
        nick_name="Alice",
        avatar="https://x/a.png",
        wechat_id="wx_alice",
        last_login_ip="1.2.3.4",
    )
    MoyunMemberProfile.objects.create(tenant=tenant, member=member, active_email="alice@example.com")
    MagicLoginToken.objects.create(
        tenant=tenant,
        email="alice@example.com",
        token_hash=hmac_token_hash("old_magic"),
        expires_at=timezone.now() + timedelta(minutes=10),
    )

    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path), MOYUN_DELETE_GRACE_SECONDS=30):
        # Reject normal + cancelled combination
        with pytest.raises(MoyunBusinessException) as bad_mode:
            create_or_get_session(
                tenant,
                member,
                {
                    "idempotency_key": "idem-invalid",
                    "export_mode": "normal",
                    "expected_record_status": "cancelled",
                    "name": "Invalid Normal",
                    "layout": "a4",
                },
            )
        assert bad_mode.value.status_code == 400

        sess = create_or_get_session(
            tenant,
            member,
            {
                "idempotency_key": "idem-1",
                "export_mode": "batch",
                "expected_record_status": "cancelled",
                "name": "Batch Unit 1",
                "layout": "a4",
                "unique_char_count": 540,
                "params_snapshot_json": {"grid": "mi"},
            },
        )
        pdf1 = SimpleUploadedFile("unit1.pdf", b"%PDF-1.7 one", content_type="application/pdf")
        with pytest.raises(MoyunBusinessException) as bad_sha:
            save_staged_file(tenant, member, sess.id, pdf1, {"file_type": "worksheet", "unit_code": "u1", "volume_number": 1, "sha256": "0" * 64})
        assert bad_sha.value.error_code == "CHECKSUM_MISMATCH"
        pdf1.seek(0)
        f1 = save_staged_file(tenant, member, sess.id, pdf1, {"file_type": "worksheet", "unit_code": "u1", "volume_number": 1})
        pdf1_dup = SimpleUploadedFile("unit1.pdf", b"%PDF-1.7 one", content_type="application/pdf")
        f1_dup = save_staged_file(tenant, member, sess.id, pdf1_dup, {"file_type": "worksheet", "unit_code": "u1", "volume_number": 1})
        assert f1.id == f1_dup.id

        pdf2 = SimpleUploadedFile("unit1.pdf", b"%PDF-1.7 two", content_type="application/pdf")
        save_staged_file(tenant, member, sess.id, pdf2, {"file_type": "worksheet", "unit_code": "u1", "volume_number": 2})
        idx_pdf = SimpleUploadedFile("index.pdf", b"%PDF-1.7 idx", content_type="application/pdf")
        save_staged_file(tenant, member, sess.id, idx_pdf, {"file_type": "volume_index", "unit_code": "u1"})
        with pytest.raises(MoyunBusinessException) as bad_idem:
            commit_session(tenant, member, sess.id, idempotency_key="wrong-key")
        assert bad_idem.value.status_code == 409
        rec = commit_session(tenant, member, sess.id, idempotency_key="idem-1")
        assert rec.status == "cancelled"
        assert rec.file_count == 2
        assert rec.index_count == 1
        assert rec.result_summary == "Cancelled · 2 files completed, 1 volume indexes"

        # Build export ZIP and verify strict 6-field data.json
        exp = request_data_export(tenant, member)
        build_export_zip(exp.id)
        exp.refresh_from_db()
        assert exp.status == "ready"
        zip_abs = tmp_path / exp.zip_path
        with zipfile.ZipFile(zip_abs, "r") as zf:
            data = json.loads(zf.read("data.json").decode("utf-8"))
            assert set(data.keys()) == {
                "export_generated_at",
                "download_expires_at",
                "account_email",
                "preferences",
                "worksheet_records",
                "worksheet_files",
            }
            assert data["worksheet_records"][0]["record_id"] == str(rec.id)
            assert len(data["worksheet_files"]) == 3
            names = [item["zip_path"] for item in data["worksheet_files"]]
            assert any(" (2).pdf" in n for n in names)

        # Create a staging session that must be aborted on deletion confirm
        sess2 = create_or_get_session(
            tenant,
            member,
            {
                "idempotency_key": "idem-2",
                "export_mode": "normal",
                "expected_record_status": "complete",
                "name": "Staged",
                "layout": "letter",
                "unique_char_count": 5,
            },
        )
        _del_req, raw_del_tok = request_account_deletion(tenant, member)
        del_req = confirm_account_deletion(tenant, raw_del_tok)
        assert del_req.status == "processing"

        exp.refresh_from_db()
        sess2.refresh_from_db()
        assert exp.status == "invalidated"
        assert sess2.status == "aborted"

        # Guards block ALL 6 mutating endpoints with 409 ACCOUNT_DELETION_ACTIVE
        for op in (
            lambda: create_or_get_session(tenant, member, {"idempotency_key": "blocked", "export_mode": "normal", "name": "b", "layout": "a4"}),
            lambda: save_staged_file(tenant, member, sess2.id, SimpleUploadedFile("b.pdf", b"%PDF-1.7 x", content_type="application/pdf"), {"file_type": "worksheet"}),
            lambda: commit_session(tenant, member, sess2.id),
            lambda: delete_record(tenant, member, rec.id),
            lambda: request_data_export(tenant, member),
            lambda: retry_data_export(tenant, member, exp.id),
        ):
            with pytest.raises(MoyunBusinessException) as exc:
                op()
            assert exc.value.status_code == 409
            assert exc.value.error_code == "ACCOUNT_DELETION_ACTIVE"

        with pytest.raises(MoyunBusinessException) as exp_inv:
            resolve_export_download(tenant, member, exp.id)
        assert exp_inv.value.status_code == 410
        assert exp_inv.value.error_code == "EXPORT_INVALIDATED"

        cancel_account_deletion(tenant, member)
        exp.refresh_from_db()
        assert exp.status == "invalidated"

        _, raw_del_tok2 = request_account_deletion(tenant, member)
        del_req2 = confirm_account_deletion(tenant, raw_del_tok2)
        AccountDeletionRequest.objects.filter(id=del_req2.id).update(scheduled_execute_at=timezone.now() - timedelta(seconds=1))
        assert execute_deletion_record(del_req2.id) is True

        member.refresh_from_db()
        assert member.is_deleted is True
        assert member.is_active is False
        assert member.email.endswith("@deleted.invalid")
        assert member.username.startswith("deleted_")
        assert member.phone is None
        assert member.nick_name == ""
        assert member.avatar == ""
        assert member.wechat_id is None
        assert member.last_login_ip is None
        assert MagicLoginToken.objects.filter(email="alice@example.com").count() == 0
        assert WorksheetRecord.objects.filter(member=member).count() == 0
        assert MoyunMemberProfile.objects.filter(member=member).count() == 0

        # Crash reconciliation
        fake_id = uuid.uuid4()
        AccountDeletionRequest.objects.create(
            tenant=tenant, member=None, email_snapshot_hash="d" * 64,
            confirm_token_hash="e" * 64, confirm_expires_at=timezone.now(),
            status="failed", id=fake_id,
        )
        orig = tmp_path / "worksheets" / "999" / "keep.pdf"
        quar = tmp_path / "quarantine" / str(fake_id) / "worksheets" / "keep.pdf"
        quar.parent.mkdir(parents=True, exist_ok=True)
        quar.write_bytes(b"%PDF-1.7 restore")
        mp = tmp_path / "quarantine" / str(fake_id) / "manifest.json"
        mp.write_text(json.dumps({
            "deletion_id": str(fake_id),
            "state": "staged",
            "created_at": timezone.now().isoformat().replace("+00:00", "Z"),
            "moves": [{"src": str(orig), "dst": str(quar)}],
        }))
        assert reconcile_quarantine_dir()["skipped"] >= 1
        assert not orig.exists()

        aged_ts = (timezone.now() - timedelta(seconds=900)).isoformat().replace("+00:00", "Z")
        mp.write_text(json.dumps({
            "deletion_id": str(fake_id),
            "state": "staged",
            "created_at": aged_ts,
            "moves": [{"src": str(orig), "dst": str(quar)}],
        }))
        stats = reconcile_quarantine_dir()
        assert stats["restored"] == 1
        assert orig.read_bytes() == b"%PDF-1.7 restore"


@pytest.mark.django_db
def test_export_zip_fails_on_missing_disk_file_and_deletion_rolls_back_on_error(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create(tenant=tenant, username=f"m_{uuid.uuid4().hex}", email="miss@example.com")
    MoyunMemberProfile.objects.create(tenant=tenant, member=member, active_email="miss@example.com")
    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path), MOYUN_DELETE_GRACE_SECONDS=30):
        sess = create_or_get_session(tenant, member, {"idempotency_key": "m1", "export_mode": "normal", "name": "Miss", "layout": "a4"})
        wf = save_staged_file(tenant, member, sess.id, SimpleUploadedFile("m.pdf", b"%PDF-1.7 ok", content_type="application/pdf"), {"file_type": "worksheet"})
        commit_session(tenant, member, sess.id)
        wf.refresh_from_db()
        os.unlink(tmp_path / wf.storage_path)

        exp = request_data_export(tenant, member)
        with pytest.raises(FileNotFoundError):
            build_export_zip(exp.id)
        exp.refresh_from_db()
        assert exp.status == "failed"

        disk_file = tmp_path / wf.storage_path
        disk_file.parent.mkdir(parents=True, exist_ok=True)
        disk_file.write_bytes(b"%PDF-1.7 restored")
        _, raw_tok = request_account_deletion(tenant, member)
        del_req = confirm_account_deletion(tenant, raw_tok)
        AccountDeletionRequest.objects.filter(id=del_req.id).update(scheduled_execute_at=timezone.now() - timedelta(seconds=1))
        with patch("moyun.services.deletion_service.MagicLoginToken.objects.filter", side_effect=RuntimeError("boom")):
            assert execute_deletion_record(del_req.id) is False
        assert disk_file.exists()
        del_req.refresh_from_db()
        assert del_req.status == "failed"
