import errno
import logging
import os
from datetime import timedelta
from unittest.mock import patch
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from common.models import APILog
from common.middleware.enhanced_api_logging_middleware import EnhancedAPILoggingMiddleware
from common.services.tenant_validator import TenantPathChecker
from moyun.authentication import issue_moyun_tokens
from moyun.constants import (
    DELETE_CANCELLED,
    DELETE_PENDING,
    DELETE_PROCESSING,
    EXPORT_FAILED,
    EXPORT_PROCESSING,
    SAMPLE_PACK_EXPIRED,
    SAMPLE_PACK_PENDING,
    SAMPLE_PACK_UNAVAILABLE,
)
from moyun.exceptions import MoyunBusinessException
from moyun.models import (
    AccountDeletionRequest,
    DailyPoemCard,
    DataExportRequest,
    GuideArticle,
    HanziEntry,
    MoyunMemberProfile,
    ReadingWork,
    SamplePackRequest,
    WorksheetRecord,
    WorksheetUploadSession,
)
from moyun.services.crypto import hmac_token_hash, validate_safe_next_path
from moyun.services.deletion_service import confirm_account_deletion, execute_deletion_record
from moyun.services.export_service import retry_data_export
from moyun.services.sample_pack_service import confirm_sample_pack
from moyun.services.storage import build_private_file_response, resolve_private_path, safe_atomic_move
from moyun.services.worksheet_service import save_staged_file
from moyun.tasks import cleanup_expired_sample_packs, cleanup_stale_staging
from tenants.models import Tenant
from users.models import Member, User


