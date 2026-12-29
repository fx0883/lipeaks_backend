import logging
import os
import re
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Max, ProtectedError, Q
from django.http import FileResponse
from django.utils import timezone
from rest_framework.parsers import MultiPartParser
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
    CourseLesson,
    CourseLevel,
    CourseProgress,
    MoyunMemberProfile,
    PinyinAudioClip,
    PresetWordlist,
)
from users.models import Member
from moyun.permissions import IsMoyunAdmin
from moyun.serializers.course import (
    AdminCourseLessonSerializer,
    AdminCourseLevelSerializer,
    AdminPinyinAudioClipSerializer,
)
from moyun.services.course_pdf import render_course_lesson_pdf
from moyun.services.course_validator import validate_course_lesson_for_publish
from moyun.services.revalidate import schedule_revalidate
from moyun.services.storage import (
    demote_lesson_media_to_staging,
    promote_lesson_media_to_public,
    remove_dir_safe,
    resolve_private_path,
    resolve_public_path,
    verify_pdf_magic,
)
from moyun.services.tts_service import (
    COACH_STEP_KEYS,
    RECOMMENDED_VOICES,
    LessonPublishedLockedError,
    TtsLockConflictError,
    generate_lesson_coach_tts,
    generate_lesson_tts,
    generate_lesson_vocab_tts,
    synthesize_pinyin_clip,
)

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_HASH12_RE = re.compile(r"[0-9a-f]{12}")
logger = logging.getLogger(__name__)

_LOCKED_PUBLISHED_FIELDS = frozenset(
    {
        "lines_json",
        "vocab_json",
        "slug",
        "level",
        "pronunciation_dict_json",
        "pedagogy_version",
        "default_scaffold",
        "review_vocab_json",
        "support_vocab_json",
        "writing_chars_json",
        "scene_media_json",
        "coach_scripts_json",
    }
)

_MEDIA_KIND_ATTR = {
    "audio-normal": ("audio_normal_path", "audio"),
    "audio-slow": ("audio_slow_path", "audio"),
    "hans-letter": ("pdf_hans_letter_path", "pdf"),
    "hans-a4": ("pdf_hans_a4_path", "pdf"),
    "hant-letter": ("pdf_hant_letter_path", "pdf"),
    "hant-a4": ("pdf_hant_a4_path", "pdf"),
}


class _AdminCourseView(MoyunTenantMixin, APIView):
    is_moyun_admin_view = True
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunAdmin]


def _paginate(request, qs, transform_fn):
    paginator = StandardResultsSetPagination()
    page = paginator.paginate_queryset(qs, request)
    return paginator.get_paginated_response([transform_fn(item) for item in page])


def _extract_unique_cjk(lesson: CourseLesson) -> str:
    seen: list[str] = []
    seen_set: set[str] = set()
    for v in lesson.vocab_json or []:
        for ch in str(v.get("hans") or ""):
            if _CJK_CHAR_RE.match(ch) and ch not in seen_set:
                seen_set.add(ch)
                seen.append(ch)
    for line in lesson.lines_json or []:
        for c in line.get("chars") or []:
            ch = str(c.get("hans") or "").strip()
            if len(ch) == 1 and _CJK_CHAR_RE.match(ch) and ch not in seen_set:
                seen_set.add(ch)
                seen.append(ch)
    return "".join(seen)


def _sync_lesson_wordlist_availability(lesson: CourseLesson) -> None:
    wl = lesson.linked_wordlist
    if not wl:
        return
    available = lesson.status == CONTENT_STATUS_PUBLISHED and lesson.level.status == CONTENT_STATUS_PUBLISHED
    wl.is_available = available
    wl.unavailable_reason = "" if available else "Associated course lesson is currently unpublished."
    wl.save(update_fields=["is_available", "unavailable_reason", "updated_at"])


# --- Course Levels ---

class AdminCourseLevelListCreateView(_AdminCourseView):
    def get(self, request):
        qs = CourseLevel.objects.filter(tenant=self.moyun_tenant).order_by("sort_order", "hsk_band")
        if request.GET.get("status") in ("draft", "published", "unpublished"):
            qs = qs.filter(status=request.GET["status"])
        return _paginate(request, qs, lambda x: AdminCourseLevelSerializer(x).data)

    def post(self, request):
        ser = AdminCourseLevelSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                level = ser.save(tenant=self.moyun_tenant, status=CONTENT_STATUS_DRAFT)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A course level with this slug already exists.", status_code=409)
        return Response(AdminCourseLevelSerializer(level).data, status=201)


