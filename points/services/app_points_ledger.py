"""
Application-scoped points ledger service & deterministic idempotency key builder.

Anti-deadlock Root Lock Law:
1. Always call `ensure_account(tenant, application, member)` OUTSIDE `select_for_update()`.
2. Inside `@transaction.atomic`, acquire `lock_account(...)` FIRST before any streak,
   achievement, quota, grant, or VIP row locks.
"""
import logging
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional, Tuple

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from common.exceptions import (
    AccountGrowthSuspendedException,
    PointsException,
    PointsInsufficientException,
)
from points.models import (
    AppGrowthConfig,
    ApplicationUserLevel,
    AppUserPointsAccount,
    TenantUserPoints,
    TenantUserProfile,
)
from points.services.app_level_service import AppLevelService
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)


class IdempotencyKeyBuilder:
    """Encodes app_id and member_id into every key to eliminate cross-member/cross-app collisions."""

    @staticmethod
    def checkin(app_id: int, member_id: int, checkin_date: date) -> str:
        return f"checkin:a{app_id}:m{member_id}:{checkin_date.isoformat()}"

    @staticmethod
    def recheckin_cost(app_id: int, member_id: int, target_date: date) -> str:
        return f"recheckin_cost:a{app_id}:m{member_id}:{target_date.isoformat()}"

    @staticmethod
    def recheckin_reward(app_id: int, member_id: int, target_date: date) -> str:
        return f"recheckin_reward:a{app_id}:m{member_id}:{target_date.isoformat()}"

    @staticmethod
    def behavior(app_id: int, member_id: int, rule_id: int, event_idem_key: str) -> str:
        raw = f"beh:a{app_id}:m{member_id}:r{rule_id}:{event_idem_key}"
        return raw[:128]

    @staticmethod
    def achievement_reward(app_id: int, member_id: int, achievement_id: int, completion_count: int) -> str:
        return f"ach_reward:a{app_id}:m{member_id}:ach{achievement_id}:c{completion_count}"

    @staticmethod
    def admin_adjust(app_id: int, member_id: int, nonce: str) -> str:
        return f"adj:a{app_id}:m{member_id}:{nonce}"[:128]


