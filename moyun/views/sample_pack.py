from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunBinaryResponseMixin, MoyunTenantMixin
from moyun.models import ReadingWork
from moyun.serializers.privacy import SamplePackRequestSerializer, TokenConfirmSerializer
from moyun.services.sample_pack_service import (
    confirm_sample_pack,
    request_sample_pack,
    resolve_sample_pack_download,
)
from moyun.services.storage import build_private_file_response
from moyun.throttles import (
    SamplePackEmailHourlyThrottle,
    SamplePackIPThrottle,
    SamplePackRequestCooldownThrottle,
    VerifyIPThrottle,
)


class SamplePackRequestView(MoyunTenantMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [SamplePackRequestCooldownThrottle, SamplePackEmailHourlyThrottle, SamplePackIPThrottle]

    def post(self, request):
        ser = SamplePackRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        qs = ReadingWork.objects.filter(tenant=self.moyun_tenant, status="published")
        work = qs.filter(id=d["work_id"]).first() if d.get("work_id") else qs.filter(channel=d.get("channel"), slug=d.get("slug")).first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Published work not found.", status_code=404)
        sp, _raw = request_sample_pack(self.moyun_tenant, work, d["email"])
        return Response({"status": sp.status, "pack_name": sp.pack_name})


class SamplePackConfirmView(MoyunTenantMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [VerifyIPThrottle]

    def post(self, request):
        ser = TokenConfirmSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(confirm_sample_pack(self.moyun_tenant, ser.validated_data["token"]))


class SamplePackDownloadView(MoyunBinaryResponseMixin, MoyunTenantMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request, token: str):
        rel_path, filename = resolve_sample_pack_download(self.moyun_tenant, token)
        return build_private_file_response(rel_path, filename, "application/pdf")
