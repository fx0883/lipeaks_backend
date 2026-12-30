"""Achievement evaluation and reward granting engine (runs under Account Root Lock)."""
import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.db import IntegrityError, transaction
from django.utils import timezone

from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    AppGrowthConfig,
    AppUserPointsAccount,
    MemberAppAchievement,
    MemberAppEntitlementGrant,
)
from points.services.app_points_ledger import AppPointsLedgerService, IdempotencyKeyBuilder
from points.services.db_retry import retry_on_deadlock
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)


def matches_filter(payload: Dict[str, Any], filter_spec: Dict[str, Any]) -> bool:
    """Finite safe equality/list-membership matcher (never eval!)."""
    if not filter_spec:
        return True
    if not isinstance(payload, dict):
        return False
    for key, expected in filter_spec.items():
        actual = payload.get(key)
        if isinstance(expected, list):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


class AchievementEngine:
    """Evaluates finite safe achievement rules & awards points + entitlement grants."""

    @classmethod
    def _grant_achievement_rewards(
        cls,
        *,
        account: AppUserPointsAccount,
        ach: AppAchievementDefinition,
        completion_count: int,
        operator_id: Optional[int] = None,
        config: Optional[AppGrowthConfig] = None,
    ) -> Dict[str, Any]:
        reward_pts = int(ach.reward_points or 0)
        points_awarded = 0
        level_changed = False
        granted_features: List[str] = []

        if reward_pts > 0:
            idem = IdempotencyKeyBuilder.achievement_reward(
                account.application_id, account.member_id, ach.id, completion_count
            )
            rec, created, lvl_chg, _, _ = AppPointsLedgerService.record_delta_locked(
                account=account,
                points_delta=reward_pts,
                point_type="earn",
                category="achievement",
                subcategory=ach.code[:50],
                idempotency_key=idem,
                reason=f"解锁成就「{ach.name}」奖励",
                source_type="system" if operator_id is None else "manual",
                source_biz_id=f"ach:{ach.id}:c{completion_count}",
                operator_id=operator_id,
                achievement=ach,
                config=config,
            )
            if created and rec:
                points_awarded = reward_pts
                level_changed = lvl_chg

        now = timezone.now()
        for entry in ach.entitlement_grants_json or []:
            if not isinstance(entry, dict):
                continue
            fcode = entry.get("feature_code")
            if not fcode:
                continue
            feat = AppFeatureDefinition.objects.filter(
                tenant_id=account.tenant_id,
                application_id=account.application_id,
                feature_code=fcode,
                is_active=True,
            ).first()
            if not feat:
                continue
            duration_days = entry.get("duration_days")
            expires_at = now + timedelta(days=int(duration_days)) if duration_days else None
            source_key = f"ach:{ach.id}:c{completion_count}"
            MemberAppEntitlementGrant.objects.update_or_create(
                tenant_id=account.tenant_id,
                application_id=account.application_id,
                member_id=account.member_id,
                feature=feat,
                source_type="achievement",
                source_key=source_key,
                defaults={
                    "app_account": account,
                    "grant_mode": entry.get("grant_mode", "enable"),
                    "quota_value": entry.get("quota_value"),
                    "quota_period": entry.get("quota_period"),
                    "params_json": entry.get("params_json") or {},
                    "effective_from": now,
                    "expires_at": expires_at,
                    "status": "active",
                    "granted_by_id": operator_id,
                    "reason": f"成就「{ach.name}」解锁奖励",
                },
            )
            granted_features.append(fcode)

        if granted_features:
            AppGrowthClock.bump_account_entitlement_version(account)

        return {
            "points_awarded": points_awarded,
            "level_changed": level_changed,
            "granted_features": granted_features,
        }

    @classmethod
    def evaluate_locked(
        cls,
        *,
        account: AppUserPointsAccount,
        event_type: str = "",
        target_id: str = "",
        payload: Optional[Dict[str, Any]] = None,
        streak_days: Optional[int] = None,
        config: Optional[AppGrowthConfig] = None,
    ) -> List[Dict[str, Any]]:
        """
        Evaluate matching achievements under ALREADY-HELD `account` lock.
        Returns list of newly unlocked achievement dicts.
        """
        payload = payload or {}
        now = timezone.now()
        unlocked: List[Dict[str, Any]] = []

        achs = list(
            AppAchievementDefinition.objects.filter(
                tenant_id=account.tenant_id,
                application_id=account.application_id,
                is_active=True,
            ).exclude(rule_type="manual")
        )

        for ach in achs:
            rtype = ach.rule_type
            # Fast-skip irrelevant rules
            if rtype in ("event_count", "event_distinct_target"):
                if not event_type or ach.trigger_event_type != event_type:
                    continue
                if not matches_filter(payload, ach.trigger_filter_json or {}):
                    continue
            elif rtype == "streak_days" and streak_days is None and event_type != "checkin":
                continue

            rec, _ = MemberAppAchievement.objects.get_or_create(
                tenant_id=account.tenant_id,
                application_id=account.application_id,
                member_id=account.member_id,
                achievement=ach,
                defaults={"app_account": account, "status": "in_progress", "current_value": 0, "completion_count": 0},
            )
            max_comp = max(1, int(ach.max_completions or 1)) if ach.is_repeatable else 1
            if rec.completion_count >= max_comp:
                continue

            state = dict(rec.progress_state_json or {})
            should_unlock = False
            new_val = rec.current_value

            if rtype == "event_count":
                new_val = rec.current_value + 1
                if new_val >= ach.target_value:
                    should_unlock = True
            elif rtype == "event_distinct_target":
                seen = list(state.get("seen_targets") or [])
                tid = str(target_id or "")
                if tid and tid not in seen:
                    seen.append(tid)
                    # Cap stored list for safety (prevents runaway JSON blobs)
                    if len(seen) > 1000:
                        seen = seen[-1000:]
                    state["seen_targets"] = seen
                    new_val = len(seen)
                if new_val >= ach.target_value:
                    should_unlock = True
            elif rtype == "streak_days":
                val = int(streak_days or 0)
                new_val = max(rec.current_value, val)
                if val >= ach.target_value:
                    should_unlock = True
            elif rtype == "total_points":
                val = int(account.total_points or 0)
                new_val = max(rec.current_value, val)
                if val >= ach.target_value:
                    should_unlock = True
            elif rtype == "level_reached":
                val = int(account.current_level.level_order) if account.current_level else 0
                new_val = max(rec.current_value, val)
                if val >= ach.target_value:
                    should_unlock = True

            rec.current_value = new_val
            rec.progress_state_json = state

            if should_unlock:
                rec.completion_count += 1
                rec.status = "unlocked"
                if rec.first_unlocked_at is None:
                    rec.first_unlocked_at = now
                rec.last_unlocked_at = now
                rec.reward_claimed = True
                rec.reward_claimed_at = now
                # Reset progress only if repeatable & more completions allowed
                if ach.is_repeatable and rec.completion_count < max_comp and rtype == "event_count":
                    rec.current_value = 0
                rec.save()

                rewards = cls._grant_achievement_rewards(
                    account=account,
                    ach=ach,
                    completion_count=rec.completion_count,
                    config=config,
                )
                unlocked.append({
                    "id": ach.id,
                    "code": ach.code,
                    "name": ach.name,
                    "completion_count": rec.completion_count,
                    **rewards,
                })
            else:
                rec.save(update_fields=["current_value", "progress_state_json", "updated_at"])

        return unlocked

    @classmethod
    @retry_on_deadlock(max_retries=3)
    def manual_award(
        cls,
        tenant,
        application,
        member,
        achievement: AppAchievementDefinition,
        *,
        operator_id: Optional[int] = None,
        reason: str = "管理员手动颁发",
    ) -> Dict[str, Any]:
        """Manually award any achievement (respecting `max_completions`) under Root Lock."""
        AppPointsLedgerService.ensure_account(tenant, application, member)
        with transaction.atomic():
            account = AppPointsLedgerService.lock_account(tenant, application, member)
            config = AppGrowthConfig.objects.filter(application=application).first()
            try:
                rec, _ = MemberAppAchievement.objects.get_or_create(
                    tenant=tenant,
                    application=application,
                    member=member,
                    achievement=achievement,
                    defaults={"app_account": account, "status": "in_progress", "current_value": 0, "completion_count": 0},
                )
            except IntegrityError:
                rec = MemberAppAchievement.objects.get(
                    tenant=tenant, application=application, member=member, achievement=achievement
                )
            now = timezone.now()
            rec.completion_count += 1
            rec.current_value = max(rec.current_value, achievement.target_value)
            rec.status = "unlocked"
            if rec.first_unlocked_at is None:
                rec.first_unlocked_at = now
            rec.last_unlocked_at = now
            rec.reward_claimed = True
            rec.reward_claimed_at = now
            state = dict(rec.progress_state_json or {})
            state["manual_awards"] = list(state.get("manual_awards") or []) + [
                {"operator_id": operator_id, "reason": reason, "at": now.isoformat()}
            ]
            rec.progress_state_json = state
            rec.save()

            rewards = cls._grant_achievement_rewards(
                account=account,
                ach=achievement,
                completion_count=rec.completion_count,
                operator_id=operator_id,
                config=config,
            )
            return {
                "record_id": rec.id,
                "achievement_code": achievement.code,
                "achievement_name": achievement.name,
                "completion_count": rec.completion_count,
                **rewards,
            }
