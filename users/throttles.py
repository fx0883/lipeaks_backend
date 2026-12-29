"""
认证接口限流类（基于 Django Cache / Redis，支持 AUTH_THROTTLE_RATES 覆盖）
"""
import hashlib
import hmac
from django.conf import settings
from rest_framework.throttling import SimpleRateThrottle
from common.utils.network import get_client_ip


def _hash_ident(raw: str) -> str:
    key = settings.SECRET_KEY.encode("utf-8")
    return hmac.new(key, raw.encode("utf-8"), hashlib.sha256).hexdigest()


class _AuthBaseThrottle(SimpleRateThrottle):
    default_rate: str = "30/m"

    def get_rate(self):
        rates = getattr(settings, "AUTH_THROTTLE_RATES", {})
        if isinstance(rates, dict) and self.scope in rates:
            return rates[self.scope]
        return self.default_rate

    def _client_ip(self, request) -> str:
        return get_client_ip(request) or self.get_ident(request)


class AuthLoginIPThrottle(_AuthBaseThrottle):
    scope = "auth_login_ip"
    default_rate = "30/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self._client_ip(request)}


class AuthLoginAccountThrottle(_AuthBaseThrottle):
    scope = "auth_login_account"
    default_rate = "10/m"

    def get_cache_key(self, request, view):
        username = ""
        if hasattr(request, "data") and isinstance(request.data, dict):
            raw = request.data.get("username")
            if isinstance(raw, str):
                username = raw.strip().lower()
        if not username:
            return None
        tenant_hdr = str(request.META.get("HTTP_X_TENANT_ID", "")).strip()
        ident = _hash_ident(f"{tenant_hdr}:{username}")
        return self.cache_format % {"scope": self.scope, "ident": ident}


class AuthRegisterIPThrottle(_AuthBaseThrottle):
    scope = "auth_register_ip"
    default_rate = "20/h"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self._client_ip(request)}


class AuthPasswordResetVerifyIPThrottle(_AuthBaseThrottle):
    scope = "auth_pw_reset_verify_ip"
    default_rate = "15/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self._client_ip(request)}


class AuthPasswordResetConfirmIPThrottle(_AuthBaseThrottle):
    scope = "auth_pw_reset_confirm_ip"
    default_rate = "10/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self._client_ip(request)}


class AuthTokenRefreshIPThrottle(_AuthBaseThrottle):
    scope = "auth_token_refresh_ip"
    default_rate = "60/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self._client_ip(request)}


class AuthGoogleLoginIPThrottle(_AuthBaseThrottle):
    scope = "auth_google_login_ip"
    default_rate = "30/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self._client_ip(request)}
