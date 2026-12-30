"""
Per-application timezone clock and DB-owned cache version helpers.

DB is the sole source of truth for `AppGrowthConfig.config_version` and
`AppUserPointsAccount.entitlement_version`. Redis mirrors are updated via
`cache.set()` (never `cache.incr()`).
"""
import logging
from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.cache import cache
from django.db.models import F
from django.utils import timezone

logger = logging.getLogger(__name__)

_CFG_VERSION_KEY = "growth:cfg_ver:t{tid}:a{aid}"
_ACCT_VERSION_KEY = "growth:acct_ver:t{tid}:a{aid}:m{mid}"
_VERSION_MIRROR_TTL = 60


class AppGrowthClock:
    """Timezone-aware clock and version invalidation utility per Application."""

    DEFAULT_TZ = "Asia/Shanghai"

    @classmethod
    def get_config(cls, application) -> Optional["object"]:
        from points.models import AppGrowthConfig

        if application is None:
            return None
        return AppGrowthConfig.objects.filter(application=application).first()

    @classmethod
    def get_app_tz(cls, application) -> ZoneInfo:
        cfg = cls.get_config(application)
        tz_name = (cfg.timezone if cfg and cfg.timezone else cls.DEFAULT_TZ) or cls.DEFAULT_TZ
        try:
            return ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, Exception):
            logger.warning("Invalid timezone %r for app %s; falling back to %s", tz_name, getattr(application, "id", None), cls.DEFAULT_TZ)
            return ZoneInfo(cls.DEFAULT_TZ)

    @classmethod
    def now_local(cls, application, now: Optional[datetime] = None) -> datetime:
        base = now or timezone.now()
        return base.astimezone(cls.get_app_tz(application))

    @classmethod
    def today(cls, application, now: Optional[datetime] = None) -> date:
        return cls.now_local(application, now).date()

    @classmethod
    def period_key(cls, period_type: str, application, now: Optional[datetime] = None) -> str:
        if period_type == "lifetime" or period_type == "none":
            return "lifetime"
        local_dt = cls.now_local(application, now)
        if period_type == "daily":
            return local_dt.date().isoformat()
        if period_type == "weekly":
            iso_year, iso_week, _ = local_dt.isocalendar()
            return f"{iso_year}-W{iso_week:02d}"
        if period_type == "monthly":
            return f"{local_dt.year:04d}-{local_dt.month:02d}"
        return local_dt.date().isoformat()

    @classmethod
    def period_reset_at(cls, period_type: str, application, now: Optional[datetime] = None) -> Optional[datetime]:
        if period_type in ("lifetime", "none"):
            return None
        tz = cls.get_app_tz(application)
        local_dt = (now or timezone.now()).astimezone(tz)
        if period_type == "daily":
            next_day = local_dt.date() + timedelta(days=1)
            return datetime(next_day.year, next_day.month, next_day.day, tzinfo=tz)
        if period_type == "weekly":
            days_until_monday = 7 - local_dt.weekday()
            next_mon = local_dt.date() + timedelta(days=days_until_monday)
            return datetime(next_mon.year, next_mon.month, next_mon.day, tzinfo=tz)
        if period_type == "monthly":
            if local_dt.month == 12:
                return datetime(local_dt.year + 1, 1, 1, tzinfo=tz)
            return datetime(local_dt.year, local_dt.month + 1, 1, tzinfo=tz)
        return None

    @classmethod
    def seconds_until_period_end(cls, period_type: str, application, now: Optional[datetime] = None) -> Optional[int]:
        reset_at = cls.period_reset_at(period_type, application, now)
        if reset_at is None:
            return None
        base = now or timezone.now()
        delta = int((reset_at - base).total_seconds())
        return max(0, delta)

    @classmethod
    def get_config_version(cls, tenant_id: int, app_id: int) -> int:
        from points.models import AppGrowthConfig

        key = _CFG_VERSION_KEY.format(tid=tenant_id, aid=app_id)
        try:
            cached = cache.get(key)
            if isinstance(cached, int) and cached > 0:
                return cached
        except Exception:
            pass
        ver = (
            AppGrowthConfig.objects.filter(tenant_id=tenant_id, application_id=app_id)
            .values_list("config_version", flat=True)
            .first()
        )
        ver_int = int(ver) if ver else 1
        try:
            cache.set(key, ver_int, _VERSION_MIRROR_TTL)
        except Exception:
            pass
        return ver_int

    @classmethod
    def bump_config_version(cls, tenant_id: int, app_id: int) -> int:
        from points.models import AppGrowthConfig

        cfg, created = AppGrowthConfig.objects.get_or_create(
            application_id=app_id,
            defaults={
                "tenant_id": tenant_id,
                "is_growth_enabled": False,
                "config_version": 1,
            },
        )
        if not created:
            AppGrowthConfig.objects.filter(pk=cfg.pk).update(
                config_version=F("config_version") + 1,
                updated_at=timezone.now(),
            )
            cfg.refresh_from_db(fields=["config_version"])
        ver_int = int(cfg.config_version)
        try:
            cache.set(_CFG_VERSION_KEY.format(tid=tenant_id, aid=app_id), ver_int, _VERSION_MIRROR_TTL)
        except Exception:
            pass
        return ver_int

    @classmethod
    def get_account_entitlement_version(cls, tenant_id: int, app_id: int, member_id: int) -> int:
        from points.models import AppUserPointsAccount

        key = _ACCT_VERSION_KEY.format(tid=tenant_id, aid=app_id, mid=member_id)
        try:
            cached = cache.get(key)
            if isinstance(cached, int) and cached > 0:
                return cached
        except Exception:
            pass
        ver = (
            AppUserPointsAccount.objects.filter(
                tenant_id=tenant_id, application_id=app_id, member_id=member_id
            )
            .values_list("entitlement_version", flat=True)
            .first()
        )
        ver_int = int(ver) if ver else 1
        try:
            cache.set(key, ver_int, _VERSION_MIRROR_TTL)
        except Exception:
            pass
        return ver_int

    @classmethod
    def bump_account_entitlement_version(cls, account) -> int:
        from points.models import AppUserPointsAccount

        AppUserPointsAccount.objects.filter(pk=account.pk).update(
            entitlement_version=F("entitlement_version") + 1,
            updated_at=timezone.now(),
        )
        account.refresh_from_db(fields=["entitlement_version"])
        ver_int = int(account.entitlement_version)
        try:
            key = _ACCT_VERSION_KEY.format(
                tid=account.tenant_id, aid=account.application_id, mid=account.member_id
            )
            cache.set(key, ver_int, _VERSION_MIRROR_TTL)
        except Exception:
            pass
        return ver_int
