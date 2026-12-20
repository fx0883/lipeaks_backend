from django.conf import settings
from rest_framework.permissions import SAFE_METHODS, BasePermission
from applications.models import UserApplication


class IsMoyunMember(BasePermission):
    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if not hasattr(user, "_meta") or user._meta.model_name != "member":
            return False
        if getattr(user, "is_deleted", False) or not getattr(user, "is_active", False):
            return False
        tenant = getattr(user, "tenant", None)
        return bool(tenant and tenant.code == settings.MOYUN_TENANT_CODE and not tenant.is_deleted and tenant.status == "active")


class IsMoyunAdmin(BasePermission):
    """Enforces tenant scope, application assignment (is_deleted=False), and UserApplication.role."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if not hasattr(user, "_meta") or user._meta.model_name != "user":
            return False
        if getattr(user, "is_deleted", False) or not getattr(user, "is_active", False):
            return False
        if getattr(user, "is_super_admin", False):
            return True
        tenant = getattr(user, "tenant", None)
        if not getattr(user, "is_tenant_admin", False) or not tenant:
            return False
        if tenant.code != settings.MOYUN_TENANT_CODE or tenant.is_deleted or tenant.status != "active":
            return False
        if getattr(user, "is_tenant_owner", False):
            return True
        ua = UserApplication.original_objects.filter(
            tenant=tenant,
            user=user,
            application__code=settings.MOYUN_APP_CODE,
            application__is_deleted=False,
            application__is_active=True,
            application__status="active",
            is_deleted=False,
        ).only("role").first()
        if not ua:
            return False
        method = (getattr(request, "method", "GET") or "GET").upper()
        if method in SAFE_METHODS:
            return ua.role in ("admin", "editor", "viewer")
        if method == "DELETE":
            return ua.role == "admin"
        return ua.role in ("admin", "editor")
