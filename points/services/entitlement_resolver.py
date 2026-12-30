"""
5-Layer Deterministic Entitlement Resolver & Admin Simulator.

Merge precedence (lowest -> highest):
1. AppFeatureDefinition defaults
2. ApplicationUserLevel x AppLevelEntitlement
3. Active Application-scoped VIP / Identity Tags (`TenantUserTypeTag` where `application=app`;
   plus tenant-only legacy tags ONLY when `AppGrowthConfig.accept_tenant_vip_tags=True`)
4. Active `MemberAppEntitlementGrant` rows (time-window filtered in SQL; NO Celery Beat dependency):
   enable / quota_override / quota_bonus / params_override / explicit disable (safety veto)
5. Live `MemberAppQuotaUsage` counts & `prerequisites_json` checks
"""
import copy
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Q
from django.utils import timezone

from points.models import (
    AppFeatureDefinition,
    AppGrowthConfig,
    ApplicationUserLevel,
    AppLevelEntitlement,
    AppUserPointsAccount,
    MemberAppEntitlementGrant,
    MemberAppQuotaUsage,
    TenantUserTypeTag,
    UserTypeTag,
)
from points.services.app_level_service import AppLevelService
from points.services.entitlement_cache import EntitlementCache
from points.services.growth_clock import AppGrowthClock

logger = logging.getLogger(__name__)


