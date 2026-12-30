"""
Unified Growth Behavior Event Bus.

Flow (under single `AppUserPointsAccount` Root Lock):
1. Pre-tx `ensure_account`.
2. Deduplicate `PointsBehaviorEvent` by `(tenant, application, member, idempotency_key)`.
3. Match active `AppPointsRule` entries, enforce daily/total/points-cap/target-dedup limits
   via `MemberAppQuotaUsage(bucket_key='rule:{rule_id}')`.
4. Award points via `AppPointsLedgerService` (auto-recalculates level).
5. Evaluate `AchievementEngine` (awards points & entitlement grants).
6. Cascade `level_reached` up to `MAX_CASCADE_DEPTH = 3`.
"""
import logging
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional

from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from points.models import (
    AppGrowthConfig,
    AppPointsRule,
    MemberAppQuotaUsage,
    PointsBehaviorEvent,
)
from points.services.achievement_engine import AchievementEngine, matches_filter
from points.services.app_points_ledger import AppPointsLedgerService, IdempotencyKeyBuilder
from points.services.db_retry import retry_on_deadlock
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)

MAX_CASCADE_DEPTH = 3


class GrowthEventService:
    """Drives points rules & achievement progression from member behavior events."""

    @classmethod
    @retry_on_deadlock(max_retries=3)
    def emit(
        cls,
        *,
        tenant,
        application,
        member,
        event_type: str,
        target_type: str = "",
        target_id: str = "",
        idempotency_key: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        cascade_depth: int = 0,
    ) -> Dict[str, Any]:
        if cascade_depth > MAX_CASCADE_DEPTH:
            logger.warning("GrowthEventService cascade depth exceeded for event=%s", event_type)
            return {"duplicate": False, "points_awarded": 0, "matched_rules": [], "unlocked_achievements": []}

        payload = payload or {}
        idem_key = (idempotency_key or uuid.uuid4().hex)[:128]
        target_type_s = str(target_type or "")[:32]
        target_id_s = str(target_id or "")[:64]

        AppPointsLedgerService.ensure_account(tenant, application, member)

        with transaction.atomic():
            account = AppPointsLedgerService.lock_account(tenant, application, member)
            config = AppGrowthConfig.objects.filter(application=application).first()

            existing_evt = PointsBehaviorEvent.objects.filter(
                tenant=tenant, application=application, member=member, idempotency_key=idem_key
            ).first()
            if existing_evt is not None:
                return {
                    "event_id": existing_evt.id,
                    "duplicate": True,
                    "points_awarded": existing_evt.points_awarded,
                    "matched_rules": existing_evt.matched_rule_ids or [],
                    "unlocked_achievements": [],
                }

            now = timezone.now()
            event_log = PointsBehaviorEvent.objects.create(
                tenant=tenant,
                application=application,
                member=member,
                event_type=event_type[:64],
                target_type=target_type_s,
                target_id=target_id_s,
                idempotency_key=idem_key,
                payload_json=payload,
                occurred_at=now,
            )

            rules = (
                AppPointsRule.objects.filter(
                    tenant=tenant, application=application, event_type=event_type, is_active=True
                )
                .filter(Q(valid_from__isnull=True) | Q(valid_from__lte=now))
                .filter(Q(valid_until__isnull=True) | Q(valid_until__gte=now))
                .order_by("priority", "id")
            )

            total_awarded = 0
            matched_rule_ids: List[int] = []
            any_level_changed = False
            daily_pkey = AppGrowthClock.period_key("daily", application, now)
            multiplier = AppPointsLedgerService.effective_multiplier(account, tenant, application, member)

            for rule in rules:
                if not matches_filter(payload, rule.event_filter_json or {}):
                    continue
                cur_lvl_order = account.current_level.level_order if account.current_level else 0
                if rule.min_level_order and cur_lvl_order < rule.min_level_order:
                    continue
                if rule.dedup_by_target and target_id_s:
                    prior_same_target = (
                        PointsBehaviorEvent.objects.filter(
                            tenant=tenant,
                            application=application,
                            member=member,
                            event_type=event_type,
                            target_type=target_type_s,
                            target_id=target_id_s,
                        )
                        .exclude(pk=event_log.pk)
                        .exists()
                    )
                    if prior_same_target:
                        continue

                bkey = f"rule:{rule.id}"
                # Check daily rule cap
                try:
                    daily_usage, _ = MemberAppQuotaUsage.objects.select_for_update().get_or_create(
                        tenant=tenant,
                        application=application,
                        member=member,
                        bucket_key=bkey,
                        period_key=daily_pkey,
                        defaults={"period_type": "daily", "used_count": 0, "used_points": 0},
                    )
                except IntegrityError:
                    daily_usage = MemberAppQuotaUsage.objects.select_for_update().get(
                        tenant=tenant,
                        application=application,
                        member=member,
                        bucket_key=bkey,
                        period_key=daily_pkey,
                    )
                if rule.max_times_per_day is not None and daily_usage.used_count >= rule.max_times_per_day:
                    continue

                # Check lifetime rule cap
                life_usage = None
                if rule.max_times_total is not None:
                    try:
                        life_usage, _ = MemberAppQuotaUsage.objects.select_for_update().get_or_create(
                            tenant=tenant,
                            application=application,
                            member=member,
                            bucket_key=bkey,
                            period_key="lifetime",
                            defaults={"period_type": "lifetime", "used_count": 0, "used_points": 0},
                        )
                    except IntegrityError:
                        life_usage = MemberAppQuotaUsage.objects.select_for_update().get(
                            tenant=tenant,
                            application=application,
                            member=member,
                            bucket_key=bkey,
                            period_key="lifetime",
                        )
                    if life_usage.used_count >= rule.max_times_total:
                        continue

                raw_delta = int(rule.points_delta)
                if raw_delta > 0 and rule.apply_multiplier:
                    delta = int(Decimal(raw_delta) * multiplier)
                else:
                    delta = raw_delta

                if delta > 0 and rule.daily_points_cap is not None:
                    remaining_cap = max(0, rule.daily_points_cap - daily_usage.used_points)
                    if remaining_cap <= 0:
                        continue
                    delta = min(delta, remaining_cap)

                if delta == 0:
                    continue

                rec_idem = IdempotencyKeyBuilder.behavior(application.id, member.id, rule.id, idem_key)
                rec, created, lvl_chg, _, _ = AppPointsLedgerService.record_delta_locked(
                    account=account,
                    points_delta=delta,
                    point_type="earn" if delta > 0 else "spend",
                    category="behavior",
                    subcategory=rule.rule_code[:50],
                    idempotency_key=rec_idem,
                    reason=f"行为规则「{rule.name}」",
                    source_type="system",
                    source_biz_id=f"evt:{event_log.id}:r{rule.id}",
                    rule=rule,
                    event_log=event_log,
                    original_points=abs(raw_delta),
                    multiplier=multiplier if rule.apply_multiplier else Decimal("1.00"),
                    expires_days=config.points_expire_days if config else None,
                    config=config,
                )
                if created and rec:
                    total_awarded += delta
                    matched_rule_ids.append(rule.id)
                    any_level_changed = any_level_changed or lvl_chg
                    MemberAppQuotaUsage.objects.filter(pk=daily_usage.pk).update(
                        used_count=F("used_count") + 1,
                        used_points=F("used_points") + max(0, delta),
                        last_used_at=now,
                    )
                    if life_usage is not None:
                        MemberAppQuotaUsage.objects.filter(pk=life_usage.pk).update(
                            used_count=F("used_count") + 1,
                            used_points=F("used_points") + max(0, delta),
                            last_used_at=now,
                        )

            unlocked = AchievementEngine.evaluate_locked(
                account=account,
                event_type=event_type,
                target_id=target_id_s,
                payload=payload,
                config=config,
            )
            for u in unlocked:
                total_awarded += int(u.get("points_awarded") or 0)
                if u.get("level_changed"):
                    any_level_changed = True

            # Cascade level-reached achievements if level changed during this event
            if any_level_changed and cascade_depth < MAX_CASCADE_DEPTH:
                lvl_unlocked = AchievementEngine.evaluate_locked(
                    account=account,
                    event_type="level_reached",
                    payload={"level_order": account.current_level.level_order if account.current_level else 0},
                    config=config,
                )
                unlocked.extend(lvl_unlocked)
                for u in lvl_unlocked:
                    total_awarded += int(u.get("points_awarded") or 0)

            event_log.points_awarded = total_awarded
            event_log.matched_rule_ids = matched_rule_ids
            event_log.unlocked_achievement_ids = [u["id"] for u in unlocked]
            event_log.save(update_fields=["points_awarded", "matched_rule_ids", "unlocked_achievement_ids"])

            return {
                "event_id": event_log.id,
                "duplicate": False,
                "points_awarded": total_awarded,
                "available_points": account.available_points,
                "total_points": account.total_points,
                "current_level": account.current_level.level_name if account.current_level else None,
                "level_upgraded": any_level_changed,
                "matched_rules": matched_rule_ids,
                "unlocked_achievements": unlocked,
            }
