import json
import time
import jwt
import pytest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from rest_framework.test import APIClient

from common.middleware.enhanced_api_logging_middleware import EnhancedAPILoggingMiddleware
from common.models import APILog
from moyun.models import MoyunMemberProfile
from tenants.models import Tenant
from users.models import Member


CLIENT_ID = "1011555158062-testclient.apps.googleusercontent.com"
KID = "test-google-kid-1"


def _make_rsa_keypair_and_jwk():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = KID
    public_jwk["alg"] = "RS256"
    public_jwk["use"] = "sig"
    return private_key, {KID: public_jwk}


def _sign_google_token(private_key, *, overrides=None, alg="RS256", kid=KID):
    now = int(time.time())
    payload = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-sub-1234567890",
        "email": "Google.Reader@Gmail.COM",
        "email_verified": True,
        "name": "Lin Reader",
        "picture": "https://lh3.googleusercontent.com/a/avatar123",
        "iat": now,
        "exp": now + 3600,
    }
    if overrides:
        for k, v in overrides.items():
            if v is None:
                payload.pop(k, None)
            else:
                payload[k] = v
    headers = {"kid": kid} if kid else {}
    return jwt.encode(payload, private_key, algorithm=alg, headers=headers)


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_IDS=[CLIENT_ID])
def test_google_login_auto_registers_and_accesses_moyun_account():
    cache.clear()
    priv, jwks = _make_rsa_keypair_and_jwk()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    token = _sign_google_token(priv)

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))
    with patch("users.services.google_auth.fetch_google_jwks", return_value=jwks):
        res = client.post("/api/v1/auth/google/", {"credential": token}, format="json")

    assert res.status_code == 200, res.json()
    body = res.json()
    assert body["success"] is True
    data = body["data"]
    assert data["is_new_user"] is True
    assert data["user"]["email"] == "google.reader@gmail.com"
    assert data["user"]["username"] == "google.reader@gmail.com"
    assert data["user"]["nick_name"] == "Lin Reader"
    assert data["user"]["is_member"] is True
    assert data["user"]["is_admin"] is False
    assert data["user"]["tenant_id"] == moyun.id

    member = Member.objects.get(tenant=moyun, email="google.reader@gmail.com")
    assert not member.has_usable_password()

    # Issued standard JWT works immediately on protected MOYUN endpoint & auto-creates profile
    client.credentials(
        HTTP_X_TENANT_ID=str(moyun.id),
        HTTP_AUTHORIZATION=f"Bearer {data['token']}",
    )
    ov = client.get("/api/v1/moyun/account/overview/")
    assert ov.status_code == 200
    assert MoyunMemberProfile.objects.filter(tenant=moyun, member=member).exists()

    # Returning Google login signs into the exact same Member
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))
    with patch("users.services.google_auth.fetch_google_jwks", return_value=jwks):
        res2 = client.post("/api/v1/auth/google/", {"credential": token}, format="json")
    assert res2.status_code == 200
    assert res2.json()["data"]["is_new_user"] is False
    assert res2.json()["data"]["user"]["id"] == member.id
    assert Member.objects.filter(tenant=moyun, email="google.reader@gmail.com").count() == 1


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_IDS=[CLIENT_ID])
def test_google_login_blocks_unverified_password_takeover_and_generates_fallback_nickname():
    import re

    cache.clear()
    priv, jwks = _make_rsa_keypair_and_jwk()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    existing = Member.objects.create_user(
        username="pw.member@gmail.com",
        email="pw.member@gmail.com",
        password="StrongPassword123",
    )
    existing.tenant = moyun
    existing.status = "active"
    existing.is_active = True
    existing.save()

    client = APIClient()
    # Even a stale/expired Bearer token must NOT block /api/v1/auth/google/
    client.credentials(
        HTTP_X_TENANT_ID=str(moyun.id),
        HTTP_AUTHORIZATION="Bearer expired.stale.token",
    )

    tok_existing = _sign_google_token(priv, overrides={"email": "pw.member@gmail.com"})
    with patch("users.services.google_auth.fetch_google_jwks", return_value=jwks):
        r1 = client.post("/api/v1/auth/google/", {"id_token": tok_existing}, format="json")
    assert r1.status_code == 409
    assert r1.json()["error_code"] == "ACCOUNT_LINK_REQUIRED"

    # Missing name falls back to random English nickname; non-Google avatar URL is stripped
    tok_noname = _sign_google_token(
        priv,
        overrides={
            "email": "noname@gmail.com",
            "name": None,
            "sub": "sub-noname",
            "picture": "https://evil-tracker.example.com/pixel.png",
        },
    )
    with patch("users.services.google_auth.fetch_google_jwks", return_value=jwks):
        r2 = client.post("/api/v1/auth/google/", {"credential": tok_noname}, format="json")
    assert r2.status_code == 200
    assert r2.json()["data"]["is_new_user"] is True
    assert r2.json()["data"]["user"]["avatar"] == ""
    assert re.fullmatch(r"[A-Z][a-z]+[A-Z][a-z]+\d{2,3}", r2.json()["data"]["user"]["nick_name"])


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_IDS=[CLIENT_ID])
def test_google_login_security_rejections():
    cache.clear()
    priv, jwks = _make_rsa_keypair_and_jwk()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    client = APIClient()

    # Missing X-Tenant-ID -> 400
    valid_tok = _sign_google_token(priv)
    with patch("users.services.google_auth.fetch_google_jwks", return_value=jwks):
        assert client.post("/api/v1/auth/google/", {"credential": valid_tok}, format="json").status_code == 400

    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))
    with patch("users.services.google_auth.fetch_google_jwks", return_value=jwks):
        # Wrong algorithm (HS256) -> 401
        hs_tok = jwt.encode(
            {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "1", "email": "a@b.com", "email_verified": True, "iat": int(time.time()), "exp": int(time.time()) + 300},
            "secret-key",
            algorithm="HS256",
            headers={"kid": KID},
        )
        assert client.post("/api/v1/auth/google/", {"credential": hs_tok}, format="json").status_code == 401

        # Wrong audience -> 401
        bad_aud = _sign_google_token(priv, overrides={"aud": "other-client.apps.googleusercontent.com"})
        assert client.post("/api/v1/auth/google/", {"credential": bad_aud}, format="json").status_code == 401

        # Wrong issuer -> 401
        bad_iss = _sign_google_token(priv, overrides={"iss": "https://evil.example.com"})
        assert client.post("/api/v1/auth/google/", {"credential": bad_iss}, format="json").status_code == 401

        # Multi-aud without authorized party (azp) -> 401
        multi_aud_no_azp = _sign_google_token(
            priv, overrides={"aud": [CLIENT_ID, "other-app.apps.googleusercontent.com"]}
        )
        assert client.post("/api/v1/auth/google/", {"credential": multi_aud_no_azp}, format="json").status_code == 401

        # Expired token -> 401
        exp_tok = _sign_google_token(priv, overrides={"exp": int(time.time()) - 60})
        assert client.post("/api/v1/auth/google/", {"credential": exp_tok}, format="json").status_code == 401

        # Unverified email -> 400
        unverified = _sign_google_token(priv, overrides={"email_verified": False})
        r_unv = client.post("/api/v1/auth/google/", {"credential": unverified}, format="json")
        assert r_unv.status_code == 400
        assert r_unv.json()["error_code"] == "EMAIL_NOT_VERIFIED"

        # Suspended member -> 403
        suspended = Member.objects.create(
            tenant=moyun, username="sus@gmail.com", email="sus@gmail.com", status="suspended", is_active=False
        )
        sus_tok = _sign_google_token(priv, overrides={"email": suspended.email})
        assert client.post("/api/v1/auth/google/", {"credential": sus_tok}, format="json").status_code == 403

        # Sub-account -> 403
        parent = Member.objects.create(tenant=moyun, username="parent@gmail.com", email="parent@gmail.com", status="active", is_active=True)
        sub = Member.objects.create(tenant=moyun, username="sub@gmail.com", email="sub@gmail.com", parent=parent, status="active", is_active=False)
        sub_tok = _sign_google_token(priv, overrides={"email": sub.email})
        assert client.post("/api/v1/auth/google/", {"credential": sub_tok}, format="json").status_code == 403


