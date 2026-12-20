import uuid
import pytest
from django.test import RequestFactory
from rest_framework import exceptions
from applications.models import Application, UserApplication
from moyun.authentication import (
    MoyunMemberJWTAuthentication,
    issue_moyun_tokens,
    verify_moyun_refresh_token,
)
from moyun.models import MoyunMemberProfile
from moyun.permissions import IsMoyunAdmin, IsMoyunMember
from tenants.models import Tenant
from users.models import Member, User


@pytest.mark.django_db
def test_jwt_strict_type_tenant_and_token_version():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create(tenant=tenant, username=f"m_{uuid.uuid4().hex}", email="u@example.com")
    profile = MoyunMemberProfile.objects.create(tenant=tenant, member=member, active_email="u@example.com")
    tokens = issue_moyun_tokens(member, profile)

    auth = MoyunMemberJWTAuthentication()
    rf = RequestFactory()

    # Valid access token passes
    req = rf.get("/", HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}")
    user, _ = auth.authenticate(req)
    assert user.id == member.id
    assert req.auth_type == "moyun_member_jwt"

    # Refresh token rejected on access endpoint
    req_ref = rf.get("/", HTTP_AUTHORIZATION=f"Bearer {tokens['refresh_token']}")
    with pytest.raises(exceptions.AuthenticationFailed):
        auth.authenticate(req_ref)

    # Access token rejected on refresh verifier
    with pytest.raises(exceptions.AuthenticationFailed):
        verify_moyun_refresh_token(tokens["access_token"])

    # Valid refresh token succeeds until token_version increments
    m_ok, _ = verify_moyun_refresh_token(tokens["refresh_token"])
    assert m_ok.id == member.id
    profile.token_version += 1
    profile.save(update_fields=["token_version"])

    with pytest.raises(exceptions.AuthenticationFailed):
        auth.authenticate(rf.get("/", HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}"))
    with pytest.raises(exceptions.AuthenticationFailed):
        verify_moyun_refresh_token(tokens["refresh_token"])


@pytest.mark.django_db
def test_is_moyun_admin_checks_tenant_and_user_application_is_deleted():
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    other = Tenant.objects.create(name="Other", code="other")
    moyun.quota.max_admins = 10
    moyun.quota.max_users = 100
    moyun.quota.save()
    other.quota.max_admins = 10
    other.quota.max_users = 100
    other.quota.save()

    app = Application.original_objects.create(tenant=moyun, name="MOYUN Web", code="moyun_web", status="active")
    super_admin = User.objects.create(username="sa", email="sa@example.com", is_super_admin=True)
    moyun_owner = User.objects.create(tenant=moyun, username="mo", email="mo@example.com", is_admin=True, admin_type="tenant_owner")
    moyun_app_admin = User.objects.create(tenant=moyun, username="ma", email="ma@example.com", is_admin=True, admin_type="app_admin")
    other_owner = User.objects.create(tenant=other, username="oo", email="oo@example.com", is_admin=True, admin_type="tenant_owner")
    member = Member.objects.create(tenant=moyun, username=f"m_{uuid.uuid4().hex}", email="m@example.com")

    perm = IsMoyunAdmin()
    rf = RequestFactory()
    for user, expected in [
        (super_admin, True),
        (moyun_owner, True),
        (moyun_app_admin, False),
        (other_owner, False),
        (member, False),
    ]:
        req = rf.get("/")
        req.user = user
        assert perm.has_permission(req, None) is expected

    ua = UserApplication.original_objects.create(tenant=moyun, user=moyun_app_admin, application=app, role="admin")
    req_get = rf.get("/")
    req_get.user = moyun_app_admin
    req_post = rf.post("/")
    req_post.user = moyun_app_admin
    req_del = rf.delete("/")
    req_del.user = moyun_app_admin
    assert perm.has_permission(req_get, None) is True
    assert perm.has_permission(req_post, None) is True
    assert perm.has_permission(req_del, None) is True

    # Editor can read/write/publish but cannot delete
    ua.role = "editor"
    ua.save(update_fields=["role"])
    assert perm.has_permission(req_get, None) is True
    assert perm.has_permission(req_post, None) is True
    assert perm.has_permission(req_del, None) is False

    # Viewer is strictly read-only
    ua.role = "viewer"
    ua.save(update_fields=["role"])
    assert perm.has_permission(req_get, None) is True
    assert perm.has_permission(req_post, None) is False
    assert perm.has_permission(req_del, None) is False

    ua.is_deleted = True
    ua.save(update_fields=["is_deleted"])
    assert perm.has_permission(req_get, None) is False

    # IsMoyunMember rejects admin User
    mperm = IsMoyunMember()
    req_m = rf.get("/")
    req_m.user = member
    req_m.auth_type = "moyun_member_jwt"
    assert mperm.has_permission(req_m, None) is True
    req_u = rf.get("/")
    req_u.user = moyun_owner
    assert mperm.has_permission(req_u, None) is False
