"""DRF permission & helper gates for application-scoped entitlements."""
from typing import Any, Dict, Optional

from rest_framework.permissions import BasePermission

from common.exceptions import LoginRequiredForEntitlementException
from points.models import AppGrowthConfig
from points.services.quota_service import QuotaService


def require_app_feature(
    *,
    tenant,
    application,
    member,
    feature_code: str,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    amount: int = 1,
    consume: bool = True,
) -> Dict[str, Any]:
    """
    Reusable gate helper for any app backend (e.g., MOYUN, Coloring, Phonics).
    When `AppGrowthConfig.is_growth_enabled` is False or absent, returns allowed=True
    for zero-regression backward compatibility.
    """
    cfg = AppGrowthConfig.objects.filter(tenant=tenant, application=application).first()
    if not cfg or not cfg.is_growth_enabled:
        return {"allowed": True, "bypassed": True, "feature_code": feature_code}

    if member is None or not getattr(member, "is_authenticated", False):
        raise LoginRequiredForEntitlementException(detail="请先登录后解锁或继续使用该功能")

    return QuotaService.check_and_consume(
        tenant=tenant,
        application=application,
        member=member,
        feature_code=feature_code,
        resource_type=resource_type,
        resource_id=resource_id,
        amount=amount,
        consume=consume,
    )


class HasAppFeaturePermission(BasePermission):
    """DRF permission gating a view behind `view.required_feature_code`."""

    def has_permission(self, request, view):
        feature_code = getattr(view, "required_feature_code", None)
        if not feature_code:
            return True
        tenant = getattr(request, "tenant", None)
        application = getattr(request, "application", None)
        if tenant is None or application is None:
            return True
        require_app_feature(
            tenant=tenant,
            application=application,
            member=request.user,
            feature_code=feature_code,
            consume=False,
        )
        return True
