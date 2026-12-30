# points/api/permissions.py
"""
多租户积分系统的API权限控制
"""

from rest_framework.permissions import BasePermission, SAFE_METHODS
from django.core.exceptions import PermissionDenied
from points.models import TenantUserProfile, TenantUserTypeTag


def is_super_admin_user(user) -> bool:
    """Return True if `user` is a platform User with super admin privileges."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    from users.models import User as AdminUser
    if not isinstance(user, AdminUser):
        return False
    return bool(getattr(user, 'is_super_admin', False) or getattr(user, 'is_superuser', False))


def is_tenant_owner_user(user) -> bool:
    """Return True if `user` is a platform User who owns a tenant (or is super admin)."""
    if is_super_admin_user(user):
        return True
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    from users.models import User as AdminUser
    if not isinstance(user, AdminUser):
        return False
    tenant = getattr(user, 'tenant', None)
    if not tenant or getattr(tenant, 'is_deleted', False) or getattr(tenant, 'status', 'active') != 'active':
        return False
    return bool(getattr(user, 'is_admin', False) and getattr(user, 'admin_type', '') == 'tenant_owner')


def is_member_user(user) -> bool:
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    from users.models import Member
    return isinstance(user, Member)


def get_user_managed_app_roles(user) -> dict:
    """
    Return {application_id: role} strictly filtering `is_deleted=False`
    on `UserApplication.original_objects`.
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return {}
    from users.models import User as AdminUser
    if not isinstance(user, AdminUser):
        return {}
    from applications.models import UserApplication
    rows = UserApplication.original_objects.filter(
        user=user,
        is_deleted=False,
        application__is_deleted=False,
    ).values_list('application_id', 'role')
    return {app_id: role for app_id, role in rows}


def _extract_request_app_id(request, view=None):
    raw = request.headers.get('X-Application-ID') if hasattr(request, 'headers') else None
    if raw in (None, '') and hasattr(request, 'query_params'):
        raw = request.query_params.get('application_id') or request.query_params.get('application')
    if raw in (None, '') and request.method in ('POST', 'PUT', 'PATCH') and hasattr(request, 'data'):
        try:
            if isinstance(request.data, dict):
                raw = request.data.get('application_id') or request.data.get('application')
        except Exception:
            raw = None
    if raw in (None, ''):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


class AppGrowthAdminPermission(BasePermission):
    """
    Strict permission class for growth, points, level, achievement, check-in,
    entitlement, and VIP management endpoints.

    - Rejects Member accounts outright (403).
    - SuperAdmin: full access across tenants/apps.
    - Tenant Owner: full access inside active `user.tenant`.
    - App Admin / Editor / Viewer (via UserApplication with `is_deleted=False`):
        - viewer: SAFE_METHODS only.
        - editor: SAFE_METHODS + config CRUD (blocked from DELETE & admin_only_actions).
        - admin: full access inside assigned applications.
    """

    def has_permission(self, request, view):
        user = getattr(request, 'user', None)
        if not user or not getattr(user, 'is_authenticated', False):
            return False

        from users.models import User as AdminUser
        if not isinstance(user, AdminUser):
            return False

        if is_super_admin_user(user):
            return True

        tenant = getattr(user, 'tenant', None)
        if not tenant or getattr(tenant, 'is_deleted', False) or getattr(tenant, 'status', 'active') != 'active':
            return False

        if not getattr(user, 'is_admin', False):
            return False

        if is_tenant_owner_user(user):
            return True

        # App-level admin / sub-admin
        role_map = get_user_managed_app_roles(user)
        if not role_map:
            return False

        action = getattr(view, 'action', None)
        admin_only_actions = set(getattr(view, 'admin_only_actions', (
            'destroy', 'adjust', 'grant', 'renew', 'revoke', 'reset',
            'manual_award', 'apply_blueprint', 'clone_from', 'import_config',
        )))
        is_safe = request.method in SAFE_METHODS
        is_admin_only = (request.method == 'DELETE') or (action in admin_only_actions)

        target_app_id = _extract_request_app_id(request, view)
        if target_app_id is not None:
            role = role_map.get(target_app_id)
            if not role:
                return False
            if is_safe:
                return True
            if role == 'viewer':
                return False
            if is_admin_only and role != 'admin':
                return False
            return True

        # Without explicit app_id on list/action, verify user holds required role on at least one app
        roles = set(role_map.values())
        if is_safe:
            return True
        if is_admin_only:
            return 'admin' in roles
        return bool(roles & {'admin', 'editor'})

    def has_object_permission(self, request, view, obj):
        user = request.user
        if is_super_admin_user(user):
            return True

        tenant = getattr(user, 'tenant', None)
        if not tenant or getattr(tenant, 'is_deleted', False) or getattr(tenant, 'status', 'active') != 'active':
            return False

        obj_tenant_id = getattr(obj, 'tenant_id', None)
        if obj_tenant_id is not None and int(obj_tenant_id) != int(tenant.id):
            return False

        if is_tenant_owner_user(user):
            return True

        role_map = get_user_managed_app_roles(user)
        obj_app_id = getattr(obj, 'application_id', None)
        if obj_app_id is None:
            return False
        role = role_map.get(obj_app_id)
        if not role:
            return False

        if request.method in SAFE_METHODS:
            return True
        if role == 'viewer':
            return False
        action = getattr(view, 'action', None)
        admin_only_actions = set(getattr(view, 'admin_only_actions', (
            'destroy', 'adjust', 'grant', 'renew', 'revoke', 'reset',
            'manual_award', 'apply_blueprint', 'clone_from', 'import_config',
        )))
        if request.method == 'DELETE' or action in admin_only_actions:
            return role == 'admin'
        return role in ('admin', 'editor')


