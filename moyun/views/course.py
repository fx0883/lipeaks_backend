import uuid
from django.db import transaction
from django.db.models import Count, F, Q
from django.shortcuts import redirect
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from common.authentication.api_auth import APIJWTAuthentication
from common.viewsets import TenantModelViewSet
from moyun.constants import COURSE_PROGRESS_SYNC_MAX_ITEMS, PDF_VARIANTS
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunBinaryResponseMixin, MoyunTenantMixin
from moyun.models import CourseLesson, CourseLevel, CourseProgress, PinyinAudioClip
from moyun.permissions import IsMoyunMemberTenant, MoyunPublicReadPermission
from moyun.serializers.course import (
    CourseLessonDetailSerializer,
    CourseLessonSummarySerializer,
    CourseLevelPublicSerializer,
    CourseProgressSerializer,
    PinyinAudioClipPublicSerializer,
)
from moyun.serializers.public import _media_url
from moyun.services.worksheet_service import lock_profile_and_assert_not_deleting
from moyun.throttles import CourseProgressThrottle
from moyun.views.public import _alternatives


class _PublicCourseViewSet(MoyunTenantMixin, TenantModelViewSet):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [MoyunPublicReadPermission]
    pagination_class = None
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        return self.queryset.filter(tenant=self.moyun_tenant)


class _PublicCourseAPIView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [MoyunPublicReadPermission]


def _validate_quiz_score(raw_score) -> int | None:
    if raw_score is None:
        return None
    if isinstance(raw_score, bool) or not isinstance(raw_score, int):
        raise MoyunBusinessException("INVALID_QUIZ_SCORE", "quiz_score must be an integer between 0 and 100.", status_code=400)
    if raw_score < 0 or raw_score > 100:
        raise MoyunBusinessException("INVALID_QUIZ_SCORE", "quiz_score must be between 0 and 100.", status_code=400)
    return raw_score


def resolve_course_lesson_visibility(tenant, level_slug: str, lesson_slug: str):
    """Enforce exact 3x3 (level.status, lesson.status) truth table."""
    level = CourseLevel.objects.filter(tenant=tenant, slug=level_slug).first()
    if not level or level.status == "draft":
        return None, "not_found", ""
    lesson = (
        CourseLesson.objects.select_related("level", "linked_wordlist")
        .filter(tenant=tenant, level=level, slug=lesson_slug)
        .first()
    )
    if not lesson or lesson.status == "draft":
        return None, "not_found", ""
    if level.status == "published" and lesson.status == "published":
        return lesson, "published", ""
    reason = lesson.unpublish_reason or level.unpublish_reason or "This lesson is no longer published."
    return lesson, "unpublished", reason


class CourseLevelPublicViewSet(_PublicCourseViewSet):
    queryset = CourseLevel.objects.all()
    serializer_class = CourseLevelPublicSerializer
    lookup_field = "slug"
    lookup_url_kwarg = "level_slug"

    def list(self, request, *args, **kwargs):
        levels = list(
            self.get_queryset()
            .filter(status="published")
            .annotate(published_lesson_count=Count("lessons", filter=Q(lessons__status="published")))
            .order_by("sort_order", "hsk_band")
        )
        lesson_ids_by_level: dict = {lv.id: [] for lv in levels}
        if levels:
            rows = (
                CourseLesson.objects.filter(
                    tenant=self.moyun_tenant,
                    status="published",
                    level_id__in=list(lesson_ids_by_level.keys()),
                )
                .order_by("unit_number", "lesson_order", "slug")
                .values_list("level_id", "id")
            )
            for level_id, lesson_id in rows:
                lesson_ids_by_level[level_id].append(str(lesson_id))
        for lv in levels:
            lv._published_lesson_ids = lesson_ids_by_level.get(lv.id, [])
        return Response(CourseLevelPublicSerializer(levels, many=True).data)

    def retrieve(self, request, level_slug: str = "", *args, **kwargs):
        level = (
            self.get_queryset()
            .filter(slug=level_slug)
            .annotate(published_lesson_count=Count("lessons", filter=Q(lessons__status="published")))
            .first()
        )
        if not level or level.status == "draft":
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course level not found.", status_code=404)
        if level.status == "unpublished":
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                level.unpublish_reason or "This course level is no longer published.",
                status_code=410,
                extra={"alternatives": _alternatives(self.moyun_tenant)},
            )
        lessons = list(
            CourseLesson.objects.select_related("level")
            .filter(tenant=self.moyun_tenant, level=level, status="published")
            .order_by("unit_number", "lesson_order", "slug")
        )
        level._published_lesson_ids = [str(ls.id) for ls in lessons]
        return Response(
            {
                "level": CourseLevelPublicSerializer(level).data,
                "lessons": CourseLessonSummarySerializer(lessons, many=True).data,
            }
        )