@pytest.mark.django_db
@override_settings(
    GOOGLE_OAUTH_CLIENT_IDS=[CLIENT_ID],
    AUTH_THROTTLE_RATES={"auth_google_login_ip": "1/m"},
    API_LOG_SYNC=True,
)
def test_google_login_throttled_and_apilog_redacts_credential():
    cache.clear()
    moyun = Tenant.objects.create(name="MOYUN", code="moyun")
    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(moyun.id))

    assert client.post("/api/v1/auth/google/", {"credential": "bad-1"}, format="json").status_code == 401
    assert client.post("/api/v1/auth/google/", {"credential": "bad-2"}, format="json").status_code == 429

    rf = RequestFactory()
    log_req = rf.post(
        "/api/v1/auth/google/",
        data=json.dumps({"credential": "SENSITIVE_GOOGLE_ID_TOKEN", "id_token": "SENSITIVE_2"}),
        content_type="application/json",
    )
    mw = EnhancedAPILoggingMiddleware(
        lambda r: HttpResponse(json.dumps({"success": True}), content_type="application/json")
    )
    mw(log_req)
    row = APILog.original_objects.order_by("-id").first()
    assert row.request_body["credential"] == "[redacted]"
    assert row.request_body["id_token"] == "[redacted]"

    # Non-JSON text/plain payload on /api/v1/auth/google/ must NOT store raw token
    raw_req = rf.post(
        "/api/v1/auth/google/",
        data="eyJhbGciOiJSUzI1NiJ9.RAW_SENSITIVE_TOKEN_PAYLOAD",
        content_type="text/plain",
    )
    mw(raw_req)
    row2 = APILog.original_objects.order_by("-id").first()
    assert row2.request_body.get("redacted") is True
    assert "RAW_SENSITIVE_TOKEN_PAYLOAD" not in json.dumps(row2.request_body)


@pytest.mark.django_db
@override_settings(GOOGLE_OAUTH_CLIENT_IDS=[CLIENT_ID])
def test_google_jwks_force_refresh_cooldown_blocks_dos():
    from users.services.google_auth import JWKS_CACHE_KEY, fetch_google_jwks

    cache.clear()
    _priv, jwks = _make_rsa_keypair_and_jwk()
    cache.set(JWKS_CACHE_KEY, jwks, timeout=3600)

    class _FakeResp:
        headers = {"Cache-Control": "max-age=3600"}
        def raise_for_status(self):
            pass
        def json(self):
            return {"keys": list(jwks.values())}

    with patch("users.services.google_auth.requests.get", return_value=_FakeResp()) as mock_get:
        fetch_google_jwks(force_refresh=True)
        fetch_google_jwks(force_refresh=True)
        fetch_google_jwks(force_refresh=True)
        assert mock_get.call_count == 1
