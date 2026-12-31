import json
import logging
import os
import re
import uuid
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView
from common.authentication.api_auth import APIJWTAuthentication
from common.pagination import StandardResultsSetPagination
from moyun.constants import (
    ALLOWED_AUDIO_MIMES,
    CONTENT_STATUS_DRAFT,
    CONTENT_STATUS_PUBLISHED,
    CONTENT_STATUS_UNPUBLISHED,
    PDF_VARIANTS,
)
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunTenantMixin
from moyun.models import (
    AccountDeletionRequest,
    DailyPoemCard,
    DataExportRequest,
    GuideArticle,
    HanziEntry,
    PresetWordlist,
    ReadingWork,
    SamplePackRequest,
    ZhuyinLexiconEntry,
)
from moyun.permissions import IsMoyunAdmin
from moyun.serializers.admin import (
    AdminDailyPoemSerializer,
    AdminGuideArticleSerializer,
    AdminHanziEntrySerializer,
    AdminPresetWordlistSerializer,
    AdminReadingWorkSerializer,
    AdminZhuyinLexiconSerializer,
)
from moyun.services.crypto import mask_email
from moyun.services.publish_validator import (
    validate_daily_poem_for_publish,
    validate_guide_for_publish,
    validate_hanzi_for_publish,
    validate_work_for_publish,
)
from moyun.services.revalidate import schedule_revalidate
from django.http import FileResponse
from moyun.services.storage import (
    demote_work_media_to_staging,
    private_root,
    promote_work_media_to_public,
    remove_dir_safe,
    resolve_private_path,
    resolve_public_path,
    verify_pdf_magic,
)
from moyun.services.tts_service import (
    RECOMMENDED_VOICES,
    LessonPublishedLockedError,
    TtsLockConflictError,
    default_voice_for_work,
    generate_work_commentary_tts,
    generate_work_tts,
)
from moyun.services.work_pdf import render_work_pdf

logger = logging.getLogger(__name__)

_LOCKED_PUBLISHED_WORK_FIELDS = frozenset({
    "channel",
    "slug",
    "series_slug",
    "tradition",
    "literary_form",
    "lines_json",
    "pronunciation_dict_json",
})

_OPS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}|(?:worksheets|exports|quarantine|admin_staging|uploads_staging|sample_packs)/\S+")


def _sanitize_ops_error(msg: str) -> str:
    if not msg:
        return ""
    return _OPS_PATH_RE.sub("[path]", msg)[:200]

_MEDIA_KIND_ATTR = {
    "audio-normal": ("audio_normal_path", "audio"),
    "audio-slow": ("audio_slow_path", "audio"),
    "hans-letter": ("pdf_hans_letter_path", "pdf"),
    "hans-a4": ("pdf_hans_a4_path", "pdf"),
    "hant-letter": ("pdf_hant_letter_path", "pdf"),
    "hant-a4": ("pdf_hant_a4_path", "pdf"),
}


class IsMoyunOpsViewer(BasePermission):
    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not IsMoyunAdmin().has_permission(request, view):
            return False
        return bool(getattr(user, "is_super_admin", False) or getattr(user, "is_tenant_owner", False))


class _AdminView(MoyunTenantMixin, APIView):
    is_moyun_admin_view = True
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunAdmin]


def _paginate(request, qs, transform_fn):
    paginator = StandardResultsSetPagination()
    page = paginator.paginate_queryset(qs, request)
    return paginator.get_paginated_response([transform_fn(item) for item in page])


# --- Reading Works ---
class AdminWorkListCreateView(_AdminView):
    def get(self, request):
        qs = ReadingWork.objects.filter(tenant=self.moyun_tenant).order_by("sort_order", "-updated_at")
        if request.GET.get("channel") in ("poetry", "mengxue"):
            qs = qs.filter(channel=request.GET["channel"])
        if request.GET.get("tradition") in ("tang_shi", "song_ci", "mengxue"):
            qs = qs.filter(tradition=request.GET["tradition"])
        if request.GET.get("literary_form"):
            qs = qs.filter(literary_form=request.GET["literary_form"].strip())
        if request.GET.get("status") in ("draft", "published", "unpublished"):
            qs = qs.filter(status=request.GET["status"])
        q = (request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(title_hans__icontains=q)
                | Q(title_hant__icontains=q)
                | Q(title_en__icontains=q)
                | Q(author_hans__icontains=q)
                | Q(author_en__icontains=q)
                | Q(cipai_hans__icontains=q)
                | Q(slug__icontains=q)
            )
        return _paginate(request, qs, lambda w: AdminReadingWorkSerializer(w).data)

    def post(self, request):
        ser = AdminReadingWorkSerializer(data=request.data, context={"tenant": self.moyun_tenant})
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                work = ser.save(tenant=self.moyun_tenant, status=CONTENT_STATUS_DRAFT)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A work with this channel and slug already exists.", status_code=409)
        return Response(AdminReadingWorkSerializer(work).data, status=201)


