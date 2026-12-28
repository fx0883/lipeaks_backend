import json
import pytest
from django.core import mail
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from rest_framework.test import APIClient
from common.authentication.jwt_auth import generate_jwt_token
from common.middleware.enhanced_api_logging_middleware import EnhancedAPILoggingMiddleware
from common.models import APILog
from moyun.models import MoyunMemberProfile, ReadingWork, WorksheetRecord
from moyun.services.profile import get_or_create_moyun_profile
from moyun.exceptions import MoyunBusinessException
from tenants.models import Tenant
from users.models import Member, User


@pytest.mark.django_db
def test_register_auto_creates_profile_and_accesses_all_private_endpoints():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))

    reg = client.post(
        "/api/v1/auth/member/register/",
        {
            "username": "std_reader",
            "email": "StdReader@Example.COM",
            "nick_name": "Std Reader",
            "password": "SafePassword123",
            "password_confirm": "SafePassword123",
        },
        format="json",
    )
    assert reg.status_code == 201
    token = reg.json()["data"]["token"]
    refresh = reg.json()["data"]["refresh_token"]

    # C-1: refresh_token MUST NOT be accepted as access token
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id), HTTP_AUTHORIZATION=f"Bearer {refresh}")
    assert client.get("/api/v1/moyun/account/overview/").status_code == 401

    # Access token works across all private endpoints & auto-creates profile
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id), HTTP_AUTHORIZATION=f"Bearer {token}")
    ov = client.get("/api/v1/moyun/account/overview/")
    assert ov.status_code == 200
    assert ov.json()["success"] is True
    assert ov.json()["code"] == 2000
    assert ov.json()["data"]["username"] == "std_reader"
    assert MoyunMemberProfile.objects.filter(tenant=tenant, member__username="std_reader").exists()

    # Worksheet list preserves cursor envelope { items, next_cursor }
    ws = client.get("/api/v1/moyun/worksheets/")
    assert ws.status_code == 200
    assert "items" in ws.json()["data"] and "next_cursor" in ws.json()["data"]

    assert client.get("/api/v1/moyun/courses/progress/").status_code == 200
    assert client.get("/api/v1/moyun/privacy/status/").status_code == 200


@pytest.mark.django_db
def test_cross_tenant_member_blocked_and_email_conflict_returns_409():
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    other = Tenant.objects.create(name="Main Site", code="main")
    m_other = Member.objects.create_user(username="main_user", email="main@example.com", password="Password123")
    m_other.tenant = other
    m_other.status = "active"
    m_other.is_active = True
    m_other.save()

    tok_other = generate_jwt_token(m_other)["access_token"]
    client = APIClient()
    # Trying with MOYUN header + main-site token -> 403
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id), HTTP_AUTHORIZATION=f"Bearer {tok_other}")
    assert client.get("/api/v1/moyun/account/overview/").status_code == 403
    # Trying with main-site header + main-site token -> 403
    client.credentials(HTTP_X_TENANT_ID=str(other.id), HTTP_AUTHORIZATION=f"Bearer {tok_other}")
    assert client.get("/api/v1/moyun/account/overview/").status_code == 403

    # active_email collision turns into explicit 409 EMAIL_CONFLICT instead of 500 DoesNotExist
    m1 = Member.objects.create(tenant=moyun, username="m1", email="dup@example.com", status="active", is_active=True)
    m2 = Member.objects.create(tenant=moyun, username="m2", email="DUP@example.com", status="active", is_active=True)
    get_or_create_moyun_profile(moyun, m1)
    with pytest.raises(MoyunBusinessException) as ex:
        get_or_create_moyun_profile(moyun, m2)
    assert ex.value.status_code == 409
    assert ex.value.error_code == "EMAIL_CONFLICT"


@pytest.mark.django_db
def test_headerless_and_invalid_tenant_header_return_400_not_500():
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    client = APIClient()
    assert client.get("/api/v1/moyun/works/").status_code == 400
    assert client.get("/api/v1/moyun/works/", HTTP_X_TENANT_ID="undefined").status_code == 400
    # Query param alone cannot bypass X-Tenant-ID on public endpoints
    assert client.get(f"/api/v1/moyun/works/?tenant_id={moyun.id}").status_code == 400


