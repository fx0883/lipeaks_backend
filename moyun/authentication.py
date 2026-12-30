"""
.. deprecated::
   DEPRECATED: MOYUN 现已全面统一走 `common.authentication.api_auth.APIJWTAuthentication`
   与 `/api/v1/auth/*` 标准认证管线。本模块仅保留用于历史回归测试兼容，
   禁止在任何新增视图或路由中引用。
"""
import uuid
from datetime import datetime, timedelta, timezone
import jwt
from django.conf import settings
from rest_framework import authentication, exceptions
from users.models import Member
from .models import MoyunMemberProfile

MOYUN_ISS = "moyun"
MOYUN_AUD = "moyun-web"
REQUIRED_CLAIMS = ["exp", "iat", "user_id", "model_type", "token_type", "token_version", "tenant_code", "jti"]


def issue_moyun_tokens(member: Member, profile: MoyunMemberProfile) -> dict:
    now = datetime.now(timezone.utc)
    access_ttl = settings.MOYUN_ACCESS_TOKEN_TTL_SECONDS
    refresh_ttl = settings.MOYUN_REFRESH_TOKEN_TTL_SECONDS
    base = {
        "user_id": member.id,
        "model_type": "member",
        "tenant_code": settings.MOYUN_TENANT_CODE,
        "token_version": profile.token_version,
        "iss": MOYUN_ISS,
        "aud": MOYUN_AUD,
        "iat": int(now.timestamp()),
    }
    access_payload = {**base, "token_type": "access", "exp": int((now + timedelta(seconds=access_ttl)).timestamp()), "jti": uuid.uuid4().hex}
    refresh_payload = {**base, "token_type": "refresh", "exp": int((now + timedelta(seconds=refresh_ttl)).timestamp()), "jti": uuid.uuid4().hex}
    secret = settings.JWT_AUTH["JWT_SECRET_KEY"]
    alg = settings.JWT_AUTH["JWT_ALGORITHM"]
    return {
        "access_token": jwt.encode(access_payload, secret, algorithm=alg),
        "refresh_token": jwt.encode(refresh_payload, secret, algorithm=alg),
        "expires_in": access_ttl,
    }


def _decode_and_load(token: str, expected_type: str) -> tuple[Member, MoyunMemberProfile]:
    try:
        payload = jwt.decode(
            token,
            settings.JWT_AUTH["JWT_SECRET_KEY"],
            algorithms=[settings.JWT_AUTH["JWT_ALGORITHM"]],
            issuer=MOYUN_ISS,
            audience=MOYUN_AUD,
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError:
        raise exceptions.AuthenticationFailed("Session has expired.")
    except jwt.InvalidTokenError:
        raise exceptions.AuthenticationFailed("Invalid session token.")

    if payload.get("token_type") != expected_type:
        raise exceptions.AuthenticationFailed("Invalid token type.")
    if payload.get("model_type") != "member":
        raise exceptions.AuthenticationFailed("Invalid account type.")
    if payload.get("tenant_code") != settings.MOYUN_TENANT_CODE:
        raise exceptions.AuthenticationFailed("Invalid tenant scope.")

    user_id = payload.get("user_id")
    if type(user_id) is not int or user_id <= 0:
        raise exceptions.AuthenticationFailed("Invalid user ID.")

    member = (
        Member.objects.select_related("tenant")
        .filter(
            pk=user_id,
            is_active=True,
            is_deleted=False,
            status="active",
            tenant__code=settings.MOYUN_TENANT_CODE,
            tenant__status="active",
            tenant__is_deleted=False,
        )
        .first()
    )
    if not member or member.parent_id is not None:
        raise exceptions.AuthenticationFailed("Account not found or disabled.")

    profile = MoyunMemberProfile.objects.filter(tenant=member.tenant, member=member).first()
    if not profile or profile.token_version != payload.get("token_version"):
        raise exceptions.AuthenticationFailed("Session has been revoked.")

    return member, profile


def verify_moyun_refresh_token(refresh_token: str) -> tuple[Member, MoyunMemberProfile]:
    return _decode_and_load(refresh_token, expected_type="refresh")


class MoyunMemberJWTAuthentication(authentication.BaseAuthentication):
    def authenticate(self, request):
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if not auth_header:
            return None
        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        member, _profile = _decode_and_load(parts[1], expected_type="access")
        request.auth_type = "moyun_member_jwt"
        raw = getattr(request, "_request", None)
        if raw is not None:
            raw.auth_type = "moyun_member_jwt"
        return (member, parts[1])

    def authenticate_header(self, request):
        return "Bearer"