class CourseLessonPublicViewSet(MoyunBinaryResponseMixin, _PublicCourseViewSet):
    queryset = CourseLesson.objects.select_related("level", "linked_wordlist")
    serializer_class = CourseLessonDetailSerializer

    def retrieve(self, request, level_slug: str = "", lesson_slug: str = "", *args, **kwargs):
        lesson, vis, reason = resolve_course_lesson_visibility(self.moyun_tenant, level_slug, lesson_slug)
        if vis == "not_found":
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if vis == "unpublished":
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                reason,
                status_code=410,
                extra={"alternatives": _alternatives(self.moyun_tenant)},
            )
        return Response(CourseLessonDetailSerializer(lesson).data)

    @action(detail=False, methods=["get"])
    def pdf(self, request, level_slug: str = "", lesson_slug: str = "", variant: str = ""):
        if variant not in PDF_VARIANTS:
            raise MoyunBusinessException("INVALID_VARIANT", "Unsupported PDF variant.", status_code=400)
        lesson, vis, reason = resolve_course_lesson_visibility(self.moyun_tenant, level_slug, lesson_slug)
        if vis == "not_found":
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Course lesson not found.", status_code=404)
        if vis == "unpublished":
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                reason,
                status_code=410,
                extra={"alternatives": _alternatives(self.moyun_tenant)},
            )
        rel = getattr(lesson, f"pdf_{variant.replace('-', '_')}_path") or ""
        url = _media_url(rel)
        if not url:
            raise MoyunBusinessException("PDF_NOT_FOUND", "Lesson PDF is not available.", status_code=404)
        return redirect(url)


class PinyinClipPublicViewSet(_PublicCourseViewSet):
    queryset = PinyinAudioClip.objects.all()
    serializer_class = PinyinAudioClipPublicSerializer

    def list(self, request, *args, **kwargs):
        clips = (
            self.get_queryset()
            .filter(is_published=True)
            .exclude(audio_path="")
            .order_by("category", "canonical_syllable", "tone")
        )
        resp = Response(PinyinAudioClipPublicSerializer(clips, many=True).data)
        resp["Cache-Control"] = "public, max-age=3600"
        return resp


class CourseSitemapEntriesView(_PublicCourseAPIView):
    def get(self, request):
        levels = list(
            CourseLevel.objects.filter(tenant=self.moyun_tenant, status="published")
            .order_by("sort_order")
            .values("slug", "updated_at")
        )
        lessons = list(
            CourseLesson.objects.filter(
                tenant=self.moyun_tenant, status="published", level__status="published"
            )
            .order_by("level__sort_order", "unit_number", "lesson_order")
            .values("level__slug", "slug", "updated_at")
        )
        return Response(
            {
                "levels": [
                    {"level_slug": lv["slug"], "updated_at": lv["updated_at"].isoformat().replace("+00:00", "Z")}
                    for lv in levels
                ],
                "lessons": [
                    {
                        "level_slug": ls["level__slug"],
                        "lesson_slug": ls["slug"],
                        "updated_at": ls["updated_at"].isoformat().replace("+00:00", "Z"),
                    }
                    for ls in lessons
                ],
            }
        )


def _upsert_progress(
    tenant,
    member,
    lesson: CourseLesson,
    *,
    completed: bool | None,
    quiz_score: int | None,
    submission_id: str,
) -> tuple[CourseProgress, bool]:
    now = timezone.now()
    prog, created = CourseProgress.objects.select_for_update().get_or_create(
        tenant=tenant,
        member=member,
        lesson=lesson,
        defaults={
            "completed_at": now if completed else None,
            "best_quiz_score": quiz_score if quiz_score is not None else 0,
            "attempts": 1 if (quiz_score is not None or completed) else 0,
            "last_submission_id": submission_id,
        },
    )
    if created:
        return prog, True
    if submission_id and prog.last_submission_id == submission_id:
        return prog, False

    update_fields = ["last_studied_at"]
    if completed is True and not prog.completed_at:
        prog.completed_at = now
        update_fields.append("completed_at")
    if quiz_score is not None and quiz_score > prog.best_quiz_score:
        prog.best_quiz_score = quiz_score
        update_fields.append("best_quiz_score")
    if quiz_score is not None or completed:
        prog.attempts = F("attempts") + 1
        update_fields.append("attempts")
    if submission_id:
        prog.last_submission_id = submission_id
        update_fields.append("last_submission_id")
    prog.save(update_fields=update_fields)
    prog.refresh_from_db()
    return prog, True