class AdminWorkDetailView(_AdminView):
    def _get(self, pk):
        w = ReadingWork.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not w:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        return w

    def get(self, request, pk):
        return Response(AdminReadingWorkSerializer(self._get(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                work = ReadingWork.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not work:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
                ser = AdminReadingWorkSerializer(
                    work, data=request.data, partial=True, context={"tenant": self.moyun_tenant}
                )
                ser.is_valid(raise_exception=True)
                if work.status == CONTENT_STATUS_PUBLISHED:
                    changed_locked = [
                        field
                        for field in _LOCKED_PUBLISHED_WORK_FIELDS
                        if field in ser.validated_data and ser.validated_data[field] != getattr(work, field)
                    ]
                    if changed_locked:
                        raise MoyunBusinessException(
                            "WORK_PUBLISHED_LOCKED",
                            f"Unpublish this work before changing locked fields: {', '.join(sorted(changed_locked))}.",
                            status_code=409,
                            extra={"locked_fields": sorted(changed_locked)},
                        )
                work = ser.save()
                if work.status == CONTENT_STATUS_PUBLISHED:
                    errors = validate_work_for_publish(work)
                    if errors:
                        raise MoyunBusinessException(
                            "PUBLISH_VALIDATION_FAILED",
                            "; ".join(errors),
                            status_code=400,
                            extra={"errors": errors},
                        )
                    schedule_revalidate(["moyun:works", f"moyun:work:{work.channel}:{work.slug}", "moyun:daily-poem"])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A work with this channel and slug already exists.", status_code=409)
        return Response(AdminReadingWorkSerializer(work).data)

    def delete(self, request, pk):
        work = self._get(pk)
        if work.status != CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish this work before deleting.", status_code=409)
        staging_dir = resolve_private_path(f"admin_staging/{work.id}")
        with transaction.atomic():
            work.delete()
            transaction.on_commit(lambda d=staging_dir: remove_dir_safe(d))
        return Response({"deleted": True})


class AdminWorkValidateView(_AdminView):
    def post(self, request, pk):
        work = ReadingWork.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        errors = validate_work_for_publish(work)
        return Response({"valid": not errors, "errors": errors})


class AdminWorkPublishView(_AdminView):
    def post(self, request, pk):
        with transaction.atomic():
            work = ReadingWork.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not work:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
            errors = validate_work_for_publish(work)
            if errors:
                raise MoyunBusinessException("PUBLISH_VALIDATION_FAILED", "; ".join(errors), status_code=400, extra={"errors": errors})
            work.status = CONTENT_STATUS_PUBLISHED
            work.unpublish_reason = ""
            work.published_at = work.published_at or timezone.now()
            work.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
            promote_work_media_to_public(work)
            schedule_revalidate(["moyun:works", f"moyun:work:{work.channel}:{work.slug}", "moyun:daily-poem", "moyun:status"])
        return Response(AdminReadingWorkSerializer(work).data)


class AdminWorkUnpublishView(_AdminView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        with transaction.atomic():
            work = ReadingWork.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not work:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
            work.status = CONTENT_STATUS_UNPUBLISHED
            work.unpublish_reason = reason
            work.save(update_fields=["status", "unpublish_reason", "updated_at"])
            demote_work_media_to_staging(work)
            tags = ["moyun:works", f"moyun:work:{work.channel}:{work.slug}", "moyun:daily-poem", "moyun:status"]
            linked_lv_slugs = list(work.linked_course_lessons.values_list("level__slug", flat=True).distinct())
            if linked_lv_slugs:
                tags.append("moyun:courses")
                tags.extend(f"moyun:course-level:{s}" for s in linked_lv_slugs)
            linked_strat_slugs = list(work.related_stratagems.values_list("slug", flat=True))
            if linked_strat_slugs:
                tags.append("moyun:stratagems")
                tags.extend(f"moyun:stratagem:{s}" for s in linked_strat_slugs)
            schedule_revalidate(tags)
        return Response(AdminReadingWorkSerializer(work).data)


class AdminWorkUploadMediaView(_AdminView):
    parser_classes = [MultiPartParser]

    def post(self, request, pk):
        with transaction.atomic():
            work = ReadingWork.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not work:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
            if work.status == CONTENT_STATUS_PUBLISHED:
                raise MoyunBusinessException(
                    "WORK_PUBLISHED_LOCKED",
                    "Unpublish this work before replacing its media assets.",
                    status_code=409,
                )
            kind = (request.POST.get("kind") or "").strip()
            if kind not in _MEDIA_KIND_ATTR:
                raise MoyunBusinessException("INVALID_MEDIA_KIND", "Unsupported media kind.", status_code=400)
            f = request.FILES.get("file")
            if not f:
                raise MoyunBusinessException("FILE_REQUIRED", "Missing file field.", status_code=400)
            attr, cat = _MEDIA_KIND_ATTR[kind]
            if cat == "audio":
                if f.size > settings.MOYUN_ADMIN_AUDIO_MAX_BYTES:
                    raise MoyunBusinessException("FILE_TOO_LARGE", "Audio exceeds 25 MB.", status_code=400)
                if (f.content_type or "").lower() not in ALLOWED_AUDIO_MIMES:
                    raise MoyunBusinessException("INVALID_AUDIO_MIME", "Unsupported audio MIME type.", status_code=400)
                ext = ".mp3" if "mpeg" in (f.content_type or "").lower() else ".m4a"
            else:
                if f.size > settings.MOYUN_ADMIN_PDF_MAX_BYTES:
                    raise MoyunBusinessException("FILE_TOO_LARGE", "PDF exceeds 20 MB.", status_code=400)
                if not verify_pdf_magic(f):
                    raise MoyunBusinessException("INVALID_PDF", "Uploaded file is not a valid PDF.", status_code=400)
                ext = ".pdf"

            rel_staging = f"admin_staging/{work.id}/{kind}-{uuid.uuid4().hex[:8]}{ext}"
            abs_dst = resolve_private_path(rel_staging)
            os.makedirs(os.path.dirname(abs_dst), exist_ok=True)
            with open(abs_dst, "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)

            old = getattr(work, attr) or ""
            if old.startswith("admin_staging/") and old != rel_staging:
                old_abs = resolve_private_path(old)
                if os.path.isfile(old_abs):
                    os.unlink(old_abs)
            setattr(work, attr, rel_staging)
            work.save(update_fields=[attr, "updated_at"])
        return Response({"kind": kind, "storage_path": rel_staging, "size_bytes": f.size})


class AdminWorkGenerateTtsView(_AdminView):
    def post(self, request, pk):
        work = ReadingWork.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        if work.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException(
                "WORK_PUBLISHED_LOCKED",
                "Unpublish this work before regenerating its audio tracks.",
                status_code=409,
            )
        body = request.data if isinstance(request.data, dict) else {}
        voice_id = (body.get("voice_id") or "").strip() or default_voice_for_work(work)
        pronunciation_dict = body.get("pronunciation_dict")
        if pronunciation_dict is not None:
            if not isinstance(pronunciation_dict, list) or any(
                not isinstance(x, str) or "/" not in x or not x.strip() for x in pronunciation_dict
            ):
                raise MoyunBusinessException(
                    "INVALID_PRONUNCIATION_DICT",
                    "pronunciation_dict must be a list of 'phrase/replacement' strings.",
                    status_code=400,
                )
        raw_speeds = body.get("speeds")
        if raw_speeds is None:
            speeds = ("normal", "slow")
        elif isinstance(raw_speeds, list) and raw_speeds and all(s in ("normal", "slow") for s in raw_speeds):
            speeds = tuple(dict.fromkeys(raw_speeds))
        else:
            raise MoyunBusinessException(
                "INVALID_SPEEDS",
                "speeds must be a non-empty list containing 'normal' and/or 'slow'.",
                status_code=400,
            )
        try:
            summary = generate_work_tts(
                work,
                voice_id=voice_id,
                speeds=speeds,
                pronunciation_dict=pronunciation_dict,
                promote_if_published=False,
            )
        except LessonPublishedLockedError as exc:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", str(exc), status_code=409)
        except TtsLockConflictError as exc:
            raise MoyunBusinessException("CONFLICT", str(exc), status_code=409)
        except ValueError as exc:
            raise MoyunBusinessException("TTS_INVALID_INPUT", str(exc), status_code=400)
        except Exception as exc:
            logger.exception("Work TTS generation failed for %s: %s", work.id, exc)
            raise MoyunBusinessException("TTS_GENERATION_FAILED", "TTS synthesis failed; check server logs.", status_code=502)
        work.refresh_from_db()
        payload = AdminReadingWorkSerializer(work).data
        payload["tts_summary"] = summary
        payload["recommended_voices"] = RECOMMENDED_VOICES
        return Response(payload)


class AdminWorkGenerateCommentaryTtsView(_AdminView):
    def post(self, request, pk):
        work = ReadingWork.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        if work.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException(
                "WORK_PUBLISHED_LOCKED",
                "Unpublish this work before regenerating commentary audio.",
                status_code=409,
            )
        body = request.data if isinstance(request.data, dict) else {}
        raw_langs = body.get("langs")
        if raw_langs is None:
            langs = ("en", "zh")
        elif isinstance(raw_langs, list) and raw_langs and all(lg in ("en", "zh") for lg in raw_langs):
            langs = tuple(dict.fromkeys(raw_langs))
        else:
            raise MoyunBusinessException("INVALID_LANGS", "langs must contain 'en' and/or 'zh'.", status_code=400)
        try:
            summary = generate_work_commentary_tts(
                work,
                langs=langs,
                force=bool(body.get("force")),
                promote_if_published=False,
            )
        except LessonPublishedLockedError as exc:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", str(exc), status_code=409)
        except TtsLockConflictError as exc:
            raise MoyunBusinessException("CONFLICT", str(exc), status_code=409)
        except ValueError as exc:
            raise MoyunBusinessException("TTS_INVALID_INPUT", str(exc), status_code=400)
        except Exception as exc:
            logger.exception("Work commentary TTS failed for %s: %s", work.id, exc)
            raise MoyunBusinessException("TTS_GENERATION_FAILED", "Commentary TTS synthesis failed.", status_code=502)
        work.refresh_from_db()
        payload = AdminReadingWorkSerializer(work).data
        payload["commentary_tts_summary"] = summary
        return Response(payload)


class AdminWorkGeneratePdfsView(_AdminView):
    def post(self, request, pk):
        work = ReadingWork.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        if work.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException(
                "WORK_PUBLISHED_LOCKED",
                "Unpublish this work before regenerating its PDFs.",
                status_code=409,
            )
        new_rels: dict[str, str] = {}
        old_rels: list[str] = []
        try:
            for variant in PDF_VARIANTS:
                rel = f"admin_staging/{work.id}/{variant}-{uuid.uuid4().hex[:8]}.pdf"
                abs_p = resolve_private_path(rel)
                render_work_pdf(work, abs_p, variant=variant, sample_pack_footer=False)
                new_rels[f"pdf_{variant.replace('-', '_')}_path"] = rel
            with transaction.atomic():
                locked = ReadingWork.objects.select_for_update().get(id=work.id)
                if locked.status == CONTENT_STATUS_PUBLISHED:
                    for rel in new_rels.values():
                        try:
                            p = resolve_private_path(rel)
                            if os.path.isfile(p):
                                os.unlink(p)
                        except (ValueError, OSError):
                            pass
                    raise MoyunBusinessException(
                        "WORK_PUBLISHED_LOCKED",
                        "Work was published concurrently; refusing to overwrite PDFs.",
                        status_code=409,
                    )
                for attr, rel in new_rels.items():
                    old = getattr(locked, attr) or ""
                    if old.startswith("admin_staging/") and old != rel:
                        old_rels.append(old)
                    setattr(locked, attr, rel)
                locked.save(update_fields=[*new_rels.keys(), "updated_at"])
                work = locked
                if old_rels:
                    def _cleanup(paths=list(old_rels)):
                        for old_r in paths:
                            try:
                                p = resolve_private_path(old_r)
                                if os.path.isfile(p):
                                    os.unlink(p)
                            except (ValueError, OSError):
                                pass

                    transaction.on_commit(_cleanup)
        except MoyunBusinessException:
            raise
        except Exception as exc:
            for rel in new_rels.values():
                try:
                    p = resolve_private_path(rel)
                    if os.path.isfile(p):
                        os.unlink(p)
                except (ValueError, OSError):
                    pass
            logger.exception("Work PDF generation failed for %s: %s", work.id, exc)
            raise MoyunBusinessException("PDF_GENERATION_FAILED", "PDF generation failed; check server logs.", status_code=502)
        return Response(AdminReadingWorkSerializer(work).data)


class AdminWorkMediaPreviewView(_AdminView):
    def get(self, request, pk, kind):
        if kind not in ("audio-normal", "audio-slow"):
            raise MoyunBusinessException("INVALID_MEDIA_KIND", "Preview supports audio-normal or audio-slow.", status_code=400)
        work = ReadingWork.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        attr, _ = _MEDIA_KIND_ATTR[kind]
        rel = getattr(work, attr) or ""
        if not rel:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Audio asset not generated yet.", status_code=404)
        try:
            if rel.startswith("admin_staging/"):
                abs_path = resolve_private_path(rel)
            elif rel.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
                abs_path = resolve_public_path(rel[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1:])
            else:
                raise MoyunBusinessException("MEDIA_NOT_FOUND", "Audio asset path is invalid.", status_code=404)
        except ValueError:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Audio asset path is invalid.", status_code=404)
        if not os.path.isfile(abs_path):
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Audio file missing on disk.", status_code=404)
        content_type = "audio/mp4" if abs_path.lower().endswith(".m4a") else "audio/mpeg"
        resp = FileResponse(open(abs_path, "rb"), content_type=content_type)
        resp["Cache-Control"] = "private, no-store"
        resp["X-Content-Type-Options"] = "nosniff"
        return resp


# --- Hanzi & Zhuyin ---
class AdminHanziListCreateView(_AdminView):
    def get(self, request):
        qs = HanziEntry.objects.filter(tenant=self.moyun_tenant).order_by("codepoint_hex")
        return _paginate(request, qs, lambda h: AdminHanziEntrySerializer(h).data)

    def post(self, request):
        ser = AdminHanziEntrySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                obj = ser.save(tenant=self.moyun_tenant, status=CONTENT_STATUS_DRAFT)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A Hanzi entry with this codepoint already exists.", status_code=409)
        return Response(AdminHanziEntrySerializer(obj).data, status=201)


class AdminHanziDetailView(_AdminView):
    def _get(self, pk):
        obj = HanziEntry.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Hanzi entry not found.", status_code=404)
        return obj

    def get(self, request, pk):
        return Response(AdminHanziEntrySerializer(self._get(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                obj = HanziEntry.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not obj:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Hanzi entry not found.", status_code=404)
                ser = AdminHanziEntrySerializer(obj, data=request.data, partial=True)
                ser.is_valid(raise_exception=True)
                obj = ser.save()
                if obj.status == CONTENT_STATUS_PUBLISHED:
                    errors = validate_hanzi_for_publish(obj)
                    if errors:
                        raise MoyunBusinessException(
                            "PUBLISH_VALIDATION_FAILED",
                            "; ".join(errors),
                            status_code=400,
                            extra={"errors": errors},
                        )
                    schedule_revalidate(["moyun:hanzi", f"moyun:hanzi:u{obj.codepoint_hex}", "moyun:works", "moyun:status"])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A Hanzi entry with this codepoint already exists.", status_code=409)
        return Response(AdminHanziEntrySerializer(obj).data)

    def delete(self, request, pk):
        obj = self._get(pk)
        if obj.status != CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish before deleting.", status_code=409)
        obj.delete()
        return Response({"deleted": True})


class AdminHanziPublishView(_AdminView):
    def post(self, request, pk):
        obj = HanziEntry.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Hanzi entry not found.", status_code=404)
        errors = validate_hanzi_for_publish(obj)
        if errors:
            raise MoyunBusinessException("PUBLISH_VALIDATION_FAILED", "; ".join(errors), status_code=400, extra={"errors": errors})
        obj.status = CONTENT_STATUS_PUBLISHED
        obj.unpublish_reason = ""
        obj.published_at = obj.published_at or timezone.now()
        obj.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
        schedule_revalidate(["moyun:hanzi", f"moyun:hanzi:u{obj.codepoint_hex}", "moyun:works", "moyun:status"])
        return Response(AdminHanziEntrySerializer(obj).data)


class AdminHanziUnpublishView(_AdminView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        obj = HanziEntry.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Hanzi entry not found.", status_code=404)
        obj.status = CONTENT_STATUS_UNPUBLISHED
        obj.unpublish_reason = reason
        obj.save(update_fields=["status", "unpublish_reason", "updated_at"])
        tags = ["moyun:hanzi", f"moyun:hanzi:u{obj.codepoint_hex}", "moyun:works", "moyun:status"]
        linked_lv_slugs = list(obj.linked_course_lessons.values_list("level__slug", flat=True).distinct())
        if linked_lv_slugs:
            tags.append("moyun:courses")
            tags.extend(f"moyun:course-level:{s}" for s in linked_lv_slugs)
        linked_strat_slugs = list(obj.related_stratagems.values_list("slug", flat=True))
        if linked_strat_slugs:
            tags.append("moyun:stratagems")
            tags.extend(f"moyun:stratagem:{s}" for s in linked_strat_slugs)
        schedule_revalidate(tags)
        return Response(AdminHanziEntrySerializer(obj).data)


class AdminZhuyinListCreateView(_AdminView):
    def get(self, request):
        qs = ZhuyinLexiconEntry.objects.filter(tenant=self.moyun_tenant).order_by("char")
        return _paginate(request, qs, lambda z: AdminZhuyinLexiconSerializer(z).data)

    def post(self, request):
        ser = AdminZhuyinLexiconSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                obj = ser.save(tenant=self.moyun_tenant)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A Zhuyin entry for this character already exists.", status_code=409)
        return Response(AdminZhuyinLexiconSerializer(obj).data, status=201)


class AdminZhuyinDetailView(_AdminView):
    def patch(self, request, pk):
        obj = ZhuyinLexiconEntry.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Zhuyin entry not found.", status_code=404)
        ser = AdminZhuyinLexiconSerializer(obj, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                obj = ser.save()
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A Zhuyin entry for this character already exists.", status_code=409)
        return Response(AdminZhuyinLexiconSerializer(obj).data)


class AdminZhuyinExportSnapshotView(_AdminView):
    def post(self, request):
        version = timezone.now().strftime("v%Y%m%d%H%M%S")
        entries = ZhuyinLexiconEntry.objects.filter(tenant=self.moyun_tenant, is_verified=True).order_by("char")
        data = {e.char: {"primary": e.primary_zhuyin, "readings": e.readings_json} for e in entries}
        rel = f"admin_staging/zhuyin_snapshots/{version}.json"
        abs_p = resolve_private_path(rel)
        os.makedirs(os.path.dirname(abs_p), exist_ok=True)
        with open(abs_p, "w", encoding="utf-8") as fh:
            json.dump({"version": version, "entries": data}, fh, ensure_ascii=False)
        return Response({"version": version, "count": len(data), "snapshot_path": rel})


# --- Daily Poems ---
class AdminDailyPoemListCreateView(_AdminView):
    def get(self, request):
        qs = DailyPoemCard.objects.filter(tenant=self.moyun_tenant).order_by("-display_date")
        return _paginate(request, qs, lambda c: AdminDailyPoemSerializer(c).data)

    def post(self, request):
        ser = AdminDailyPoemSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                obj = ser.save(tenant=self.moyun_tenant, status=CONTENT_STATUS_DRAFT)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A daily poem card for this date already exists.", status_code=409)
        return Response(AdminDailyPoemSerializer(obj).data, status=201)


class AdminDailyPoemDetailView(_AdminView):
    def _get(self, pk):
        obj = DailyPoemCard.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Daily poem not found.", status_code=404)
        return obj

    def get(self, request, pk):
        return Response(AdminDailyPoemSerializer(self._get(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                obj = DailyPoemCard.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not obj:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Daily poem not found.", status_code=404)
                ser = AdminDailyPoemSerializer(obj, data=request.data, partial=True)
                ser.is_valid(raise_exception=True)
                obj = ser.save()
                if obj.status == CONTENT_STATUS_PUBLISHED:
                    errors = validate_daily_poem_for_publish(obj)
                    if errors:
                        raise MoyunBusinessException(
                            "PUBLISH_VALIDATION_FAILED",
                            "; ".join(errors),
                            status_code=400,
                            extra={"errors": errors},
                        )
                    schedule_revalidate(["moyun:daily-poem"])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A daily poem card for this date already exists.", status_code=409)
        return Response(AdminDailyPoemSerializer(obj).data)

    def delete(self, request, pk):
        obj = self._get(pk)
        if obj.status != CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish before deleting.", status_code=409)
        obj.delete()
        return Response({"deleted": True})


class AdminDailyPoemPublishView(_AdminView):
    def post(self, request, pk):
        obj = DailyPoemCard.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Daily poem not found.", status_code=404)
        errors = validate_daily_poem_for_publish(obj)
        if errors:
            raise MoyunBusinessException("PUBLISH_VALIDATION_FAILED", "; ".join(errors), status_code=400, extra={"errors": errors})
        obj.status = CONTENT_STATUS_PUBLISHED
        obj.unpublish_reason = ""
        obj.save(update_fields=["status", "unpublish_reason", "updated_at"])
        schedule_revalidate(["moyun:daily-poem"])
        return Response(AdminDailyPoemSerializer(obj).data)


class AdminDailyPoemUnpublishView(_AdminView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        obj = DailyPoemCard.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Daily poem not found.", status_code=404)
        obj.status = CONTENT_STATUS_UNPUBLISHED
        obj.unpublish_reason = reason
        obj.save(update_fields=["status", "unpublish_reason", "updated_at"])
        schedule_revalidate(["moyun:daily-poem"])
        return Response(AdminDailyPoemSerializer(obj).data)


# --- Guides ---
class AdminGuideListCreateView(_AdminView):
    def get(self, request):
        qs = GuideArticle.objects.filter(tenant=self.moyun_tenant).order_by("-updated_at")
        return _paginate(request, qs, lambda g: AdminGuideArticleSerializer(g).data)

    def post(self, request):
        ser = AdminGuideArticleSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                obj = ser.save(tenant=self.moyun_tenant, status=CONTENT_STATUS_DRAFT)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A guide article with this slug already exists.", status_code=409)
        return Response(AdminGuideArticleSerializer(obj).data, status=201)


class AdminGuideDetailView(_AdminView):
    def _get(self, pk):
        obj = GuideArticle.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Guide not found.", status_code=404)
        return obj

    def get(self, request, pk):
        return Response(AdminGuideArticleSerializer(self._get(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                obj = GuideArticle.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not obj:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Guide not found.", status_code=404)
                ser = AdminGuideArticleSerializer(obj, data=request.data, partial=True)
                ser.is_valid(raise_exception=True)
                obj = ser.save()
                if obj.status == CONTENT_STATUS_PUBLISHED:
                    errors = validate_guide_for_publish(obj)
                    if errors:
                        raise MoyunBusinessException(
                            "PUBLISH_VALIDATION_FAILED",
                            "; ".join(errors),
                            status_code=400,
                            extra={"errors": errors},
                        )
                    schedule_revalidate(["moyun:guides", f"moyun:guide:{obj.slug}", "moyun:status"])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A guide article with this slug already exists.", status_code=409)
        return Response(AdminGuideArticleSerializer(obj).data)

    def delete(self, request, pk):
        obj = self._get(pk)
        if obj.status != CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish before deleting.", status_code=409)
        obj.delete()
        return Response({"deleted": True})


class AdminGuidePublishView(_AdminView):
    def post(self, request, pk):
        obj = GuideArticle.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Guide not found.", status_code=404)
        errors = validate_guide_for_publish(obj)
        if errors:
            raise MoyunBusinessException("PUBLISH_VALIDATION_FAILED", "; ".join(errors), status_code=400, extra={"errors": errors})
        obj.status = CONTENT_STATUS_PUBLISHED
        obj.unpublish_reason = ""
        obj.published_at = obj.published_at or timezone.now()
        obj.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
        schedule_revalidate(["moyun:guides", f"moyun:guide:{obj.slug}", "moyun:status"])
        return Response(AdminGuideArticleSerializer(obj).data)


class AdminGuideUnpublishView(_AdminView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        obj = GuideArticle.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Guide not found.", status_code=404)
        obj.status = CONTENT_STATUS_UNPUBLISHED
        obj.unpublish_reason = reason
        obj.save(update_fields=["status", "unpublish_reason", "updated_at"])
        schedule_revalidate(["moyun:guides", f"moyun:guide:{obj.slug}", "moyun:status"])
        return Response(AdminGuideArticleSerializer(obj).data)


# --- Wordlists ---
class AdminWordlistListCreateView(_AdminView):
    def get(self, request):
        qs = PresetWordlist.objects.filter(tenant=self.moyun_tenant).order_by("textbook_name", "sort_order")
        return _paginate(request, qs, lambda wl: AdminPresetWordlistSerializer(wl).data)

    def post(self, request):
        ser = AdminPresetWordlistSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        chars = list(dict.fromkeys(c for c in ser.validated_data["characters_text"] if not c.isspace()))
        try:
            with transaction.atomic():
                obj = ser.save(tenant=self.moyun_tenant, unique_char_count=len(chars))
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A wordlist with this code already exists.", status_code=409)
        schedule_revalidate(["moyun:wordlists"])
        return Response(AdminPresetWordlistSerializer(obj).data, status=201)


class AdminWordlistDetailView(_AdminView):
    def _get(self, pk):
        obj = PresetWordlist.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Wordlist not found.", status_code=404)
        return obj

    def patch(self, request, pk):
        obj = self._get(pk)
        ser = AdminPresetWordlistSerializer(obj, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                obj = ser.save()
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A wordlist with this code already exists.", status_code=409)
        chars = list(dict.fromkeys(c for c in obj.characters_text if not c.isspace()))
        if obj.unique_char_count != len(chars):
            obj.unique_char_count = len(chars)
            obj.save(update_fields=["unique_char_count", "updated_at"])
        schedule_revalidate(["moyun:wordlists"])
        return Response(AdminPresetWordlistSerializer(obj).data)

    def delete(self, request, pk):
        self._get(pk).delete()
        schedule_revalidate(["moyun:wordlists"])
        return Response({"deleted": True})


class AdminWordlistScanStrokesView(_AdminView):
    def post(self, request):
        known = set(
            HanziEntry.objects.filter(tenant=self.moyun_tenant, stroke_available=True).values_list("char_hans", flat=True)
        )
        updated = 0
        for wl in PresetWordlist.objects.filter(tenant=self.moyun_tenant):
            chars = list(dict.fromkeys(c for c in wl.characters_text if not c.isspace()))
            missing = [c for c in chars if c not in known]
            wl.unique_char_count = len(chars)
            wl.missing_stroke_chars_json = missing
            wl.save(update_fields=["unique_char_count", "missing_stroke_chars_json", "updated_at"])
            updated += 1
        return Response({"scanned": updated})


# --- Ops Monitor (Strictly Read-Only & Masked) ---
class _OpsView(_AdminView):
    permission_classes = [IsMoyunOpsViewer]


class AdminOpsSamplePacksView(_OpsView):
    def get(self, request):
        qs = SamplePackRequest.objects.filter(tenant=self.moyun_tenant).order_by("-created_at")
        return _paginate(
            request,
            qs,
            lambda s: {
                "id": str(s.id),
                "masked_email": mask_email(s.email),
                "pack_name": s.pack_name,
                "status": s.status,
                "download_count": s.download_count,
                "created_at": s.created_at.isoformat().replace("+00:00", "Z"),
            },
        )


class AdminOpsExportsView(_OpsView):
    def get(self, request):
        qs = DataExportRequest.objects.filter(tenant=self.moyun_tenant).select_related("member").order_by("-created_at")
        return _paginate(
            request,
            qs,
            lambda e: {
                "id": str(e.id),
                "masked_email": mask_email(e.member.email if e.member else ""),
                "status": e.status,
                "zip_size_bytes": e.zip_size_bytes,
                "error_message": _sanitize_ops_error(e.error_message),
                "created_at": e.created_at.isoformat().replace("+00:00", "Z"),
            },
        )


class AdminOpsDeletionsView(_OpsView):
    def get(self, request):
        qs = AccountDeletionRequest.objects.filter(tenant=self.moyun_tenant).order_by("-created_at")
        return _paginate(
            request,
            qs,
            lambda d: {
                "id": str(d.id),
                "status": d.status,
                "retry_count": d.retry_count,
                "scheduled_execute_at": d.scheduled_execute_at.isoformat().replace("+00:00", "Z") if d.scheduled_execute_at else None,
                "completed_at": d.completed_at.isoformat().replace("+00:00", "Z") if d.completed_at else None,
                "failure_reason": _sanitize_ops_error(d.failure_reason),
                "created_at": d.created_at.isoformat().replace("+00:00", "Z"),
            },
        )


class AdminOpsQuarantineLogsView(_OpsView):
    def get(self, request):
        q_root = os.path.join(private_root(), "quarantine")
        entries = []
        if os.path.isdir(q_root):
            for name in sorted(os.listdir(q_root)):
                mp = os.path.join(q_root, name, "manifest.json")
                if os.path.isfile(mp):
                    with open(mp, "r", encoding="utf-8") as fh:
                        m = json.load(fh)
                    entries.append({
                        "deletion_id": m.get("deletion_id", name),
                        "state": m.get("state", "unknown"),
                        "move_count": len(m.get("moves") or []),
                        "created_at": m.get("created_at"),
                    })
        return _paginate(request, entries, lambda item: item)
