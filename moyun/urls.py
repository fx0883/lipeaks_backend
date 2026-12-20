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
