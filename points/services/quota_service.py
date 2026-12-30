"""Atomic entitlement & quota enforcement service."""
import logging
from typing import Any, Dict, Optional

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from common.exceptions import (
    AccountGrowthSuspendedException,
    EntitlementLockedException,
    QuotaExceededException,
)
from points.models import (
    AppFeatureDefinition,
    MemberAppQuotaUsage,
    MemberAppResourceAccess,
)
from points.services.app_points_ledger import AppPointsLedgerService
from points.services.db_retry import retry_on_deadlock
from points.services.entitlement_resolver import EntitlementResolver
from points.services.growth_clock import AppGrowthClock
from points.services.upgrade_hint_builder import UpgradeHintBuilder

logger = logging.getLogger(__name__)


class QuotaService:
    """
    Checks feature unlock & period quota, deducts atomically under `AppUserPointsAccount`
    Root Lock, and prevents double-charge for previously unlocked `resource_id`s.
    """

    @classmethod
    @retry_on_deadlock(max_retries=3)
    def check_and_consume(
        cls,
        tenant,
        application,
        member,
        feature_code: str,
        *,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        amount: int = 1,
        consume: bool = True,
    ) -> Dict[str, Any]:
        if amount < 1:
            amount = 1

        feature = AppFeatureDefinition.objects.filter(
            tenant=tenant, application=application, feature_code=feature_code, is_active=True
        ).first()
        if feature is None:
            raise EntitlementLockedException(
                detail=f"应用未定义或未启用能力: {feature_code}",
                response_data={"feature_code": feature_code, "reason": "feature_not_found"},
            )

        # Pre-tx lazy create account (never select_for_update().get_or_create())
        AppPointsLedgerService.ensure_account(tenant, application, member)

        with transaction.atomic():
            account = AppPointsLedgerService.lock_account(tenant, application, member)
            if not account.is_enabled:
                raise AccountGrowthSuspendedException(detail="用户在该应用的成长与权益账户已被停用")

            # 1. Free repeat access check if resource was previously unlocked
            if resource_type and resource_id:
                now = timezone.now()
                existing_access = MemberAppResourceAccess.objects.filter(
                    tenant=tenant,
                    application=application,
                    member=member,
                    feature=feature,
                    resource_type=resource_type,
                    resource_id=str(resource_id)[:64],
                ).first()
                if existing_access and (existing_access.expires_at is None or existing_access.expires_at > now):
                    return {
                        "allowed": True,
                        "already_unlocked": True,
                        "consumed": 0,
                        "feature_code": feature_code,
                        "resource_type": resource_type,
                        "resource_id": str(resource_id),
                    }

            # 2. Resolve effective entitlement fresh under lock
            snapshot = EntitlementResolver.resolve(
                tenant, application, member, force_refresh=True, include_hidden=True
            )
            f_state = snapshot["features"].get(feature_code)
            cur_level_order = snapshot["level"]["level_order"] if snapshot["level"] else 0
            cur_points = snapshot["points"]["total_points"]

            if not f_state or not f_state["is_enabled"]:
                hint = UpgradeHintBuilder.build(
                    tenant_id=tenant.id,
                    application_id=application.id,
                    feature=feature,
                    current_points=cur_points,
                    current_level_order=cur_level_order,
                    reason="locked",
                )
                raise EntitlementLockedException(
                    detail=hint["message"],
                    response_data={"feature_code": feature_code, "upgrade_hint": hint},
                )

            quota_limit = f_state["quota_limit"]
            quota_period = f_state["quota_period"]
            if quota_limit is None or quota_limit == -1 or quota_period == "none":
                if consume and resource_type and resource_id:
                    MemberAppResourceAccess.objects.get_or_create(
                        tenant=tenant,
                        application=application,
                        member=member,
                        feature=feature,
                        resource_type=resource_type,
                        resource_id=str(resource_id)[:64],
                        defaults={"access_mode": "quota_consumed"},
                    )
                return {
                    "allowed": True,
                    "already_unlocked": False,
                    "consumed": 0 if not consume else amount,
                    "feature_code": feature_code,
                    "quota_limit": quota_limit,
                    "remaining": -1 if quota_limit == -1 else None,
                    "params": f_state["params"],
                    "sources": f_state["sources"],
                }

            # 3. Lock/create period usage bucket
            bucket_key = f"feat:{feature.id}"
            period_key = AppGrowthClock.period_key(quota_period, application)
            try:
                usage, _ = MemberAppQuotaUsage.objects.select_for_update().get_or_create(
                    tenant=tenant,
                    application=application,
                    member=member,
                    bucket_key=bucket_key,
                    period_key=period_key,
                    defaults={"period_type": quota_period, "used_count": 0, "used_points": 0},
                )
            except IntegrityError:
                usage = MemberAppQuotaUsage.objects.select_for_update().get(
                    tenant=tenant,
                    application=application,
                    member=member,
                    bucket_key=bucket_key,
                    period_key=period_key,
                )

            if usage.used_count + amount > quota_limit:
                hint = UpgradeHintBuilder.build(
                    tenant_id=tenant.id,
                    application_id=application.id,
                    feature=feature,
                    current_points=cur_points,
                    current_level_order=cur_level_order,
                    reason="quota_exceeded",
                )
                raise QuotaExceededException(
                    detail=hint["message"],
                    response_data={
                        "feature_code": feature_code,
                        "quota_limit": quota_limit,
                        "used": usage.used_count,
                        "remaining": max(0, quota_limit - usage.used_count),
                        "reset_at": f_state["reset_at"],
                        "upgrade_hint": hint,
                    },
                )

            if consume:
                MemberAppQuotaUsage.objects.filter(pk=usage.pk).update(
                    used_count=F("used_count") + amount,
                    last_used_at=timezone.now(),
                )
                usage.refresh_from_db(fields=["used_count"])
                if resource_type and resource_id:
                    MemberAppResourceAccess.objects.get_or_create(
                        tenant=tenant,
                        application=application,
                        member=member,
                        feature=feature,
                        resource_type=resource_type,
                        resource_id=str(resource_id)[:64],
                        defaults={"access_mode": "quota_consumed"},
                    )
                AppGrowthClock.bump_account_entitlement_version(account)

            return {
                "allowed": True,
                "already_unlocked": False,
                "consumed": amount if consume else 0,
                "feature_code": feature_code,
                "quota_limit": quota_limit,
                "used": usage.used_count,
                "remaining": max(0, quota_limit - usage.used_count),
                "reset_at": f_state["reset_at"],
                "params": f_state["params"],
                "sources": f_state["sources"],
            }

    @classmethod
    def reset_usage(cls, usage: MemberAppQuotaUsage) -> MemberAppQuotaUsage:
        usage.used_count = 0
        usage.used_points = 0
        usage.save(update_fields=["used_count", "used_points", "last_used_at"])
        from points.models import AppUserPointsAccount

        acct = AppUserPointsAccount.objects.filter(
            tenant_id=usage.tenant_id, application_id=usage.application_id, member_id=usage.member_id
        ).first()
        if acct:
            AppGrowthClock.bump_account_entitlement_version(acct)
        return usage
