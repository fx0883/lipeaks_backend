import json
import os
import zipfile
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from moyun.constants import EXPORT_EXPIRED, EXPORT_FAILED, EXPORT_INVALIDATED, EXPORT_PROCESSING, EXPORT_READY
from moyun.exceptions import MoyunBusinessException
from moyun.models import CourseProgress, DataExportRequest, MoyunMemberProfile, WorksheetFile, WorksheetRecord
from .profile import get_or_create_moyun_profile
from .storage import resolve_private_path, sanitize_download_filename
from .worksheet_service import lock_profile_and_assert_not_deleting


def _dedup_zip_filename(name: str, used: set[str]) -> str:
    clean = sanitize_download_filename(name)
    if clean not in used:
        used.add(clean)
        return clean
    stem, ext = os.path.splitext(clean)
    n = 2
    while True:
        cand = f"{stem} ({n}){ext}"
        if cand not in used:
            used.add(cand)
            return cand
        n += 1


def request_data_export(tenant, member) -> DataExportRequest:
    with transaction.atomic():
        lock_profile_and_assert_not_deleting(tenant, member)
        existing = DataExportRequest.objects.filter(
            tenant=tenant, member=member, status=EXPORT_PROCESSING
        ).first()
        if existing:
            return existing
        exp = DataExportRequest.objects.create(tenant=tenant, member=member, status=EXPORT_PROCESSING)

        def _enqueue():
            from moyun.tasks import generate_export_zip
            res = generate_export_zip.delay(str(exp.id))
            if getattr(res, "id", None):
                DataExportRequest.objects.filter(id=exp.id).update(celery_task_id=str(res.id))

        transaction.on_commit(_enqueue)
        return exp


def retry_data_export(tenant, member, export_id) -> DataExportRequest:
    with transaction.atomic():
        lock_profile_and_assert_not_deleting(tenant, member)
        active = DataExportRequest.objects.filter(
            tenant=tenant, member=member, status=EXPORT_PROCESSING
        ).exclude(id=export_id).first()
        if active:
            raise MoyunBusinessException("EXPORT_IN_PROGRESS", "Another export is already in progress.", status_code=409)
        exp = DataExportRequest.objects.select_for_update().filter(id=export_id, tenant=tenant, member=member).first()
        if not exp or exp.status != EXPORT_FAILED:
            raise MoyunBusinessException("EXPORT_NOT_RETRYABLE", "Only failed exports can be retried.", status_code=409)
        exp.status = EXPORT_PROCESSING
        exp.error_message = ""
        exp.celery_task_id = ""
        exp.save(update_fields=["status", "error_message", "celery_task_id", "updated_at"])

        def _enqueue():
            from moyun.tasks import generate_export_zip
            res = generate_export_zip.delay(str(exp.id))
            if getattr(res, "id", None):
                DataExportRequest.objects.filter(id=exp.id).update(celery_task_id=str(res.id))

        transaction.on_commit(_enqueue)
        return exp