@pytest.mark.django_db
def test_p0_1_atomic_status_persists_on_sample_pack_and_deletion_errors(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    work = ReadingWork.objects.create(tenant=tenant, channel="poetry", slug="sp-fail", title_hans="山行", status="published")
    raw_render = "SP_RENDER_FAIL_TOK"
    sp = SamplePackRequest.objects.create(
        tenant=tenant, work=work, email="a@example.com", pack_name="Pack",
        status=SAMPLE_PACK_PENDING, confirm_token_hash=hmac_token_hash(raw_render),
        confirm_expires_at=timezone.now() + timedelta(hours=1),
    )
    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv")):
        with patch("moyun.services.sample_pack_service.render_sample_pack_pdf", side_effect=RuntimeError("boom")):
            with pytest.raises(MoyunBusinessException) as exc:
                confirm_sample_pack(tenant, raw_render)
            assert exc.value.error_code == "SAMPLE_PACK_UNAVAILABLE"
    sp.refresh_from_db()
    assert sp.status == SAMPLE_PACK_UNAVAILABLE

    # Expired pending sample pack persists EXPIRED and stays CONFIRM_EXPIRED after Beat cleanup
    raw_exp = "SP_EXPIRED_TOK"
    sp2 = SamplePackRequest.objects.create(
        tenant=tenant, work=work, email="b@example.com", pack_name="Old",
        status=SAMPLE_PACK_PENDING, confirm_token_hash=hmac_token_hash(raw_exp),
        confirm_expires_at=timezone.now() - timedelta(minutes=5),
    )
    with pytest.raises(MoyunBusinessException) as exc2:
        confirm_sample_pack(tenant, raw_exp)
    assert exc2.value.error_code == "CONFIRM_EXPIRED"
    sp2.refresh_from_db()
    assert sp2.status == SAMPLE_PACK_EXPIRED
    # Calling confirm again on Beat-expired unconfirmed row still raises 410 CONFIRM_EXPIRED (P1-3)
    with pytest.raises(MoyunBusinessException) as exc3:
        confirm_sample_pack(tenant, raw_exp)
    assert exc3.value.status_code == 410
    assert exc3.value.error_code == "CONFIRM_EXPIRED"

    # Expired deletion confirmation persists CANCELLED + active_member_id=None
    member = Member.objects.create(tenant=tenant, username="m_del_exp", email="d@example.com")
    MoyunMemberProfile.objects.create(tenant=tenant, member=member, active_email="d@example.com")
    raw_del = "DEL_EXP_TOK"
    req = AccountDeletionRequest.objects.create(
        tenant=tenant, member=member, email_snapshot_hash=hmac_token_hash("d@example.com"),
        status=DELETE_PENDING, confirm_token_hash=hmac_token_hash(raw_del),
        confirm_expires_at=timezone.now() - timedelta(minutes=1), active_member_id=member.id,
    )
    with pytest.raises(MoyunBusinessException) as dexc:
        confirm_account_deletion(tenant, raw_del)
    assert dexc.value.error_code == "DELETE_CONFIRM_EXPIRED"
    req.refresh_from_db()
    assert req.status == DELETE_CANCELLED
    assert req.active_member_id is None


@pytest.mark.django_db
def test_p0_2_p0_4_p0_5_admin_patch_lock_m4a_and_wordlist_code(tmp_path, django_capture_on_commit_callbacks):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    tenant.quota.max_admins = 5
    tenant.quota.save()
    owner = User.objects.create(tenant=tenant, username="owner2", email="o2@example.com", is_admin=True, admin_type="tenant_owner")
    client = APIClient()
    client.force_authenticate(user=owner)

    with override_settings(MEDIA_ROOT=str(tmp_path / "pub"), MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv")):
        # P0-5: PresetWordlist.code string must NOT overwrite envelope code=2000 (both middleware & StandardJSONRenderer)
        from common.renderers import StandardJSONRenderer
        rendered = StandardJSONRenderer().render({"id": "123", "code": "unit-check-1"})
        import json as _json
        assert _json.loads(rendered)["code"] == 2000
        r_wl = client.post(
            "/api/v1/moyun/admin/wordlists/",
            {"textbook_name": "Core", "volume_name": "Vol 1", "unit_name": "Unit 1", "code": "unit-check-1", "characters_text": "道和心"},
            format="json",
        )
        assert r_wl.status_code == 201
        j_wl = r_wl.json()
        assert j_wl["code"] == 2000
        assert j_wl["data"]["code"] == "unit-check-1"
        # Duplicate create returns 409 (P1-6)
        r_dup = client.post(
            "/api/v1/moyun/admin/wordlists/",
            {"textbook_name": "Core", "volume_name": "Vol 1", "unit_name": "Unit 1", "code": "unit-check-1", "characters_text": "道和心"},
            format="json",
        )
        assert r_dup.status_code == 409

        # P0-2: PATCH cannot bypass publish validation or inject media path
        rw = client.post(
            "/api/v1/moyun/admin/works/",
            {
                "channel": "poetry", "slug": "gate-test", "title_hans": "静夜思",
                "lines_json": [{"line_index": 0, "chars": [{"hans": "床", "hant": "床", "pinyin": "chuáng", "zhuyin": "ㄔㄨㄤˊ"}]}],
                "literal_translation_json": [{"zh": "床", "en": "bed"}],
                "modern_translation_en": "Moonlight.",
                "cultural_story_json": {"en": "Homesick."},
                "faq_json": [{"q": "Who?", "a": "Li Bai."}],
            },
            format="json",
        )
        wid = rw.json()["data"]["id"]
        rp = client.patch(
            f"/api/v1/moyun/admin/works/{wid}/",
            {"status": "published", "pdf_hans_letter_path": "evil/path.pdf"},
            format="json",
        )
        assert rp.status_code == 200
        assert rp.json()["data"]["status"] == "draft"
        assert rp.json()["data"]["pdf_hans_letter_path"] == ""

        # Upload PDFs + .m4a audio, publish, verify .m4a extension preserved & upload blocked when published (P0-4)
        for v in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
            pdf = SimpleUploadedFile(f"{v}.pdf", b"%PDF-1.7 test", content_type="application/pdf")
            assert client.post(f"/api/v1/moyun/admin/works/{wid}/upload-media/", {"kind": v, "file": pdf}, format="multipart").status_code == 200
        m4a = SimpleUploadedFile("normal.m4a", b"\x00\x00\x00\x20ftypM4A ", content_type="audio/mp4")
        assert client.post(f"/api/v1/moyun/admin/works/{wid}/upload-media/", {"kind": "audio-normal", "file": m4a}, format="multipart").status_code == 200
        # Add monotonic normal timing so publish passes
        assert client.patch(
            f"/api/v1/moyun/admin/works/{wid}/",
            {"lines_json": [{"line_index": 0, "timing": {"normal": {"start_ms": 0, "end_ms": 1000}}, "chars": [{"hans": "床", "hant": "床", "pinyin": "chuáng", "zhuyin": "ㄔㄨㄤˊ", "timing": {"normal": {"start_ms": 0, "end_ms": 1000}}}]}]},
            format="json",
        ).status_code == 200
        with django_capture_on_commit_callbacks(execute=True):
            pub = client.post(f"/api/v1/moyun/admin/works/{wid}/publish/")
        assert pub.status_code == 200
        assert pub.json()["data"]["audio_normal_path"].endswith("/normal.m4a")

        # Uploading media on live published work is blocked with 409
        pdf2 = SimpleUploadedFile("x.pdf", b"%PDF-1.7 test", content_type="application/pdf")
        assert client.post(f"/api/v1/moyun/admin/works/{wid}/upload-media/", {"kind": "hans-a4", "file": pdf2}, format="multipart").status_code == 409

        # NEW-P1-1: Read-only /validate/ must STILL return 200 valid=True on a published work
        r_val = client.post(f"/api/v1/moyun/admin/works/{wid}/validate/")
        assert r_val.status_code == 200
        assert r_val.json()["data"] == {"valid": True, "errors": []}

        # Breaking validation on published work via PATCH returns 400 and rolls back
        bad_patch = client.patch(f"/api/v1/moyun/admin/works/{wid}/", {"modern_translation_en": ""}, format="json")
        assert bad_patch.status_code == 400
        assert ReadingWork.objects.get(id=wid).modern_translation_en == "Moonlight."


def test_p0_3_safe_atomic_move_directory_exdev(tmp_path):
    src = tmp_path / "src_dir"
    nested = src / "rec1"
    nested.mkdir(parents=True)
    (nested / "a.pdf").write_bytes(b"%PDF-1.7 dir-move")
    dst = tmp_path / "dst_dir"
    real_replace = os.replace

    def fake_exdev(a, b):
        if a == str(src):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_replace(a, b)

    with patch("moyun.services.storage.os.replace", side_effect=fake_exdev):
        safe_atomic_move(str(src), str(dst))
    assert not src.exists()
    assert (dst / "rec1" / "a.pdf").read_bytes() == b"%PDF-1.7 dir-move"


@pytest.mark.django_db
def test_p1_1_p1_2_redaction_and_ops_error_sanitization(tmp_path, caplog):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create(tenant=tenant, username="m_pii", email="secret_reader@example.com")
    profile = MoyunMemberProfile.objects.create(tenant=tenant, member=member, active_email="secret_reader@example.com")
    tokens = issue_moyun_tokens(member, profile)
    owner = User.objects.create(tenant=tenant, username="ops_owner", email="ops@example.com", is_admin=True, admin_type="tenant_owner")

    # /account/overview/ email must be redacted by EnhancedAPILoggingMiddleware
    from django.test import RequestFactory
    from django.http import HttpResponse
    import json

    rf = RequestFactory()
    req = rf.get("/api/v1/moyun/account/overview/")
    mw = EnhancedAPILoggingMiddleware(lambda r: HttpResponse(json.dumps({"data": {"email": "secret_reader@example.com"}}), content_type="application/json"))
    body = mw._get_response_body(HttpResponse(json.dumps({"data": {"email": "secret_reader@example.com"}}), content_type="application/json"), req.path)
    assert "secret_reader@example.com" not in str(body)

    # TenantPathChecker & exception handler redact raw download token path (both text & record.path extra)
    with caplog.at_level(logging.DEBUG):
        assert TenantPathChecker().requires_tenant_verification("/api/v1/moyun/sample-packs/download/RAW_DL_SECRET/") is False
        client = APIClient()
        client.get("/api/v1/moyun/sample-packs/download/RAW_DL_SECRET/")
    assert "RAW_DL_SECRET" not in caplog.text
    assert all("RAW_DL_SECRET" not in str(getattr(rec, "path", "")) for rec in caplog.records)

    # Ops monitor sanitizes filesystem paths from export/deletion error messages
    DataExportRequest.objects.create(
        tenant=tenant, member=member, status=EXPORT_FAILED,
        error_message="FileNotFoundError: /app/media_private/moyun/worksheets/123/secret.pdf",
    )
    client.force_authenticate(user=owner)
    r_exp = client.get("/api/v1/moyun/admin/ops/exports/")
    assert r_exp.status_code == 200
    err_msg = r_exp.json()["data"]["results"][0]["error_message"]
    assert "/app/media_private" not in err_msg
    assert "secret.pdf" not in err_msg


@pytest.mark.django_db
def test_p1_4_p1_5_p1_6_p2_edge_cases(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create(tenant=tenant, username="m_edge", email="edge@example.com")
    MoyunMemberProfile.objects.create(tenant=tenant, member=member, active_email="edge@example.com")

    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv")):
        # Non-UUID orphan dir in uploads_staging does not crash cleanup_stale_staging
        bad_dir = tmp_path / "priv" / "uploads_staging" / ".DS_Store_dir"
        bad_dir.mkdir(parents=True)
        old_ts = (timezone.now() - timedelta(hours=30)).timestamp()
        os.utime(bad_dir, (old_ts, old_ts))
        assert cleanup_stale_staging() >= 1
        assert not bad_dir.exists()

        # retry_data_export persists celery_task_id and blocks concurrent processing export
        e_fail = DataExportRequest.objects.create(tenant=tenant, member=member, status=EXPORT_FAILED)
        with patch("moyun.tasks.generate_export_zip.delay") as mock_delay:
            mock_delay.return_value.id = "task-retry-999"
            from django.db import transaction
            # Simulate immediate on_commit firing
            with patch("moyun.services.export_service.transaction.on_commit", side_effect=lambda fn: fn()):
                retry_data_export(tenant, member, e_fail.id)
        e_fail.refresh_from_db()
        assert e_fail.celery_task_id == "task-retry-999"
        e_fail2 = DataExportRequest.objects.create(tenant=tenant, member=member, status=EXPORT_FAILED)
        with pytest.raises(MoyunBusinessException) as cex:
            retry_data_export(tenant, member, e_fail2.id)
        assert cex.value.status_code == 409

        # save_staged_file blocks bad session BEFORE creating staging dir
        fake_sess_id = "00000000-0000-0000-0000-000000000099"
        pdf = SimpleUploadedFile("t.pdf", b"%PDF-1.7 ok", content_type="application/pdf")
        with pytest.raises(MoyunBusinessException) as sex:
            save_staged_file(tenant, member, fake_sess_id, pdf, {"file_type": "worksheet"})
        assert sex.value.status_code == 404
        assert not (tmp_path / "priv" / "uploads_staging" / fake_sess_id).exists()

        # Public 410 alternatives on Hanzi & Guide, surrogate guard, non-san-zi-jing mengxue status
        HanziEntry.objects.create(tenant=tenant, codepoint_hex="9053", char_hans="道", status="unpublished", unpublish_reason="Editing")
        GuideArticle.objects.create(tenant=tenant, slug="gone-g", title_en="Gone", status="unpublished", unpublish_reason="Editing")
        ReadingWork.objects.create(tenant=tenant, channel="mengxue", series_slug="bai-jia-xing", slug="zhao-qian", title_hans="赵钱", status="published")
        client = APIClient()
        rh = client.get("/api/v1/moyun/hanzi/u9053/")
        assert rh.status_code == 410 and rh.json()["data"]["alternatives"]
        rg = client.get("/api/v1/moyun/guides/gone-g/")
        assert rg.status_code == 410 and rg.json()["data"]["alternatives"]
        assert client.get("/api/v1/moyun/hanzi/ud800/").status_code == 404
        rs = client.get("/api/v1/moyun/content-status/?path=/mengxue/bai-jia-xing/zhao-qian/")
        assert rs.status_code == 200 and rs.json()["data"]["status"] == "published"

        # Non-string email in throttle does not 500
        rt = client.post("/api/v1/moyun/auth/magic-link/request/", {"email": 123}, format="json")
        assert rt.status_code == 400

        # CRLF rejected in validate_safe_next_path
        assert validate_safe_next_path("/account/?a=1\r\nSet-Cookie:x=1") == "/account/"

        # Malformed worksheet query params return 400 instead of 500
        profile = MoyunMemberProfile.objects.get(tenant=tenant, member=member)
        tok = issue_moyun_tokens(member, profile)["access_token"]
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tok}")
        assert client.get("/api/v1/moyun/worksheets/?limit=abc").status_code == 400
        assert client.get("/api/v1/moyun/worksheets/?date_from=not-a-date").status_code == 400
        assert client.get("/api/v1/moyun/worksheets/?cursor=bad-cursor").status_code == 400

        # Missing backing file on worksheet download returns 404 FILE_NOT_FOUND
        from moyun.models import WorksheetFile
        rec = WorksheetRecord.objects.create(
            tenant=tenant, member=member, idempotency_key="miss-1",
            title="Missing", export_mode="normal", status="complete", layout="a4",
        )
        wf = WorksheetFile.objects.create(
            record=rec, file_type="worksheet", display_filename="missing.pdf",
            storage_path="worksheets/missing/file.pdf", mime_type="application/pdf",
            size_bytes=10, sha256="0" * 64,
        )
        r_miss = client.get(f"/api/v1/moyun/worksheets/{rec.id}/files/{wf.id}/download/")
        assert r_miss.status_code == 404
        assert r_miss.json()["error_code"] == "FILE_NOT_FOUND"
