# points/api/base.py
"""
Standard API base classes for the multi-tenant, multi-application growth,
points, entitlement, achievement, check-in, and VIP identity system.

All new and upgraded endpoints in `points` MUST inherit from:
- `AppTenantModelViewSet` (subclass of `common.viewsets.TenantModelViewSet`)
- `AppTenantApiView` (subclass of `common.views.TenantApiView`)

Responses strictly follow the project's standard envelope:
    {"success": true, "code": 2000, "message": "...", "data": <payload>}
Errors raise BusinessException / PointsException subclasses handled by
`common.exceptions.custom_exception_handler`.
"""
import logging
from typing import Any, Optional

from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.exceptions import (
    TenantHeaderInvalidOrMissing,
    TenantMismatchOrNoPermission,
)
from common.utils.tenant_header import get_header_tenant_id
from common.views import TenantApiView
from common.viewsets import TenantModelViewSet
from points.api.permissions import (
    AppGrowthAdminPermission,
    get_user_managed_app_roles,
    is_super_admin_user,
    is_tenant_owner_user,
)

logger = logging.getLogger(__name__)


class StandardResponseMixin:
    """Helper mixin returning the exact 4-key standard response envelope."""

    def success_response(
        self,
        data: Any = None,
        message: str = "操作成功",
        code: int = 2000,
        status_code: int = status.HTTP_200_OK,
    ) -> Response:
        return Response(
            {
                "success": True,
                "code": code,
                "message": message,
                "data": data,
            },
            status=status_code,
        )