class IsActiveMemberForTenant(BasePermission):
    """Require an active primary Member whose tenant is active and matches X-Tenant-ID."""

    def has_permission(self, request, view):
        user = getattr(request, 'user', None)
        if not is_member_user(user):
            return False
        if not getattr(user, 'is_active', False) or getattr(user, 'is_deleted', False):
            return False
        if getattr(user, 'status', 'active') != 'active':
            return False
        if getattr(user, 'parent_id', None) is not None:
            return False
        tenant = getattr(user, 'tenant', None)
        if not tenant or getattr(tenant, 'is_deleted', False) or getattr(tenant, 'status', 'active') != 'active':
            return False
        from common.utils.tenant_header import get_header_tenant_id
        header_tid = get_header_tenant_id(request)
        if header_tid is not None and int(header_tid) != int(tenant.id):
            return False
        return True



class TenantAwarePermission(BasePermission):
    """
    租户感知权限基类
    确保用户只能访问自己租户下的数据
    """
    
    def has_permission(self, request, view):
        """检查用户是否有访问权限"""
        if not request.user or not request.user.is_authenticated:
            return False
        
        # 超级管理员跨租户放行
        if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
            return True
        
        # 检查用户是否属于某个租户
        if hasattr(request.user, 'tenant') and request.user.tenant:
            return True
        
        # 对于Member用户，检查是否有有效的租户关联
        if hasattr(request.user, 'tenant_user_profiles'):
            return request.user.tenant_user_profiles.exists()
        
        return False
    
    def has_object_permission(self, request, view, obj):
        """检查用户是否有访问特定对象的权限"""
        return self.check_tenant_access(request.user, obj)
    
    def check_tenant_access(self, user, obj):
        """检查租户访问权限"""
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return True
        
        user_tenant = getattr(user, 'tenant', None)
        if not user_tenant:
            return False
        
        # 如果对象有tenant字段，直接比较
        if hasattr(obj, 'tenant'):
            return obj.tenant == user_tenant
        
        # 如果对象有member字段，检查member的租户
        if hasattr(obj, 'member'):
            return getattr(obj.member, 'tenant', None) == user_tenant
        
        # 如果对象有tenant_user_profile字段，检查档案的租户
        if hasattr(obj, 'tenant_user_profile'):
            return getattr(obj.tenant_user_profile, 'tenant', None) == user_tenant
        
        return False


