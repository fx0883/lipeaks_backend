from django.urls import path
from moyun.views import account, auth, privacy, public, sample_pack, worksheet

app_name = "moyun"

urlpatterns = [
    # Public content
    path("content-status/", public.ContentStatusView.as_view(), name="content-status"),
    path("daily-poem/", public.DailyPoemView.as_view(), name="daily-poem"),
    path("works/", public.WorkListView.as_view(), name="work-list"),
    path("works/<str:channel>/<slug:slug>/", public.WorkDetailView.as_view(), name="work-detail"),
    path("works/<str:channel>/<slug:slug>/pdf/<str:variant>/", public.WorkPdfView.as_view(), name="work-pdf"),
    path("hanzi/", public.HanziListView.as_view(), name="hanzi-list"),
    path("hanzi/lookup/", public.HanziLookupView.as_view(), name="hanzi-lookup"),
    path("hanzi/u<str:hex_code>/", public.HanziDetailView.as_view(), name="hanzi-detail"),
    path("zhuyin-lookup/", public.ZhuyinLookupView.as_view(), name="zhuyin-lookup"),
    path("guides/", public.GuideListView.as_view(), name="guide-list"),
    path("guides/<slug:slug>/", public.GuideDetailView.as_view(), name="guide-detail"),
    path("wordlists/", public.WordlistListView.as_view(), name="wordlist-list"),
    # Auth
    path("auth/magic-link/request/", auth.MagicLinkRequestView.as_view(), name="magic-link-request"),
    path("auth/magic-link/verify/", auth.MagicLinkVerifyView.as_view(), name="magic-link-verify"),
    path("auth/refresh/", auth.MoyunRefreshView.as_view(), name="auth-refresh"),
    path("auth/session/", auth.MoyunSessionView.as_view(), name="auth-session"),
    path("auth/logout/", auth.MoyunLogoutView.as_view(), name="auth-logout"),
    # Sample packs
    path("sample-packs/request/", sample_pack.SamplePackRequestView.as_view(), name="sample-pack-request"),
    path("sample-packs/confirm/", sample_pack.SamplePackConfirmView.as_view(), name="sample-pack-confirm"),
    path("sample-packs/download/<str:token>/", sample_pack.SamplePackDownloadView.as_view(), name="sample-pack-download"),
    # Account
    path("account/overview/", account.AccountOverviewView.as_view(), name="account-overview"),
    path("account/preferences/", account.AccountPreferencesView.as_view(), name="account-preferences"),
    path("account/preferences/reset/", account.AccountPreferencesResetView.as_view(), name="account-preferences-reset"),
    # Worksheets
    path("worksheets/", worksheet.WorksheetListView.as_view(), name="worksheet-list"),
    path("worksheets/uploads/", worksheet.WorksheetUploadCreateView.as_view(), name="worksheet-upload-create"),
    path("worksheets/uploads/<uuid:session_id>/", worksheet.WorksheetUploadDetailView.as_view(), name="worksheet-upload-detail"),
    path("worksheets/uploads/<uuid:session_id>/files/", worksheet.WorksheetUploadFileView.as_view(), name="worksheet-upload-file"),
    path("worksheets/commit/", worksheet.WorksheetCommitView.as_view(), name="worksheet-commit"),
    path("worksheets/<uuid:record_id>/", worksheet.WorksheetDetailView.as_view(), name="worksheet-detail"),
    path("worksheets/<uuid:record_id>/files/<uuid:file_id>/download/", worksheet.WorksheetFileDownloadView.as_view(), name="worksheet-file-download"),
    # Privacy
    path("privacy/status/", privacy.PrivacyStatusView.as_view(), name="privacy-status"),
    path("privacy/exports/", privacy.PrivacyExportCreateView.as_view(), name="privacy-export-create"),
    path("privacy/exports/<uuid:export_id>/retry/", privacy.PrivacyExportRetryView.as_view(), name="privacy-export-retry"),
    path("privacy/exports/<uuid:export_id>/download/", privacy.PrivacyExportDownloadView.as_view(), name="privacy-export-download"),
    path("privacy/delete/request/", privacy.PrivacyDeleteRequestView.as_view(), name="privacy-delete-request"),
    path("privacy/delete/confirm/", privacy.PrivacyDeleteConfirmView.as_view(), name="privacy-delete-confirm"),
    path("privacy/delete/cancel/", privacy.PrivacyDeleteCancelView.as_view(), name="privacy-delete-cancel"),
    path("privacy/delete/retry/", privacy.PrivacyDeleteRetryView.as_view(), name="privacy-delete-retry"),
]

from moyun.views import admin as moyun_admin

