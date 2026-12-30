import json
import pytest
from django.test import RequestFactory
from rest_framework.response import Response
from common.renderers import StandardJSONRenderer
from common.utils.error_response_builder import TenantErrorResponseBuilder, TenantErrorTypes
from common.exceptions.error_codes import ErrorCodes
from common.services.tenant_validator import TenantValidator, invalidate_tenant_cache
from tenants.models import Tenant
from docs_view.views import get_doc_content


def test_standard_json_renderer_extracts_error_and_includes_error_code():
    renderer = StandardJSONRenderer()
    resp_400 = Response({"error": "参数缺失"}, status=400)
    parsed_400 = json.loads(renderer.render(resp_400.data, renderer_context={"response": resp_400}))
    assert parsed_400["success"] is False
    assert parsed_400["code"] == 4000
    assert parsed_400["message"] == "参数缺失"
    assert parsed_400["error_code"] == "VALIDATION_ERROR"
    assert parsed_400["data"] is None

    resp_404 = Response({"error": "记录未找到"}, status=404)
    parsed_404 = json.loads(renderer.render(resp_404.data, renderer_context={"response": resp_404}))
    assert parsed_404["success"] is False
    assert parsed_404["code"] == 4040
    assert parsed_404["code"] != ErrorCodes.AUTH_TOKEN_EXPIRED
    assert parsed_404["message"] == "记录未找到"
    assert parsed_404["error_code"] == "NOT_FOUND"


def test_tenant_error_response_builder_never_uses_4004_and_emits_error_code():
    assert TenantErrorResponseBuilder.ERROR_CODES[TenantErrorTypes.INVALID_TENANT_ID_FORMAT] == 4105
    assert 4004 not in TenantErrorResponseBuilder.ERROR_CODES.values()
    resp = TenantErrorResponseBuilder.build_error_response(
        TenantErrorTypes.INVALID_TENANT_ID_FORMAT,
        source="header",
        tenant_id="abc",
    )
    payload = json.loads(resp.content)
    assert payload["success"] is False
    assert payload["code"] == 4105
    assert payload["error_code"] == TenantErrorTypes.INVALID_TENANT_ID_FORMAT


def test_docs_view_blocks_prefix_traversal_and_returns_4040():
    from django.http import Http404
    from docs_view.views import doc_view

    rf = RequestFactory()
    for bad_path in ("../docs_evil/secret.md", "/etc/passwd", "a\x00b.md"):
        resp = get_doc_content(rf.get("/docs/api/"), bad_path)
        assert resp.status_code == 404
        payload = json.loads(resp.content)
        assert payload["code"] == 4040
        assert payload["error_code"] == "NOT_FOUND"
        with pytest.raises(Http404):
            doc_view(rf.get("/docs/doc/"), bad_path)


def test_permission_checker_invalid_super_admin_tenant_id_no_500_attribute_error():
    from unittest.mock import MagicMock
    from common.services.permission_checker import TenantPermissionChecker

    rf = RequestFactory()
    req = rf.post("/api/v1/cms/articles/")
    req.user = MagicMock(is_authenticated=True, is_super_admin=True, username="root")
    checker = TenantPermissionChecker(req)
    resp = checker._validate_super_admin_tenant_id("not-an-int")
    assert resp.status_code == 400
    payload = json.loads(resp.content)
    assert payload["success"] is False
    assert payload["code"] == 4105
    assert payload["error_code"] == TenantErrorTypes.INVALID_TENANT_ID_FORMAT


@pytest.mark.django_db
def test_tenant_cache_invalidated_on_soft_delete_and_suspend():
    rf = RequestFactory()
    tenant = Tenant.objects.create(name="CacheTest", code="cache_test_p1", status="active")
    validator = TenantValidator(rf.get("/api/v1/cms/articles/"))

    # 首次查库并写入缓存
    assert validator._get_tenant_by_id(tenant.id) is not None
    # 软删除必须自动触发缓存失效
    tenant.soft_delete()
    assert validator._get_tenant_by_id(tenant.id) is None

    # 恢复活跃后重新缓存，再暂停必须自动失效
    tenant.status = "active"
    tenant.is_deleted = False
    tenant.save()
    assert validator._get_tenant_by_id(tenant.id) is not None
    tenant.status = "suspended"
    tenant.save()
    assert validator._get_tenant_by_id(tenant.id) is None
    invalidate_tenant_cache(tenant.id)


@pytest.mark.django_db
def test_feedback_vote_exceptions_return_unified_envelope_without_error_key():
    """验证 feedbacks/complete_system.py 投票异常均通过统一渲染器返回标准信封（无裸 error 键）"""
    from rest_framework.test import APIClient
    from users.models import User

    tenant = Tenant.objects.create(name="VoteEnvTenant", code="vote_env_tenant", status="active")
    user = User.objects.create_user(
        username="vote_env_user",
        email="vote_env@example.com",
        password="Password123!",
        tenant=tenant,
    )
    client = APIClient()
    client.force_authenticate(user=user)

    # 1. 不存在的反馈 POST 投票 -> 404 标准信封
    res_post_404 = client.post(
        "/api/v1/feedbacks/feedbacks/999999/vote/",
        data={"vote_type": "upvote"},
        format="json",
        HTTP_X_TENANT_ID=str(tenant.id),
    )
    assert res_post_404.status_code == 404
    body_404 = json.loads(res_post_404.content)
    assert body_404["success"] is False
    assert body_404["code"] == 4040
    assert body_404["error_code"] == "NOT_FOUND"
    assert "error" not in body_404

    # 2. 不存在的反馈 DELETE 取消投票 -> 404 标准信封
    res_del_404 = client.delete(
        "/api/v1/feedbacks/feedbacks/999999/vote/",
        HTTP_X_TENANT_ID=str(tenant.id),
    )
    assert res_del_404.status_code == 404
    body_del_404 = json.loads(res_del_404.content)
    assert body_del_404["success"] is False
    assert body_del_404["code"] == 4040
    assert body_del_404["error_code"] == "NOT_FOUND"
    assert "error" not in body_del_404

    # 3. 存在的反馈提交非法 vote_type -> 400 标准信封
    from feedbacks.models import Feedback

    fb = Feedback.objects.create(
        tenant=tenant,
        user=user,
        title="Test vote envelope",
        description="desc",
    )
    res_bad = client.post(
        f"/api/v1/feedbacks/feedbacks/{fb.id}/vote/",
        data={"vote_type": "invalid_value"},
        format="json",
        HTTP_X_TENANT_ID=str(tenant.id),
    )
    assert res_bad.status_code == 400
    body_bad = json.loads(res_bad.content)
    assert body_bad["success"] is False
    assert body_bad["code"] == 4000
    assert body_bad["error_code"] == "VALIDATION_ERROR"
    assert "error" not in body_bad