@pytest.mark.django_db
def test_superadmin_headerless_and_tenantadmin_crud_return_200_deleted_true():
    Tenant.objects.create(name="First Tenant", code="first")
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    superadmin = User.objects.create_user(
        username="sa",
        email="sa@example.com",
        password="Password123",
        is_admin=True,
        is_super_admin=True,
        tenant=moyun,
    )
    sa_tok = generate_jwt_token(superadmin)["access_token"]
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {sa_tok}")

    created = client.post(
        "/api/v1/moyun/admin/works/",
        {"channel": "poetry", "slug": "sa-test", "title_hans": "超管测试"},
        format="json",
    )
    assert created.status_code == 201
    work_id = created.json()["data"]["id"]
    assert ReadingWork.objects.get(id=work_id).tenant_id == moyun.id

    patched = client.patch(
        f"/api/v1/moyun/admin/works/{work_id}/",
        {"title_en": "SA Updated"},
        format="json",
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["title_en"] == "SA Updated"

    deleted = client.delete(f"/api/v1/moyun/admin/works/{work_id}/")
    assert deleted.status_code == 200
    assert deleted.json()["data"] == {"deleted": True}

    # Restricted methods stay closed on zhuyin-lexicon detail
    assert client.delete(f"/api/v1/moyun/admin/zhuyin-lexicon/{work_id}/").status_code == 405


@pytest.mark.django_db
def test_password_reset_moyun_link_weak_password_400_and_auth_log_redaction():
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create_user(username="reset_me", email="reset@example.com", password="OldPassword123")
    member.tenant = moyun
    member.status = "active"
    member.is_active = True
    member.save()

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))
    with override_settings(MOYUN_WEB_URL="https://moyun.cloud", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
        req = client.post(
            "/api/v1/auth/password-reset/request/",
            {"email": "reset@example.com", "account_type": "member"},
            format="json",
        )
    assert req.status_code == 200
    assert len(mail.outbox) == 1
    assert "https://moyun.cloud/password-reset/?token=" in mail.outbox[0].body
    assert "Reset your MOYUN password" in mail.outbox[0].subject

    from users.models import PasswordResetToken
    tok_obj = PasswordResetToken.objects.filter(member=member).order_by("-id").first()
    assert tok_obj is not None

    # C-3: weak password returns 400 (NOT 500)
    weak = client.post(
        "/api/v1/auth/password-reset/confirm/",
        {"token": tok_obj.token, "new_password": "123", "confirm_password": "123"},
        format="json",
    )
    assert weak.status_code == 400

    # C-4: /api/v1/auth/ PII redacted in APILog
    with override_settings(API_LOG_SYNC=True):
        rf = RequestFactory()
        log_req = rf.post(
            "/api/v1/auth/login/",
            data=json.dumps({"username": "secret_user", "email": "secret@example.com", "password": "pw"}),
            content_type="application/json",
        )
        mw = EnhancedAPILoggingMiddleware(
            lambda r: HttpResponse(
                json.dumps({"email": "secret@example.com", "nick_name": "Secret Nick", "user_email": "secret@example.com"}),
                content_type="application/json",
            )
        )
        mw(log_req)
        row = APILog.original_objects.order_by("-id").first()
        assert row.request_body["email"] == "[redacted]"
        assert row.request_body["username"] == "[redacted]"
        assert row.response_body["user_email"] == "[redacted]"
        assert row.response_body["nick_name"] == "[redacted]"


@pytest.mark.django_db
def test_sample_pack_homepage_fallback_and_explicit_404():
    from django.core.cache import cache
    from django.utils import timezone
    from moyun.models import DailyPoemCard

    cache.clear()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    work = ReadingWork.objects.create(
        tenant=moyun,
        channel="poetry",
        slug="shan-xing",
        title_hans="山行",
        title_en="Mountain Journey",
        status="published",
    )
    DailyPoemCard.objects.create(
        tenant=moyun,
        display_date=timezone.now().date(),
        poem_title_hans="山行",
        poem_title_hant="山行",
        poem_title_en="Mountain Journey",
        author_hans="杜牧",
        author_hant="杜牧",
        author_en="Du Mu",
        dynasty_hans="唐",
        dynasty_hant="唐",
        dynasty_en="Tang",
        lines_hans=["远上寒山石径斜"],
        lines_hant=["遠上寒山石徑斜"],
        linked_work=work,
        status="published",
    )

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))
    with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
        # Homepage submits only email -> falls back to today's DailyPoemCard.linked_work
        ok = client.post(
            "/api/v1/moyun/sample-packs/request/",
            {"email": "home-reader@example.com"},
            format="json",
        )
        assert ok.status_code == 200
        assert ok.json()["data"]["status"] == "pending_confirm"
        assert "山行" in ok.json()["data"]["pack_name"]

        # Explicit nonexistent slug still returns 404
        missing = client.post(
            "/api/v1/moyun/sample-packs/request/",
            {"email": "other-reader@example.com", "channel": "poetry", "slug": "does-not-exist"},
            format="json",
        )
        assert missing.status_code == 404


@pytest.mark.django_db
def test_token_refresh_tenant_header_and_jti_rotation():
    from django.core.cache import cache

    cache.clear()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    other = Tenant.objects.create(name="Other", code="other")
    member = Member.objects.create_user(
        username="rot_member", email="rot@example.com", password="SafePassword123"
    )
    member.tenant = moyun
    member.status = "active"
    member.is_active = True
    member.save()

    tokens = generate_jwt_token(member)
    refresh = tokens["refresh_token"]
    client = APIClient()

    # Missing X-Tenant-ID -> 400
    assert client.post("/api/v1/auth/refresh/", {"refresh_token": refresh}, format="json").status_code == 400
    # Invalid X-Tenant-ID -> 400
    assert client.post(
        "/api/v1/auth/refresh/",
        {"refresh_token": refresh},
        format="json",
        HTTP_X_TENANT_ID="abc",
    ).status_code == 400
    # Cross-tenant X-Tenant-ID -> 403
    assert client.post(
        "/api/v1/auth/refresh/",
        {"refresh_token": refresh},
        format="json",
        HTTP_X_TENANT_ID=str(other.id),
    ).status_code == 403
    # Matching X-Tenant-ID -> 200 and consumes old refresh jti
    ok = client.post(
        "/api/v1/auth/refresh/",
        {"refresh_token": refresh},
        format="json",
        HTTP_X_TENANT_ID=str(moyun.id),
    )
    assert ok.status_code == 200
    assert ok.json()["data"]["token"]
    # Replaying old consumed refresh token -> 401
    replay = client.post(
        "/api/v1/auth/refresh/",
        {"refresh_token": refresh},
        format="json",
        HTTP_X_TENANT_ID=str(moyun.id),
    )
    assert replay.status_code == 401