urlpatterns += [
    path("admin/works/", moyun_admin.AdminWorkListCreateView.as_view(), name="admin-work-list"),
    path("admin/works/<uuid:pk>/", moyun_admin.AdminWorkDetailView.as_view(), name="admin-work-detail"),
    path("admin/works/<uuid:pk>/validate/", moyun_admin.AdminWorkValidateView.as_view(), name="admin-work-validate"),
    path("admin/works/<uuid:pk>/publish/", moyun_admin.AdminWorkPublishView.as_view(), name="admin-work-publish"),
    path("admin/works/<uuid:pk>/unpublish/", moyun_admin.AdminWorkUnpublishView.as_view(), name="admin-work-unpublish"),
    path("admin/works/<uuid:pk>/upload-media/", moyun_admin.AdminWorkUploadMediaView.as_view(), name="admin-work-upload-media"),
    path("admin/works/<uuid:pk>/generate-tts/", moyun_admin.AdminWorkGenerateTtsView.as_view(), name="admin-work-generate-tts"),
    path("admin/works/<uuid:pk>/generate-commentary-tts/", moyun_admin.AdminWorkGenerateCommentaryTtsView.as_view(), name="admin-work-generate-commentary-tts"),
    path("admin/works/<uuid:pk>/generate-pdfs/", moyun_admin.AdminWorkGeneratePdfsView.as_view(), name="admin-work-generate-pdfs"),
    path("admin/works/<uuid:pk>/media-preview/<str:kind>/", moyun_admin.AdminWorkMediaPreviewView.as_view(), name="admin-work-media-preview"),
    path("admin/hanzi/", moyun_admin.AdminHanziListCreateView.as_view(), name="admin-hanzi-list"),
    path("admin/hanzi/<uuid:pk>/", moyun_admin.AdminHanziDetailView.as_view(), name="admin-hanzi-detail"),
    path("admin/hanzi/<uuid:pk>/publish/", moyun_admin.AdminHanziPublishView.as_view(), name="admin-hanzi-publish"),
    path("admin/hanzi/<uuid:pk>/unpublish/", moyun_admin.AdminHanziUnpublishView.as_view(), name="admin-hanzi-unpublish"),
    path("admin/zhuyin-lexicon/", moyun_admin.AdminZhuyinListCreateView.as_view(), name="admin-zhuyin-list"),
    path("admin/zhuyin-lexicon/<uuid:pk>/", moyun_admin.AdminZhuyinDetailView.as_view(), name="admin-zhuyin-detail"),
    path("admin/zhuyin-lexicon/export-snapshot/", moyun_admin.AdminZhuyinExportSnapshotView.as_view(), name="admin-zhuyin-export"),
    path("admin/daily-poems/", moyun_admin.AdminDailyPoemListCreateView.as_view(), name="admin-daily-poem-list"),
    path("admin/daily-poems/<uuid:pk>/", moyun_admin.AdminDailyPoemDetailView.as_view(), name="admin-daily-poem-detail"),
    path("admin/daily-poems/<uuid:pk>/publish/", moyun_admin.AdminDailyPoemPublishView.as_view(), name="admin-daily-poem-publish"),
    path("admin/daily-poems/<uuid:pk>/unpublish/", moyun_admin.AdminDailyPoemUnpublishView.as_view(), name="admin-daily-poem-unpublish"),
    path("admin/guides/", moyun_admin.AdminGuideListCreateView.as_view(), name="admin-guide-list"),
    path("admin/guides/<uuid:pk>/", moyun_admin.AdminGuideDetailView.as_view(), name="admin-guide-detail"),
    path("admin/guides/<uuid:pk>/publish/", moyun_admin.AdminGuidePublishView.as_view(), name="admin-guide-publish"),
    path("admin/guides/<uuid:pk>/unpublish/", moyun_admin.AdminGuideUnpublishView.as_view(), name="admin-guide-unpublish"),
    path("admin/wordlists/", moyun_admin.AdminWordlistListCreateView.as_view(), name="admin-wordlist-list"),
    path("admin/wordlists/<uuid:pk>/", moyun_admin.AdminWordlistDetailView.as_view(), name="admin-wordlist-detail"),
    path("admin/wordlists/scan-strokes/", moyun_admin.AdminWordlistScanStrokesView.as_view(), name="admin-wordlist-scan"),
    path("admin/ops/sample-packs/", moyun_admin.AdminOpsSamplePacksView.as_view(), name="admin-ops-sample-packs"),
    path("admin/ops/exports/", moyun_admin.AdminOpsExportsView.as_view(), name="admin-ops-exports"),
    path("admin/ops/deletions/", moyun_admin.AdminOpsDeletionsView.as_view(), name="admin-ops-deletions"),
    path("admin/ops/quarantine-logs/", moyun_admin.AdminOpsQuarantineLogsView.as_view(), name="admin-ops-quarantine"),
]

from moyun.views import course as moyun_course
from moyun.views import course_admin as moyun_course_admin

