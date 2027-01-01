from django.conf import settings
from django.db import transaction
from rest_framework.response import Response
from rest_framework.views import APIView
from common.authentication.api_auth import APIJWTAuthentication
from moyun.constants import ANNOTATION_PINYIN, DELETE_PROCESSING, LOCALE_EN, SCRIPT_SIMPLIFIED
from moyun.mixins import MoyunTenantMixin
from moyun.models import AccountDeletionRequest, WorksheetRecord
from moyun.permissions import IsMoyunMemberTenant
from moyun.serializers.auth import PreferencesPatchSerializer
from moyun.services.profile import get_or_create_moyun_profile
from moyun.services.worksheet_service import lock_profile_and_assert_not_deleting
from users.services.member_profile import resolve_member_avatar_url

_MAX_ACTIVITY_ITEMS = 500


def _clean_str(val, max_len: int = 240) -> str:
    if not isinstance(val, str):
        return ""
    return val.strip()[:max_len]


def _normalize_study_activity(raw) -> dict:
    src = raw if isinstance(raw, dict) else {}
    read_works: dict[str, dict] = {}
    for k, v in list((src.get("readWorks") or {}).items() if isinstance(src.get("readWorks"), dict) else [])[:_MAX_ACTIVITY_ITEMS]:
        if not isinstance(v, dict):
            continue
        channel = _clean_str(v.get("channel"), 20)
        slug = _clean_str(v.get("slug"), 128)
        if channel not in ("poetry", "mengxue") or not slug:
            continue
        key = f"{channel}:{slug}"
        href = _clean_str(v.get("href"), 240) or (
            f"/poetry/{slug}/" if channel == "poetry" else f"/mengxue/san-zi-jing/{slug}/"
        )
        read_works[key] = {
            "slug": slug,
            "channel": channel,
            "title": _clean_str(v.get("title"), 200) or slug,
            "href": href,
            "readAt": _clean_str(v.get("readAt"), 64),
        }

    completed_quizzes: dict[str, dict] = {}
    for k, v in list((src.get("completedQuizzes") or {}).items() if isinstance(src.get("completedQuizzes"), dict) else [])[:_MAX_ACTIVITY_ITEMS]:
        if not isinstance(v, dict):
            continue
        slug = _clean_str(v.get("slug") or k, 128)
        if not slug:
            continue
        try:
            score = max(0, int(v.get("score", 0)))
            total = max(1, int(v.get("total", 1)))
        except (TypeError, ValueError):
            continue
        completed_quizzes[slug] = {
            "slug": slug,
            "title": _clean_str(v.get("title"), 200) or slug,
            "score": min(score, total),
            "total": total,
            "completedAt": _clean_str(v.get("completedAt"), 64),
        }

    practiced_chars: dict[str, dict] = {}
    for k, v in list((src.get("practicedChars") or {}).items() if isinstance(src.get("practicedChars"), dict) else [])[:_MAX_ACTIVITY_ITEMS]:
        if not isinstance(v, dict):
            continue
        ch = _clean_str(v.get("char") or k, 4)
        if not ch:
            continue
        try:
            count = max(1, min(10000, int(v.get("count", 1))))
        except (TypeError, ValueError):
            count = 1
        rec = {
            "char": ch,
            "count": count,
            "lastAt": _clean_str(v.get("lastAt"), 64),
        }
        cp = _clean_str(v.get("codepointHex"), 8)
        if cp:
            rec["codepointHex"] = cp
        practiced_chars[ch] = rec

    return {
        "readWorks": read_works,
        "completedQuizzes": completed_quizzes,
        "practicedChars": practiced_chars,
    }


