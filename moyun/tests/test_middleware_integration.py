import json
import logging
import jwt
import pytest
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from common.exceptions.handler import custom_exception_handler
from common.middleware.api_auth_middleware import APIAuthMiddleware
from common.middleware.api_cache_middleware import APICacheMiddleware
from common.middleware.browser_console_logging_middleware import BrowserConsoleLoggingMiddleware
from common.middleware.enhanced_api_logging_middleware import EnhancedAPILoggingMiddleware
from common.middleware.response_standardization_middleware import ResponseStandardizationMiddleware
from common.middleware.tenant_middleware import TenantMiddleware
from common.models import APILog
from common.renderers import StandardJSONRenderer
from common.services.tenant_validator import TenantPathChecker
from menus.views.routes_views import is_route_allowed_for_app_admin
from tenants.models import Tenant
from users.models import Member


@override_settings(API_CACHE_ENABLED=True)
def test_api_cache_blacklists_moyun_and_rejects_unverified_jwt():
    rf = RequestFactory()
    mw = APICacheMiddleware(lambda req: HttpResponse(json.dumps({"ok": True}), content_type="application/json"))
    forged = jwt.encode({"user_id": 999, "model_type": "user"}, "wrong-secret", algorithm="HS256")
    req = rf.get("/api/v1/moyun/works/", HTTP_AUTHORIZATION=f"Bearer {forged}")
    assert mw.process_request(req) is None
    resp = mw(req)
    assert resp.get("X-Cache") is None

    non_moyun = rf.get("/api/v1/cms/articles/", HTTP_AUTHORIZATION=f"Bearer {forged}")
    assert mw._get_user_scope(non_moyun) == "anon"


@pytest.mark.django_db
@override_settings(API_LOG_SYNC=True, DEBUG=True)
def test_logging_middleware_masks_path_at_entry_skips_upload_and_nulls_member_user(caplog, monkeypatch):
    tenant = Tenant.objects.create(name="MOYUN Test", code="moyun")
    member = Member.objects.create(tenant=tenant, username="m_abc123", email="secret@example.com")
    rf = RequestFactory()
    secret_tok = "tok_SUPER_SECRET_DOWNLOAD_999"

    caplog.set_level(logging.INFO)
    dl_req = rf.get(f"/api/v1/moyun/sample-packs/download/{secret_tok}/")
    dl_req.user = member
    ok_resp = HttpResponse(b"%PDF-1.7", content_type="application/pdf")
    APIAuthMiddleware(lambda req: ok_resp)(dl_req)
    TenantMiddleware(lambda req: ok_resp)(dl_req)
    BrowserConsoleLoggingMiddleware(lambda req: ok_resp)(dl_req)
    mw = EnhancedAPILoggingMiddleware(lambda req: ok_resp)
    mw(dl_req)

    assert secret_tok not in caplog.text
    assert "/sample-packs/download/<redacted>/" in caplog.text
    browser_logs = getattr(dl_req, "_browser_logs", [])
    assert secret_tok not in json.dumps(browser_logs)
    log_row = APILog.original_objects.order_by("-id").first()
    assert log_row is not None
    assert secret_tok not in log_row.request_path
    assert log_row.user_id is None

    # Multipart upload must not touch request.body / request.POST / request.FILES
    upload_req = rf.post(
        "/api/v1/moyun/worksheets/uploads/123e4567-e89b-12d3-a456-426614174000/files/",
        data=b"dummy",
        content_type="multipart/form-data; boundary=----x",
    )
    upload_req.user = member

    def fail_if_read(*args, **kwargs):
        raise AssertionError("middleware must not read body/POST/FILES on moyun upload")

    monkeypatch.setattr(upload_req, "read", fail_if_read)
    monkeypatch.setattr(upload_req, "_load_post_and_files", fail_if_read)
    mw_upload = EnhancedAPILoggingMiddleware(lambda req: HttpResponse('{"ok": true}', content_type="application/json"))
    mw_upload.process_request(upload_req)
    assert upload_req.api_log_data["request_body"] is None


