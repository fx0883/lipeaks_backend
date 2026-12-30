"""Growth Blueprint Loader, Applicator, Cross-App Cloner & JSON Import/Export."""
import json
import logging
import os
from decimal import Decimal
from typing import Any, Dict, List, Optional

from django.db import transaction

from common.exceptions import PointsException
from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    AppGrowthConfig,
    ApplicationUserLevel,
    AppLevelEntitlement,
    AppPointsRule,
    CheckinConfig,
    UserTypeTag,
)
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)

BLUEPRINTS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "blueprints")


class BlueprintService:
    """Manages preset industry blueprints and cross-application growth config cloning."""

    @classmethod
    def list_blueprints(cls) -> List[Dict[str, Any]]:
        results = []
        if not os.path.isdir(BLUEPRINTS_DIR):
            return results
        for fname in sorted(os.listdir(BLUEPRINTS_DIR)):
            if not fname.endswith(".json"):
                continue
            path = os.path.join(BLUEPRINTS_DIR, fname)
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            results.append({
                "blueprint_code": data["blueprint_code"],
                "name": data["name"],
                "description": data.get("description", ""),
                "timezone": data.get("timezone", "Asia/Shanghai"),
                "counts": {
                    "features": len(data.get("features", [])),
                    "levels": len(data.get("levels", [])),
                    "entitlements": len(data.get("level_entitlements", [])),
                    "achievements": len(data.get("achievements", [])),
                    "points_rules": len(data.get("points_rules", [])),
                    "vip_tags": len(data.get("vip_tags", [])),
                },
            })
        return results

    @classmethod
    def _load_blueprint(cls, blueprint_code: str) -> Dict[str, Any]:
        safe_code = os.path.basename(blueprint_code)
        path = os.path.join(BLUEPRINTS_DIR, f"{safe_code}.json")
        if not os.path.isfile(path):
            raise PointsException(error_code="BLUEPRINT_NOT_FOUND", detail=f"未找到蓝图模板: {blueprint_code}")
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)

    @classmethod
    @transaction.atomic
    def apply_payload(
        cls,
        tenant,
        application,
        payload: Dict[str, Any],
        *,
        blueprint_code: str = "",
        enable_growth: bool = True,
    ) -> Dict[str, Any]:
        """Idempotently merge a growth blueprint/export payload into `(tenant, application)`."""
        cfg, _ = AppGrowthConfig.objects.update_or_create(
            application=application,
            defaults={
                "tenant": tenant,
                "is_growth_enabled": enable_growth,
                "blueprint_code": blueprint_code or payload.get("blueprint_code", ""),
                "timezone": payload.get("timezone", "Asia/Shanghai"),
                "level_calc_mode": payload.get("level_calc_mode", "total_points"),
            },
        )

        # 1. Features
        feat_map: Dict[str, AppFeatureDefinition] = {}
        for f in payload.get("features", []):
            obj, _ = AppFeatureDefinition.objects.update_or_create(
                tenant=tenant,
                application=application,
                feature_code=f["feature_code"],
                defaults={
                    "feature_name": f.get("feature_name", f["feature_code"]),
                    "category": f.get("category", "capability"),
                    "feature_type": f.get("feature_type", "boolean"),
                    "description": f.get("description", ""),
                    "default_enabled": bool(f.get("default_enabled", False)),
                    "default_quota_limit": f.get("default_quota_limit"),
                    "default_quota_period": f.get("default_quota_period", "none"),
                    "default_params_json": f.get("default_params_json") or {},
                    "prerequisites_json": f.get("prerequisites_json") or {},
                    "upgrade_hint_template": f.get("upgrade_hint_template", ""),
                    "sort_order": int(f.get("sort_order", 0)),
                    "is_active": True,
                },
            )
            feat_map[obj.feature_code] = obj

        # 2. Levels
        lvl_map: Dict[str, ApplicationUserLevel] = {}
        for l in payload.get("levels", []):
            obj, _ = ApplicationUserLevel.objects.update_or_create(
                application=application,
                level_code=l["level_code"],
                defaults={
                    "tenant": tenant,
                    "level_name": l.get("level_name", l["level_code"]),
                    "level_order": int(l["level_order"]),
                    "min_points": int(l.get("min_points", 0)),
                    "max_points": l.get("max_points"),
                    "level_color": l.get("level_color", "#999999"),
                    "level_description": l.get("level_description", ""),
                    "points_multiplier": Decimal(str(l.get("points_multiplier", "1.00"))),
                    "is_default": bool(l.get("is_default", False)),
                    "is_active": True,
                },
            )
            lvl_map[obj.level_code] = obj

        # 3. Level Entitlements Matrix
        ent_count = 0
        for e in payload.get("level_entitlements", []):
            lvl = lvl_map.get(e.get("level_code")) or ApplicationUserLevel.objects.filter(
                application=application, level_code=e.get("level_code")
            ).first()
            feat = feat_map.get(e.get("feature_code")) or AppFeatureDefinition.objects.filter(
                application=application, feature_code=e.get("feature_code")
            ).first()
            if not lvl or not feat:
                continue
            AppLevelEntitlement.objects.update_or_create(
                level=lvl,
                feature=feat,
                defaults={
                    "tenant": tenant,
                    "application": application,
                    "is_enabled": bool(e.get("is_enabled", True)),
                    "quota_limit": e.get("quota_limit"),
                    "quota_period": e.get("quota_period"),
                    "params_json": e.get("params_json") or {},
                    "display_summary": e.get("display_summary", ""),
                },
            )
            ent_count += 1

        # 4. Points Rules
        rule_count = 0
        for r in payload.get("points_rules", []):
            AppPointsRule.objects.update_or_create(
                tenant=tenant,
                application=application,
                rule_code=r["rule_code"],
                defaults={
                    "name": r.get("name", r["rule_code"]),
                    "event_type": r["event_type"],
                    "event_filter_json": r.get("event_filter_json") or {},
                    "points_delta": int(r.get("points_delta", 0)),
                    "apply_multiplier": bool(r.get("apply_multiplier", True)),
                    "max_times_per_day": r.get("max_times_per_day"),
                    "max_times_total": r.get("max_times_total"),
                    "daily_points_cap": r.get("daily_points_cap"),
                    "dedup_by_target": bool(r.get("dedup_by_target", False)),
                    "min_level_order": r.get("min_level_order"),
                    "priority": int(r.get("priority", 100)),
                    "is_active": True,
                },
            )
            rule_count += 1

        # 5. Achievements
        ach_count = 0
        for a in payload.get("achievements", []):
            AppAchievementDefinition.objects.update_or_create(
                tenant=tenant,
                application=application,
                code=a["code"],
                defaults={
                    "name": a.get("name", a["code"]),
                    "description": a.get("description", ""),
                    "badge_color": a.get("badge_color", "#F59E0B"),
                    "category": a.get("category", "onboarding"),
                    "rule_type": a.get("rule_type", "event_count"),
                    "trigger_event_type": a.get("trigger_event_type", ""),
                    "trigger_filter_json": a.get("trigger_filter_json") or {},
                    "target_value": int(a.get("target_value", 1)),
                    "is_repeatable": bool(a.get("is_repeatable", False)),
                    "max_completions": int(a.get("max_completions", 1)),
                    "reward_points": int(a.get("reward_points", 0)),
                    "entitlement_grants_json": a.get("entitlement_grants_json") or [],
                    "is_hidden": bool(a.get("is_hidden", False)),
                    "is_active": True,
                },
            )
            ach_count += 1

        # 6. App-scoped VIP Tags
        vip_count = 0
        scope_key = f"t{tenant.id}:a{application.id}"
        for v in payload.get("vip_tags", []):
            UserTypeTag.objects.update_or_create(
                scope_key=scope_key,
                tag_code=v["tag_code"],
                defaults={
                    "tenant": tenant,
                    "application": application,
                    "tag_name": v.get("tag_name", v["tag_code"]),
                    "tag_type": v.get("tag_type", "vip"),
                    "tag_color": v.get("tag_color", "#D97706"),
                    "tag_description": v.get("tag_description", ""),
                    "tag_level": int(v.get("tag_level", 10)),
                    "default_duration_days": v.get("default_duration_days", 30),
                    "requires_payment": bool(v.get("requires_payment", True)),
                    "points_multiplier": Decimal(str(v.get("points_multiplier", "1.50"))),
                    "feature_grants_json": v.get("feature_grants_json") or [],
                    "is_active": True,
                    "is_assignable": True,
                },
            )
            vip_count += 1

        # 7. Check-in config
        chk = payload.get("checkin_config")
        if chk:
            CheckinConfig.objects.update_or_create(
                tenant=tenant,
                scope_key=f"app:{application.id}",
                defaults={
                    "application": application,
                    "name": chk.get("name", f"{application.name}每日签到"),
                    "cycle_days": int(chk.get("cycle_days", 7)),
                    "cycle_mode": chk.get("cycle_mode", "repeat"),
                    "reward_ladder": chk.get("reward_ladder") or CheckinConfig.get_default_ladder(),
                    "allow_recheckin": bool(chk.get("allow_recheckin", False)),
                    "recheckin_cost": int(chk.get("recheckin_cost", 30)),
                    "is_active": True,
                },
            )

        ver = AppGrowthClock.bump_config_version(tenant.id, application.id)
        return {
            "config_version": ver,
            "is_growth_enabled": cfg.is_growth_enabled,
            "applied": {
                "features": len(feat_map),
                "levels": len(lvl_map),
                "level_entitlements": ent_count,
                "points_rules": rule_count,
                "achievements": ach_count,
                "vip_tags": vip_count,
            },
        }

    @classmethod
    def apply_blueprint(cls, tenant, application, blueprint_code: str, enable_growth: bool = True) -> Dict[str, Any]:
        payload = cls._load_blueprint(blueprint_code)
        return cls.apply_payload(
            tenant, application, payload, blueprint_code=blueprint_code, enable_growth=enable_growth
        )

    @classmethod
    def export_config(cls, tenant, application) -> Dict[str, Any]:
        cfg = AppGrowthConfig.objects.filter(tenant=tenant, application=application).first()
        features = [
            {
                "feature_code": f.feature_code,
                "feature_name": f.feature_name,
                "category": f.category,
                "feature_type": f.feature_type,
                "description": f.description,
                "default_enabled": f.default_enabled,
                "default_quota_limit": f.default_quota_limit,
                "default_quota_period": f.default_quota_period,
                "default_params_json": f.default_params_json,
                "prerequisites_json": f.prerequisites_json,
                "upgrade_hint_template": f.upgrade_hint_template,
                "sort_order": f.sort_order,
            }
            for f in AppFeatureDefinition.objects.filter(tenant=tenant, application=application)
        ]
        levels = [
            {
                "level_code": l.level_code,
                "level_name": l.level_name,
                "level_order": l.level_order,
                "min_points": l.min_points,
                "max_points": l.max_points,
                "level_color": l.level_color,
                "level_description": l.level_description,
                "points_multiplier": str(l.points_multiplier),
                "is_default": l.is_default,
            }
            for l in ApplicationUserLevel.objects.filter(tenant=tenant, application=application).order_by("level_order")
        ]
        level_entitlements = [
            {
                "level_code": e.level.level_code,
                "feature_code": e.feature.feature_code,
                "is_enabled": e.is_enabled,
                "quota_limit": e.quota_limit,
                "quota_period": e.quota_period,
                "params_json": e.params_json,
                "display_summary": e.display_summary,
            }
            for e in AppLevelEntitlement.objects.filter(tenant=tenant, application=application).select_related(
                "level", "feature"
            )
        ]
        points_rules = [
            {
                "rule_code": r.rule_code,
                "name": r.name,
                "event_type": r.event_type,
                "event_filter_json": r.event_filter_json,
                "points_delta": r.points_delta,
                "apply_multiplier": r.apply_multiplier,
                "max_times_per_day": r.max_times_per_day,
                "max_times_total": r.max_times_total,
                "daily_points_cap": r.daily_points_cap,
                "dedup_by_target": r.dedup_by_target,
                "min_level_order": r.min_level_order,
                "priority": r.priority,
            }
            for r in AppPointsRule.objects.filter(tenant=tenant, application=application)
        ]
        achievements = [
            {
                "code": a.code,
                "name": a.name,
                "description": a.description,
                "badge_color": a.badge_color,
                "category": a.category,
                "rule_type": a.rule_type,
                "trigger_event_type": a.trigger_event_type,
                "trigger_filter_json": a.trigger_filter_json,
                "target_value": a.target_value,
                "is_repeatable": a.is_repeatable,
                "max_completions": a.max_completions,
                "reward_points": a.reward_points,
                "entitlement_grants_json": a.entitlement_grants_json,
                "is_hidden": a.is_hidden,
            }
            for a in AppAchievementDefinition.objects.filter(tenant=tenant, application=application)
        ]
        vip_tags = [
            {
                "tag_code": t.tag_code,
                "tag_name": t.tag_name,
                "tag_type": t.tag_type,
                "tag_color": t.tag_color,
                "tag_description": t.tag_description,
                "tag_level": t.tag_level,
                "default_duration_days": t.default_duration_days,
                "requires_payment": t.requires_payment,
                "points_multiplier": str(t.points_multiplier),
                "feature_grants_json": t.feature_grants_json,
            }
            for t in UserTypeTag.objects.filter(tenant=tenant, application=application)
        ]
        chk = CheckinConfig.objects.filter(tenant=tenant, application=application).first()
        checkin_config = (
            {
                "name": chk.name,
                "cycle_days": chk.cycle_days,
                "cycle_mode": chk.cycle_mode,
                "reward_ladder": chk.reward_ladder,
                "allow_recheckin": chk.allow_recheckin,
                "recheckin_cost": chk.recheckin_cost,
            }
            if chk
            else None
        )
        return {
            "blueprint_code": cfg.blueprint_code if cfg else "",
            "timezone": cfg.timezone if cfg else "Asia/Shanghai",
            "level_calc_mode": cfg.level_calc_mode if cfg else "total_points",
            "features": features,
            "levels": levels,
            "level_entitlements": level_entitlements,
            "points_rules": points_rules,
            "achievements": achievements,
            "vip_tags": vip_tags,
            "checkin_config": checkin_config,
        }

    @classmethod
    def clone_from_application(cls, tenant, source_app, target_app, enable_growth: bool = True) -> Dict[str, Any]:
        payload = cls.export_config(tenant, source_app)
        return cls.apply_payload(tenant, target_app, payload, enable_growth=enable_growth)
