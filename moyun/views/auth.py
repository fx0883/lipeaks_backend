from django.db.models import F
from rest_framework.response import Response
from rest_framework.views import APIView
from common.authentication.api_auth import APIJWTAuthentication
from common.authentication.token_blacklist import blacklist_raw_token, revoke_all_user_tokens
from moyun.constants import DELETE_PROCESSING
from moyun.mixins import MoyunTenantMixin
from moyun.models import AccountDeletionRequest, MoyunMemberProfile
from moyun.permissions import IsMoyunMemberTenant
from moyun.services.profile import get_or_create_moyun_profile
from users.services.member_profile import resolve_member_avatar_url


class MoyunSessionView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def get(self, request):
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        deleting = AccountDeletionRequest.objects.filter(
            tenant=self.moyun_tenant, member=request.user, status=DELETE_PROCESSING
        ).exists()
        return Response({
            "user": {
                "id": request.user.id,
                "username": request.user.username,
                "nick_name": getattr(request.user, "nick_name", "") or "",
                "phone": getattr(request.user, "phone", "") or "",
                "avatar": resolve_member_avatar_url(request.user, request),
                "has_password": bool(request.user.has_usable_password()),
                "email": request.user.email,
                "is_member": True,
                "tenant_id": self.moyun_tenant.id,
                "tenant_name": self.moyun_tenant.name,
            },
            "email": request.user.email,
            "preferences": {
                "default_script": profile.default_script,
                "default_annotation": profile.default_annotation,
                "preferred_locale": profile.preferred_locale,
            },
            "deletion_active": deleting,
        })


class MoyunLogoutView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]

    def post(self, request):
        profile = get_or_create_moyun_profile(self.moyun_tenant, request.user)
        MoyunMemberProfile.objects.filter(pk=profile.pk).update(
            token_version=F("token_version") + 1
        )
        if isinstance(request.auth, str):
            blacklist_raw_token(request.auth)
        raw_refresh = request.data.get("refresh_token") if isinstance(request.data, dict) else None
        if isinstance(raw_refresh, str) and raw_refresh.strip():
            blacklist_raw_token(raw_refresh.strip())
        revoke_all_user_tokens(request.user)
        return Response({"logged_out": True})
