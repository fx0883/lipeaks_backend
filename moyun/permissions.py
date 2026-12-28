import jwt
from django.conf import settings
from rest_framework.permissions import SAFE_METHODS, BasePermission
from applications.models import UserApplication
from tenants.models import Tenant


def _is_refresh_token(raw_token) -> bool:
    if not isinstance(raw_token, str) or not raw_token:
        return False
    try:
        payload = jwt.decode(
            raw_token,
            settings.JWT_AUTH["JWT_SECRET_KEY"],
            algorithms=[settings.JWT_AUTH["JWT_ALGORITHM"]],
            options={"verify_exp": False},
        )
        return payload.get("token_type") == "refresh"
    except Exception:
        return False


def _is_active_moyun_tenant(tenant) -> bool:
    return bool(
        tenant
        and tenant.code == settings.MOYUN_TENANT_CODE
        and not tenant.is_deleted
        and tenant.status == "active"
    )


class MoyunPublicReadPermission(BasePermission):
    """Aligns with CMSBasePermission: anonymous SAFE_METHODS require an active MOYUN tenant context."""

    def has_permission(self, request, view):
        if request.method not in SAFE_METHODS:
            return False
        tenant = getattr(view, "moyun_tenant", None) or getattr(request, "tenant", None)
        if _is_active_moyun_tenant(tenant):
            return True
        tid = getattr(request, "tenant_id", None)
        if not tid:
            return False
        try:
            resolved = Tenant.objects.filter(id=int(tid)).first()
        except (TypeError, ValueError):
            return False
        return _is_active_moyun_tenant(resolved)


class IsMoyunMemberTenant(BasePermission):
    """Strict member permission for MOYUN domain using standard APIJWTAuthentication."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if not hasattr(user, "_meta") or user._meta.model_name != "member":
            return False
        if getattr(user, "is_deleted", False) or not getattr(user, "is_active", False):
            return False
        if getattr(user, "status", None) != "active":
            return False
        if getattr(user, "parent_id", None) is not None:
            return False
        # Defense-in-depth alongside C-1: never accept refresh token as access token.
        if _is_refresh_token(getattr(request, "auth", None)):
            return False
        tenant = getattr(user, "tenant", None)
        if not _is_active_moyun_tenant(tenant):
            return False
        return True


# Backward-compatible alias for any external imports.
IsMoyunMember = IsMoyunMemberTenant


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
        if not _is_active_moyun_tenant(tenant):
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
