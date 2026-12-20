import os
import uuid
from datetime import timedelta
from celery import shared_task
from django.db import transaction
from django.utils import timezone
from moyun.constants import (
    DELETE_PROCESSING,
    EXPORT_EXPIRED,
    EXPORT_INVALIDATED,
    EXPORT_READY,
    SAMPLE_PACK_CONFIRMED,
    SAMPLE_PACK_EXPIRED,
    SAMPLE_PACK_PENDING,
    SESSION_STATUS_ABORTED,
    SESSION_STATUS_STAGING,
)
from moyun.models import (
    AccountDeletionRequest,
    DataExportRequest,
    SamplePackRequest,
    WorksheetFile,
    WorksheetUploadSession,
)
from moyun.services.deletion_service import execute_deletion_record, reconcile_quarantine_dir
from moyun.services.export_service import build_export_zip
from moyun.services.revalidate import post_revalidate_webhook
from moyun.services.storage import private_root, remove_dir_safe, resolve_private_path


@shared_task(bind=True, max_retries=3, default_retry_delay=10)
def send_revalidate_webhook(self, tags: list[str]):
    try:
        post_revalidate_webhook(tags)
    except Exception as exc:
        raise self.retry(exc=exc, countdown=2 ** self.request.retries * 5)


@shared_task
def generate_export_zip(export_id: str):
    build_export_zip(export_id)


@shared_task
def execute_due_deletions() -> int:
    now = timezone.now()
    due_ids = list(
        AccountDeletionRequest.objects.filter(
            status=DELETE_PROCESSING, scheduled_execute_at__lte=now
        ).values_list("id", flat=True)
    )
    done = 0
    for did in due_ids:
        if execute_deletion_record(did):
            done += 1
    return done


@shared_task
def cleanup_stale_staging() -> int:
    now = timezone.now()
    count = 0
    candidate_ids = list(
        WorksheetUploadSession.objects.filter(
            status=SESSION_STATUS_STAGING, expires_at__lte=now
        ).values_list("id", flat=True)
    )
    for sid in candidate_ids:
        with transaction.atomic():
            sess = (
                WorksheetUploadSession.objects.select_for_update(skip_locked=True)
                .filter(id=sid, status=SESSION_STATUS_STAGING, expires_at__lte=now)
                .first()
            )
            if not sess:
                continue
            sess.status = SESSION_STATUS_ABORTED
            sess.save(update_fields=["status", "updated_at"])
            WorksheetFile.objects.filter(session=sess, record__isnull=True).delete()
            staging_dir = resolve_private_path(f"uploads_staging/{sess.id}")
            transaction.on_commit(lambda d=staging_dir: remove_dir_safe(d))
            count += 1
    # Sweep orphan directories > 24h old (skip non-UUID names cleanly)
    staging_root = os.path.join(private_root(), "uploads_staging")
    cutoff_ts = (now - timedelta(hours=24)).timestamp()
    if os.path.isdir(staging_root):
        for name in os.listdir(staging_root):
            path = os.path.join(staging_root, name)
            if not os.path.isdir(path) or os.path.getmtime(path) >= cutoff_ts:
                continue
            try:
                parsed_uuid = uuid.UUID(name)
            except ValueError:
                remove_dir_safe(path)
                count += 1
                continue
            if not WorksheetUploadSession.objects.filter(id=parsed_uuid, status=SESSION_STATUS_STAGING).exists():
                remove_dir_safe(path)
                count += 1
    return count


@shared_task
def cleanup_expired_exports() -> int:
    now = timezone.now()
    count = 0
    qs = DataExportRequest.objects.filter(status=EXPORT_READY, download_expires_at__lte=now)
    for exp in qs:
        if exp.zip_path:
            remove_dir_safe(os.path.dirname(resolve_private_path(exp.zip_path)))
        exp.status = EXPORT_EXPIRED
        exp.save(update_fields=["status", "updated_at"])
        count += 1
    for inv in DataExportRequest.objects.filter(status=EXPORT_INVALIDATED).exclude(zip_path=""):
        remove_dir_safe(os.path.dirname(resolve_private_path(inv.zip_path)))
        inv.zip_path = ""
        inv.save(update_fields=["zip_path", "updated_at"])
        count += 1
    return count


@shared_task
def cleanup_expired_sample_packs() -> int:
    now = timezone.now()
    count = 0
    for sp in SamplePackRequest.objects.filter(status=SAMPLE_PACK_PENDING, confirm_expires_at__lte=now):
        sp.status = SAMPLE_PACK_EXPIRED
        sp.save(update_fields=["status", "updated_at"])
        count += 1
    for sp in SamplePackRequest.objects.filter(status=SAMPLE_PACK_CONFIRMED, download_expires_at__lte=now):
        if sp.pdf_path:
            remove_dir_safe(os.path.dirname(resolve_private_path(sp.pdf_path)))
        sp.status = SAMPLE_PACK_EXPIRED
        sp.save(update_fields=["status", "updated_at"])
        count += 1
    return count


@shared_task
def reconcile_quarantine() -> dict:
    return reconcile_quarantine_dir()
