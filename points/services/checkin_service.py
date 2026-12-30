"""
每日连续签到与成长激励服务（已升级：统一 Account 根锁防死锁 + 幂等键 + 成就联动）
支持应用级专属签到与租户全局签到
"""
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional

from django.db import IntegrityError, transaction
from django.utils import timezone

from common.exceptions import PointsException
from points.models import (
    AppGrowthConfig,
    CheckinConfig,
    TenantUserPoints,
    TenantUserProfile,
    UserCheckinRecord,
    UserCheckinStreak,
)
from points.services.achievement_engine import AchievementEngine
from points.services.app_points_ledger import AppPointsLedgerService, IdempotencyKeyBuilder
from points.services.db_retry import retry_on_deadlock
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)


def _scope_key(application) -> str:
    return f"app:{application.id}" if application else "tenant"


class CheckinService:
    """签到业务引擎服务"""

    @classmethod
    def get_or_create_config(cls, tenant, application=None) -> CheckinConfig:
        sk = _scope_key(application)
        try:
            config, _ = CheckinConfig.objects.get_or_create(
                tenant=tenant,
                scope_key=sk,
                defaults={
                    "application": application,
                    "name": f"{application.name if application else '全局'}每日签到",
                    "cycle_days": 7,
                    "cycle_mode": "repeat",
                    "reward_ladder": CheckinConfig.get_default_ladder(),
                    "allow_recheckin": False,
                    "recheckin_cost": 50,
                    "is_active": True,
                },
            )
            return config
        except IntegrityError:
            return CheckinConfig.objects.get(tenant=tenant, scope_key=sk)

    @classmethod
    def _ensure_streak(cls, tenant, application, member) -> UserCheckinStreak:
        sk = _scope_key(application)
        try:
            streak, _ = UserCheckinStreak.objects.get_or_create(
                tenant=tenant,
                scope_key=sk,
                member=member,
                defaults={
                    "application": application,
                    "current_streak": 0,
                    "max_streak": 0,
                    "total_days": 0,
                    "last_checkin_date": None,
                },
            )
            return streak
        except IntegrityError:
            return UserCheckinStreak.objects.get(tenant=tenant, scope_key=sk, member=member)

    @classmethod
    def get_checkin_status(
        cls,
        member,
        tenant,
        application=None,
        today: Optional[date] = None,
    ) -> Dict[str, Any]:
        today = today or (AppGrowthClock.today(application) if application else timezone.localdate())
        yesterday = today - timedelta(days=1)
        sk = _scope_key(application)

        config = cls.get_or_create_config(tenant, application)
        streak = UserCheckinStreak.objects.filter(tenant=tenant, scope_key=sk, member=member).first()

        current_streak = streak.current_streak if streak else 0
        max_streak = streak.max_streak if streak else 0
        total_days = streak.total_days if streak else 0
        last_checkin_date = streak.last_checkin_date if streak else None
        has_checked_in_today = last_checkin_date == today

        if has_checked_in_today:
            active_streak_day = current_streak
            next_day_streak = current_streak + 1
        elif last_checkin_date == yesterday:
            active_streak_day = current_streak + 1
            next_day_streak = current_streak + 2
        else:
            active_streak_day = 1
            next_day_streak = 2

        today_points = config.get_points_for_day(active_streak_day)
        tomorrow_points = config.get_points_for_day(next_day_streak)

        cycle = max(config.cycle_days, 1)
        cycle_position = (
            ((active_streak_day - 1) % cycle) + 1
            if config.cycle_mode == "repeat"
            else min(active_streak_day, cycle)
        )

        ladder = config.reward_ladder if config.reward_ladder else config.get_default_ladder()
        ladder_map = {item.get("day"): item.get("points", 0) for item in ladder if isinstance(item, dict)}

        calendar = []
        for d in range(1, cycle + 1):
            day_points = ladder_map.get(d, config.get_points_for_day(d))
            if has_checked_in_today:
                day_status = "checked" if d <= cycle_position else "upcoming"
            else:
                if d < cycle_position:
                    day_status = "checked"
                elif d == cycle_position:
                    day_status = "current"
                else:
                    day_status = "upcoming"
            calendar.append({
                "day": d,
                "points": day_points,
                "status": day_status,
                "is_today": d == cycle_position,
                "label": f"第{d}天",
            })

        missed_dates = []
        if config.allow_recheckin:
            checked_dates_set = set(
                UserCheckinRecord.objects.filter(
                    tenant=tenant,
                    scope_key=sk,
                    member=member,
                    checkin_date__gte=today - timedelta(days=14),
                    checkin_date__lt=today,
                ).values_list("checkin_date", flat=True)
            )
            for i in range(1, 15):
                past_date = today - timedelta(days=i)
                if past_date not in checked_dates_set:
                    missed_dates.append({"date": past_date.isoformat(), "cost": config.recheckin_cost})

        return {
            "has_checked_in_today": has_checked_in_today,
            "current_streak": current_streak,
            "max_streak": max_streak,
            "total_days": total_days,
            "last_checkin_date": last_checkin_date.isoformat() if last_checkin_date else None,
            "today_reward": today_points,
            "tomorrow_reward": tomorrow_points,
            "cycle_days": config.cycle_days,
            "cycle_mode": config.cycle_mode,
            "is_active": config.is_active,
            "allow_recheckin": config.allow_recheckin,
            "recheckin_cost": config.recheckin_cost,
            "missed_dates": missed_dates,
            "calendar": calendar,
        }

    @classmethod
    @retry_on_deadlock(max_retries=3)
    def execute_checkin(
        cls,
        member,
        tenant,
        application=None,
        today: Optional[date] = None,
    ) -> Dict[str, Any]:
        """执行每日签到打卡（严格根锁顺序：Account -> Streak）"""
        today = today or (AppGrowthClock.today(application) if application else timezone.localdate())
        yesterday = today - timedelta(days=1)
        sk = _scope_key(application)

        config = cls.get_or_create_config(tenant, application)
        if not config.is_active:
            raise PointsException(error_code="CHECKIN_DISABLED", detail="该应用暂未开启每日签到功能")

        # Pre-tx lazy creates (never select_for_update().get_or_create())
        if application:
            AppPointsLedgerService.ensure_account(tenant, application, member)
        cls._ensure_streak(tenant, application, member)

        with transaction.atomic():
            unlocked_achievements = []
            level_upgraded = False
            current_level_name = None
            new_balance = 0

            # Root Lock FIRST
            account = None
            if application:
                account = AppPointsLedgerService.lock_account(tenant, application, member)
                if not account.is_enabled:
                    raise PointsException(error_code="POINTS_DISABLED", detail="用户在该应用的积分账户已被停用")
            else:
                profile, _ = TenantUserProfile.objects.get_or_create(
                    tenant=tenant, member=member, defaults={"is_points_enabled": True}
                )
                profile = TenantUserProfile.objects.select_for_update().get(pk=profile.pk)
                if not profile.is_points_enabled:
                    raise PointsException(error_code="POINTS_DISABLED", detail="租户积分账户已被停用")

            streak = UserCheckinStreak.objects.select_for_update().get(
                tenant=tenant, scope_key=sk, member=member
            )

            if streak.last_checkin_date == today or UserCheckinRecord.objects.filter(
                tenant=tenant, scope_key=sk, member=member, checkin_date=today
            ).exists():
                raise PointsException(error_code="ALREADY_CHECKED_IN", detail="今日已完成签到，请明天再来")

            new_streak = (streak.current_streak + 1) if streak.last_checkin_date == yesterday else 1
            reward_points = config.get_points_for_day(new_streak)

            if application and account is not None:
                growth_cfg = AppGrowthConfig.objects.filter(application=application).first()
                idem = IdempotencyKeyBuilder.checkin(application.id, member.id, today)
                _, _, level_upgraded, _, _ = AppPointsLedgerService.record_delta_locked(
                    account=account,
                    points_delta=reward_points,
                    point_type="earn",
                    category="checkin",
                    idempotency_key=idem,
                    reason=f"应用【{application.name}】连续签到第{new_streak}天奖励",
                    source_type="api",
                    source_biz_id=f"checkin:{today.isoformat()}",
                    expires_days=growth_cfg.points_expire_days if growth_cfg else None,
                    config=growth_cfg,
                )
                unlocked_achievements = AchievementEngine.evaluate_locked(
                    account=account,
                    event_type="checkin",
                    target_id=today.isoformat(),
                    payload={"streak_days": new_streak},
                    streak_days=new_streak,
                    config=growth_cfg,
                )
                for u in unlocked_achievements:
                    if u.get("level_changed"):
                        level_upgraded = True
                current_level_name = account.current_level.level_name if account.current_level else None
                new_balance = account.available_points
            else:
                balance_before = profile.available_points
                profile.available_points += reward_points
                profile.total_points += reward_points
                profile.points_earned_total += reward_points
                profile.last_points_update = timezone.now()
                profile.save(
                    update_fields=["available_points", "total_points", "points_earned_total", "last_points_update"]
                )
                new_balance = profile.available_points
                current_level_name = profile.current_level.level_name if profile.current_level else None
                TenantUserPoints.objects.create(
                    tenant=tenant,
                    member=member,
                    tenant_user_profile=profile,
                    point_type="earn",
                    category="checkin",
                    source_type="api",
                    points=reward_points,
                    balance_before=balance_before,
                    balance_after=new_balance,
                    operation_reason=f"平台连续签到第{new_streak}天奖励",
                    balance_scope="tenant_total",
                    status="active",
                )

            streak.current_streak = new_streak
            streak.max_streak = max(streak.max_streak, new_streak)
            streak.total_days += 1
            streak.last_checkin_date = today
            streak.save(
                update_fields=["current_streak", "max_streak", "total_days", "last_checkin_date", "updated_at"]
            )

            UserCheckinRecord.objects.create(
                tenant=tenant,
                application=application,
                scope_key=sk,
                member=member,
                checkin_date=today,
                streak_day=new_streak,
                reward_points=reward_points,
                is_recheckin=False,
            )

            return {
                "success": True,
                "points_earned": reward_points,
                "current_streak": new_streak,
                "total_days": streak.total_days,
                "new_balance": new_balance,
                "level_upgraded": level_upgraded,
                "current_level": current_level_name,
                "checkin_date": today.isoformat(),
                "unlocked_achievements": unlocked_achievements,
            }

    @classmethod
    @retry_on_deadlock(max_retries=3)
    def execute_recheckin(
        cls,
        member,
        tenant,
        target_date: date,
        application=None,
    ) -> Dict[str, Any]:
        """执行补签打卡（Root Lock 顺序：Account -> Streak，消除 N+1 查询）"""
        if isinstance(target_date, str):
            target_date = datetime.strptime(target_date, "%Y-%m-%d").date()

        today = AppGrowthClock.today(application) if application else timezone.localdate()
        sk = _scope_key(application)

        if target_date >= today:
            raise PointsException(
                error_code="INVALID_RECHECKIN_DATE",
                detail="只能补签过去的日期，今日及未来日期不可补签",
            )
        if (today - target_date).days > 30:
            raise PointsException(
                error_code="RECHECKIN_EXPIRED",
                detail="超出补签有效期，仅支持补签近30天内的漏签记录",
            )

        config = cls.get_or_create_config(tenant, application)
        if not config.is_active:
            raise PointsException(error_code="CHECKIN_DISABLED", detail="该应用暂未开启每日签到功能")
        if not config.allow_recheckin:
            raise PointsException(error_code="RECHECKIN_DISABLED", detail="该应用未开启补签功能")

        if application:
            AppPointsLedgerService.ensure_account(tenant, application, member)
        cls._ensure_streak(tenant, application, member)

        with transaction.atomic():
            level_upgraded = False
            current_level_name = None
            new_balance = 0
            cost = max(config.recheckin_cost, 0)

            account = None
            profile = None
            if application:
                account = AppPointsLedgerService.lock_account(tenant, application, member)
                if not account.is_enabled:
                    raise PointsException(error_code="POINTS_DISABLED", detail="用户在该应用的积分账户已被停用")
            else:
                profile, _ = TenantUserProfile.objects.get_or_create(
                    tenant=tenant, member=member, defaults={"is_points_enabled": True}
                )
                profile = TenantUserProfile.objects.select_for_update().get(pk=profile.pk)
                if not profile.is_points_enabled:
                    raise PointsException(error_code="POINTS_DISABLED", detail="租户积分账户已被停用")

            streak = UserCheckinStreak.objects.select_for_update().get(
                tenant=tenant, scope_key=sk, member=member
            )

            # Single query fetch of recent dates (eliminates N+1 while loops)
            window_start = min(target_date, today) - timedelta(days=60)
            checked_dates = set(
                UserCheckinRecord.objects.filter(
                    tenant=tenant,
                    scope_key=sk,
                    member=member,
                    checkin_date__gte=window_start,
                ).values_list("checkin_date", flat=True)
            )
            if target_date in checked_dates:
                raise PointsException(
                    error_code="ALREADY_CHECKED_IN",
                    detail=f"{target_date.isoformat()} 已经完成过签到或补签，无需重复补签",
                )

            prior_streak = 0
            check_day = target_date - timedelta(days=1)
            while check_day in checked_dates:
                prior_streak += 1
                check_day -= timedelta(days=1)
            target_streak_day = prior_streak + 1
            reward_points = config.get_points_for_day(target_streak_day)

            if application and account is not None:
                growth_cfg = AppGrowthConfig.objects.filter(application=application).first()
                if cost > 0:
                    AppPointsLedgerService.record_delta_locked(
                        account=account,
                        points_delta=-cost,
                        point_type="spend",
                        category="recheckin",
                        subcategory="recheckin_cost",
                        idempotency_key=IdempotencyKeyBuilder.recheckin_cost(application.id, member.id, target_date),
                        reason=f"应用【{application.name}】补签扣除积分（补签日期：{target_date}）",
                        source_type="api",
                        source_biz_id=f"recheckin:{target_date.isoformat()}",
                        config=growth_cfg,
                    )
                _, _, level_upgraded, _, _ = AppPointsLedgerService.record_delta_locked(
                    account=account,
                    points_delta=reward_points,
                    point_type="earn",
                    category="recheckin",
                    subcategory="recheckin_reward",
                    idempotency_key=IdempotencyKeyBuilder.recheckin_reward(application.id, member.id, target_date),
                    reason=f"应用【{application.name}】补签【{target_date}】第{target_streak_day}天奖励",
                    source_type="api",
                    source_biz_id=f"recheckin:{target_date.isoformat()}",
                    expires_days=growth_cfg.points_expire_days if growth_cfg else None,
                    config=growth_cfg,
                )
                current_level_name = account.current_level.level_name if account.current_level else None
                new_balance = account.available_points
            else:
                if cost > 0:
                    if profile.available_points < cost:
                        raise PointsException(
                            error_code="INSUFFICIENT_POINTS",
                            detail=f"积分不足，补签需要消耗 {cost} 积分，当前可用积分仅为 {profile.available_points}",
                        )
                    bal_b = profile.available_points
                    profile.available_points -= cost
                    profile.points_spent_total += cost
                    profile.last_points_update = timezone.now()
                    profile.save(update_fields=["available_points", "points_spent_total", "last_points_update"])
                    TenantUserPoints.objects.create(
                        tenant=tenant,
                        member=member,
                        tenant_user_profile=profile,
                        point_type="spend",
                        category="checkin",
                        subcategory="recheckin_cost",
                        source_type="api",
                        points=-cost,
                        balance_before=bal_b,
                        balance_after=profile.available_points,
                        operation_reason=f"平台补签扣除积分（补签日期：{target_date}）",
                        balance_scope="tenant_total",
                        status="active",
                    )
                bal_r = profile.available_points
                profile.available_points += reward_points
                profile.total_points += reward_points
                profile.points_earned_total += reward_points
                profile.last_points_update = timezone.now()
                profile.save(
                    update_fields=["available_points", "total_points", "points_earned_total", "last_points_update"]
                )
                new_balance = profile.available_points
                current_level_name = profile.current_level.level_name if profile.current_level else None
                TenantUserPoints.objects.create(
                    tenant=tenant,
                    member=member,
                    tenant_user_profile=profile,
                    point_type="earn",
                    category="checkin",
                    subcategory="recheckin_reward",
                    source_type="api",
                    points=reward_points,
                    balance_before=bal_r,
                    balance_after=new_balance,
                    operation_reason=f"平台补签【{target_date}】第{target_streak_day}天奖励",
                    balance_scope="tenant_total",
                    status="active",
                )

            UserCheckinRecord.objects.create(
                tenant=tenant,
                application=application,
                scope_key=sk,
                member=member,
                checkin_date=target_date,
                streak_day=target_streak_day,
                reward_points=reward_points,
                is_recheckin=True,
                extra_data={"cost_points": cost},
            )
            checked_dates.add(target_date)

            anchor = today if today in checked_dates else today - timedelta(days=1)
            cur_streak = 0
            while anchor in checked_dates:
                cur_streak += 1
                anchor -= timedelta(days=1)

            streak.total_days += 1
            streak.current_streak = cur_streak
            streak.max_streak = max(streak.max_streak, cur_streak)
            latest_date = max(checked_dates)
            if not streak.last_checkin_date or latest_date > streak.last_checkin_date:
                streak.last_checkin_date = latest_date
            streak.save(
                update_fields=["current_streak", "max_streak", "total_days", "last_checkin_date", "updated_at"]
            )

            return {
                "success": True,
                "target_date": target_date.isoformat(),
                "cost_points": cost,
                "points_earned": reward_points,
                "net_points_change": reward_points - cost,
                "current_streak": cur_streak,
                "total_days": streak.total_days,
                "new_balance": new_balance,
                "level_upgraded": level_upgraded,
                "current_level": current_level_name,
            }