def _media_rel_to_url(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    if path.startswith(("http://", "https://", "/")):
        return path
    return f"/media/{path}"


def _apply_vip_grant_entry(entry: Dict[str, Any], state: Dict[str, Any], source_label: str):
    """Apply one structured grant dict from `UserTypeTag.feature_grants_json`."""
    if not isinstance(entry, dict):
        return
    if "is_enabled" in entry:
        if entry["is_enabled"] is True:
            state["is_enabled"] = True
            state["sources"].append(source_label)
        elif entry["is_enabled"] is False:
            state["is_enabled"] = False
            state["sources"].append(f"{source_label}:disable")

    if "quota_limit" in entry and entry["quota_limit"] is not None:
        qval = int(entry["quota_limit"])
        cur = state["quota_limit"]
        # -1 means unlimited and always wins over finite values
        if qval == -1 or cur is None or (cur != -1 and qval > cur):
            state["quota_limit"] = qval
            state["sources"].append(source_label)

    if "quota_multiplier" in entry and entry["quota_multiplier"] is not None:
        try:
            mult = float(entry["quota_multiplier"])
        except (TypeError, ValueError):
            mult = 1.0
        cur = state["quota_limit"]
        if cur is not None and cur > 0 and mult > 0:
            state["quota_limit"] = int(cur * mult)
            state["sources"].append(f"{source_label}:x{mult}")

    if entry.get("quota_period"):
        state["quota_period"] = entry["quota_period"]

    if isinstance(entry.get("params_json"), dict) and entry["params_json"]:
        state["params"] = {**state["params"], **entry["params_json"]}


def _apply_member_grant(grant: MemberAppEntitlementGrant, state: Dict[str, Any]):
    src = f"grant:{grant.source_type}:{grant.source_key}"
    mode = grant.grant_mode
    if mode == "enable":
        state["is_enabled"] = True
        state["sources"].append(src)
    elif mode == "disable":
        state["is_enabled"] = False
        state["force_disabled"] = True
        state["sources"].append(f"{src}:disable")
    elif mode == "quota_override":
        if grant.quota_value is not None:
            state["quota_limit"] = int(grant.quota_value)
        if grant.quota_period:
            state["quota_period"] = grant.quota_period
        state["sources"].append(f"{src}:override")
    elif mode == "quota_bonus":
        if grant.quota_value is not None:
            bonus = int(grant.quota_value)
            cur = state["quota_limit"]
            if bonus == -1:
                state["quota_limit"] = -1
            elif cur is None:
                state["quota_limit"] = bonus
            elif cur != -1:
                state["quota_limit"] = cur + bonus
        state["sources"].append(f"{src}:bonus")
    elif mode == "params_override":
        if isinstance(grant.params_json, dict):
            state["params"] = {**state["params"], **grant.params_json}
        state["sources"].append(f"{src}:params")


class EntitlementResolver:
    """Computes effective feature entitlements & quotas for a Member in an Application."""

    @classmethod
    def resolve(
        cls,
        tenant,
        application,
        member,
        now: Optional[datetime] = None,
        force_refresh: bool = False,
        include_hidden: bool = False,
    ) -> Dict[str, Any]:
        ts = now or timezone.now()
        tenant_id = tenant.id
        app_id = application.id
        member_id = member.id

        # Fast-path snapshot cache (only used for shared Redis cache backends & default visibility)
        if not force_refresh and not include_hidden and now is None:
            cached = EntitlementCache.get(tenant_id, app_id, member_id)
            if cached is not None:
                return copy.deepcopy(cached)

        config = AppGrowthConfig.objects.filter(tenant_id=tenant_id, application_id=app_id).first()
        cfg_ver = int(config.config_version) if config else 1
        accept_tenant_vip = bool(config.accept_tenant_vip_tags) if config else False

        account = (
            AppUserPointsAccount.objects.select_related("current_level")
            .filter(tenant_id=tenant_id, application_id=app_id, member_id=member_id)
            .first()
        )
        acct_ver = int(account.entitlement_version) if account else 1
        current_level = account.current_level if account else None
        if current_level is None:
            current_level = (
                ApplicationUserLevel.objects.filter(
                    tenant_id=tenant_id, application_id=app_id, is_active=True, is_default=True
                ).first()
                or ApplicationUserLevel.objects.filter(
                    tenant_id=tenant_id, application_id=app_id, is_active=True
                )
                .order_by("level_order")
                .first()
            )

        # Layer 1: AppFeatureDefinition defaults
        feat_qs = AppFeatureDefinition.objects.filter(
            tenant_id=tenant_id, application_id=app_id, is_active=True
        ).order_by("sort_order", "id")
        if not include_hidden:
            feat_qs = feat_qs.filter(is_visible_to_member=True)
        features = list(feat_qs)
        feat_by_code: Dict[str, AppFeatureDefinition] = {}
        states: Dict[str, Dict[str, Any]] = {}

        for feat in features:
            feat_by_code[feat.feature_code] = feat
            states[feat.feature_code] = {
                "feature_id": feat.id,
                "feature_code": feat.feature_code,
                "feature_name": feat.feature_name,
                "category": feat.category,
                "feature_type": feat.feature_type,
                "is_enabled": bool(feat.default_enabled),
                "quota_limit": feat.default_quota_limit,
                "quota_period": feat.default_quota_period or "none",
                "params": copy.deepcopy(feat.default_params_json or {}),
                "used": 0,
                "remaining": None,
                "reset_at": None,
                "force_disabled": False,
                "sources": ["default"],
            }

        # Layer 2: Level x Feature matrix
        if current_level is not None:
            lvl_ents = AppLevelEntitlement.objects.filter(
                tenant_id=tenant_id, application_id=app_id, level=current_level
            ).select_related("feature")
            for le in lvl_ents:
                st = states.get(le.feature.feature_code)
                if not st:
                    continue
                st["is_enabled"] = bool(le.is_enabled)
                if le.quota_limit is not None:
                    st["quota_limit"] = int(le.quota_limit)
                if le.quota_period:
                    st["quota_period"] = le.quota_period
                if isinstance(le.params_json, dict) and le.params_json:
                    st["params"] = {**st["params"], **le.params_json}
                st["sources"].append(f"level:{current_level.level_code}")

        # Layer 3: Active App-Scoped VIP / Identity Tags
        earliest_expiry: Optional[datetime] = None
        tag_filter = Q(application_id=app_id)
        if accept_tenant_vip:
            tag_filter = tag_filter | Q(application__isnull=True)

        active_vip_rows = list(
            TenantUserTypeTag.objects.filter(
                tenant_id=tenant_id,
                member_id=member_id,
                is_active=True,
                status__in=["active", "grace_period"],
            )
            .filter(tag_filter)
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=ts))
            .select_related("tag")
            .order_by("tag__tag_level", "id")
        )
        vip_summary = []
        for utt in active_vip_rows:
            if utt.expires_at and (earliest_expiry is None or utt.expires_at < earliest_expiry):
                earliest_expiry = utt.expires_at
            src_label = f"vip:{utt.tag.tag_code}"
            for entry in utt.tag.feature_grants_json or []:
                fcode = entry.get("feature_code") if isinstance(entry, dict) else None
                if fcode and fcode in states:
                    _apply_vip_grant_entry(entry, states[fcode], src_label)
            vip_summary.append({
                "id": utt.id,
                "tag_id": utt.tag_id,
                "tag_code": utt.tag.tag_code,
                "tag_name": utt.tag.tag_name,
                "tag_type": utt.tag.tag_type,
                "tag_color": utt.tag.tag_color,
                "tag_icon": utt.tag.tag_icon,
                "tag_icon_url": _media_rel_to_url(utt.tag.tag_icon),
                "tag_description": utt.tag.tag_description,
                "points_multiplier": str(utt.tag.points_multiplier or 1),
                "scope_key": utt.scope_key,
                "expires_at": utt.expires_at.isoformat() if utt.expires_at else None,
            })

        # Layer 4: Active MemberAppEntitlementGrant (SQL time-window enforced)
        active_grants = list(
            MemberAppEntitlementGrant.objects.filter(
                tenant_id=tenant_id,
                application_id=app_id,
                member_id=member_id,
                status="active",
                effective_from__lte=ts,
            )
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=ts))
            .select_related("feature")
            .order_by("id")
        )
        grants_summary = []
        # Apply non-disable grants first, then safety disable vetoes last
        for g in [x for x in active_grants if x.grant_mode != "disable"] + [
            x for x in active_grants if x.grant_mode == "disable"
        ]:
            if g.expires_at and (earliest_expiry is None or g.expires_at < earliest_expiry):
                earliest_expiry = g.expires_at
            st = states.get(g.feature.feature_code)
            if st:
                _apply_member_grant(g, st)
            grants_summary.append({
                "id": g.id,
                "feature_code": g.feature.feature_code,
                "source_type": g.source_type,
                "source_key": g.source_key,
                "grant_mode": g.grant_mode,
                "quota_value": g.quota_value,
                "expires_at": g.expires_at.isoformat() if g.expires_at else None,
                "reason": g.reason,
            })

        # Layer 5: Quota usages + prerequisites
        period_keys_needed: List[Tuple[str, str]] = []
        feat_bucket_period: Dict[str, Tuple[str, str]] = {}
        min_period_reset: Optional[int] = None

        for fcode, st in states.items():
            ptype = st["quota_period"]
            if st["quota_limit"] is not None and ptype and ptype != "none":
                pkey = AppGrowthClock.period_key(ptype, application, ts)
                bkey = f"feat:{st['feature_id']}"
                feat_bucket_period[fcode] = (bkey, pkey)
                period_keys_needed.append((bkey, pkey))
                reset_at = AppGrowthClock.period_reset_at(ptype, application, ts)
                st["reset_at"] = reset_at.isoformat() if reset_at else None
                secs = AppGrowthClock.seconds_until_period_end(ptype, application, ts)
                if secs is not None and (min_period_reset is None or secs < min_period_reset):
                    min_period_reset = secs

        usage_map: Dict[Tuple[str, str], int] = {}
        if period_keys_needed:
            bkeys = list({b for b, _ in period_keys_needed})
            pkeys = list({p for _, p in period_keys_needed})
            for u in MemberAppQuotaUsage.objects.filter(
                tenant_id=tenant_id,
                application_id=app_id,
                member_id=member_id,
                bucket_key__in=bkeys,
                period_key__in=pkeys,
            ):
                usage_map[(u.bucket_key, u.period_key)] = u.used_count

        # Apply prerequisites & remaining calculation
        for fcode, st in states.items():
            feat = feat_by_code[fcode]
            prereq = feat.prerequisites_json or {}
            req_feats = prereq.get("requires_features") or []
            if st["is_enabled"] and req_feats:
                for rf in req_feats:
                    if rf in states and not states[rf]["is_enabled"]:
                        st["is_enabled"] = False
                        st["sources"].append(f"blocked_by_prereq:{rf}")
                        break

            bp = feat_bucket_period.get(fcode)
            if bp:
                st["used"] = usage_map.get(bp, 0)
            limit = st["quota_limit"]
            if limit is None:
                st["remaining"] = None
            elif limit == -1:
                st["remaining"] = -1
            else:
                st["remaining"] = max(0, int(limit) - int(st["used"]))
            st.pop("force_disabled", None)

        next_level = AppLevelService.get_next_level(tenant_id, app_id, current_level)
        snapshot = {
            "tenant_id": tenant_id,
            "application_id": app_id,
            "member_id": member_id,
            "is_growth_enabled": bool(config.is_growth_enabled) if config else False,
            "timezone": config.timezone if config else AppGrowthClock.DEFAULT_TZ,
            "versions": {"config_version": cfg_ver, "entitlement_version": acct_ver},
            "points": {
                "total_points": account.total_points if account else 0,
                "available_points": account.available_points if account else 0,
            },
            "level": (
                {
                    "id": current_level.id,
                    "level_name": current_level.level_name,
                    "level_code": current_level.level_code,
                    "level_order": current_level.level_order,
                    "level_color": current_level.level_color,
                    "icon": current_level.icon,
                    "icon_url": _media_rel_to_url(current_level.icon),
                    "points_multiplier": str(current_level.points_multiplier or 1),
                }
                if current_level
                else None
            ),
            "next_level": (
                {
                    "id": next_level.id,
                    "level_name": next_level.level_name,
                    "level_code": next_level.level_code,
                    "level_color": next_level.level_color,
                    "icon": next_level.icon,
                    "icon_url": _media_rel_to_url(next_level.icon),
                    "min_points": next_level.min_points,
                    "points_needed": max(0, next_level.min_points - (account.total_points if account else 0)),
                }
                if next_level
                else None
            ),
            "active_vip_tags": vip_summary,
            "active_grants": grants_summary,
            "features": states,
            "resolved_at": ts.isoformat(),
        }

        if not include_hidden and now is None:
            EntitlementCache.set(
                tenant_id,
                app_id,
                member_id,
                cfg_ver,
                acct_ver,
                snapshot,
                earliest_expiry=earliest_expiry,
                period_reset_seconds=min_period_reset,
                now=ts,
            )

        return snapshot

    @classmethod
    def simulate(
        cls,
        tenant,
        application,
        *,
        level_id: Optional[int] = None,
        vip_tag_ids: Optional[List[int]] = None,
        grant_overrides: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Dry-run 5-layer entitlement resolver for Admin Simulator Drawer."""
        tenant_id = tenant.id
        app_id = application.id

        level = None
        if level_id:
            level = ApplicationUserLevel.objects.filter(
                id=level_id, tenant_id=tenant_id, application_id=app_id
            ).first()
        if level is None:
            level = (
                ApplicationUserLevel.objects.filter(
                    tenant_id=tenant_id, application_id=app_id, is_active=True, is_default=True
                ).first()
                or ApplicationUserLevel.objects.filter(
                    tenant_id=tenant_id, application_id=app_id, is_active=True
                )
                .order_by("level_order")
                .first()
            )

        features = list(
            AppFeatureDefinition.objects.filter(
                tenant_id=tenant_id, application_id=app_id, is_active=True
            ).order_by("sort_order", "id")
        )
        states: Dict[str, Dict[str, Any]] = {}
        for feat in features:
            states[feat.feature_code] = {
                "feature_id": feat.id,
                "feature_code": feat.feature_code,
                "feature_name": feat.feature_name,
                "feature_type": feat.feature_type,
                "is_enabled": bool(feat.default_enabled),
                "quota_limit": feat.default_quota_limit,
                "quota_period": feat.default_quota_period or "none",
                "params": copy.deepcopy(feat.default_params_json or {}),
                "sources": ["default"],
            }

        if level:
            for le in AppLevelEntitlement.objects.filter(level=level).select_related("feature"):
                st = states.get(le.feature.feature_code)
                if not st:
                    continue
                st["is_enabled"] = bool(le.is_enabled)
                if le.quota_limit is not None:
                    st["quota_limit"] = int(le.quota_limit)
                if le.quota_period:
                    st["quota_period"] = le.quota_period
                if isinstance(le.params_json, dict) and le.params_json:
                    st["params"] = {**st["params"], **le.params_json}
                st["sources"].append(f"level:{level.level_code}")

        if vip_tag_ids:
            tags = UserTypeTag.objects.filter(
                id__in=vip_tag_ids, tenant_id=tenant_id, application_id=app_id, is_active=True
            ).order_by("tag_level", "id")
            for tag in tags:
                for entry in tag.feature_grants_json or []:
                    fcode = entry.get("feature_code") if isinstance(entry, dict) else None
                    if fcode and fcode in states:
                        _apply_vip_grant_entry(entry, states[fcode], f"vip:{tag.tag_code}")

        if grant_overrides:
            for ov in grant_overrides:
                if not isinstance(ov, dict):
                    continue
                fcode = ov.get("feature_code")
                if fcode not in states:
                    continue
                fake_grant = MemberAppEntitlementGrant(
                    source_type="simulate",
                    source_key="preview",
                    grant_mode=ov.get("grant_mode", "enable"),
                    quota_value=ov.get("quota_value"),
                    quota_period=ov.get("quota_period"),
                    params_json=ov.get("params_json") or {},
                )
                _apply_member_grant(fake_grant, states[fcode])

        return {
            "tenant_id": tenant_id,
            "application_id": app_id,
            "simulated_level": (
                {"id": level.id, "level_name": level.level_name, "level_code": level.level_code}
                if level
                else None
            ),
            "features": states,
        }