@pytest.mark.django_db
@override_settings(API_LOG_SYNC=True)
def test_logging_middleware_redacts_auth_and_sample_pack_response_pii():
    rf = RequestFactory()
    req = rf.post(
        "/api/v1/moyun/sample-packs/confirm/",
        data=json.dumps({"token": "raw_tok", "email": "reader@example.com"}),
        content_type="application/json",
    )

    def view(r):
        resp = HttpResponse(
            json.dumps({
                "email": "reader@example.com",
                "download_url": "https://moyun.cloud/sample-packs/download/secret_dl/",
                "next": "/account/",
            }),
            content_type="application/json",
        )
        return resp

    mw = EnhancedAPILoggingMiddleware(view)
    mw(req)
    log_row = APILog.original_objects.order_by("-id").first()
    assert log_row.request_body["token"] == "[redacted]"
    assert log_row.request_body["email"] == "[redacted]"
    assert log_row.response_body["download_url"] == "[redacted]"
    assert log_row.response_body["email"] == "[redacted]"

    # 4xx/5xx error response branch must also redact PII
    err_req = rf.post(
        "/api/v1/moyun/sample-packs/confirm/",
        data=json.dumps({"token": "raw_tok_err"}),
        content_type="application/json",
    )
    err_mw = EnhancedAPILoggingMiddleware(
        lambda r: HttpResponse(
            json.dumps({"email": "leak@example.com", "download_url": "https://moyun.cloud/sample-packs/download/leaked/", "message": "already used"}),
            status=409,
            content_type="application/json",
        )
    )
    err_mw(err_req)
    err_log = APILog.original_objects.order_by("-id").first()
    assert "leak@example.com" not in json.dumps(err_log.response_body)
    assert "leaked" not in json.dumps(err_log.response_body)


def test_tenant_path_checker_isolates_moyun_and_exempts_exact_callbacks():
    checker = TenantPathChecker()
    assert checker.requires_tenant_verification("/api/v1/moyun/works/") is True
    assert checker.requires_tenant_verification("/api/v1/moyun/account/overview/") is True
    assert checker.requires_tenant_verification("/api/v1/moyun/sample-packs/download/tok123/") is False
    assert checker.requires_tenant_verification("/api/v1/moyun/sample-packs/confirm/") is False
    assert checker.requires_tenant_verification("/api/v1/moyun/privacy/delete/confirm/") is False
    assert checker.requires_tenant_verification("/api/v1/moyun/admin/works/") is False
    assert checker.requires_tenant_verification("/api/v1/cms/articles/") is True


def test_exception_handler_and_renderer_avoid_4004_collision():
    resp = custom_exception_handler(NotFound("missing"), {"request": APIRequestFactory().get("/api/v1/moyun/works/x/"), "view": None})
    assert resp.status_code == 404
    assert resp.data["code"] == 4040

    renderer = StandardJSONRenderer()
    rendered_409 = json.loads(renderer.render({"detail": "conflict"}, renderer_context={"response": Response(status=409)}))
    rendered_410 = json.loads(renderer.render({"detail": "gone"}, renderer_context={"response": Response(status=410)}))
    rendered_404 = json.loads(renderer.render({"detail": "missing"}, renderer_context={"response": Response(status=404)}))
    assert rendered_409["code"] == 4090
    assert rendered_410["code"] == 4100
    assert rendered_404["code"] == 4040

    rsm = ResponseStandardizationMiddleware(lambda r: HttpResponse("{}", status=404))
    assert rsm._get_business_code(404) == 4040
    assert rsm._get_business_code(409) == 4090
    assert rsm._get_business_code(410) == 4100
    assert rsm._get_business_code(429) == 4029


def test_app_admin_route_allowlist_excludes_ops_monitor():
    assert is_route_allowed_for_app_admin({"path": "/moyun", "name": "Moyun"}) is True
    assert is_route_allowed_for_app_admin({"path": "/moyun/works", "name": "MoyunWorks"}) is True
    assert is_route_allowed_for_app_admin({"path": "/moyun/ops-monitor", "name": "MoyunOpsMonitor"}) is False
    assert is_route_allowed_for_app_admin({"path": "/system/users", "name": "SystemUsers"}) is False


def test_moyun_path_sanitize_filter_redacts_django_request_record():
    from common.utils.sensitive import MoyunPathSanitizeFilter

    filt = MoyunPathSanitizeFilter()
    rec = logging.LogRecord(
        name="django.request",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Not Found: %s",
        args=("/api/v1/moyun/sample-packs/download/RAW_SECRET_TOKEN/",),
        exc_info=None,
    )
    assert filt.filter(rec) is True
    rendered = rec.getMessage()
    assert "RAW_SECRET_TOKEN" not in rendered
    assert "/api/v1/moyun/sample-packs/download/<redacted>/" in rendered


@pytest.mark.django_db
@override_settings(API_LOG_SYNC=True)
def test_sync_logging_middleware_does_not_poison_atomic_transaction():
    from django.db import connection, transaction

    rf = RequestFactory()
    mw = EnhancedAPILoggingMiddleware(lambda req: HttpResponse('{"ok": true}', content_type="application/json"))
    with transaction.atomic():
        req1 = rf.get("/api/v1/moyun/works/")
        mw(req1)
        assert connection.needs_rollback is False
        req2 = rf.get("/api/v1/moyun/guides/")
        mw(req2)
        assert connection.needs_rollback is False
        assert APILog.original_objects.count() >= 2
