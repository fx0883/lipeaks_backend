"""Builds actionable upgrade hints when a feature is locked or quota is exhausted."""
from typing import Any, Dict, List, Optional

from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    ApplicationUserLevel,
    AppLevelEntitlement,
    UserTypeTag,
)


class UpgradeHintBuilder:
    """Recommends the lowest level, achievement, or app VIP tag that unlocks/expands a feature."""

    @classmethod
    def build(
        cls,
        *,
        tenant_id: int,
        application_id: int,
        feature: AppFeatureDefinition,
        current_points: int = 0,
        current_level_order: int = 0,
        reason: str = "locked",
    ) -> Dict[str, Any]:
        # 1. Next level that enables or raises quota
        level_ents = (
            AppLevelEntitlement.objects.filter(
                tenant_id=tenant_id,
                application_id=application_id,
                feature=feature,
                is_enabled=True,
                level__is_active=True,
            )
            .select_related("level")
            .order_by("level__level_order")
        )
        next_level: Optional[ApplicationUserLevel] = None
        for le in level_ents:
            if le.level.level_order > current_level_order:
                next_level = le.level
                break

        # 2. Active achievements granting this feature
        ach_list: List[Dict[str, Any]] = []
        for ach in AppAchievementDefinition.objects.filter(
            tenant_id=tenant_id, application_id=application_id, is_active=True, is_hidden=False
        ):
            grants = ach.entitlement_grants_json or []
            if any(isinstance(g, dict) and g.get("feature_code") == feature.feature_code for g in grants):
                ach_list.append({"id": ach.id, "code": ach.code, "name": ach.name})

        # 3. Active app-scoped VIP tags granting this feature
        vip_list: List[Dict[str, Any]] = []
        for tag in UserTypeTag.objects.filter(
            tenant_id=tenant_id, application_id=application_id, is_active=True, is_assignable=True
        ):
            grants = tag.feature_grants_json or []
            if any(isinstance(g, dict) and g.get("feature_code") == feature.feature_code for g in grants):
                vip_list.append({"id": tag.id, "tag_code": tag.tag_code, "tag_name": tag.tag_name})

        message = feature.upgrade_hint_template or ""
        if not message:
            if next_level:
                pts_needed = max(0, next_level.min_points - current_points)
                if reason == "quota_exceeded":
                    message = f"当前周期配额已用完，升至「{next_level.level_name}」（还需 {pts_needed} 积分）可获得更高额度"
                else:
                    message = f"该功能需要「{next_level.level_name}」及以上等级解锁（还需 {pts_needed} 积分）"
            elif vip_list:
                message = f"开通本应用「{vip_list[0]['tag_name']}」即可解锁或升级该权益"
            elif ach_list:
                message = f"完成成就「{ach_list[0]['name']}」即可解锁该权益"
            else:
                message = "当前等级暂未开通该权益" if reason == "locked" else "当前周期配额已耗尽，请下周期再试"

        return {
            "feature_code": feature.feature_code,
            "feature_name": feature.feature_name,
            "reason": reason,
            "message": message,
            "next_unlock_level": (
                {
                    "id": next_level.id,
                    "level_name": next_level.level_name,
                    "level_code": next_level.level_code,
                    "level_order": next_level.level_order,
                    "min_points": next_level.min_points,
                    "points_needed": max(0, next_level.min_points - current_points),
                }
                if next_level
                else None
            ),
            "unlock_achievements": ach_list[:5],
            "unlock_vip_tags": vip_list[:5],
        }