class TenantUserProfilePermission(TenantAwarePermission):
    """租户用户档案权限"""
    
    def has_permission(self, request, view):
        """检查基本权限"""
        if not super().has_permission(request, view):
            return False
        
        # 仅超级管理员可跨租户访问所有租户的数据
        if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
            return True
        
        # 租户管理员只能在所属租户内访问
        if getattr(request.user, 'is_admin', False) or request.user.is_staff:
            return bool(getattr(request.user, 'tenant', None))
        
        # 普通用户只能访问自己的数据
        return True
    
    def has_object_permission(self, request, view, obj):
        """检查对象级权限"""
        if not super().has_object_permission(request, view, obj):
            return False
        
        # 仅超级管理员可以跨租户访问所有对象
        if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
            return True
        
        # 租户管理员可访问本租户对象（super已保证租户一致性）
        if getattr(request.user, 'is_admin', False) or request.user.is_staff:
            return True
        
        # 用户只能访问自己的档案
        if hasattr(request.user, 'tenant_user_profiles'):
            return obj in request.user.tenant_user_profiles.all()
        
        return getattr(obj, 'member', None) == request.user


class PointsManagementPermission(TenantAwarePermission):
    """积分管理权限"""
    
    def has_permission(self, request, view):
        """检查基本权限"""
        if not super().has_permission(request, view):
            return False
        
        # 只读操作（GET）：所有认证用户都可以查看自己的积分
        if request.method in ['GET', 'HEAD', 'OPTIONS']:
            return True
        
        # 写操作：需要特殊权限
        if request.method in ['POST', 'PUT', 'PATCH', 'DELETE']:
            # 仅超级管理员可以跨租户进行所有操作
            if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
                return True
            
            # 租户管理员在本租户内可操作
            user_tenant = getattr(request.user, 'tenant', None)
            if user_tenant and (getattr(request.user, 'is_admin', False) or request.user.is_staff):
                return True
            
            # 检查普通用户是否有积分管理权限
            if user_tenant:
                from points.services.permission_service import TenantAwarePermissionService
                perms = TenantAwarePermissionService.get_effective_permissions(
                    request.user, user_tenant
                )
                return perms.get('can_manage_points', False)
        
        return False


class VipManagementPermission(TenantAwarePermission):
    """VIP标签管理权限"""
    
    def has_permission(self, request, view):
        """检查基本权限"""
        if not super().has_permission(request, view):
            return False
        
        # 只读操作：用户可以查看自己的VIP状态
        if request.method in ['GET', 'HEAD', 'OPTIONS']:
            return True
        
        # 写操作：需要管理员权限或特殊权限
        if request.method in ['POST', 'PUT', 'PATCH', 'DELETE']:
            # 仅超级管理员可以跨租户进行所有操作
            if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
                return True
            
            # 租户管理员在本租户内可操作
            user_tenant = getattr(request.user, 'tenant', None)
            if user_tenant and (getattr(request.user, 'is_admin', False) or request.user.is_staff):
                return True
            
            # 检查普通用户是否有VIP管理权限
            if user_tenant:
                from points.services.permission_service import TenantAwarePermissionService
                perms = TenantAwarePermissionService.get_effective_permissions(
                    request.user, user_tenant
                )
                return perms.get('can_manage_vip_tags', False)
        
        return False


class LicenseAssignmentPermission(TenantAwarePermission):
    """许可证分配权限"""
    
    def has_permission(self, request, view):
        """检查基本权限"""
        if not super().has_permission(request, view):
            return False
        
        # 只读操作：用户可以查看自己的许可证分配
        if request.method in ['GET', 'HEAD', 'OPTIONS']:
            return True
        
        # 写操作：需要许可证管理权限
        if request.method in ['POST', 'PUT', 'PATCH', 'DELETE']:
            # 仅超级管理员可以跨租户进行所有操作
            if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
                return True
            
            # 租户管理员在本租户内可操作
            user_tenant = getattr(request.user, 'tenant', None)
            if user_tenant and (getattr(request.user, 'is_admin', False) or request.user.is_staff):
                return True
            
            # 检查普通用户是否有许可证管理权限
            if user_tenant:
                from points.services.permission_service import TenantAwarePermissionService
                perms = TenantAwarePermissionService.get_effective_permissions(
                    request.user, user_tenant
                )
                return perms.get('can_manage_licenses', False)
        
        return False


