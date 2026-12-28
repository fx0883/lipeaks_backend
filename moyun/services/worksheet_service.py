import hashlib
import os
import uuid
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from moyun.constants import (
    DELETE_PROCESSING,
    FILE_TYPE_VOLUME_INDEX,
    FILE_TYPE_WORKSHEET,
    SESSION_STATUS_ABORTED,
    SESSION_STATUS_COMMITTED,
    SESSION_STATUS_STAGING,
)
from moyun.exceptions import MoyunBusinessException
from moyun.models import (
    AccountDeletionRequest,
    MoyunMemberProfile,
    WorksheetFile,
    WorksheetRecord,
    WorksheetUploadSession,
)
from .profile import get_or_create_moyun_profile
from .storage import (
    remove_dir_safe,
    resolve_private_path,
    safe_atomic_move,
    sanitize_download_filename,
    verify_pdf_magic,
)


def lock_profile_and_assert_not_deleting(tenant, member) -> MoyunMemberProfile:
    profile = get_or_create_moyun_profile(tenant, member, for_update=True)
    is_deleting = AccountDeletionRequest.objects.filter(
        tenant=tenant, member=member, status=DELETE_PROCESSING
    ).exists()
    if is_deleting:
        raise MoyunBusinessException(
            error_code="ACCOUNT_DELETION_ACTIVE",
            detail="Data export and saving are paused while account deletion is pending.",
            status_code=409,
        )
    return profile


def create_or_get_session(tenant, member, payload: dict) -> WorksheetUploadSession:
    idem = payload["idempotency_key"].strip()
    export_mode = payload["export_mode"]
    expected_status = payload.get("expected_record_status", "complete")
    if export_mode == "normal" and expected_status == "cancelled":
        raise MoyunBusinessException(
            "INVALID_RECORD_STATUS",
            "Normal exports cannot be saved with cancelled status.",
            status_code=400,
        )
    with transaction.atomic():
        lock_profile_and_assert_not_deleting(tenant, member)
        existing = WorksheetUploadSession.objects.filter(member=member, idempotency_key=idem).first()
        if existing:
            return existing
        return WorksheetUploadSession.objects.create(
            tenant=tenant,
            member=member,
            export_mode=export_mode,
            expected_record_status=expected_status,
            name=payload["name"].strip()[:200],
            layout=payload["layout"],
            unique_char_count=int(payload.get("unique_char_count", 0)),
            params_snapshot_json=payload.get("params_snapshot_json") or {},
            idempotency_key=idem,
            status=SESSION_STATUS_STAGING,
            expires_at=timezone.now() + timedelta(hours=24),
        )


