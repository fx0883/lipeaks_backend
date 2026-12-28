from rest_framework.throttling import SimpleRateThrottle
from .services.crypto import hmac_token_hash


class _BaseKeyThrottle(SimpleRateThrottle):
    def get_rate(self):
        return self.rate

    @staticmethod
    def _str_field(request, key: str) -> str:
        raw = request.data.get(key) if hasattr(request, "data") and isinstance(request.data, dict) else None
        return raw.strip() if isinstance(raw, str) else ""


class MagicLinkEmailCooldownThrottle(_BaseKeyThrottle):
    scope = "moyun_magic_email_cd"
    rate = "1/m"

    def get_cache_key(self, request, view):
        email = self._str_field(request, "email").lower()
        return self.cache_format % {"scope": self.scope, "ident": hmac_token_hash(email)} if email else None


class MagicLinkEmailHourlyThrottle(_BaseKeyThrottle):
    scope = "moyun_magic_email_hr"
    rate = "5/h"

    def get_cache_key(self, request, view):
        email = self._str_field(request, "email").lower()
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
        email = self._str_field(request, "email").lower()
        if not email:
            return None
        from moyun.models import ReadingWork
        raw_wid = self._str_field(request, "work_id")
        slug = self._str_field(request, "slug")
        channel = self._str_field(request, "channel")
        work_key = raw_wid
        if not work_key and slug:
            tenant = getattr(view, "moyun_tenant", None)
            qs = ReadingWork.objects.filter(slug=slug)
            if tenant:
                qs = qs.filter(tenant=tenant)
            if channel:
                qs = qs.filter(channel=channel)
            found_id = qs.values_list("id", flat=True).first()
            work_key = str(found_id) if found_id else f"{channel}:{slug}"
        work_key = work_key or "__featured__"
        return self.cache_format % {"scope": self.scope, "ident": hmac_token_hash(f"{email}:{work_key}")}


class SamplePackEmailHourlyThrottle(_BaseKeyThrottle):
    scope = "moyun_sp_email_hr"
    rate = "5/h"

    def get_cache_key(self, request, view):
        email = self._str_field(request, "email").lower()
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


class CourseProgressThrottle(_BaseKeyThrottle):
    scope = "moyun_course_progress"
    rate = "60/m"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": str(request.user.pk)}