class SelfOrAdminPermission(BasePermission):
    """
    自己或管理员权限
    超级管理员可跨租户访问所有对象，租户管理员仅限本租户，用户只能访问自己的数据
    """
    
    def has_permission(self, request, view):
        """检查基本权限"""
        return bool(request.user and request.user.is_authenticated)
    
    def has_object_permission(self, request, view, obj):
        """检查对象级权限"""
        # 超级管理员可以访问所有对象
        if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
            return True
        
        # 租户管理员只能访问本租户对象
        if getattr(request.user, 'is_admin', False) or request.user.is_staff:
            user_tenant = getattr(request.user, 'tenant', None)
            if user_tenant:
                if hasattr(obj, 'tenant') and obj.tenant == user_tenant:
                    return True
                if hasattr(obj, 'member') and getattr(obj.member, 'tenant', None) == user_tenant:
                    return True
                if hasattr(obj, 'tenant_user_profile') and getattr(obj.tenant_user_profile, 'tenant', None) == user_tenant:
                    return True
            return False
        
        # 用户只能访问自己相关的对象
        if hasattr(obj, 'member'):
            return obj.member == request.user
        
        if hasattr(obj, 'user'):
            return obj.user == request.user
        
        # 如果对象就是用户本身
        if obj == request.user:
            return True
        
        return False


class ReadOnlyOrAdminPermission(BasePermission):
    """
    只读或管理员权限
    普通用户只能读取，超级管理员可跨租户操作，租户管理员可在本租户内操作
    """
    
    def has_permission(self, request, view):
        """检查基本权限"""
        if not request.user or not request.user.is_authenticated:
            return False
        
        # 只读操作：所有认证用户都可以
        if request.method in ['GET', 'HEAD', 'OPTIONS']:
            return True
        
        # 写操作：超级管理员或本租户管理员
        if getattr(request.user, 'is_super_admin', False) or request.user.is_superuser:
            return True
        if getattr(request.user, 'is_admin', False) or request.user.is_staff:
            return getattr(request.user, 'tenant', None) is not None
        return False


class PointsOperationPermission(BasePermission):
    """
    积分操作权限
    根据操作类型检查不同的权限
    """
    
    def has_permission(self, request, view):
        """检查基本权限"""
        if not request.user or not request.user.is_authenticated:
            return False
        
        action = getattr(view, 'action', None)
        
        # 查询操作：所有认证用户
        if action in ['list', 'retrieve', 'summary']:
            return True
        
        # 积分操作：仅限管理员操作，严禁普通成员自助加分/消费/调账
        if action in ['earn_points', 'spend_points', 'adjust_points']:
            if is_super_admin_user(request.user):
                return True
            user_tenant = getattr(request.user, 'tenant', None)
            if user_tenant and not is_member_user(request.user) and getattr(request.user, 'is_admin', False):
                return True
            return False
        
        return False


def get_user_tenant(user):
    """获取用户的租户（严禁静默回退到首个租户）"""
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    if hasattr(user, 'tenant') and user.tenant:
        return user.tenant

    # 对于Member用户，获取第一个关联的租户
    if hasattr(user, 'tenant_user_profiles'):
        profile = user.tenant_user_profiles.select_related('tenant').first()
        if profile:
            return profile.tenant

    return None


def ensure_tenant_isolation(request, queryset):
    """
    确保查询集只包含current用户租户的数据
    """
    # 仅超级管理员可以跨租户查看所有租户的数据
    if request.user.is_superuser or getattr(request.user, 'is_super_admin', False):
        return queryset
    
    user_tenant = get_user_tenant(request.user)
    if not user_tenant:
        return queryset.none()
    
    # 普通用户或租户管理员只能查看自己租户的数据
    if hasattr(queryset.model, 'tenant'):
        return queryset.filter(tenant=user_tenant)
    
    # 如果模型通过其他关系关联到租户
    if hasattr(queryset.model, 'member'):
        return queryset.filter(member__tenant=user_tenant)
    
    if hasattr(queryset.model, 'tenant_user_profile'):
        return queryset.filter(tenant_user_profile__tenant=user_tenant)
    
    return queryset