urlpatterns += [
    # Courses public & member
    path("courses/levels/", moyun_course.CourseLevelListView.as_view(), name="course-level-list"),
    path("courses/levels/<slug:level_slug>/", moyun_course.CourseLevelDetailView.as_view(), name="course-level-detail"),
    path("courses/levels/<slug:level_slug>/lessons/<slug:lesson_slug>/", moyun_course.CourseLessonDetailView.as_view(), name="course-lesson-detail"),
    path("courses/levels/<slug:level_slug>/lessons/<slug:lesson_slug>/pdf/<str:variant>/", moyun_course.CourseLessonPdfView.as_view(), name="course-lesson-pdf"),
    path("courses/pinyin-clips/", moyun_course.PinyinClipListView.as_view(), name="course-pinyin-clips"),
    path("courses/sitemap-entries/", moyun_course.CourseSitemapEntriesView.as_view(), name="course-sitemap-entries"),
    path("courses/progress/", moyun_course.CourseProgressListView.as_view(), name="course-progress-list"),
    path("courses/progress/sync/", moyun_course.CourseProgressSyncView.as_view(), name="course-progress-sync"),
    path("courses/lessons/<uuid:lesson_id>/progress/", moyun_course.CourseLessonProgressView.as_view(), name="course-lesson-progress"),
    # Courses admin
    path("admin/course-levels/", moyun_course_admin.AdminCourseLevelListCreateView.as_view(), name="admin-course-level-list"),
    path("admin/course-levels/<uuid:pk>/", moyun_course_admin.AdminCourseLevelDetailView.as_view(), name="admin-course-level-detail"),
    path("admin/course-levels/<uuid:pk>/publish/", moyun_course_admin.AdminCourseLevelPublishView.as_view(), name="admin-course-level-publish"),
    path("admin/course-levels/<uuid:pk>/unpublish/", moyun_course_admin.AdminCourseLevelUnpublishView.as_view(), name="admin-course-level-unpublish"),
    path("admin/course-lessons/", moyun_course_admin.AdminCourseLessonListCreateView.as_view(), name="admin-course-lesson-list"),
    path("admin/course-lessons/<uuid:pk>/", moyun_course_admin.AdminCourseLessonDetailView.as_view(), name="admin-course-lesson-detail"),
    path("admin/course-lessons/<uuid:pk>/validate/", moyun_course_admin.AdminCourseLessonValidateView.as_view(), name="admin-course-lesson-validate"),
    path("admin/course-lessons/<uuid:pk>/publish/", moyun_course_admin.AdminCourseLessonPublishView.as_view(), name="admin-course-lesson-publish"),
    path("admin/course-lessons/<uuid:pk>/unpublish/", moyun_course_admin.AdminCourseLessonUnpublishView.as_view(), name="admin-course-lesson-unpublish"),
    path("admin/course-lessons/<uuid:pk>/sync-wordlist/", moyun_course_admin.AdminCourseLessonSyncWordlistView.as_view(), name="admin-course-lesson-sync-wordlist"),
    path("admin/course-lessons/<uuid:pk>/generate-tts/", moyun_course_admin.AdminCourseLessonGenerateTtsView.as_view(), name="admin-course-lesson-generate-tts"),
    path("admin/course-lessons/<uuid:pk>/generate-vocab-tts/", moyun_course_admin.AdminCourseLessonGenerateVocabTtsView.as_view(), name="admin-course-lesson-generate-vocab-tts"),
    path("admin/course-lessons/<uuid:pk>/generate-coach-tts/", moyun_course_admin.AdminCourseLessonGenerateCoachTtsView.as_view(), name="admin-course-lesson-generate-coach-tts"),
    path("admin/course-lessons/<uuid:pk>/generate-pdfs/", moyun_course_admin.AdminCourseLessonGeneratePdfsView.as_view(), name="admin-course-lesson-generate-pdfs"),
    path("admin/course-lessons/<uuid:pk>/upload-media/", moyun_course_admin.AdminCourseLessonUploadMediaView.as_view(), name="admin-course-lesson-upload-media"),
    path("admin/course-lessons/<uuid:pk>/media-preview/<str:kind>/", moyun_course_admin.AdminCourseLessonMediaPreviewView.as_view(), name="admin-course-lesson-media-preview"),
    path("admin/course-lessons/<uuid:pk>/vocab-audio-preview/<str:audio_hash>/", moyun_course_admin.AdminCourseLessonVocabAudioPreviewView.as_view(), name="admin-course-lesson-vocab-audio-preview"),
    path("admin/course-lessons/<uuid:pk>/coach-audio-preview/<str:step_key>/<str:lang>/", moyun_course_admin.AdminCourseLessonCoachAudioPreviewView.as_view(), name="admin-course-lesson-coach-audio-preview"),
    path("admin/pinyin-clips/", moyun_course_admin.AdminPinyinClipListCreateView.as_view(), name="admin-pinyin-clip-list"),
    path("admin/pinyin-clips/<uuid:pk>/", moyun_course_admin.AdminPinyinClipDetailView.as_view(), name="admin-pinyin-clip-detail"),
    path("admin/pinyin-clips/<uuid:pk>/regenerate-tts/", moyun_course_admin.AdminPinyinClipRegenerateTtsView.as_view(), name="admin-pinyin-clip-regenerate-tts"),
]