class CourseProgressViewSet(MoyunTenantMixin, TenantModelViewSet):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]
    queryset = CourseProgress.objects.select_related("lesson", "lesson__level")
    serializer_class = CourseProgressSerializer
    pagination_class = None
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return (
            CourseProgress.objects.select_related("lesson", "lesson__level")
            .filter(tenant=self.moyun_tenant, member=self.request.user)
            .order_by("lesson__level__sort_order", "lesson__unit_number", "lesson__lesson_order")
        )

    def list(self, request, *args, **kwargs):
        return Response(CourseProgressSerializer(self.get_queryset(), many=True).data)

    @action(detail=False, methods=["post"], throttle_classes=[CourseProgressThrottle])
    def upsert_lesson_progress(self, request, lesson_id=None):
        if not isinstance(request.data, dict):
            raise MoyunBusinessException("INVALID_BODY", "JSON object expected.", status_code=400)
        completed = request.data.get("completed")
        if completed is not None and not isinstance(completed, bool):
            raise MoyunBusinessException("INVALID_PARAM", "completed must be a boolean.", status_code=400)
        quiz_score = _validate_quiz_score(request.data.get("quiz_score"))
        raw_sub = request.data.get("client_submission_id")
        if raw_sub is not None and not isinstance(raw_sub, str):
            raise MoyunBusinessException("INVALID_PARAM", "client_submission_id must be a string.", status_code=400)
        sub_id = (raw_sub or "").strip()[:64]

        with transaction.atomic():
            lock_profile_and_assert_not_deleting(self.moyun_tenant, request.user)
            lesson = (
                CourseLesson.objects.select_related("level")
                .filter(id=lesson_id, tenant=self.moyun_tenant)
                .first()
            )
            if not lesson or lesson.status != "published" or lesson.level.status != "published":
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Published course lesson not found.", status_code=404)
            prog, _ = _upsert_progress(
                self.moyun_tenant,
                request.user,
                lesson,
                completed=completed,
                quiz_score=quiz_score,
                submission_id=sub_id,
            )
        return Response(CourseProgressSerializer(prog).data)

    @action(detail=False, methods=["post"], throttle_classes=[CourseProgressThrottle])
    def sync(self, request):
        items = request.data.get("items") if isinstance(request.data, dict) else None
        if not isinstance(items, list):
            raise MoyunBusinessException("INVALID_BODY", "items must be a list.", status_code=400)
        if len(items) > COURSE_PROGRESS_SYNC_MAX_ITEMS:
            raise MoyunBusinessException(
                "SYNC_LIMIT_EXCEEDED",
                f"Maximum {COURSE_PROGRESS_SYNC_MAX_ITEMS} progress items per sync request.",
                status_code=400,
            )
        merged = 0
        skipped = 0
        merged_lesson_ids: list[str] = []
        skipped_lesson_ids: list[str] = []
        with transaction.atomic():
            lock_profile_and_assert_not_deleting(self.moyun_tenant, request.user)
            for item in items:
                if not isinstance(item, dict):
                    skipped += 1
                    continue
                raw_lid = str(item.get("lesson_id") or "")
                try:
                    lid = uuid.UUID(raw_lid)
                except ValueError:
                    skipped += 1
                    if raw_lid:
                        skipped_lesson_ids.append(raw_lid)
                    continue
                lesson = (
                    CourseLesson.objects.select_related("level")
                    .filter(id=lid, tenant=self.moyun_tenant, status="published", level__status="published")
                    .first()
                )
                if not lesson:
                    skipped += 1
                    skipped_lesson_ids.append(str(lid))
                    continue
                raw_completed = item.get("completed")
                if raw_completed is not None and not isinstance(raw_completed, bool):
                    skipped += 1
                    skipped_lesson_ids.append(str(lid))
                    continue
                completed = raw_completed
                raw_score = item.get("quiz_score")
                if raw_score is not None and (
                    isinstance(raw_score, bool)
                    or not isinstance(raw_score, int)
                    or raw_score < 0
                    or raw_score > 100
                ):
                    skipped += 1
                    skipped_lesson_ids.append(str(lid))
                    continue
                raw_sub = item.get("client_submission_id")
                if raw_sub is not None and not isinstance(raw_sub, str):
                    skipped += 1
                    skipped_lesson_ids.append(str(lid))
                    continue
                sub_id = (raw_sub or "").strip()[:64]
                _, updated = _upsert_progress(
                    self.moyun_tenant,
                    request.user,
                    lesson,
                    completed=completed,
                    quiz_score=raw_score,
                    submission_id=sub_id,
                )
                if updated:
                    merged += 1
                else:
                    skipped += 1
                merged_lesson_ids.append(str(lid))
            rows = self.get_queryset()
            serialized = CourseProgressSerializer(rows, many=True).data
        return Response(
            {
                "merged": merged,
                "skipped": skipped,
                "merged_lesson_ids": sorted(set(merged_lesson_ids)),
                "skipped_lesson_ids": sorted(set(skipped_lesson_ids)),
                "progress": serialized,
            }
        )