def build_export_zip(export_id) -> None:
    exp = DataExportRequest.objects.select_related("member", "tenant").filter(id=export_id).first()
    if not exp or exp.status != EXPORT_PROCESSING:
        return

    now = timezone.now()
    expires = now + timedelta(days=settings.MOYUN_DATA_EXPORT_TTL_DAYS)
    rel_zip = f"exports/{exp.member_id}/{exp.id}/moyun-data-export.zip"
    abs_zip = resolve_private_path(rel_zip)
    os.makedirs(os.path.dirname(abs_zip), exist_ok=True)
    tmp_zip = f"{abs_zip}.tmp"

    try:
        profile = get_or_create_moyun_profile(exp.tenant, exp.member)
        records = list(
            WorksheetRecord.objects.filter(tenant=exp.tenant, member=exp.member).order_by("-created_at", "-id")
        )
        ws_records_payload = []
        ws_files_payload = []
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rec in records:
                ws_records_payload.append({
                    "record_id": str(rec.id),
                    "name": rec.title,
                    "created_at": rec.created_at.isoformat().replace("+00:00", "Z"),
                    "unique_char_count": rec.unique_char_count,
                    "layout": rec.layout,
                    "result_summary": rec.result_summary,
                    "export_mode": rec.export_mode,
                    "re_edit_params": rec.params_snapshot_json or {},
                })
                used_names: set[str] = set()
                for wf in WorksheetFile.objects.filter(record=rec).order_by("sort_order", "created_at"):
                    dedup_name = _dedup_zip_filename(wf.display_filename, used_names)
                    zip_path = f"worksheets/{rec.id}/{dedup_name}"
                    abs_src = resolve_private_path(wf.storage_path)
                    if not os.path.isfile(abs_src):
                        raise FileNotFoundError("MISSING_SOURCE_FILE: A required worksheet file is missing from storage.")
                    zf.write(abs_src, arcname=zip_path)
                    ws_files_payload.append({
                        "filename": dedup_name,
                        "record_id": str(rec.id),
                        "file_type": wf.file_type,
                        "zip_path": zip_path,
                    })

            # Strict 6 top-level keys only (FR-ACCT-08)
            data_json = {
                "export_generated_at": now.isoformat().replace("+00:00", "Z"),
                "download_expires_at": expires.isoformat().replace("+00:00", "Z"),
                "account_email": exp.member.email,
                "preferences": {
                    "default_script": profile.default_script,
                    "default_annotation": profile.default_annotation,
                    "preferred_locale": profile.preferred_locale,
                },
                "worksheet_records": ws_records_payload,
                "worksheet_files": ws_files_payload,
            }
            zf.writestr("data.json", json.dumps(data_json, ensure_ascii=False, indent=2))

            # Sibling course_progress.json (always emitted, [] when empty)
            progress_rows = [
                {
                    "lesson_id": str(cp.lesson_id),
                    "level_slug": cp.lesson.level.slug,
                    "lesson_slug": cp.lesson.slug,
                    "title_en": cp.lesson.title_en,
                    "completed_at": cp.completed_at.isoformat().replace("+00:00", "Z") if cp.completed_at else None,
                    "current_step": cp.current_step,
                    "completed_steps": sorted(
                        {
                            s
                            for s in (cp.completed_steps_json if isinstance(cp.completed_steps_json, list) else [])
                            if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= 6
                        }
                    ),
                    "completion_source": cp.completion_source,
                    "best_quiz_score": cp.best_quiz_score,
                    "attempts": cp.attempts,
                    "last_studied_at": cp.last_studied_at.isoformat().replace("+00:00", "Z") if cp.last_studied_at else None,
                }
                for cp in CourseProgress.objects.select_related("lesson", "lesson__level")
                .filter(tenant=exp.tenant, member=exp.member)
                .order_by("lesson__level__sort_order", "lesson__unit_number", "lesson__lesson_order")
            ]
            zf.writestr("course_progress.json", json.dumps(progress_rows, ensure_ascii=False, indent=2))

            # Sibling study_activity.json (cross-channel readWorks / quizzes / practicedChars)
            raw_act = profile.study_activity_json if isinstance(profile.study_activity_json, dict) else {}
            study_activity_payload = {
                "readWorks": raw_act.get("readWorks") if isinstance(raw_act.get("readWorks"), dict) else {},
                "completedQuizzes": raw_act.get("completedQuizzes") if isinstance(raw_act.get("completedQuizzes"), dict) else {},
                "practicedChars": raw_act.get("practicedChars") if isinstance(raw_act.get("practicedChars"), dict) else {},
            }
            zf.writestr("study_activity.json", json.dumps(study_activity_payload, ensure_ascii=False, indent=2))

            # Sibling stratagem_progress.json (always emitted, [] when empty; data.json stays strict 6 keys)
            from moyun.models import StratagemProgress
            strat_rows = [
                {
                    "stratagem_id": str(sp.stratagem_id),
                    "set_index": sp.stratagem.set_index,
                    "stratagem_number": sp.stratagem.stratagem_number,
                    "slug": sp.stratagem.slug,
                    "title_hans": sp.stratagem.title_hans,
                    "title_hant": sp.stratagem.title_hant,
                    "literal_en": sp.stratagem.literal_en,
                    "current_step": sp.current_step,
                    "completed_steps": sorted(
                        {
                            s
                            for s in (sp.completed_steps_json if isinstance(sp.completed_steps_json, list) else [])
                            if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= 5
                        }
                    ),
                    "study_completed_at": sp.study_completed_at.isoformat().replace("+00:00", "Z") if sp.study_completed_at else None,
                    "best_quiz_score": sp.best_quiz_score,
                    "game_best_seals": sp.game_best_seals,
                    "game_best_moves": sp.game_best_moves,
                    "game_attempts": sp.game_attempts,
                    "game_cleared_at": sp.game_cleared_at.isoformat().replace("+00:00", "Z") if sp.game_cleared_at else None,
                    "last_interacted_at": sp.last_interacted_at.isoformat().replace("+00:00", "Z") if sp.last_interacted_at else None,
                }
                for sp in StratagemProgress.objects.select_related("stratagem")
                .filter(tenant=exp.tenant, member=exp.member)
                .order_by("stratagem__set_index", "stratagem__stratagem_number")
            ]
            zf.writestr("stratagem_progress.json", json.dumps(strat_rows, ensure_ascii=False, indent=2))

        os.replace(tmp_zip, abs_zip)
        zip_size = os.path.getsize(abs_zip)

        # Conditional update WHERE status='processing' so deletion invalidation always wins
        updated = DataExportRequest.objects.filter(id=exp.id, status=EXPORT_PROCESSING).update(
            status=EXPORT_READY,
            export_generated_at=now,
            download_expires_at=expires,
            zip_path=rel_zip,
            zip_size_bytes=zip_size,
            error_message="",
        )
        if not updated:
            if os.path.exists(abs_zip):
                os.unlink(abs_zip)
    except Exception as exc:
        if os.path.exists(tmp_zip):
            os.unlink(tmp_zip)
        safe_err = "MISSING_SOURCE_FILE: A required worksheet file is missing from storage." if isinstance(exc, FileNotFoundError) else f"{exc.__class__.__name__}: export archive generation failed."
        DataExportRequest.objects.filter(id=exp.id, status=EXPORT_PROCESSING).update(
            status=EXPORT_FAILED,
            error_message=safe_err[:500],
        )
        raise


def resolve_export_download(tenant, member, export_id) -> tuple[str, str]:
    exp = DataExportRequest.objects.filter(id=export_id, tenant=tenant, member=member).first()
    if not exp:
        raise MoyunBusinessException("EXPORT_NOT_FOUND", "Export request not found.", status_code=404)
    if exp.status == EXPORT_INVALIDATED:
        raise MoyunBusinessException("EXPORT_INVALIDATED", "This export link was invalidated by account deletion.", status_code=410)
    if exp.status != EXPORT_READY or not exp.download_expires_at or timezone.now() > exp.download_expires_at:
        if exp.status == EXPORT_READY:
            DataExportRequest.objects.filter(id=exp.id).update(status=EXPORT_EXPIRED)
        raise MoyunBusinessException("EXPORT_EXPIRED", "This export link has expired.", status_code=410)
    abs_zip = resolve_private_path(exp.zip_path)
    if not os.path.isfile(abs_zip):
        raise MoyunBusinessException("EXPORT_EXPIRED", "Export archive is no longer available.", status_code=410)
    return exp.zip_path, "moyun-data-export.zip"