class AdminCourseLevelDetailView(_AdminCourseView):
    def _get(self, pk):
        lv = CourseLevel.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not lv:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course level not found.", status_code=404)
        return lv

    def get(self, request, pk):
        return Response(AdminCourseLevelSerializer(self._get(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                lv = CourseLevel.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not lv:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course level not found.", status_code=404)
                if lv.status == CONTENT_STATUS_PUBLISHED:
                    locked_lv = sorted(set(request.data.keys()) & {"slug", "hsk_band"}) if isinstance(request.data, dict) else []
                    if locked_lv:
                        raise MoyunBusinessException(
                            "WORK_PUBLISHED_LOCKED",
                            f"Unpublish this level before editing: {', '.join(locked_lv)}.",
                            status_code=409,
                        )
                ser = AdminCourseLevelSerializer(lv, data=request.data, partial=True)
                ser.is_valid(raise_exception=True)
                lv = ser.save()
                if lv.status == CONTENT_STATUS_PUBLISHED:
                    schedule_revalidate(["moyun:courses", f"moyun:course-level:{lv.slug}", "moyun:status"])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A course level with this slug already exists.", status_code=409)
        return Response(AdminCourseLevelSerializer(lv).data)

    def delete(self, request, pk):
        try:
            with transaction.atomic():
                lv = CourseLevel.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not lv:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course level not found.", status_code=404)
                if lv.status != CONTENT_STATUS_DRAFT:
                    raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish this level before deleting.", status_code=409)
                lv.delete()
        except ProtectedError:
            raise MoyunBusinessException("LEVEL_NOT_EMPTY", "Delete or move all lessons in this level first.", status_code=409)
        return Response({"deleted": True})


class AdminCourseLevelPublishView(_AdminCourseView):
    def post(self, request, pk):
        with transaction.atomic():
            lv = CourseLevel.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not lv:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course level not found.", status_code=404)
            lv.status = CONTENT_STATUS_PUBLISHED
            lv.unpublish_reason = ""
            lv.published_at = lv.published_at or timezone.now()
            lv.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
            # R2-P2-NEW-02: restore linked PresetWordlist availability for published child lessons
            pub_lessons = CourseLesson.objects.select_related("linked_wordlist").filter(
                tenant=self.moyun_tenant, level=lv, status=CONTENT_STATUS_PUBLISHED, linked_wordlist__isnull=False
            )
            for ls in pub_lessons:
                ls.linked_wordlist.is_available = True
                ls.linked_wordlist.unavailable_reason = ""
                ls.linked_wordlist.save(update_fields=["is_available", "unavailable_reason", "updated_at"])
            schedule_revalidate(["moyun:courses", f"moyun:course-level:{lv.slug}", "moyun:status"])
        return Response(AdminCourseLevelSerializer(lv).data)


class AdminCourseLevelUnpublishView(_AdminCourseView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip() if isinstance(request.data, dict) else ""
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        with transaction.atomic():
            lv = CourseLevel.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not lv:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course level not found.", status_code=404)
            lv.status = CONTENT_STATUS_UNPUBLISHED
            lv.unpublish_reason = reason
            lv.save(update_fields=["status", "unpublish_reason", "updated_at"])
            child_wordlists = PresetWordlist.objects.filter(course_lessons__level=lv, tenant=self.moyun_tenant)
            child_wordlists.update(
                is_available=False,
                unavailable_reason="Associated course level is currently unpublished.",
                updated_at=timezone.now(),
            )
            schedule_revalidate(["moyun:courses", f"moyun:course-level:{lv.slug}", "moyun:status"])
        return Response(AdminCourseLevelSerializer(lv).data)


# --- Course Lessons ---

class AdminCourseLessonListCreateView(_AdminCourseView):
    def get(self, request):
        qs = CourseLesson.objects.select_related("level", "linked_wordlist").filter(tenant=self.moyun_tenant)
        if request.GET.get("level_id"):
            qs = qs.filter(level_id=request.GET["level_id"])
        if request.GET.get("level_slug"):
            qs = qs.filter(level__slug=request.GET["level_slug"])
        if request.GET.get("status") in ("draft", "published", "unpublished"):
            qs = qs.filter(status=request.GET["status"])
        qs = qs.order_by("level__sort_order", "unit_number", "lesson_order")
        return _paginate(request, qs, lambda x: AdminCourseLessonSerializer(x).data)

    def post(self, request):
        ser = AdminCourseLessonSerializer(data=request.data, context={"tenant": self.moyun_tenant})
        ser.is_valid(raise_exception=True)
        level = ser.validated_data.get("level")
        if level.tenant_id != self.moyun_tenant.id:
            raise MoyunBusinessException("INVALID_LEVEL", "Level does not belong to MOYUN tenant.", status_code=400)
        try:
            with transaction.atomic():
                lesson = ser.save(tenant=self.moyun_tenant, status=CONTENT_STATUS_DRAFT)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A lesson with this level and slug already exists.", status_code=409)
        return Response(AdminCourseLessonSerializer(lesson).data, status=201)


class AdminCourseLessonDetailView(_AdminCourseView):
    def _get(self, pk):
        ls = (
            CourseLesson.objects.select_related("level", "linked_wordlist")
            .filter(tenant=self.moyun_tenant, id=pk)
            .first()
        )
        if not ls:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        return ls

    def get(self, request, pk):
        return Response(AdminCourseLessonSerializer(self._get(pk)).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                lesson = (
                    CourseLesson.objects.select_for_update()
                    .select_related("level", "linked_wordlist")
                    .filter(tenant=self.moyun_tenant, id=pk)
                    .first()
                )
                if not lesson:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
                if lesson.status == CONTENT_STATUS_PUBLISHED:
                    locked_touched = (
                        sorted(set(request.data.keys()) & _LOCKED_PUBLISHED_FIELDS)
                        if isinstance(request.data, dict)
                        else []
                    )
                    if locked_touched:
                        raise MoyunBusinessException(
                            "WORK_PUBLISHED_LOCKED",
                            f"Unpublish this lesson before editing media-coupled fields: {', '.join(locked_touched)}.",
                            status_code=409,
                        )
                ser = AdminCourseLessonSerializer(
                    lesson, data=request.data, partial=True, context={"tenant": self.moyun_tenant}
                )
                ser.is_valid(raise_exception=True)
                lesson = ser.save()
                if lesson.status == CONTENT_STATUS_PUBLISHED:
                    errs, ool = validate_course_lesson_for_publish(lesson)
                    if errs:
                        raise MoyunBusinessException(
                            "PUBLISH_VALIDATION_FAILED",
                            "; ".join(errs),
                            status_code=400,
                            extra={"errors": errs, "out_of_level_words": ool},
                        )
                    schedule_revalidate([
                        "moyun:courses",
                        f"moyun:course-level:{lesson.level.slug}",
                        f"moyun:course-lesson:{lesson.level.slug}:{lesson.slug}",
                        "moyun:status",
                    ])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "A lesson with this level and slug already exists.", status_code=409)
        return Response(AdminCourseLessonSerializer(lesson).data)

    def delete(self, request, pk):
        with transaction.atomic():
            lesson = (
                CourseLesson.objects.select_for_update()
                .select_related("linked_wordlist")
                .filter(tenant=self.moyun_tenant, id=pk)
                .first()
            )
            if not lesson:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
            if lesson.status != CONTENT_STATUS_DRAFT:
                raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish this lesson before deleting.", status_code=409)
            staging_dir = resolve_private_path(f"admin_staging/course_lessons/{lesson.id}")
            wl = lesson.linked_wordlist
            lesson.delete()
            if wl and wl.code.startswith("course-"):
                wl.delete()
            transaction.on_commit(lambda d=staging_dir: remove_dir_safe(d))
        return Response({"deleted": True})


class AdminCourseLessonValidateView(_AdminCourseView):
    def post(self, request, pk):
        lesson = CourseLesson.objects.select_related("level").filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        errors, out_of_level = validate_course_lesson_for_publish(lesson)
        return Response({"valid": not errors, "errors": errors, "out_of_level_words": out_of_level})


class AdminCourseLessonPublishView(_AdminCourseView):
    def post(self, request, pk):
        with transaction.atomic():
            lesson = (
                CourseLesson.objects.select_for_update()
                .select_related("level", "linked_wordlist")
                .filter(tenant=self.moyun_tenant, id=pk)
                .first()
            )
            if not lesson:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
            errors, out_of_level = validate_course_lesson_for_publish(lesson)
            if errors:
                raise MoyunBusinessException(
                    "PUBLISH_VALIDATION_FAILED",
                    "; ".join(errors),
                    status_code=400,
                    extra={"errors": errors, "out_of_level_words": out_of_level},
                )
            lesson.status = CONTENT_STATUS_PUBLISHED
            lesson.unpublish_reason = ""
            lesson.published_at = lesson.published_at or timezone.now()
            lesson.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
            promote_lesson_media_to_public(lesson)
            _sync_lesson_wordlist_availability(lesson)
            schedule_revalidate([
                "moyun:courses",
                f"moyun:course-level:{lesson.level.slug}",
                f"moyun:course-lesson:{lesson.level.slug}:{lesson.slug}",
                "moyun:status",
            ])
        return Response(AdminCourseLessonSerializer(lesson).data)


class AdminCourseLessonUnpublishView(_AdminCourseView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip() if isinstance(request.data, dict) and isinstance(request.data.get("reason"), str) else ""
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        with transaction.atomic():
            lesson = (
                CourseLesson.objects.select_for_update()
                .select_related("level", "linked_wordlist")
                .filter(tenant=self.moyun_tenant, id=pk)
                .first()
            )
            if not lesson:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
            lesson.status = CONTENT_STATUS_UNPUBLISHED
            lesson.unpublish_reason = reason
            lesson.save(update_fields=["status", "unpublish_reason", "updated_at"])
            demote_lesson_media_to_staging(lesson)
            _sync_lesson_wordlist_availability(lesson)
            schedule_revalidate([
                "moyun:courses",
                f"moyun:course-level:{lesson.level.slug}",
                f"moyun:course-lesson:{lesson.level.slug}:{lesson.slug}",
                "moyun:status",
            ])
        return Response(AdminCourseLessonSerializer(lesson).data)


class AdminCourseLessonSyncWordlistView(_AdminCourseView):
    def post(self, request, pk):
        with transaction.atomic():
            lesson = (
                CourseLesson.objects.select_for_update()
                .select_related("level", "linked_wordlist")
                .filter(tenant=self.moyun_tenant, id=pk)
                .first()
            )
            if not lesson:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
            if lesson.status == CONTENT_STATUS_PUBLISHED:
                raise MoyunBusinessException(
                    "WORK_PUBLISHED_LOCKED",
                    "Unpublish this lesson before syncing its wordlist.",
                    status_code=409,
                )
            chars_text = _extract_unique_cjk(lesson)
            if not chars_text:
                raise MoyunBusinessException("EMPTY_WORDLIST", "Lesson contains no CJK characters to sync.", status_code=400)
            code = f"course-{lesson.level.slug}-{lesson.slug}"
            if len(code) > 120:
                raise MoyunBusinessException("WORDLIST_CODE_TOO_LONG", f"Generated wordlist code exceeds 120 chars ({len(code)}).", status_code=400)
            available = lesson.status == CONTENT_STATUS_PUBLISHED and lesson.level.status == CONTENT_STATUS_PUBLISHED
            wl, _ = PresetWordlist.objects.update_or_create(
                tenant=self.moyun_tenant,
                code=code,
                defaults={
                    "textbook_name": lesson.level.title_en[:120],
                    "volume_name": f"Unit {lesson.unit_number}",
                    "unit_name": f"L{lesson.lesson_order} · {lesson.title_en}"[:120],
                    "scope_label": f"{len(chars_text)} chars",
                    "characters_text": chars_text,
                    "unique_char_count": len(chars_text),
                    "is_available": available,
                    "unavailable_reason": "" if available else "Associated course lesson is currently unpublished.",
                    "sort_order": 100 + lesson.level.hsk_band * 100 + lesson.lesson_order,
                },
            )
            lesson.linked_wordlist = wl
            lesson.save(update_fields=["linked_wordlist", "updated_at"])
        return Response({"code": wl.code, "unique_char_count": wl.unique_char_count, "is_available": wl.is_available})


class AdminCourseLessonGenerateTtsView(_AdminCourseView):
    def post(self, request, pk):
        lesson = CourseLesson.objects.select_related("level").filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if lesson.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Unpublish this lesson before regenerating audio.", status_code=409)
        body = request.data if isinstance(request.data, dict) else {}
        speaker_voices = body.get("speaker_voices")
        if speaker_voices is not None and not isinstance(speaker_voices, dict):
            raise MoyunBusinessException("INVALID_PARAM", "speaker_voices must be an object.", status_code=400)
        pronunciation_dict = body.get("pronunciation_dict")
        if pronunciation_dict is not None and not isinstance(pronunciation_dict, list):
            raise MoyunBusinessException("INVALID_PARAM", "pronunciation_dict must be a list.", status_code=400)
        default_voice = body.get("default_voice_id")
        if default_voice is not None and not isinstance(default_voice, str):
            raise MoyunBusinessException("INVALID_PARAM", "default_voice_id must be a string.", status_code=400)
        try:
            summary = generate_lesson_tts(
                lesson,
                default_voice_id=(default_voice or "").strip() or None,
                speaker_voices=speaker_voices,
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
            logger.exception("Course lesson TTS generation failed for %s: %s", lesson.id, exc)
            raise MoyunBusinessException("TTS_GENERATION_FAILED", "TTS synthesis failed; check server logs.", status_code=502)
        payload = AdminCourseLessonSerializer(lesson).data
        payload["tts_summary"] = summary
        payload["recommended_voices"] = RECOMMENDED_VOICES
        return Response(payload)


class AdminCourseLessonGeneratePdfsView(_AdminCourseView):
    def post(self, request, pk):
        lesson = CourseLesson.objects.select_related("level").filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if lesson.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Unpublish this lesson before regenerating PDFs.", status_code=409)
        renderers = {}
        new_rels: dict[str, str] = {}
        old_rels: list[str] = []
        try:
            for variant in PDF_VARIANTS:
                rel = f"admin_staging/course_lessons/{lesson.id}/{variant}-{uuid.uuid4().hex[:8]}.pdf"
                abs_p = resolve_private_path(rel)
                renderers[variant] = render_course_lesson_pdf(lesson, abs_p, variant=variant)
                new_rels[f"pdf_{variant.replace('-', '_')}_path"] = rel
            with transaction.atomic():
                locked = CourseLesson.objects.select_for_update().get(id=lesson.id)
                if locked.status == CONTENT_STATUS_PUBLISHED:
                    for rel in new_rels.values():
                        try:
                            p = resolve_private_path(rel)
                            if os.path.isfile(p):
                                os.unlink(p)
                        except (ValueError, OSError):
                            pass
                    raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Lesson was published concurrently; refusing to overwrite PDFs.", status_code=409)
                for attr, rel in new_rels.items():
                    old = getattr(locked, attr) or ""
                    if old.startswith("admin_staging/course_lessons/") and old != rel:
                        old_rels.append(old)
                    setattr(locked, attr, rel)
                locked.save(update_fields=[*new_rels.keys(), "updated_at"])
                lesson = locked
                if old_rels:
                    def _cleanup_pdfs(paths=list(old_rels)):
                        for old_r in paths:
                            try:
                                p = resolve_private_path(old_r)
                                if os.path.isfile(p):
                                    os.unlink(p)
                            except (ValueError, OSError):
                                pass

                    transaction.on_commit(_cleanup_pdfs)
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
            logger.exception("Course lesson PDF generation failed for %s: %s", lesson.id, exc)
            raise MoyunBusinessException("PDF_GENERATION_FAILED", "PDF generation failed; check server logs.", status_code=502)
        payload = AdminCourseLessonSerializer(lesson).data
        payload["renderers"] = renderers
        return Response(payload)


class AdminCourseLessonUploadMediaView(_AdminCourseView):
    parser_classes = [MultiPartParser]

    def post(self, request, pk):
        lesson = CourseLesson.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if lesson.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Unpublish this lesson before replacing media.", status_code=409)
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
        rel_staging = f"admin_staging/course_lessons/{lesson.id}/{kind}-{uuid.uuid4().hex[:8]}{ext}"
        abs_dst = resolve_private_path(rel_staging)
        os.makedirs(os.path.dirname(abs_dst), exist_ok=True)
        with open(abs_dst, "wb") as out:
            for chunk in f.chunks():
                out.write(chunk)
        with transaction.atomic():
            locked = CourseLesson.objects.select_for_update().get(id=lesson.id)
            if locked.status == CONTENT_STATUS_PUBLISHED:
                if os.path.isfile(abs_dst):
                    os.unlink(abs_dst)
                raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Lesson was published concurrently; refusing to replace media.", status_code=409)
            old = getattr(locked, attr) or ""
            setattr(locked, attr, rel_staging)
            locked.save(update_fields=[attr, "updated_at"])
            if old.startswith("admin_staging/course_lessons/") and old != rel_staging:
                def _cleanup_old(p_rel=old):
                    try:
                        old_abs = resolve_private_path(p_rel)
                        if os.path.isfile(old_abs):
                            os.unlink(old_abs)
                    except (ValueError, OSError):
                        pass

                transaction.on_commit(_cleanup_old)
        return Response({"kind": kind, "storage_path": rel_staging, "size_bytes": f.size})


class AdminCourseLessonMediaPreviewView(_AdminCourseView):
    def get(self, request, pk, kind):
        if kind not in ("audio-normal", "audio-slow"):
            raise MoyunBusinessException("INVALID_MEDIA_KIND", "Preview supports audio-normal or audio-slow.", status_code=400)
        lesson = CourseLesson.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        attr, _ = _MEDIA_KIND_ATTR[kind]
        rel = getattr(lesson, attr) or ""
        if not rel:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Audio asset not generated yet.", status_code=404)
        try:
            if rel.startswith("admin_staging/"):
                abs_path = resolve_private_path(rel)
            elif rel.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
                abs_path = resolve_public_path(rel[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :])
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


class AdminCourseLessonGenerateVocabTtsView(_AdminCourseView):
    def post(self, request, pk):
        lesson = CourseLesson.objects.select_related("level").filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if lesson.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Unpublish this lesson before regenerating vocab audio.", status_code=409)
        body = request.data if isinstance(request.data, dict) else {}
        voice_id = body.get("voice_id")
        if voice_id is not None and not isinstance(voice_id, str):
            raise MoyunBusinessException("INVALID_PARAM", "voice_id must be a string.", status_code=400)
        terms = body.get("terms")
        if terms is not None and not isinstance(terms, list):
            raise MoyunBusinessException("INVALID_PARAM", "terms must be a list.", status_code=400)
        force = body.get("force", False)
        if not isinstance(force, bool):
            raise MoyunBusinessException("INVALID_PARAM", "force must be a boolean.", status_code=400)
        try:
            summary = generate_lesson_vocab_tts(
                lesson,
                voice_id=(voice_id or "").strip() or None,
                terms=terms,
                force=force,
            )
        except LessonPublishedLockedError as exc:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", str(exc), status_code=409)
        except TtsLockConflictError as exc:
            raise MoyunBusinessException("CONFLICT", str(exc), status_code=409)
        except ValueError as exc:
            raise MoyunBusinessException("TTS_INVALID_INPUT", str(exc), status_code=400)
        except Exception as exc:
            logger.exception("Course lesson vocab TTS generation failed for %s: %s", lesson.id, exc)
            raise MoyunBusinessException("TTS_GENERATION_FAILED", "Vocab TTS synthesis failed; check server logs.", status_code=502)
        payload = AdminCourseLessonSerializer(lesson).data
        payload["vocab_tts_summary"] = summary
        return Response(payload)


class AdminCourseLessonGenerateCoachTtsView(_AdminCourseView):
    def post(self, request, pk):
        lesson = CourseLesson.objects.select_related("level").filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if lesson.status == CONTENT_STATUS_PUBLISHED:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", "Unpublish this lesson before regenerating coach audio.", status_code=409)
        body = request.data if isinstance(request.data, dict) else {}
        langs = body.get("langs")
        if langs is None:
            resolved_langs = ("en", "zh")
        elif isinstance(langs, list) and all(isinstance(x, str) and x in ("en", "zh") for x in langs):
            resolved_langs = tuple(langs)
        else:
            raise MoyunBusinessException("INVALID_PARAM", "langs must be a list containing 'en' and/or 'zh'.", status_code=400)
        step_keys = body.get("step_keys")
        if step_keys is not None and (not isinstance(step_keys, list) or any(x not in COACH_STEP_KEYS for x in step_keys)):
            raise MoyunBusinessException("INVALID_PARAM", "step_keys contains invalid step key.", status_code=400)
        force = body.get("force", False)
        if not isinstance(force, bool):
            raise MoyunBusinessException("INVALID_PARAM", "force must be a boolean.", status_code=400)
        try:
            summary = generate_lesson_coach_tts(
                lesson,
                langs=resolved_langs,
                step_keys=step_keys,
                force=force,
            )
        except LessonPublishedLockedError as exc:
            raise MoyunBusinessException("WORK_PUBLISHED_LOCKED", str(exc), status_code=409)
        except TtsLockConflictError as exc:
            raise MoyunBusinessException("CONFLICT", str(exc), status_code=409)
        except ValueError as exc:
            raise MoyunBusinessException("TTS_INVALID_INPUT", str(exc), status_code=400)
        except Exception as exc:
            logger.exception("Course lesson coach TTS generation failed for %s: %s", lesson.id, exc)
            raise MoyunBusinessException("TTS_GENERATION_FAILED", "Coach TTS synthesis failed; check server logs.", status_code=502)
        payload = AdminCourseLessonSerializer(lesson).data
        payload["coach_tts_summary"] = summary
        return Response(payload)


class AdminCourseLessonVocabAudioPreviewView(_AdminCourseView):
    def get(self, request, pk, audio_hash: str):
        if not _HASH12_RE.fullmatch(audio_hash or ""):
            raise MoyunBusinessException("INVALID_HASH", "audio_hash must be 12 lowercase hex characters.", status_code=400)
        lesson = CourseLesson.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        expected_fname = f"{audio_hash}.mp3"
        matched_rel = ""
        for meta in (lesson.vocab_audio_map_json or {}).values():
            if not isinstance(meta, dict):
                continue
            p = str(meta.get("path") or "").strip()
            if os.path.basename(p) == expected_fname:
                matched_rel = p
                break
        if not matched_rel:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Vocab audio not associated with this lesson.", status_code=404)
        try:
            staging_prefix = f"admin_staging/course_vocab/{expected_fname}"
            pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/vocab/{expected_fname}"
            if matched_rel == staging_prefix:
                abs_path = resolve_private_path(matched_rel)
            elif matched_rel == pub_prefix:
                abs_path = resolve_public_path(f"courses/vocab/{expected_fname}")
            else:
                raise MoyunBusinessException("MEDIA_NOT_FOUND", "Vocab audio path invalid.", status_code=404)
        except ValueError:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Vocab audio path invalid.", status_code=404)
        if not os.path.isfile(abs_path):
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Vocab audio file missing on disk.", status_code=404)
        resp = FileResponse(open(abs_path, "rb"), content_type="audio/mpeg")
        resp["Cache-Control"] = "private, no-store"
        resp["X-Content-Type-Options"] = "nosniff"
        return resp


class AdminCourseLessonCoachAudioPreviewView(_AdminCourseView):
    def get(self, request, pk, step_key: str, lang: str):
        if step_key not in COACH_STEP_KEYS or lang not in ("en", "zh"):
            raise MoyunBusinessException("INVALID_PARAM", "Invalid step_key or lang.", status_code=400)
        lesson = CourseLesson.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not lesson:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        meta = (lesson.coach_audio_map_json or {}).get(f"{step_key}:{lang}")
        rel = str(meta.get("path") or "").strip() if isinstance(meta, dict) else ""
        if not rel:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Coach audio not generated yet.", status_code=404)
        staging_prefix = f"admin_staging/course_lessons/{lesson.id}/"
        pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/coach/{lesson.id}/"
        try:
            if rel.startswith(staging_prefix):
                abs_path = resolve_private_path(rel)
            elif rel.startswith(pub_prefix):
                abs_path = resolve_public_path(rel[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :])
            else:
                raise MoyunBusinessException("MEDIA_NOT_FOUND", "Coach audio path outside lesson boundary.", status_code=404)
        except ValueError:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Coach audio path invalid.", status_code=404)
        if not os.path.isfile(abs_path):
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Coach audio file missing on disk.", status_code=404)
        resp = FileResponse(open(abs_path, "rb"), content_type="audio/mpeg")
        resp["Cache-Control"] = "private, no-store"
        resp["X-Content-Type-Options"] = "nosniff"
        return resp


# --- Pinyin Clips Admin ---

class AdminPinyinClipListCreateView(_AdminCourseView):
    def get(self, request):
        qs = PinyinAudioClip.objects.filter(tenant=self.moyun_tenant).order_by("category", "canonical_syllable", "tone")
        if request.GET.get("category"):
            qs = qs.filter(category=request.GET["category"])
        return _paginate(request, qs, lambda x: AdminPinyinAudioClipSerializer(x).data)

    def post(self, request):
        ser = AdminPinyinAudioClipSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                clip = ser.save(tenant=self.moyun_tenant)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "Clip already exists for this syllable and tone.", status_code=409)
        return Response(AdminPinyinAudioClipSerializer(clip).data, status=201)


class AdminPinyinClipDetailView(_AdminCourseView):
    def patch(self, request, pk):
        clip = PinyinAudioClip.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not clip:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Pinyin clip not found.", status_code=404)
        ser = AdminPinyinAudioClipSerializer(clip, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                clip = ser.save()
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "Clip already exists for this syllable and tone.", status_code=409)
        return Response(AdminPinyinAudioClipSerializer(clip).data)


class AdminPinyinClipRegenerateTtsView(_AdminCourseView):
    def post(self, request, pk):
        clip = PinyinAudioClip.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not clip:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Pinyin clip not found.", status_code=404)
        body = request.data if isinstance(request.data, dict) else {}
        voice_id = body.get("voice_id")
        if voice_id is not None and not isinstance(voice_id, str):
            raise MoyunBusinessException("INVALID_PARAM", "voice_id must be a string.", status_code=400)
        try:
            res = synthesize_pinyin_clip(
                clip,
                voice_id=(voice_id or "").strip() or None,
                force=True,
            )
        except ValueError as exc:
            raise MoyunBusinessException("TTS_INVALID_INPUT", str(exc), status_code=400)
        except Exception as exc:
            logger.exception("Pinyin clip TTS regeneration failed for %s: %s", clip.id, exc)
            raise MoyunBusinessException("TTS_GENERATION_FAILED", "Pinyin TTS synthesis failed; check server logs.", status_code=502)
        payload = AdminPinyinAudioClipSerializer(clip).data
        payload["tts_result"] = res
        return Response(payload)


# --- Student Progress Admin (Read-Only) ---


def _clean_completed_steps(raw) -> list[int]:
    if not isinstance(raw, list):
        return []
    return sorted({s for s in raw if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= 6})


def _study_activity_counts(raw) -> dict[str, int]:
    act = raw if isinstance(raw, dict) else {}
    read_works = act.get("readWorks") if isinstance(act.get("readWorks"), dict) else {}
    completed_quizzes = act.get("completedQuizzes") if isinstance(act.get("completedQuizzes"), dict) else {}
    practiced_chars = act.get("practicedChars") if isinstance(act.get("practicedChars"), dict) else {}
    return {
        "read_works_count": len(read_works),
        "completed_quizzes_count": len(completed_quizzes),
        "practiced_chars_count": len(practiced_chars),
    }


def _progress_status(completed_at, current_step: int, attempts: int, completed_steps: list[int]) -> str:
    if completed_at is not None:
        return "completed"
    if current_step > 1 or attempts > 0 or bool(completed_steps):
        return "in_progress"
    return "not_started"


def _fmt_iso(dt) -> str | None:
    if not dt:
        return None
    return dt.isoformat().replace("+00:00", "Z")


class AdminStudentProgressListView(_AdminCourseView):
    def get(self, request):
        level_slug = (request.GET.get("level_slug") or "").strip()
        status_filter = (request.GET.get("status") or "all").strip()
        q = (request.GET.get("q") or "").strip()
        ordering = (request.GET.get("ordering") or "-last_studied_at").strip()

        lesson_qs = CourseLesson.objects.filter(
            tenant=self.moyun_tenant,
            status=CONTENT_STATUS_PUBLISHED,
            level__status=CONTENT_STATUS_PUBLISHED,
        )
        if level_slug:
            lesson_qs = lesson_qs.filter(level__slug=level_slug)
        published_lesson_ids = list(lesson_qs.values_list("id", flat=True))
        total_lessons = len(published_lesson_ids)

        progress_filter = Q(
            moyun_course_progress__tenant=self.moyun_tenant,
            moyun_course_progress__lesson_id__in=published_lesson_ids,
        )
        active_filter = progress_filter & (
            Q(moyun_course_progress__completed_at__isnull=False)
            | Q(moyun_course_progress__current_step__gt=1)
            | Q(moyun_course_progress__attempts__gt=0)
            | ~Q(moyun_course_progress__completed_steps_json=[])
        )
        in_progress_filter = progress_filter & Q(moyun_course_progress__completed_at__isnull=True) & (
            Q(moyun_course_progress__current_step__gt=1)
            | Q(moyun_course_progress__attempts__gt=0)
            | ~Q(moyun_course_progress__completed_steps_json=[])
        )

        members_qs = (
            Member.objects.filter(tenant=self.moyun_tenant, is_deleted=False, parent__isnull=True)
            .annotate(
                completed_count=Count(
                    "moyun_course_progress",
                    filter=progress_filter & Q(moyun_course_progress__completed_at__isnull=False),
                    distinct=True,
                ),
                in_progress_count=Count(
                    "moyun_course_progress",
                    filter=in_progress_filter,
                    distinct=True,
                ),
                active_rows_count=Count(
                    "moyun_course_progress",
                    filter=active_filter,
                    distinct=True,
                ),
                avg_quiz_score=Avg(
                    "moyun_course_progress__best_quiz_score",
                    filter=progress_filter & Q(moyun_course_progress__attempts__gt=0),
                ),
                last_studied_at=Max(
                    "moyun_course_progress__last_studied_at",
                    filter=progress_filter,
                ),
            )
        )

        # Global summary over all non-deleted top-level members for current level scope
        total_students = members_qs.count()
        active_students = members_qs.filter(active_rows_count__gt=0).count()
        students_with_completions = members_qs.filter(completed_count__gt=0).count()
        total_lesson_completions = CourseProgress.objects.filter(
            tenant=self.moyun_tenant,
            member__tenant=self.moyun_tenant,
            member__is_deleted=False,
            member__parent__isnull=True,
            lesson_id__in=published_lesson_ids,
            completed_at__isnull=False,
        ).count()

        if q:
            members_qs = members_qs.filter(
                Q(username__icontains=q) | Q(nick_name__icontains=q) | Q(email__icontains=q)
            )
        if status_filter == "active":
            members_qs = members_qs.filter(active_rows_count__gt=0)
        elif status_filter == "completed_any":
            members_qs = members_qs.filter(completed_count__gt=0)
        elif status_filter == "not_started":
            members_qs = members_qs.filter(active_rows_count=0)

        if ordering == "-completed_count":
            members_qs = members_qs.order_by(
                "-completed_count",
                F("last_studied_at").desc(nulls_last=True),
                "-id",
            )
        elif ordering == "-date_joined":
            members_qs = members_qs.order_by("-date_joined", "-id")
        else:
            members_qs = members_qs.order_by(
                F("last_studied_at").desc(nulls_last=True),
                "-completed_count",
                "-id",
            )

        paginator = StandardResultsSetPagination()
        page = paginator.paginate_queryset(members_qs, request)
        page_member_ids = [m.id for m in page]
        profiles_by_member = {
            p.member_id: p.study_activity_json
            for p in MoyunMemberProfile.objects.filter(
                tenant=self.moyun_tenant, member_id__in=page_member_ids
            ).only("member_id", "study_activity_json")
        }

        results = []
        for m in page:
            completed_cnt = int(m.completed_count or 0)
            in_prog_cnt = int(m.in_progress_count or 0)
            not_started_cnt = max(0, total_lessons - completed_cnt - in_prog_cnt)
            completion_pct = round((completed_cnt / total_lessons) * 100) if total_lessons > 0 else 0
            act = _study_activity_counts(profiles_by_member.get(m.id))
            results.append(
                {
                    "member_id": m.id,
                    "username": m.username,
                    "nick_name": getattr(m, "nick_name", "") or "",
                    "email": m.email,
                    "date_joined": _fmt_iso(getattr(m, "date_joined", None)),
                    "completed_count": completed_cnt,
                    "in_progress_count": in_prog_cnt,
                    "not_started_count": not_started_cnt,
                    "total_lessons": total_lessons,
                    "completion_pct": completion_pct,
                    "avg_quiz_score": round(m.avg_quiz_score) if m.avg_quiz_score is not None else None,
                    "last_studied_at": _fmt_iso(m.last_studied_at),
                    "read_works_count": act["read_works_count"],
                    "practiced_chars_count": act["practiced_chars_count"],
                }
            )

        resp = paginator.get_paginated_response(results)
        resp.data["summary"] = {
            "total_students": total_students,
            "active_students": active_students,
            "students_with_completions": students_with_completions,
            "total_published_lessons": total_lessons,
            "total_lesson_completions": total_lesson_completions,
        }
        return resp


class AdminStudentProgressDetailView(_AdminCourseView):
    def get(self, request, member_id: int):
        member = (
            Member.objects.filter(
                id=member_id,
                tenant=self.moyun_tenant,
                is_deleted=False,
                parent__isnull=True,
            ).first()
        )
        if not member:
            raise MoyunBusinessException("MEMBER_NOT_FOUND", "Student member not found.", status_code=404)

        level_slug = (request.GET.get("level_slug") or "").strip()
        status_filter = (request.GET.get("status") or "all").strip()

        published_levels = list(
            CourseLevel.objects.filter(tenant=self.moyun_tenant, status=CONTENT_STATUS_PUBLISHED).order_by(
                "sort_order", "hsk_band", "slug"
            )
        )
        all_lessons = list(
            CourseLesson.objects.select_related("level")
            .filter(
                tenant=self.moyun_tenant,
                status=CONTENT_STATUS_PUBLISHED,
                level__status=CONTENT_STATUS_PUBLISHED,
            )
            .order_by("level__sort_order", "unit_number", "lesson_order", "slug")
        )
        progress_by_lesson = {
            cp.lesson_id: cp
            for cp in CourseProgress.objects.filter(
                tenant=self.moyun_tenant,
                member=member,
                lesson_id__in=[ls.id for ls in all_lessons],
            )
        }

        level_stats: dict = {
            lv.id: {
                "level_id": str(lv.id),
                "level_slug": lv.slug,
                "hsk_band": lv.hsk_band,
                "title_en": lv.title_en,
                "title_zh": lv.title_zh,
                "total_lessons": 0,
                "completed_count": 0,
                "in_progress_count": 0,
                "completion_pct": 0,
            }
            for lv in published_levels
        }

        total_completed = 0
        total_in_progress = 0
        quiz_scores: list[int] = []
        last_studied_dt = None
        lessons_payload: list[dict] = []

        for ls in all_lessons:
            cp = progress_by_lesson.get(ls.id)
            completed_steps = _clean_completed_steps(cp.completed_steps_json) if cp else []
            current_step = int(cp.current_step) if cp else 1
            attempts = int(cp.attempts) if cp else 0
            completed_at = cp.completed_at if cp else None
            st = _progress_status(completed_at, current_step, attempts, completed_steps)

            if ls.level_id in level_stats:
                level_stats[ls.level_id]["total_lessons"] += 1
                if st == "completed":
                    level_stats[ls.level_id]["completed_count"] += 1
                elif st == "in_progress":
                    level_stats[ls.level_id]["in_progress_count"] += 1

            if st == "completed":
                total_completed += 1
            elif st == "in_progress":
                total_in_progress += 1

            best_score = int(cp.best_quiz_score) if (cp and attempts > 0) else None
            if best_score is not None:
                quiz_scores.append(best_score)

            if cp and cp.last_studied_at and (last_studied_dt is None or cp.last_studied_at > last_studied_dt):
                last_studied_dt = cp.last_studied_at

            if level_slug and ls.level.slug != level_slug:
                continue
            if status_filter in ("completed", "in_progress", "not_started") and st != status_filter:
                continue

            lessons_payload.append(
                {
                    "lesson_id": str(ls.id),
                    "level_slug": ls.level.slug,
                    "level_title_en": ls.level.title_en,
                    "hsk_band": ls.level.hsk_band,
                    "unit_number": ls.unit_number,
                    "lesson_order": ls.lesson_order,
                    "lesson_slug": ls.slug,
                    "title_hans": ls.title_hans,
                    "title_en": ls.title_en,
                    "status": st,
                    "completed_at": _fmt_iso(completed_at),
                    "completion_source": cp.completion_source if cp else "",
                    "current_step": current_step,
                    "completed_steps": completed_steps,
                    "best_quiz_score": best_score,
                    "attempts": attempts,
                    "last_studied_at": _fmt_iso(cp.last_studied_at if cp else None),
                }
            )

        levels_out = []
        for stat in level_stats.values():
            tot = stat["total_lessons"]
            stat["completion_pct"] = round((stat["completed_count"] / tot) * 100) if tot > 0 else 0
            levels_out.append(stat)

        total_lessons_all = len(all_lessons)
        profile = MoyunMemberProfile.objects.filter(tenant=self.moyun_tenant, member=member).only("study_activity_json").first()
        return Response(
            {
                "member": {
                    "member_id": member.id,
                    "username": member.username,
                    "nick_name": getattr(member, "nick_name", "") or "",
                    "email": member.email,
                    "date_joined": _fmt_iso(getattr(member, "date_joined", None)),
                },
                "summary": {
                    "total_lessons": total_lessons_all,
                    "completed_count": total_completed,
                    "in_progress_count": total_in_progress,
                    "not_started_count": max(0, total_lessons_all - total_completed - total_in_progress),
                    "completion_pct": round((total_completed / total_lessons_all) * 100) if total_lessons_all > 0 else 0,
                    "avg_quiz_score": round(sum(quiz_scores) / len(quiz_scores)) if quiz_scores else None,
                    "last_studied_at": _fmt_iso(last_studied_dt),
                },
                "levels": levels_out,
                "lessons": lessons_payload,
                "study_activity": _study_activity_counts(profile.study_activity_json if profile else None),
            }
        )
