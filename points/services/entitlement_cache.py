"""
Entitlement snapshot cache adapter.

Guarantees:
- Uses DB-owned double version anchor (`config_version` + `entitlement_version`).
- Automatically bypasses cache reads/writes when Django uses `LocMemCache` or `DummyCache`
  so multi-worker/process deployments never suffer split-brain snapshots.
- TTL is strictly clamped to min(60s, earliest expiring grant/VIP, period boundary).
"""
import logging
from datetime import datetime
from typing import Any, Dict, Optional

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)

MAX_SNAPSHOT_TTL = 60
_SNAPSHOT_KEY = "growth:ent:t{tid}:a{aid}:m{mid}:cv{cv}:av{av}"


def is_shared_cache_backend() -> bool:
    backend = (settings.CACHES.get("default", {}).get("BACKEND") or "").lower()
    if "locmemcache" in backend or "dummycache" in backend:
        return False
    return True


class EntitlementCache:
    """Safe Redis-backed entitlement snapshot cache with automatic LocMem bypass."""

    @classmethod
    def build_key(cls, tenant_id: int, app_id: int, member_id: int, cfg_ver: int, acct_ver: int) -> str:
        return _SNAPSHOT_KEY.format(tid=tenant_id, aid=app_id, mid=member_id, cv=cfg_ver, av=acct_ver)

    @classmethod
    def get(cls, tenant_id: int, app_id: int, member_id: int) -> Optional[Dict[str, Any]]:
        if not is_shared_cache_backend():
            return None
        try:
            cv = AppGrowthClock.get_config_version(tenant_id, app_id)
            av = AppGrowthClock.get_account_entitlement_version(tenant_id, app_id, member_id)
            key = cls.build_key(tenant_id, app_id, member_id, cv, av)
            return cache.get(key)
        except Exception as exc:
            logger.warning("[EntitlementCache] get failed: %s", exc)
            return None

    @classmethod
    def set(
        cls,
        tenant_id: int,
        app_id: int,
        member_id: int,
        cfg_ver: int,
        acct_ver: int,
        snapshot: Dict[str, Any],
        earliest_expiry: Optional[datetime] = None,
        period_reset_seconds: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> bool:
        if not is_shared_cache_backend():
            return False
        ttl = MAX_SNAPSHOT_TTL
        base = now or timezone.now()
        if earliest_expiry is not None:
            rem = int((earliest_expiry - base).total_seconds())
            if rem <= 0:
                return False
            ttl = min(ttl, rem)
        if period_reset_seconds is not None:
            if period_reset_seconds <= 0:
                return False
            ttl = min(ttl, period_reset_seconds)
        ttl = max(1, ttl)
        key = cls.build_key(tenant_id, app_id, member_id, cfg_ver, acct_ver)
        try:
            cache.set(key, snapshot, ttl)
            return True
        except Exception as exc:
            logger.warning("[EntitlementCache] set failed: %s", exc)
            return False