class AppTenantModelViewSet(StandardResponseMixin, TenantModelViewSet):
    """
    Standard CRUD ViewSet for tenant + application scoped growth/entitlement models.

    Security guarantees:
    - Never silently falls back to Tenant ID 1 for SuperAdmin writes.
    - SuperAdmin can target any tenant via X-Tenant-ID, ?tenant_id=, body tenant/tenant_id,
      or automatically derived from the submitted `application` FK.
    - Tenant Owner is strictly locked to `user.tenant_id`.
    - App Admin / Editor / Viewer is strictly locked to `user.tenant_id` AND
      `UserApplication.original_objects.filter(user=user, is_deleted=False)`.
    """

    permission_classes = [IsAuthenticated, AppGrowthAdminPermission]
    # Actions that require `admin` role for app admins (blocked for `editor` and `viewer`)
    admin_only_actions = (
        "destroy",
        "adjust",
        "grant",
        "renew",
        "revoke",
        "reset",
        "manual_award",
        "apply_blueprint",
        "clone_from",
        "import_config",
    )

    def _resolve_read_tenant_id(self) -> Optional[int]:
        request = self.request
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            raise PermissionDenied("未认证")

        header_tid = get_header_tenant_id(request)
        q_tid = request.query_params.get("tenant_id")

        if is_super_admin_user(user):
            raw = header_tid if header_tid is not None else q_tid
            if raw is None or str(raw).strip() == "":
                return None
            try:
                return int(raw)
            except (TypeError, ValueError):
                raise TenantHeaderInvalidOrMissing(detail="非法的租户ID")

        user_tenant_id = getattr(user, "tenant_id", None)
        if not user_tenant_id:
            raise TenantMismatchOrNoPermission(detail="用户未绑定租户")

        if header_tid is not None and int(header_tid) != int(user_tenant_id):
            raise TenantMismatchOrNoPermission(detail="不允许跨租户访问")
        if q_tid not in (None, ""):
            try:
                if int(q_tid) != int(user_tenant_id):
                    raise TenantMismatchOrNoPermission(detail="不允许跨租户访问")
            except (TypeError, ValueError):
                raise TenantHeaderInvalidOrMissing(detail="非法的 tenant_id 参数")

        return int(user_tenant_id)

    def _effective_tenant_id_for_write(self):
        request = self.request
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            raise PermissionDenied("未认证")

        raw_header_tid = get_header_tenant_id(request)
        header_tid = None
        if raw_header_tid is not None:
            header_tid = int(raw_header_tid)

        if is_super_admin_user(user):
            if header_tid is not None:
                return header_tid
            q_tid = request.query_params.get("tenant_id")
            if q_tid not in (None, ""):
                try:
                    return int(q_tid)
                except (TypeError, ValueError):
                    raise TenantHeaderInvalidOrMissing(detail="非法的 tenant_id 参数")
            if hasattr(request, "data") and isinstance(request.data, dict):
                body_tid = request.data.get("tenant_id") or request.data.get("tenant")
                if body_tid not in (None, ""):
                    try:
                        return int(body_tid)
                    except (TypeError, ValueError):
                        raise TenantHeaderInvalidOrMissing(detail="非法的 tenant 参数")
                body_app_id = request.data.get("application_id") or request.data.get("application")
                if body_app_id not in (None, ""):
                    try:
                        from applications.models import Application

                        app = Application.objects.filter(
                            id=int(body_app_id), is_deleted=False
                        ).only("tenant_id").first()
                        if app and app.tenant_id:
                            return int(app.tenant_id)
                    except (TypeError, ValueError):
                        pass
            # Never silently fall back to Tenant 1 on growth/points APIs.
            raise TenantHeaderInvalidOrMissing(detail="请指定有效的租户或应用ID")

        user_tenant_id = getattr(user, "tenant_id", None)
        if not user_tenant_id:
            raise TenantMismatchOrNoPermission(detail="用户未绑定租户")
        if header_tid is not None and header_tid != int(user_tenant_id):
            raise TenantMismatchOrNoPermission(detail="不允许跨租户操作")
        return int(user_tenant_id)

    def _get_query_application_id(self) -> Optional[int]:
        raw = self.request.query_params.get("application_id") or self.request.query_params.get("application")
        if raw in (None, ""):
            return None
        try:
            app_id = int(raw)
        except (TypeError, ValueError):
            raise ValidationError({"application_id": "application_id 必须为整数"})
        if app_id <= 0:
            raise ValidationError({"application_id": "application_id 必须为正整数"})
        return app_id

    def get_queryset(self):
        queryset = super(TenantModelViewSet, self).get_queryset()
        user = getattr(self.request, "user", None)
        if not user or not user.is_authenticated:
            return queryset.none()

        model = queryset.model
        tenant_id = self._resolve_read_tenant_id()

        if hasattr(model, "tenant"):
            if tenant_id is not None:
                queryset = queryset.filter(tenant_id=tenant_id)
            elif not is_super_admin_user(user):
                return queryset.none()

        if hasattr(model, "application"):
            q_app_id = self._get_query_application_id()
            if is_super_admin_user(user) or is_tenant_owner_user(user):
                if q_app_id is not None:
                    queryset = queryset.filter(application_id=q_app_id)
            else:
                role_map = get_user_managed_app_roles(user)
                if not role_map:
                    return queryset.none()
                allowed_ids = list(role_map.keys())
                if q_app_id is not None:
                    if q_app_id not in role_map:
                        return queryset.none()
                    queryset = queryset.filter(application_id=q_app_id)
                else:
                    queryset = queryset.filter(application_id__in=allowed_ids)

        return queryset

    def _verify_app_write_access(self, application, tenant_id: int, require_admin_role: bool = False):
        if application is None:
            return
        if int(application.tenant_id) != int(tenant_id):
            raise ValidationError({"application": "应用不存在或不属于当前租户"})
        user = self.request.user
        if is_super_admin_user(user) or is_tenant_owner_user(user):
            return
        role_map = get_user_managed_app_roles(user)
        role = role_map.get(application.id)
        if not role:
            raise PermissionDenied("您没有该应用的管理权限")
        if role == "viewer":
            raise PermissionDenied("只读成员无权执行写操作")
        if require_admin_role and role != "admin":
            raise PermissionDenied("该操作需要应用管理员(admin)角色权限")

    def _verify_tenant_ownership(self, obj):
        user = self.request.user
        if is_super_admin_user(user):
            return
        user_tenant_id = getattr(user, "tenant_id", None)
        if not user_tenant_id:
            raise PermissionDenied("用户未绑定租户")
        if hasattr(obj, "tenant_id") and obj.tenant_id and int(obj.tenant_id) != int(user_tenant_id):
            raise PermissionDenied("无法操作不属于当前租户的对象")
        if hasattr(obj, "application") and obj.application_id and not is_tenant_owner_user(user):
            role_map = get_user_managed_app_roles(user)
            role = role_map.get(obj.application_id)
            if not role:
                raise PermissionDenied("您没有该应用的管理权限")
            if role == "viewer":
                raise PermissionDenied("只读成员无权执行写操作")

    def perform_create(self, serializer):
        model = serializer.Meta.model
        app = serializer.validated_data.get("application")
        tenant_id = self._effective_tenant_id_for_write()
        if app is not None:
            # If SuperAdmin passes application with matching tenant check
            self._verify_app_write_access(app, tenant_id, require_admin_role=False)
        if hasattr(model, "tenant"):
            serializer.save(tenant_id=tenant_id)
        else:
            serializer.save()

    def perform_update(self, serializer):
        instance = serializer.instance
        self._verify_tenant_ownership(instance)
        new_app = serializer.validated_data.get("application")
        if new_app is not None and hasattr(instance, "application_id"):
            if int(new_app.id) != int(instance.application_id or 0):
                tenant_id = instance.tenant_id or self._effective_tenant_id_for_write()
                self._verify_app_write_access(new_app, tenant_id, require_admin_role=True)
        serializer.save()

    def perform_destroy(self, instance):
        self._verify_tenant_ownership(instance)
        if hasattr(instance, "application_id") and instance.application_id:
            user = self.request.user
            if not (is_super_admin_user(user) or is_tenant_owner_user(user)):
                role = get_user_managed_app_roles(user).get(instance.application_id)
                if role != "admin":
                    raise PermissionDenied("删除操作需要应用管理员(admin)角色权限")
        if hasattr(instance, "soft_delete"):
            instance.soft_delete()
        else:
            instance.delete()


