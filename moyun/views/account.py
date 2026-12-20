from django.conf import settings
from rest_framework.response import Response
from rest_framework.views import APIView
from moyun.authentication import MoyunMemberJWTAuthentication
from moyun.constants import ANNOTATION_PINYIN, DELETE_PROCESSING, SCRIPT_SIMPLIFIED
from moyun.mixins import MoyunTenantMixin
from moyun.models import AccountDeletionRequest, MoyunMemberProfile, WorksheetRecord
from moyun.permissions import IsMoyunMember
from moyun.serializers.auth import PreferencesPatchSerializer


class AccountOverviewView(MoyunTenantMixin, APIView):
    authentication_classes = [MoyunMemberJWTAuthentication]
    permission_classes = [IsMoyunMember]

    def get(self, request):
        profile = MoyunMemberProfile.objects.get(tenant=self.moyun_tenant, member=request.user)
        ws_count = WorksheetRecord.objects.filter(tenant=self.moyun_tenant, member=request.user).count()
        active_del = AccountDeletionRequest.objects.filter(
            tenant=self.moyun_tenant, member=request.user, status=DELETE_PROCESSING
        ).first()
        return Response({
            "email": request.user.email,
            "worksheet_count": ws_count,
            "preferences": {
                "default_script": profile.default_script,
                "default_annotation": profile.default_annotation,
            },
            "deletion_active": bool(active_del),
            "scheduled_execute_at": active_del.scheduled_execute_at.isoformat().replace("+00:00", "Z") if active_del and active_del.scheduled_execute_at else None,
            "support_email": settings.MOYUN_SUPPORT_EMAIL,
        })


class AccountPreferencesView(MoyunTenantMixin, APIView):
    authentication_classes = [MoyunMemberJWTAuthentication]
    permission_classes = [IsMoyunMember]

    def get(self, request):
        profile = MoyunMemberProfile.objects.get(tenant=self.moyun_tenant, member=request.user)
        return Response({
            "default_script": profile.default_script,
            "default_annotation": profile.default_annotation,
        })

    def patch(self, request):
        ser = PreferencesPatchSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        profile = MoyunMemberProfile.objects.get(tenant=self.moyun_tenant, member=request.user)
        fields = []
        for k in ("default_script", "default_annotation"):
            if k in ser.validated_data:
                setattr(profile, k, ser.validated_data[k])
                fields.append(k)
        if fields:
            profile.save(update_fields=[*fields, "updated_at"])
        return Response({
            "default_script": profile.default_script,
            "default_annotation": profile.default_annotation,
        })


class AccountPreferencesResetView(MoyunTenantMixin, APIView):
    authentication_classes = [MoyunMemberJWTAuthentication]
    permission_classes = [IsMoyunMember]

    def post(self, request):
        profile = MoyunMemberProfile.objects.get(tenant=self.moyun_tenant, member=request.user)
        profile.default_script = SCRIPT_SIMPLIFIED
        profile.default_annotation = ANNOTATION_PINYIN
        profile.save(update_fields=["default_script", "default_annotation", "updated_at"])
        return Response({
            "default_script": profile.default_script,
            "default_annotation": profile.default_annotation,
        })