@pytest.mark.django_db
def test_logout_change_password_and_reset_revoke_old_tokens():
    from django.core.cache import cache
    from users.models import PasswordResetToken
    from django.utils import timezone
    from datetime import timedelta

    cache.clear()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    member = Member.objects.create_user(
        username="rev_member", email="rev@example.com", password="OldPassword123"
    )
    member.tenant = moyun
    member.status = "active"
    member.is_active = True
    member.save()

    # 1. Standard /api/v1/auth/logout/ blacklists access & refresh token
    t1 = generate_jwt_token(member)
    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id), HTTP_AUTHORIZATION=f"Bearer {t1['access_token']}")
    out = client.post("/api/v1/auth/logout/", {"refresh_token": t1["refresh_token"]}, format="json")
    assert out.status_code == 200
    assert client.get("/api/v1/moyun/auth/session/").status_code == 401
    assert client.post(
        "/api/v1/auth/refresh/",
        {"refresh_token": t1["refresh_token"]},
        format="json",
        HTTP_X_TENANT_ID=str(moyun.id),
    ).status_code == 401

    # 2. ChangePasswordView revokes old token and returns fresh working tokens
    t2 = generate_jwt_token(member)
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id), HTTP_AUTHORIZATION=f"Bearer {t2['access_token']}")
    cp = client.put(
        "/api/v1/auth/me/change-password/",
        {
            "old_password": "OldPassword123",
            "new_password": "NewPassword123",
            "new_password_confirm": "NewPassword123",
        },
        format="json",
    )
    assert cp.status_code == 200
    new_access = cp.json()["data"]["token"]
    new_refresh = cp.json()["data"]["refresh_token"]
    assert new_access and new_refresh
    # Old token immediately rejected
    assert client.get("/api/v1/moyun/auth/session/").status_code == 401
    # Newly rotated token immediately works
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id), HTTP_AUTHORIZATION=f"Bearer {new_access}")
    assert client.get("/api/v1/moyun/auth/session/").status_code == 200

    # 3. PasswordResetConfirmView revokes existing access & refresh tokens
    reset_tok = PasswordResetToken.objects.create(
        member=member,
        token="rev-reset-token-123456",
        expires_at=timezone.now() + timedelta(hours=1),
    )
    rc = client.post(
        "/api/v1/auth/password-reset/confirm/",
        {
            "token": reset_tok.token,
            "new_password": "ResetPassword123",
            "confirm_password": "ResetPassword123",
        },
        format="json",
    )
    assert rc.status_code == 200
    assert client.get("/api/v1/moyun/auth/session/").status_code == 401
    assert client.post(
        "/api/v1/auth/refresh/",
        {"refresh_token": new_refresh},
        format="json",
        HTTP_X_TENANT_ID=str(moyun.id),
    ).status_code == 401


@pytest.mark.django_db
def test_auth_endpoints_enforce_throttling():
    from django.core.cache import cache

    cache.clear()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))

    with override_settings(
        AUTH_THROTTLE_RATES={
            "auth_login_ip": "2/m",
            "auth_login_account": "10/m",
            "auth_register_ip": "1/h",
            "auth_pw_reset_verify_ip": "1/m",
            "auth_pw_reset_confirm_ip": "1/m",
            "auth_token_refresh_ip": "1/m",
        }
    ):
        assert client.post("/api/v1/auth/login/", {"username": "x", "password": "y"}, format="json").status_code == 401
        assert client.post("/api/v1/auth/login/", {"username": "x", "password": "y"}, format="json").status_code == 401
        assert client.post("/api/v1/auth/login/", {"username": "x", "password": "y"}, format="json").status_code == 429

        assert client.post("/api/v1/auth/member/register/", {}, format="json").status_code == 400
        assert client.post("/api/v1/auth/member/register/", {}, format="json").status_code == 429

        assert client.post("/api/v1/auth/password-reset/verify/", {"token": "bad"}, format="json").status_code == 400
        assert client.post("/api/v1/auth/password-reset/verify/", {"token": "bad"}, format="json").status_code == 429

        assert client.post("/api/v1/auth/password-reset/confirm/", {}, format="json").status_code == 400
        assert client.post("/api/v1/auth/password-reset/confirm/", {}, format="json").status_code == 429