class AppTenantApiView(StandardResponseMixin, TenantApiView):
    """
    Standard APIView inheriting TenantApiView without silent Tenant 1 fallback
    and enforcing tenant-admin cross-tenant protection.
    """

    def get_tenant_id(self):
        from common.utils.tenant_header import require_member_header_match

        request = self.request
        user = getattr(request, "user", None)
        is_auth = bool(user and getattr(user, "is_authenticated", False))
        is_sa = bool(is_auth and is_super_admin_user(user))
        is_admin = bool(is_auth and getattr(user, "is_admin", False) and not is_sa)
        header_tid = get_header_tenant_id(request)

        if is_sa:
            q_tid = request.GET.get("tenant_id") or header_tid
            if q_tid not in (None, ""):
                try:
                    return int(q_tid)
                except (TypeError, ValueError):
                    raise TenantHeaderInvalidOrMissing(detail="非法的租户ID")
            return None

        if is_admin:
            user_tenant_id = getattr(user, "tenant_id", None)
            if not user_tenant_id:
                raise TenantMismatchOrNoPermission(detail="用户未绑定租户")
            if header_tid is not None and int(header_tid) != int(user_tenant_id):
                raise TenantMismatchOrNoPermission(detail="不允许跨租户访问")
            q_tid = request.GET.get("tenant_id")
            if q_tid not in (None, ""):
                try:
                    if int(q_tid) != int(user_tenant_id):
                        raise TenantMismatchOrNoPermission(detail="不允许跨租户访问")
                except (TypeError, ValueError):
                    raise TenantHeaderInvalidOrMissing(detail="非法的 tenant_id 参数")
            return int(user_tenant_id)

        # Member or anonymous
        require_member_header_match(request)
        if header_tid is None:
            raise TenantHeaderInvalidOrMissing(detail="缺少 X-Tenant-ID 请求头")
        return int(header_tid)
