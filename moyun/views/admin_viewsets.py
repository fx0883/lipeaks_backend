from rest_framework.response import Response
from moyun.models import (
    CourseLesson,
    CourseLevel,
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    PinyinAudioClip,
    PresetWordlist,
    ReadingWork,
    ZhuyinLexiconEntry,
)
from moyun.serializers.admin import (
    AdminDailyPoemSerializer,
    AdminGuideArticleSerializer,
    AdminHanziEntrySerializer,
    AdminPresetWordlistSerializer,
    AdminReadingWorkSerializer,
    AdminZhuyinLexiconSerializer,
)
from moyun.serializers.course import (
    AdminCourseLessonSerializer,
    AdminCourseLevelSerializer,
    AdminPinyinAudioClipSerializer,
)
from . import admin as legacy_admin
from . import course_admin as legacy_course_admin
from .admin_base import AdminBaseViewSet


class AdminWorkViewSet(AdminBaseViewSet):
    queryset = ReadingWork.objects.all()
    serializer_class = AdminReadingWorkSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_admin.AdminWorkListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_admin.AdminWorkListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminWorkDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminWorkDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminWorkDetailView.as_view()(request._request, pk=pk)


class AdminHanziViewSet(AdminBaseViewSet):
    queryset = HanziEntry.objects.all()
    serializer_class = AdminHanziEntrySerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_admin.AdminHanziListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_admin.AdminHanziListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminHanziDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminHanziDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminHanziDetailView.as_view()(request._request, pk=pk)


class AdminZhuyinViewSet(AdminBaseViewSet):
    queryset = ZhuyinLexiconEntry.objects.all()
    serializer_class = AdminZhuyinLexiconSerializer
    # Strictly disallow PUT/DELETE/single-GET to preserve original surface.
    http_method_names = ["get", "post", "patch", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_admin.AdminZhuyinListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_admin.AdminZhuyinListCreateView.as_view()(request._request)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminZhuyinDetailView.as_view()(request._request, pk=pk)


class AdminDailyPoemViewSet(AdminBaseViewSet):
    queryset = DailyPoemCard.objects.all()
    serializer_class = AdminDailyPoemSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_admin.AdminDailyPoemListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_admin.AdminDailyPoemListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminDailyPoemDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminDailyPoemDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminDailyPoemDetailView.as_view()(request._request, pk=pk)


class AdminGuideViewSet(AdminBaseViewSet):
    queryset = GuideArticle.objects.all()
    serializer_class = AdminGuideArticleSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_admin.AdminGuideListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_admin.AdminGuideListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminGuideDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminGuideDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminGuideDetailView.as_view()(request._request, pk=pk)


class AdminWordlistViewSet(AdminBaseViewSet):
    queryset = PresetWordlist.objects.all()
    serializer_class = AdminPresetWordlistSerializer
    # Detail supports only PATCH / DELETE (no GET / PUT).
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_admin.AdminWordlistListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_admin.AdminWordlistListCreateView.as_view()(request._request)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminWordlistDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_admin.AdminWordlistDetailView.as_view()(request._request, pk=pk)


class AdminCourseLevelViewSet(AdminBaseViewSet):
    queryset = CourseLevel.objects.all()
    serializer_class = AdminCourseLevelSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_course_admin.AdminCourseLevelListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_course_admin.AdminCourseLevelListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminCourseLevelDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminCourseLevelDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminCourseLevelDetailView.as_view()(request._request, pk=pk)


class AdminCourseLessonViewSet(AdminBaseViewSet):
    queryset = CourseLesson.objects.all()
    serializer_class = AdminCourseLessonSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_course_admin.AdminCourseLessonListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_course_admin.AdminCourseLessonListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminCourseLessonDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminCourseLessonDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminCourseLessonDetailView.as_view()(request._request, pk=pk)


class AdminPinyinClipViewSet(AdminBaseViewSet):
    queryset = PinyinAudioClip.objects.all()
    serializer_class = AdminPinyinAudioClipSerializer
    # Strictly disallow PUT/DELETE/single-GET to preserve original surface.
    http_method_names = ["get", "post", "patch", "head", "options"]

    def list(self, request, *args, **kwargs):
        return legacy_course_admin.AdminPinyinClipListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return legacy_course_admin.AdminPinyinClipListCreateView.as_view()(request._request)

    def partial_update(self, request, pk=None, *args, **kwargs):
        return legacy_course_admin.AdminPinyinClipDetailView.as_view()(request._request, pk=pk)
