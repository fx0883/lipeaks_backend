import json
import logging
import os
import uuid
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from moyun.constants import (
    DELETE_CANCELLED,
    DELETE_COMPLETED,
    DELETE_FAILED,
    DELETE_PENDING,
    DELETE_PROCESSING,
    EXPORT_INVALIDATED,
    EXPORT_PROCESSING,
    EXPORT_READY,
    SESSION_STATUS_ABORTED,
    SESSION_STATUS_STAGING,
)
from moyun.exceptions import MoyunBusinessException
from moyun.models import (
    AccountDeletionRequest,
    CourseProgress,
    DataExportRequest,
    MagicLoginToken,
    MoyunMemberProfile,
    WorksheetFile,
    WorksheetRecord,
    WorksheetUploadSession,
)
from .crypto import generate_opaque_token, hmac_token_hash
from .mailer import send_deletion_confirm_email
from .storage import private_root, remove_dir_safe, resolve_private_path, safe_atomic_move

logger = logging.getLogger(__name__)


def _write_manifest(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _restore_from_manifest(manifest_path: str, manifest: dict) -> None:
    for item in reversed(manifest.get("moves") or []):
        src = item["src"]
        dst = item["dst"]
        if os.path.exists(dst) and not os.path.exists(src):
            safe_atomic_move(dst, src)
    manifest["state"] = "restored"
    _write_manifest(manifest_path, manifest)


def request_account_deletion(tenant, member) -> tuple[AccountDeletionRequest, str]:
    now = timezone.now()
    raw_token = generate_opaque_token()
    with transaction.atomic():
        MoyunMemberProfile.objects.select_for_update().get(tenant=tenant, member=member)
        existing = AccountDeletionRequest.objects.filter(
            tenant=tenant, active_member_id=member.id
        ).first()
        if existing and existing.status == DELETE_PROCESSING:
            raise MoyunBusinessException("ACCOUNT_DELETION_ACTIVE", "Deletion is already pending execution.", status_code=409)
        if existing:
            existing.active_member_id = None
            existing.status = DELETE_CANCELLED
            existing.cancelled_at = now
            existing.save(update_fields=["active_member_id", "status", "cancelled_at", "updated_at"])

        req = AccountDeletionRequest.objects.create(
            tenant=tenant,
            member=member,
            email_snapshot_hash=hmac_token_hash(member.email.strip().lower()),
            status=DELETE_PENDING,
            confirm_token_hash=hmac_token_hash(raw_token),
            confirm_expires_at=now + timedelta(seconds=settings.MOYUN_DELETE_CONFIRM_TTL_SECONDS),
            active_member_id=member.id,
        )
        send_deletion_confirm_email(member.email, raw_token)
    return req, raw_token


def confirm_account_deletion(tenant, raw_token: str) -> AccountDeletionRequest:
    if not raw_token:
        raise MoyunBusinessException("DELETE_CONFIRM_INVALID", "Invalid deletion confirmation link.", status_code=400)
    token_hash = hmac_token_hash(raw_token)
    now = timezone.now()

    peek = AccountDeletionRequest.objects.filter(
        tenant=tenant, confirm_token_hash=token_hash
    ).only("id", "member_id").first()
    if not peek:
        raise MoyunBusinessException("DELETE_CONFIRM_INVALID", "Deletion confirmation link is invalid.", status_code=404)

    pending_exc = None
    result = None
    with transaction.atomic():
        # Unified lock order: MoyunMemberProfile FIRST, then AccountDeletionRequest
        if peek.member_id:
            MoyunMemberProfile.objects.select_for_update().filter(tenant=tenant, member_id=peek.member_id).first()
        req = AccountDeletionRequest.objects.select_for_update().select_related("member").filter(
            id=peek.id, tenant=tenant, confirm_token_hash=token_hash
        ).first()
        if not req:
            pending_exc = MoyunBusinessException("DELETE_CONFIRM_INVALID", "Deletion confirmation link is invalid.", status_code=404)
        elif req.status != DELETE_PENDING:
            pending_exc = MoyunBusinessException("DELETE_CONFIRM_USED", "This deletion confirmation link has already been used.", status_code=409)
        elif now > req.confirm_expires_at:
            req.active_member_id = None
            req.status = DELETE_CANCELLED
            req.cancelled_at = now
            req.save(update_fields=["active_member_id", "status", "cancelled_at", "updated_at"])
            pending_exc = MoyunBusinessException("DELETE_CONFIRM_EXPIRED", "Deletion confirmation link has expired.", status_code=410)
        else:
            if req.member_id:
                exps = list(
                    DataExportRequest.objects.filter(
                        tenant=tenant, member_id=req.member_id, status__in=[EXPORT_PROCESSING, EXPORT_READY]
                    )
                )
                task_ids = [e.celery_task_id for e in exps if e.celery_task_id]
                DataExportRequest.objects.filter(id__in=[e.id for e in exps]).update(status=EXPORT_INVALIDATED)
                if task_ids:
                    def _revoke():
                        from core.celery import app as celery_app
                        for tid in task_ids:
                            try:
                                celery_app.control.revoke(tid, terminate=False)
                            except Exception:
                                pass
                    transaction.on_commit(_revoke)

                sessions = list(
                    WorksheetUploadSession.objects.filter(
                        tenant=tenant, member_id=req.member_id, status=SESSION_STATUS_STAGING
                    )
                )
                staging_dirs = [resolve_private_path(f"uploads_staging/{s.id}") for s in sessions]
                if sessions:
                    WorksheetUploadSession.objects.filter(id__in=[s.id for s in sessions]).update(status=SESSION_STATUS_ABORTED)
                    WorksheetFile.objects.filter(session_id__in=[s.id for s in sessions], record__isnull=True).delete()
                    transaction.on_commit(lambda dirs=staging_dirs: [remove_dir_safe(d) for d in dirs])

            req.status = DELETE_PROCESSING
            req.confirmed_at = now
            req.scheduled_execute_at = now + timedelta(seconds=settings.MOYUN_DELETE_GRACE_SECONDS)
            req.save(update_fields=["status", "confirmed_at", "scheduled_execute_at", "updated_at"])
            result = req
    if pending_exc is not None:
        raise pending_exc
    return result


def cancel_account_deletion(tenant, member) -> AccountDeletionRequest:
    now = timezone.now()
    with transaction.atomic():
        MoyunMemberProfile.objects.select_for_update().get(tenant=tenant, member=member)
        req = AccountDeletionRequest.objects.select_for_update().filter(
            tenant=tenant, member=member, status=DELETE_PROCESSING
        ).first()
        if not req:
            raise MoyunBusinessException("NO_ACTIVE_DELETION", "No pending deletion request to cancel.", status_code=404)
        req.status = DELETE_CANCELLED
        req.cancelled_at = now
        req.active_member_id = None
        req.save(update_fields=["status", "cancelled_at", "active_member_id", "updated_at"])
        return req


def retry_account_deletion(tenant, member) -> AccountDeletionRequest:
    with transaction.atomic():
        MoyunMemberProfile.objects.select_for_update().get(tenant=tenant, member=member)
        req = AccountDeletionRequest.objects.select_for_update().filter(
            tenant=tenant, member=member, status=DELETE_FAILED
        ).first()
        if not req:
            raise MoyunBusinessException("DELETION_NOT_RETRYABLE", "No failed deletion request to retry.", status_code=404)
        req.status = DELETE_PROCESSING
        req.failure_reason = ""
        req.retry_count += 1
        req.scheduled_execute_at = timezone.now()
        req.active_member_id = member.id
        req.save(update_fields=["status", "failure_reason", "retry_count", "scheduled_execute_at", "active_member_id", "updated_at"])
        return req


def execute_deletion_record(deletion_id) -> bool:
    """Lock profile -> deletion FIRST, fsync manifest before/after each move, wipe DB + PII, rmtree on commit."""
    now = timezone.now()
    req_peek = AccountDeletionRequest.objects.filter(id=deletion_id).only("id", "tenant_id", "member_id", "status", "scheduled_execute_at").first()
    if not req_peek or req_peek.status != DELETE_PROCESSING:
        return False
    if req_peek.scheduled_execute_at and now < req_peek.scheduled_execute_at:
        return False

    q_dir = resolve_private_path(f"quarantine/{req_peek.id}")
    manifest_path = os.path.join(q_dir, "manifest.json")
    manifest = {
        "deletion_id": str(req_peek.id),
        "state": "staged",
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "moves": [],
    }

    try:
        with transaction.atomic():
            if req_peek.member_id:
                MoyunMemberProfile.objects.select_for_update().filter(
                    tenant_id=req_peek.tenant_id, member_id=req_peek.member_id
                ).first()
            req = AccountDeletionRequest.objects.select_for_update().select_related("member", "tenant").get(id=deletion_id)
            if req.status != DELETE_PROCESSING:
                return False
            if req.scheduled_execute_at and timezone.now() < req.scheduled_execute_at:
                return False

            member = req.member
            if member:
                # Clear stale empty quarantine subdirectories left by previous failed attempt
                for folder_name in ("worksheets", "exports"):
                    stale_dst = os.path.join(q_dir, folder_name)
                    if os.path.isdir(stale_dst) and not os.listdir(stale_dst):
                        os.rmdir(stale_dst)
                for folder_name in ("worksheets", "exports"):
                    src = resolve_private_path(f"{folder_name}/{member.id}")
                    if os.path.exists(src):
                        dst = os.path.join(q_dir, folder_name)
                        pending_entry = {"src": src, "dst": dst, "done": False}
                        manifest["moves"].append(pending_entry)
                        _write_manifest(manifest_path, manifest)
                        safe_atomic_move(src, dst)
                        pending_entry["done"] = True
                        _write_manifest(manifest_path, manifest)

                email_norm = (member.email or "").strip().lower()
                WorksheetFile.objects.filter(record__member=member).delete()
                WorksheetFile.objects.filter(session__member=member).delete()
                WorksheetRecord.objects.filter(tenant=req.tenant, member=member).delete()
                WorksheetUploadSession.objects.filter(tenant=req.tenant, member=member).delete()
                CourseProgress.objects.filter(tenant=req.tenant, member=member).delete()
                from moyun.models import StratagemProgress
                StratagemProgress.objects.filter(tenant=req.tenant, member=member).delete()
                DataExportRequest.objects.filter(tenant=req.tenant, member=member).delete()
                if email_norm:
                    MagicLoginToken.objects.filter(tenant=req.tenant, email=email_norm).delete()
                MoyunMemberProfile.objects.filter(tenant=req.tenant, member=member).delete()

                # Never call BaseUserModel.soft_delete() (it retains original email/username & leaks PII)
                anon = uuid.uuid4().hex
                member.email = f"deleted_{anon}@deleted.invalid"
                member.username = f"deleted_{anon}"
                member.phone = None
                member.nick_name = ""
                member.avatar = ""
                member.wechat_id = None
                member.last_login_ip = None
                member.first_name = ""
                member.last_name = ""
                member.is_deleted = True
                member.is_active = False
                member.status = "inactive"
                member.set_unusable_password()
                member.save()

            req.status = DELETE_COMPLETED
            req.completed_at = timezone.now()
            req.active_member_id = None
            req.save(update_fields=["status", "completed_at", "active_member_id", "updated_at"])

            def _cleanup():
                manifest["state"] = "committed"
                _write_manifest(manifest_path, manifest)
                remove_dir_safe(q_dir)

            transaction.on_commit(_cleanup)
        return True
    except Exception as exc:
        logger.exception("Atomic account deletion failed for %s: %s", deletion_id, exc)
        if manifest["moves"]:
            try:
                _restore_from_manifest(manifest_path, manifest)
            except Exception:
                logger.exception("Failed to restore quarantined files for %s", deletion_id)
        safe_reason = f"{exc.__class__.__name__}: atomic deletion failed."
        AccountDeletionRequest.objects.filter(id=deletion_id, status=DELETE_PROCESSING).update(
            status=DELETE_FAILED,
            failure_reason=safe_reason[:500],
        )
        return False


def reconcile_quarantine_dir(min_age_seconds: int = 600) -> dict:
    q_root = os.path.join(private_root(), "quarantine")
    if not os.path.isdir(q_root):
        return {"cleaned": 0, "restored": 0, "skipped": 0}
    cleaned = restored = skipped = 0
    now = timezone.now()
    completed_cutoff = now - timedelta(hours=1)
    staged_cutoff = now - timedelta(seconds=min_age_seconds)
    for entry in os.listdir(q_root):
        entry_dir = os.path.join(q_root, entry)
        manifest_path = os.path.join(entry_dir, "manifest.json")
        if not os.path.isdir(entry_dir) or not os.path.isfile(manifest_path):
            skipped += 1
            continue
        with open(manifest_path, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        rec = AccountDeletionRequest.objects.filter(id=manifest.get("deletion_id")).first()
        if rec and rec.status == DELETE_COMPLETED:
            if rec.completed_at and rec.completed_at <= completed_cutoff:
                remove_dir_safe(entry_dir)
                cleaned += 1
            else:
                skipped += 1
        elif rec and rec.status in (DELETE_PROCESSING, DELETE_FAILED) and manifest.get("state") == "staged":
            created_raw = manifest.get("created_at") or ""
            try:
                created_at = timezone.datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            except ValueError:
                skipped += 1
                continue
            if created_at > staged_cutoff:
                skipped += 1
                continue
            _restore_from_manifest(manifest_path, manifest)
            logger.warning("Reconciled uncommitted quarantine %s by restoring files.", entry)
            restored += 1
        else:
            skipped += 1
    return {"cleaned": cleaned, "restored": restored, "skipped": skipped}
