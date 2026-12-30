"""Application-scoped level recalculation service."""
import logging
from typing import Optional, Tuple

from django.utils import timezone

from points.models import AppGrowthConfig, ApplicationUserLevel, AppUserPointsAccount
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)


class AppLevelService:
    """Computes and applies level upgrades/downgrades for a locked AppUserPointsAccount."""

    @classmethod
    def recalculate_for_locked_account(
        cls,
        account: AppUserPointsAccount,
        config: Optional[AppGrowthConfig] = None,
    ) -> Tuple[bool, Optional[ApplicationUserLevel], Optional[ApplicationUserLevel]]:
        """
        Recalculate `account.current_level` respecting `AppGrowthConfig` policies.

        Caller MUST already hold `select_for_update()` on `account`.
        Returns (changed, old_level, new_level).
        """
        if config is None:
            config = AppGrowthConfig.objects.filter(application_id=account.application_id).first()

        calc_mode = config.level_calc_mode if config else "total_points"
        if calc_mode == "manual_only":
            return False, account.current_level, account.current_level

        now = timezone.now()
        if account.level_locked_until and account.level_locked_until > now:
            return False, account.current_level, account.current_level

        metric = account.available_points if calc_mode == "available_points" else account.total_points

        levels_qs = ApplicationUserLevel.objects.filter(
            tenant_id=account.tenant_id,
            application_id=account.application_id,
            is_active=True,
        )
        candidate = (
            levels_qs.filter(min_points__lte=metric).order_by("-level_order").first()
            or levels_qs.filter(is_default=True).first()
            or levels_qs.order_by("level_order").first()
        )

        old_level = account.current_level
        if candidate is None or (old_level and candidate.id == old_level.id):
            return False, old_level, old_level

        # Respect downgrade protection
        if old_level is not None and candidate.level_order < old_level.level_order:
            global_allow_down = bool(config.allow_auto_downgrade) if config else False
            level_allow_down = bool(getattr(old_level, "allow_auto_downgrade", False))
            if not (global_allow_down or level_allow_down):
                return False, old_level, old_level

        account.current_level = candidate
        account.level_updated_at = now
        account.save(update_fields=["current_level", "level_updated_at", "updated_at"])
        AppGrowthClock.bump_account_entitlement_version(account)

        logger.info(
            "App level changed: member=%s app=%s %s -> %s (metric=%s)",
            account.member_id,
            account.application_id,
            old_level.level_code if old_level else None,
            candidate.level_code,
            metric,
        )
        return True, old_level, candidate

    @classmethod
    def get_next_level(cls, tenant_id: int, application_id: int, current_level: Optional[ApplicationUserLevel]):
        qs = ApplicationUserLevel.objects.filter(
            tenant_id=tenant_id,
            application_id=application_id,
            is_active=True,
        )
        if current_level is None:
            return qs.order_by("level_order").first()
        return qs.filter(level_order__gt=current_level.level_order).order_by("level_order").first()
