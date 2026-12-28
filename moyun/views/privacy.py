from django.db.models import Q
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from common.authentication.api_auth import APIJWTAuthentication
from common.viewsets import TenantModelViewSet
from moyun.constants import DELETE_FAILED, DELETE_PENDING, DELETE_PROCESSING, EXPORT_EXPIRED, EXPORT_READY
from moyun.mixins import MoyunBinaryResponseMixin, MoyunTenantMixin
from moyun.models import AccountDeletionRequest, DataExportRequest
from moyun.permissions import IsMoyunMemberTenant
from moyun.serializers.privacy import TokenConfirmSerializer
from moyun.services.deletion_service import (
    cancel_account_deletion,
    confirm_account_deletion,
    request_account_deletion,
    retry_account_deletion,
)
from moyun.services.export_service import (
    request_data_export,
    resolve_export_download,
    retry_data_export,
)
from moyun.services.storage import build_private_file_response
from moyun.throttles import DeleteRequestThrottle, ExportRequestThrottle, VerifyIPThrottle


def _serialize_export(exp: DataExportRequest | None) -> dict | None:
    if not exp:
        return None
    status = exp.status
    if status == EXPORT_READY and exp.download_expires_at and timezone.now() > exp.download_expires_at:
        status = EXPORT_EXPIRED
    return {
        "id": str(exp.id),
        "status": status,
        "export_generated_at": exp.export_generated_at.isoformat().replace("+00:00", "Z") if exp.export_generated_at else None,
        "download_expires_at": exp.download_expires_at.isoformat().replace("+00:00", "Z") if exp.download_expires_at else None,
        "zip_size_bytes": exp.zip_size_bytes,
        "error_message": exp.error_message,
    }


def _serialize_deletion(req: AccountDeletionRequest | None) -> dict | None:
    if not req:
        return None
    remaining = 0
    if req.status == DELETE_PROCESSING and req.scheduled_execute_at:
        remaining = max(0, int((req.scheduled_execute_at - timezone.now()).total_seconds()))
    return {
        "id": str(req.id),
        "status": req.status,
        "confirmed_at": req.confirmed_at.isoformat().replace("+00:00", "Z") if req.confirmed_at else None,
        "scheduled_execute_at": req.scheduled_execute_at.isoformat().replace("+00:00", "Z") if req.scheduled_execute_at else None,
        "remaining_grace_seconds": remaining,
        "failure_reason": req.failure_reason,
    }


class _MemberPrivacyView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]


class PrivacyStatusView(_MemberPrivacyView):
    def get(self, request):
        exp = DataExportRequest.objects.filter(tenant=self.moyun_tenant, member=request.user).order_by("-created_at").first()
        now = timezone.now()
        active_dele = (
            AccountDeletionRequest.objects.filter(
                tenant=self.moyun_tenant,
                member=request.user,
                status__in=[DELETE_PENDING, DELETE_PROCESSING, DELETE_FAILED],
            )
            .exclude(Q(status=DELETE_PENDING) & Q(confirm_expires_at__lte=now))
            .order_by("-created_at")
            .first()
        )
        latest_dele = AccountDeletionRequest.objects.filter(tenant=self.moyun_tenant, member=request.user).order_by("-created_at").first()
        return Response({
            "latest_export": _serialize_export(exp),
            "active_deletion": _serialize_deletion(active_dele),
            "latest_deletion": _serialize_deletion(latest_dele),
        })


class PrivacyExportViewSet(MoyunBinaryResponseMixin, MoyunTenantMixin, TenantModelViewSet):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]
    queryset = DataExportRequest.objects.all()
    lookup_url_kwarg = "export_id"
    pagination_class = None
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return DataExportRequest.objects.filter(tenant=self.moyun_tenant, member=self.request.user)

    def get_throttles(self):
        if self.action == "create":
            return [ExportRequestThrottle()]
        return super().get_throttles()

    def create(self, request, *args, **kwargs):
        exp = request_data_export(self.moyun_tenant, request.user)
        return Response(_serialize_export(exp))

    @action(detail=True, methods=["post"])
    def retry(self, request, export_id=None):
        exp = retry_data_export(self.moyun_tenant, request.user, export_id)
        return Response(_serialize_export(exp))

    @action(detail=True, methods=["get"])
    def download(self, request, export_id=None):
        rel_path, filename = resolve_export_download(self.moyun_tenant, request.user, export_id)
        return build_private_file_response(rel_path, filename, "application/zip")


class PrivacyDeleteRequestView(_MemberPrivacyView):
    throttle_classes = [DeleteRequestThrottle]

    def post(self, request):
        req, _raw = request_account_deletion(self.moyun_tenant, request.user)
        return Response(_serialize_deletion(req))


class PrivacyDeleteConfirmView(MoyunTenantMixin, APIView):
    bind_fixed_moyun_tenant = True
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [VerifyIPThrottle]

    def post(self, request):
        ser = TokenConfirmSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        req = confirm_account_deletion(self.moyun_tenant, ser.validated_data["token"])
        return Response(_serialize_deletion(req))


class PrivacyDeleteCancelView(_MemberPrivacyView):
    def post(self, request):
        req = cancel_account_deletion(self.moyun_tenant, request.user)
        return Response(_serialize_deletion(req))


class PrivacyDeleteRetryView(_MemberPrivacyView):
    def post(self, request):
        req = retry_account_deletion(self.moyun_tenant, request.user)
        return Response(_serialize_deletion(req))