class AppPointsLedgerService:
    """Atomic, idempotent ledger writer for AppUserPointsAccount."""

    @classmethod
    def ensure_account(cls, tenant, application, member) -> Tuple[TenantUserProfile, AppUserPointsAccount]:
        """
        Pre-transaction lazy creation WITHOUT select_for_update() to avoid MySQL gap-lock deadlocks.
        Safe under concurrent calls via IntegrityError retry.
        """
        try:
            profile, _ = TenantUserProfile.objects.get_or_create(
                tenant=tenant,
                member=member,
                defaults={"is_points_enabled": True},
            )
        except IntegrityError:
            profile = TenantUserProfile.objects.get(tenant=tenant, member=member)

        default_level = (
            ApplicationUserLevel.objects.filter(
                tenant=tenant, application=application, is_active=True, is_default=True
            ).first()
            or ApplicationUserLevel.objects.filter(
                tenant=tenant, application=application, is_active=True
            )
            .order_by("level_order")
            .first()
        )
        try:
            account, _ = AppUserPointsAccount.objects.get_or_create(
                tenant=tenant,
                application=application,
                member=member,
                defaults={
                    "tenant_user_profile": profile,
                    "current_level": default_level,
                    "is_enabled": True,
                    "available_points": 0,
                    "total_points": 0,
                },
            )
        except IntegrityError:
            account = AppUserPointsAccount.objects.get(
                tenant=tenant, application=application, member=member
            )
        return profile, account

    @classmethod
    def lock_account(cls, tenant, application, member) -> AppUserPointsAccount:
        """Acquire the mandatory Root Lock (`select_for_update`) on AppUserPointsAccount."""
        return (
            AppUserPointsAccount.objects.select_for_update()
            .select_related("tenant_user_profile", "current_level", "application", "tenant", "member")
            .get(tenant=tenant, application=application, member=member)
        )

    @classmethod
    def effective_multiplier(cls, account: AppUserPointsAccount, tenant, application, member) -> Decimal:
        """Compute max multiplier across account, level, and active app-scoped VIP tags."""
        from points.models import TenantUserTypeTag

        mult = account.points_multiplier or Decimal("1.00")
        if account.current_level and account.current_level.points_multiplier:
            mult = max(mult, account.current_level.points_multiplier)

        now = timezone.now()
        vip_mults = (
            TenantUserTypeTag.objects.filter(
                tenant=tenant,
                application=application,
                member=member,
                is_active=True,
                status__in=["active", "grace_period"],
            )
            .select_related("tag")
        )
        for utt in vip_mults:
            if utt.expires_at and utt.expires_at <= now:
                continue
            tag_mult = getattr(utt.tag, "points_multiplier", None)
            if tag_mult:
                mult = max(mult, tag_mult)
        return mult

    @classmethod
    def record_delta_locked(
        cls,
        *,
        account: AppUserPointsAccount,
        points_delta: int,
        point_type: str,
        category: str,
        idempotency_key: str,
        reason: str = "",
        subcategory: str = "",
        source_type: str = "system",
        source_biz_id: str = "",
        operator_id: Optional[int] = None,
        rule=None,
        achievement=None,
        event_log=None,
        original_points: Optional[int] = None,
        multiplier: Optional[Decimal] = None,
        expires_days: Optional[int] = None,
        config: Optional[AppGrowthConfig] = None,
    ) -> Tuple[Optional[TenantUserPoints], bool, bool, Optional[ApplicationUserLevel], Optional[ApplicationUserLevel]]:
        """
        Apply an idempotent points delta to an ALREADY-LOCKED `account`.

        Returns:
            (record, created, level_changed, old_level, new_level)
        """
        if not account.is_enabled:
            raise AccountGrowthSuspendedException(detail="用户在该应用的积分账户已被停用")

        if points_delta == 0:
            return None, False, False, account.current_level, account.current_level

        # Idempotency guard (tenant + member + idempotency_key)
        existing = TenantUserPoints.objects.filter(
            tenant_id=account.tenant_id,
            member_id=account.member_id,
            idempotency_key=idempotency_key,
        ).first()
        if existing is not None:
            return existing, False, False, account.current_level, account.current_level

        balance_before = account.available_points
        if points_delta < 0 and balance_before < abs(points_delta):
            raise PointsInsufficientException(
                detail=f"可用积分不足，当前可用: {balance_before}，需要扣减: {abs(points_delta)}",
                available_points=balance_before,
                required_points=abs(points_delta),
            )
        balance_after = balance_before + points_delta

        now = timezone.now()
        expires_at = None
        if points_delta > 0 and expires_days:
            expires_at = now + timedelta(days=expires_days)

        record = TenantUserPoints.objects.create(
            tenant_user_profile=account.tenant_user_profile,
            tenant_id=account.tenant_id,
            member_id=account.member_id,
            application_id=account.application_id,
            app_account=account,
            point_type=point_type,
            category=category,
            subcategory=subcategory,
            points=points_delta,
            balance_before=balance_before,
            balance_after=balance_after,
            tenant_multiplier=multiplier or Decimal("1.00"),
            original_points=original_points if original_points is not None else abs(points_delta),
            source_type=source_type,
            source_biz_id=source_biz_id[:128],
            idempotency_key=idempotency_key[:128],
            rule=rule,
            achievement=achievement,
            event_log=event_log,
            balance_scope="app_available",
            operation_reason=reason,
            operator_id=operator_id,
            expires_at=expires_at,
            is_manual=(source_type == "manual"),
            status="active",
        )

        if points_delta > 0:
            AppUserPointsAccount.objects.filter(pk=account.pk).update(
                total_points=F("total_points") + points_delta,
                available_points=F("available_points") + points_delta,
                points_earned_total=F("points_earned_total") + points_delta,
                last_points_update=now,
                updated_at=now,
            )
        else:
            AppUserPointsAccount.objects.filter(pk=account.pk).update(
                available_points=F("available_points") + points_delta,
                points_spent_total=F("points_spent_total") + abs(points_delta),
                last_points_update=now,
                updated_at=now,
            )

        account.refresh_from_db(
            fields=["total_points", "available_points", "points_earned_total", "points_spent_total", "last_points_update"]
        )
        level_changed, old_level, new_level = AppLevelService.recalculate_for_locked_account(account, config=config)
        AppGrowthClock.bump_account_entitlement_version(account)
        return record, True, level_changed, old_level, new_level
