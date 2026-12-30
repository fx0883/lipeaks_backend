# Idempotent backfill & legacy deduplication migration before adding scope_key/default_slot unique constraints.
from django.db import migrations


def backfill_growth_entitlement_data(apps, schema_editor):
    CheckinConfig = apps.get_model("points", "CheckinConfig")
    UserCheckinStreak = apps.get_model("points", "UserCheckinStreak")
    UserCheckinRecord = apps.get_model("points", "UserCheckinRecord")
    ApplicationUserLevel = apps.get_model("points", "ApplicationUserLevel")
    UserTypeTag = apps.get_model("points", "UserTypeTag")
    TenantUserTypeTag = apps.get_model("points", "TenantUserTypeTag")
    TenantUserPoints = apps.get_model("points", "TenantUserPoints")
    AppGrowthConfig = apps.get_model("points", "AppGrowthConfig")
    AppFeatureDefinition = apps.get_model("points", "AppFeatureDefinition")
    AppLevelEntitlement = apps.get_model("points", "AppLevelEntitlement")

    # 1. Backfill CheckinConfig scope_key & deduplicate legacy NULL-application duplicates (keep newest id)
    seen_cfg = {}
    for cfg in CheckinConfig.objects.all().order_by("id"):
        sk = f"app:{cfg.application_id}" if cfg.application_id else "tenant"
        key = (cfg.tenant_id, sk)
        if key in seen_cfg:
            cfg.delete()
            continue
        if cfg.scope_key != sk:
            cfg.scope_key = sk
            cfg.save(update_fields=["scope_key"])
        seen_cfg[key] = cfg.id

    # 2. Backfill UserCheckinStreak scope_key & deduplicate (keep highest total_days / newest id)
    seen_streak = {}
    for st in UserCheckinStreak.objects.all().order_by("-total_days", "-current_streak", "-id"):
        sk = f"app:{st.application_id}" if st.application_id else "tenant"
        key = (st.tenant_id, sk, st.member_id)
        if key in seen_streak:
            st.delete()
            continue
        if st.scope_key != sk:
            st.scope_key = sk
            st.save(update_fields=["scope_key"])
        seen_streak[key] = st.id

    # 3. Backfill UserCheckinRecord scope_key & deduplicate (keep earliest/highest reward)
    seen_rec = {}
    for rec in UserCheckinRecord.objects.all().order_by("id"):
        sk = f"app:{rec.application_id}" if rec.application_id else "tenant"
        key = (rec.tenant_id, sk, rec.member_id, rec.checkin_date)
        if key in seen_rec:
            rec.delete()
            continue
        if rec.scope_key != sk:
            rec.scope_key = sk
            rec.save(update_fields=["scope_key"])
        seen_rec[key] = rec.id

    # 4. Backfill ApplicationUserLevel.default_slot (at most one DEFAULT per tenant+application)
    seen_default = set()
    for lvl in ApplicationUserLevel.objects.all().order_by("level_order", "id"):
        pair = (lvl.tenant_id, lvl.application_id)
        if lvl.is_default:
            if pair in seen_default:
                lvl.is_default = False
                lvl.default_slot = None
                lvl.save(update_fields=["is_default", "default_slot"])
            else:
                seen_default.add(pair)
                if lvl.default_slot != "DEFAULT":
                    lvl.default_slot = "DEFAULT"
                    lvl.save(update_fields=["default_slot"])
        else:
            if lvl.default_slot is not None:
                lvl.default_slot = None
                lvl.save(update_fields=["default_slot"])

    # 5. Backfill UserTypeTag.scope_key ('global' for legacy global templates)
    for tag in UserTypeTag.objects.all():
        if tag.tenant_id and tag.application_id:
            sk = f"t{tag.tenant_id}:a{tag.application_id}"
        elif tag.tenant_id:
            sk = f"t{tag.tenant_id}"
        else:
            sk = "global"
        if tag.scope_key != sk:
            tag.scope_key = sk
            tag.save(update_fields=["scope_key"])

    # 6. Backfill TenantUserTypeTag.scope_key
    for utt in TenantUserTypeTag.objects.all():
        sk = f"app:{utt.application_id}" if utt.application_id else "tenant"
        if utt.scope_key != sk:
            utt.scope_key = sk
            utt.save(update_fields=["scope_key"])

    # 7. Backfill TenantUserPoints.balance_scope
    TenantUserPoints.objects.filter(app_account__isnull=False).update(balance_scope="app_available")
    TenantUserPoints.objects.filter(app_account__isnull=True).update(balance_scope="tenant_total")

    # 8. Seed default AppGrowthConfig (disabled by default for zero regression) for apps with existing levels
    app_pairs = (
        ApplicationUserLevel.objects.values_list("tenant_id", "application_id").distinct()
    )
    for tenant_id, app_id in app_pairs:
        AppGrowthConfig.objects.get_or_create(
            application_id=app_id,
            defaults={
                "tenant_id": tenant_id,
                "is_growth_enabled": False,
                "timezone": "Asia/Shanghai",
                "level_calc_mode": "total_points",
                "accept_tenant_vip_tags": False,
                "config_version": 1,
            },
        )

    # 9. Migrate legacy ApplicationUserLevel.permissions / quota_config JSON entries into relational rows
    for lvl in ApplicationUserLevel.objects.all():
        perms = lvl.permissions if isinstance(lvl.permissions, dict) else {}
        quotas = lvl.quota_config if isinstance(lvl.quota_config, dict) else {}
        for fcode, val in perms.items():
            if not fcode or not isinstance(fcode, str):
                continue
            feat, _ = AppFeatureDefinition.objects.get_or_create(
                tenant_id=lvl.tenant_id,
                application_id=lvl.application_id,
                feature_code=fcode[:64],
                defaults={
                    "feature_name": fcode[:100],
                    "category": "capability",
                    "feature_type": "boolean" if isinstance(val, bool) else "tier",
                    "default_enabled": False,
                    "is_active": True,
                },
            )
            AppLevelEntitlement.objects.get_or_create(
                level_id=lvl.id,
                feature_id=feat.id,
                defaults={
                    "tenant_id": lvl.tenant_id,
                    "application_id": lvl.application_id,
                    "is_enabled": bool(val),
                    "params_json": {"value": val} if not isinstance(val, bool) else {},
                },
            )
        for qcode, qval in quotas.items():
            if not qcode or not isinstance(qcode, str):
                continue
            if not isinstance(qval, (int, float)):
                continue
            feat, _ = AppFeatureDefinition.objects.get_or_create(
                tenant_id=lvl.tenant_id,
                application_id=lvl.application_id,
                feature_code=qcode[:64],
                defaults={
                    "feature_name": qcode[:100],
                    "category": "quota",
                    "feature_type": "quota",
                    "default_enabled": True,
                    "default_quota_limit": int(qval),
                    "default_quota_period": "daily",
                    "is_active": True,
                },
            )
            AppLevelEntitlement.objects.update_or_create(
                level_id=lvl.id,
                feature_id=feat.id,
                defaults={
                    "tenant_id": lvl.tenant_id,
                    "application_id": lvl.application_id,
                    "is_enabled": True,
                    "quota_limit": int(qval),
                    "quota_period": "daily",
                },
            )


class Migration(migrations.Migration):

    dependencies = [
        ("points", "0008_growth_entitlement_schema"),
    ]

    operations = [
        migrations.RunPython(backfill_growth_entitlement_data, migrations.RunPython.noop),
    ]