def _merge_study_activity(server_raw, client_raw, removed_read_keys=None) -> dict:
    server = _normalize_study_activity(server_raw)
    client = _normalize_study_activity(client_raw)

    removed: set[str] = set()
    if isinstance(removed_read_keys, list):
        for rk in removed_read_keys[:_MAX_ACTIVITY_ITEMS]:
            s = _clean_str(rk, 160)
            if s:
                removed.add(s)

    read_works = {k: v for k, v in server["readWorks"].items() if k not in removed}
    for k, cv in client["readWorks"].items():
        if k in removed:
            continue
        sv = read_works.get(k)
        if not sv or (cv.get("readAt") or "") >= (sv.get("readAt") or ""):
            read_works[k] = cv

    completed_quizzes = dict(server["completedQuizzes"])
    for k, cv in client["completedQuizzes"].items():
        sv = completed_quizzes.get(k)
        if not sv:
            completed_quizzes[k] = cv
        else:
            s_ratio = sv["score"] / max(1, sv["total"])
            c_ratio = cv["score"] / max(1, cv["total"])
            if c_ratio > s_ratio or (
                c_ratio == s_ratio and (cv.get("completedAt") or "") >= (sv.get("completedAt") or "")
            ):
                completed_quizzes[k] = cv

    practiced_chars = dict(server["practicedChars"])
    for k, cv in client["practicedChars"].items():
        sv = practiced_chars.get(k)
        if not sv:
            practiced_chars[k] = cv
        else:
            merged = dict(cv if (cv.get("lastAt") or "") >= (sv.get("lastAt") or "") else sv)
            merged["count"] = max(sv["count"], cv["count"])
            if not merged.get("codepointHex"):
                cp = sv.get("codepointHex") or cv.get("codepointHex")
                if cp:
                    merged["codepointHex"] = cp
            practiced_chars[k] = merged

    return _normalize_study_activity({
        "readWorks": read_works,
        "completedQuizzes": completed_quizzes,
        "practicedChars": practiced_chars,
    })


class AccountOverviewView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def get(self, request):
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        ws_count = WorksheetRecord.objects.filter(tenant=self.moyun_tenant, member=request.user).count()
        active_del = AccountDeletionRequest.objects.filter(
            tenant=self.moyun_tenant, member=request.user, status=DELETE_PROCESSING
        ).first()
        return Response({
            "username": request.user.username,
            "nick_name": getattr(request.user, "nick_name", "") or "",
            "avatar": resolve_member_avatar_url(request.user, request),
            "has_password": bool(request.user.has_usable_password()),
            "email": request.user.email,
            "worksheet_count": ws_count,
            "preferences": {
                "default_script": profile.default_script,
                "default_annotation": profile.default_annotation,
                "preferred_locale": profile.preferred_locale,
            },
            "deletion_active": bool(active_del),
            "scheduled_execute_at": (
                active_del.scheduled_execute_at.isoformat().replace("+00:00", "Z")
                if active_del and active_del.scheduled_execute_at
                else None
            ),
            "support_email": settings.MOYUN_SUPPORT_EMAIL,
        })


class AccountPreferencesView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def get(self, request):
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        return Response({
            "default_script": profile.default_script,
            "default_annotation": profile.default_annotation,
            "preferred_locale": profile.preferred_locale,
        })

    def patch(self, request):
        ser = PreferencesPatchSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        fields = []
        for k in ("default_script", "default_annotation", "preferred_locale"):
            if k in ser.validated_data:
                setattr(profile, k, ser.validated_data[k])
                fields.append(k)
        if fields:
            profile.save(update_fields=[*fields, "updated_at"])
        return Response({
            "default_script": profile.default_script,
            "default_annotation": profile.default_annotation,
            "preferred_locale": profile.preferred_locale,
        })


class AccountPreferencesResetView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def post(self, request):
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        profile.default_script = SCRIPT_SIMPLIFIED
        profile.default_annotation = ANNOTATION_PINYIN
        profile.preferred_locale = LOCALE_EN
        profile.save(update_fields=["default_script", "default_annotation", "preferred_locale", "updated_at"])
        return Response({
            "default_script": profile.default_script,
            "default_annotation": profile.default_annotation,
            "preferred_locale": profile.preferred_locale,
        })


class AccountStudyActivityView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def get(self, request):
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        normalized = _normalize_study_activity(profile.study_activity_json)
        return Response({
            **normalized,
            "updated_at": profile.updated_at.isoformat().replace("+00:00", "Z") if profile.updated_at else None,
        })


class AccountStudyActivitySyncView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def post(self, request):
        payload = request.data if isinstance(request.data, dict) else {}
        removed_read_keys = payload.get("removedReadKeys") if isinstance(payload.get("removedReadKeys"), list) else []
        with transaction.atomic():
            profile = lock_profile_and_assert_not_deleting(self.moyun_tenant, request.user)
            merged = _merge_study_activity(profile.study_activity_json, payload, removed_read_keys=removed_read_keys)
            profile.study_activity_json = merged
            profile.save(update_fields=["study_activity_json", "updated_at"])
        return Response({
            **merged,
            "updated_at": profile.updated_at.isoformat().replace("+00:00", "Z") if profile.updated_at else None,
        })
