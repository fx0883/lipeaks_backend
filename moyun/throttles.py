from rest_framework.throttling import SimpleRateThrottle
from .services.crypto import hmac_token_hash


class _BaseKeyThrottle(SimpleRateThrottle):
    def get_rate(self):
        return self.rate


class MagicLinkEmailCooldownThrottle(_BaseKeyThrottle):
    scope = "moyun_magic_email_cd"
    rate = "1/m"

    def get_cache_key(self, request, view):
        email = (request.data.get("email") or "").strip().lower()
        return self.cache_format % {"scope": self.scope, "ident": hmac_token_hash(email)} if email else None


class MagicLinkEmailHourlyThrottle(_BaseKeyThrottle):
    scope = "moyun_magic_email_hr"
    rate = "5/h"

    def get_cache_key(self, request, view):
        email = (request.data.get("email") or "").strip().lower()
        return self.cache_format % {"scope": self.scope, "ident": hmac_token_hash(email)} if email else None


class MagicLinkIPThrottle(_BaseKeyThrottle):
    scope = "moyun_magic_ip"
    rate = "20/h"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class VerifyIPThrottle(_BaseKeyThrottle):
    scope = "moyun_verify_ip"
    rate = "10/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class SamplePackRequestCooldownThrottle(_BaseKeyThrottle):
    scope = "moyun_sp_cd"
    rate = "1/m"

    def get_cache_key(self, request, view):
        email = (request.data.get("email") or "").strip().lower()
        work_key = str(request.data.get("work_id") or request.data.get("slug") or "")
        return self.cache_format % {"scope": self.scope, "ident": hmac_token_hash(f"{email}:{work_key}")} if email else None


class SamplePackEmailHourlyThrottle(_BaseKeyThrottle):
    scope = "moyun_sp_email_hr"
    rate = "5/h"

    def get_cache_key(self, request, view):
        email = (request.data.get("email") or "").strip().lower()
        return self.cache_format % {"scope": self.scope, "ident": hmac_token_hash(email)} if email else None


class SamplePackIPThrottle(_BaseKeyThrottle):
    scope = "moyun_sp_ip"
    rate = "15/h"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class DeleteRequestThrottle(_BaseKeyThrottle):
    scope = "moyun_del_member"
    rate = "3/h"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": str(request.user.pk)}


class ExportRequestThrottle(_BaseKeyThrottle):
    scope = "moyun_exp_member"
    rate = "5/h"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": str(request.user.pk)}


class LookupIPThrottle(_BaseKeyThrottle):
    scope = "moyun_lookup_ip"
    rate = "60/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}
