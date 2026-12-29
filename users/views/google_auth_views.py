"""
Google OAuth / GIS ID Token login view for tenant-scoped Member accounts.
"""
import logging
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from common.authentication.jwt_auth import generate_jwt_token
from common.exceptions import TenantHeaderInvalidOrMissing
from common.utils.image_url import add_domain_to_image_url
from common.utils.network import get_client_ip
from common.utils.tenant_header import get_header_tenant_id, require_member_header_match
from tenants.models import Tenant
from users.services import (
    GoogleAuthError,
    authenticate_or_create_google_member,
    verify_google_id_token,
)
from users.services.google_auth import MAX_ID_TOKEN_LENGTH
from users.throttles import AuthGoogleLoginIPThrottle

logger = logging.getLogger(__name__)


class GoogleLoginSerializer(serializers.Serializer):
    credential = serializers.CharField(
        required=False, allow_blank=True, write_only=True, max_length=MAX_ID_TOKEN_LENGTH
    )
    id_token = serializers.CharField(
        required=False, allow_blank=True, write_only=True, max_length=MAX_ID_TOKEN_LENGTH
    )

    def validate(self, attrs):
        token = (attrs.get("credential") or attrs.get("id_token") or "").strip()
        if not token:
            raise serializers.ValidationError({"credential": "Google credential is required."})
        attrs["token"] = token
        return attrs


def _error_code_num(http_status: int) -> int:
    mapping = {400: 4000, 401: 4001, 403: 4003, 409: 4009, 503: 5003}
    return mapping.get(http_status, http_status * 10)


class GoogleLoginView(APIView):
    """
    Verify a Google Identity Services ID token and sign in or auto-register
    a tenant-scoped Member account using standard platform JWT tokens.
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AuthGoogleLoginIPThrottle]

    @extend_schema(
        summary="Google 第三方登录",
        description="校验 Google Identity Services ID Token（RS256），按 X-Tenant-ID 自动登录或创建成员账号并签发标准 JWT。",
        request=GoogleLoginSerializer,
        tags=["认证"],
    )
    def post(self, request):
        require_member_header_match(request)
        tenant_id = get_header_tenant_id(request)
        if tenant_id is None:
            raise TenantHeaderInvalidOrMissing()

        try:
            tenant = Tenant.objects.get(id=tenant_id, status="active", is_deleted=False)
        except Tenant.DoesNotExist:
            return Response(
                {
                    "success": False,
                    "code": 4000,
                    "error_code": "INVALID_TENANT",
                    "message": "Invalid or inactive tenant ID",
                    "data": None,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = GoogleLoginSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {
                    "success": False,
                    "code": 4000,
                    "error_code": "VALIDATION_ERROR",
                    "message": "Invalid Google login request",
                    "data": serializer.errors,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        client_ip = get_client_ip(request)
        try:
            identity = verify_google_id_token(serializer.validated_data["token"])
            member, created = authenticate_or_create_google_member(
                tenant=tenant, identity=identity, client_ip=client_ip
            )
        except GoogleAuthError as exc:
            logger.warning(
                f"Google login rejected: code={exc.code}, status={exc.status_code}, tenant_id={tenant.id}"
            )
            return Response(
                {
                    "success": False,
                    "code": _error_code_num(exc.status_code),
                    "error_code": exc.code,
                    "message": exc.message,
                    "data": None,
                },
                status=exc.status_code,
            )

        tokens = generate_jwt_token(member)
        avatar_url = (
            member.avatar
            if (member.avatar or "").startswith("https://")
            else (add_domain_to_image_url(request, member.avatar) if member.avatar else "")
        )
        user_data = {
            "id": member.id,
            "username": member.username,
            "email": member.email,
            "nick_name": member.nick_name or "",
            "avatar": avatar_url,
            "is_admin": False,
            "is_super_admin": False,
            "is_member": True,
            "is_sub_account": False,
            "tenant": tenant.id,
            "tenant_id": tenant.id,
            "tenant_name": tenant.name,
        }
        logger.info(
            f"Google login succeeded: member_id={member.id}, tenant_id={tenant.id}, created={created}"
        )
        return Response(
            {
                "success": True,
                "code": 2000,
                "message": "登录成功",
                "data": {
                    "token": tokens["access_token"],
                    "refresh_token": tokens["refresh_token"],
                    "user": user_data,
                    "is_new_user": created,
                },
            },
            status=status.HTTP_200_OK,
        )