def save_staged_file(tenant, member, session_id, uploaded_file, meta: dict) -> WorksheetFile:
    if uploaded_file.size > settings.MOYUN_UPLOAD_MAX_BYTES:
        raise MoyunBusinessException("FILE_TOO_LARGE", "PDF exceeds the 50 MB limit.", status_code=400)
    if not verify_pdf_magic(uploaded_file):
        raise MoyunBusinessException("INVALID_PDF", "Uploaded file is not a valid PDF.", status_code=400)

    # Pre-check deletion guard, ownership, status, and expiration BEFORE writing any bytes to disk
    now = timezone.now()
    with transaction.atomic():
        lock_profile_and_assert_not_deleting(tenant, member)
        pre_sess = WorksheetUploadSession.objects.filter(
            id=session_id, tenant=tenant, member=member
        ).first()
        if not pre_sess:
            raise MoyunBusinessException("SESSION_NOT_FOUND", "Upload session not found.", status_code=404)
        if pre_sess.status != SESSION_STATUS_STAGING:
            raise MoyunBusinessException("SESSION_NOT_STAGING", "Upload session is no longer active.", status_code=409)
        if pre_sess.expires_at and now > pre_sess.expires_at:
            raise MoyunBusinessException("SESSION_EXPIRED", "Upload session has expired.", status_code=410)

    file_uuid = uuid.uuid4().hex
    rel_path = f"uploads_staging/{session_id}/{file_uuid}.pdf"
    abs_path = resolve_private_path(rel_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    h = hashlib.sha256()
    size = 0
    try:
        with open(abs_path, "wb") as out:
            for chunk in uploaded_file.chunks():
                out.write(chunk)
                h.update(chunk)
                size += len(chunk)
        digest = h.hexdigest()
        expected_sha = (meta.get("sha256") or "").strip().lower()
        if expected_sha and expected_sha != digest:
            raise MoyunBusinessException(
                "CHECKSUM_MISMATCH",
                "Uploaded PDF checksum does not match declared sha256.",
                status_code=400,
            )

        with transaction.atomic():
            lock_profile_and_assert_not_deleting(tenant, member)
            sess = WorksheetUploadSession.objects.select_for_update().filter(
                id=session_id, tenant=tenant, member=member
            ).first()
            if not sess or sess.status != SESSION_STATUS_STAGING:
                raise MoyunBusinessException("SESSION_NOT_STAGING", "Upload session is no longer active.", status_code=409)
            if sess.expires_at and timezone.now() > sess.expires_at:
                raise MoyunBusinessException("SESSION_EXPIRED", "Upload session has expired.", status_code=410)

            file_type = meta["file_type"]
            unit_code = (meta.get("unit_code") or "")[:120]
            vol_raw = meta.get("volume_number")
            vol_num = int(vol_raw) if vol_raw not in (None, "") else None
            existing = WorksheetFile.objects.filter(
                session=sess,
                file_type=file_type,
                unit_code=unit_code,
                volume_number=vol_num,
                sha256=digest,
            ).first()
            if existing:
                if os.path.exists(abs_path):
                    os.unlink(abs_path)
                return existing

            wf = WorksheetFile.objects.create(
                session=sess,
                file_type=file_type,
                unit_code=unit_code,
                volume_number=vol_num,
                display_filename=sanitize_download_filename(meta.get("display_filename") or uploaded_file.name),
                storage_path=rel_path,
                mime_type="application/pdf",
                size_bytes=size,
                sha256=digest,
                sort_order=int(meta.get("sort_order", 0)),
            )
            return wf
    except Exception:
        if os.path.exists(abs_path):
            os.unlink(abs_path)
        raise


def commit_session(tenant, member, session_id, idempotency_key: str | None = None) -> WorksheetRecord:
    moved_pairs: list[tuple[str, str]] = []
    with transaction.atomic():
        lock_profile_and_assert_not_deleting(tenant, member)
        sess = WorksheetUploadSession.objects.select_for_update().filter(
            id=session_id, tenant=tenant, member=member
        ).first()
        if not sess:
            raise MoyunBusinessException("SESSION_NOT_FOUND", "Upload session not found.", status_code=404)
        supplied_idem = (idempotency_key or "").strip()
        if supplied_idem and supplied_idem != sess.idempotency_key:
            raise MoyunBusinessException(
                "IDEMPOTENCY_KEY_MISMATCH",
                "Provided idempotency_key does not match upload session.",
                status_code=409,
            )
        existing_rec = WorksheetRecord.objects.filter(member=member, idempotency_key=sess.idempotency_key).first()
        if existing_rec:
            return existing_rec
        if sess.status != SESSION_STATUS_STAGING:
            raise MoyunBusinessException("SESSION_NOT_STAGING", "Upload session cannot be committed.", status_code=409)
        if sess.expires_at and timezone.now() > sess.expires_at:
            raise MoyunBusinessException("SESSION_EXPIRED", "Upload session has expired.", status_code=410)

        staged_files = list(WorksheetFile.objects.filter(session=sess).order_by("sort_order", "created_at"))
        if not staged_files:
            raise MoyunBusinessException("NO_FILES_UPLOADED", "Upload session contains no files.", status_code=400)

        n_worksheets = sum(1 for f in staged_files if f.file_type == FILE_TYPE_WORKSHEET)
        m_indexes = sum(1 for f in staged_files if f.file_type == FILE_TYPE_VOLUME_INDEX)
        if sess.expected_record_status == "complete":
            summary = "Complete"
        else:
            summary = f"Cancelled · {n_worksheets} files completed, {m_indexes} volume indexes"

        record = WorksheetRecord.objects.create(
            tenant=tenant,
            member=member,
            idempotency_key=sess.idempotency_key,
            title=sess.name,
            export_mode=sess.export_mode,
            status=sess.expected_record_status,
            layout=sess.layout,
            unique_char_count=sess.unique_char_count,
            file_count=n_worksheets,
            index_count=m_indexes,
            result_summary=summary,
            params_snapshot_json=sess.params_snapshot_json or {},
        )
        try:
            for wf in staged_files:
                src = resolve_private_path(wf.storage_path)
                rel_dst = f"worksheets/{member.id}/{record.id}/{wf.id}.pdf"
                dst = resolve_private_path(rel_dst)
                safe_atomic_move(src, dst)
                moved_pairs.append((src, dst))
                wf.record = record
                wf.storage_path = rel_dst
                wf.save(update_fields=["record", "storage_path"])
        except Exception:
            for src, dst in reversed(moved_pairs):
                if os.path.exists(dst):
                    safe_atomic_move(dst, src)
            raise

        sess.status = SESSION_STATUS_COMMITTED
        sess.save(update_fields=["status", "updated_at"])
        staging_dir = resolve_private_path(f"uploads_staging/{sess.id}")
        transaction.on_commit(lambda: remove_dir_safe(staging_dir))
        return record


def abort_session(tenant, member, session_id) -> None:
    with transaction.atomic():
        sess = WorksheetUploadSession.objects.select_for_update().filter(
            id=session_id, tenant=tenant, member=member, status=SESSION_STATUS_STAGING
        ).first()
        if not sess:
            raise MoyunBusinessException("SESSION_NOT_FOUND", "Active staging session not found.", status_code=404)
        sess.status = SESSION_STATUS_ABORTED
        sess.save(update_fields=["status", "updated_at"])
        WorksheetFile.objects.filter(session=sess, record__isnull=True).delete()
        staging_dir = resolve_private_path(f"uploads_staging/{sess.id}")
        transaction.on_commit(lambda: remove_dir_safe(staging_dir))


def delete_record(tenant, member, record_id) -> None:
    with transaction.atomic():
        lock_profile_and_assert_not_deleting(tenant, member)
        rec = WorksheetRecord.objects.select_for_update().filter(id=record_id, tenant=tenant, member=member).first()
        if not rec:
            raise MoyunBusinessException("RECORD_NOT_FOUND", "Worksheet record not found.", status_code=404)
        rec_dir = resolve_private_path(f"worksheets/{member.id}/{rec.id}")
        rec.delete()
        transaction.on_commit(lambda: remove_dir_safe(rec_dir))
