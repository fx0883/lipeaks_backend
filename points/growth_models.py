"""
Multi-tenant, multi-application Growth, Entitlement, Achievement, Points Rule,
Quota Usage, Resource Access & Behavior Event models (10 golden tables).

MySQL 8.0 / 8.4 compatibility guarantees:
- ZERO partial UniqueConstraint / Index with `condition=`.
- NO Celery Beat dependency (`MemberAppEntitlementGrant` omits `active_slot`).
- L2 / L3 FKs referencing L1 config tables use `on_delete=models.PROTECT` to prevent
  accidental cascade deletion of historical audit/progress records.
"""
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class AppGrowthConfig(models.Model):
    """L1: Per-application master switch, timezone, level policy, and cache version."""

    LEVEL_CALC_MODE_CHOICES = [
        ("total_points", "累计总积分"),
        ("available_points", "当前可用积分"),
        ("manual_only", "仅手动调整等级"),
    ]

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="app_growth_configs",
        verbose_name=_("关联租户"),
    )
    application = models.OneToOneField(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="growth_config",
        verbose_name=_("关联应用"),
    )
    is_growth_enabled = models.BooleanField(_("是否启用成长与权益体系"), default=False)
    blueprint_code = models.CharField(_("已应用蓝图代码"), max_length=64, blank=True, default="")
    timezone = models.CharField(_("业务时区"), max_length=64, default="Asia/Shanghai")
    level_calc_mode = models.CharField(
        _("等级计算依据"),
        max_length=24,
        choices=LEVEL_CALC_MODE_CHOICES,
        default="total_points",
    )
    allow_auto_downgrade = models.BooleanField(_("是否允许自动降级"), default=False)
    accept_tenant_vip_tags = models.BooleanField(
        _("是否继承租户级旧版VIP标签"),
        default=False,
        help_text=_("默认关闭，确保 VIP 标签严格按应用隔离"),
    )
    points_expire_days = models.PositiveIntegerField(_("积分默认过期天数"), null=True, blank=True)
    config_version = models.PositiveBigIntegerField(_("配置版本号(缓存失效锚点)"), default=1)
    extra_config = models.JSONField(_("扩展配置"), default=dict, blank=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_app_growth_config"
        verbose_name = _("应用成长体系配置")
        verbose_name_plural = _("应用成长体系配置")
        indexes = [
            models.Index(fields=["tenant", "is_growth_enabled"], name="idx_agcfg_tenant_enabled"),
        ]

    def __str__(self):
        return f"GrowthConfig(app={self.application_id}, enabled={self.is_growth_enabled}, v={self.config_version})"


class AppFeatureDefinition(models.Model):
    """L1: Per-application capability / feature dictionary."""

    CATEGORY_CHOICES = [
        ("content", "内容访问"),
        ("capability", "核心能力"),
        ("quota", "配额额度"),
        ("ui", "界面权益"),
        ("media", "媒体下载"),
        ("api", "API调用"),
    ]
    FEATURE_TYPE_CHOICES = [
        ("boolean", "开关型能力"),
        ("quota", "配额计数型"),
        ("tier", "档位参数型"),
        ("resource_unlock", "单资源解锁型"),
    ]
    PERIOD_CHOICES = [
        ("none", "无周期"),
        ("daily", "每日重置"),
        ("weekly", "每周重置"),
        ("monthly", "每月重置"),
        ("lifetime", "终身累计"),
    ]

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="app_feature_definitions",
        verbose_name=_("关联租户"),
    )
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="feature_definitions",
        verbose_name=_("关联应用"),
    )
    feature_code = models.CharField(_("能力编码"), max_length=64)
    feature_name = models.CharField(_("能力名称"), max_length=100)
    category = models.CharField(_("分类"), max_length=24, choices=CATEGORY_CHOICES, default="capability")
    feature_type = models.CharField(_("能力类型"), max_length=24, choices=FEATURE_TYPE_CHOICES, default="boolean")
    description = models.TextField(_("能力说明"), blank=True, default="")

    default_enabled = models.BooleanField(_("默认是否开启"), default=False)
    default_quota_limit = models.IntegerField(
        _("默认配额上限(-1=不限)"),
        null=True,
        blank=True,
    )
    default_quota_period = models.CharField(
        _("默认配额周期"),
        max_length=16,
        choices=PERIOD_CHOICES,
        default="none",
    )
    default_params_json = models.JSONField(_("默认参数"), default=dict, blank=True)
    prerequisites_json = models.JSONField(_("前置依赖规则"), default=dict, blank=True)
    upgrade_hint_template = models.CharField(_("升级引导文案模板"), max_length=255, blank=True, default="")

    sort_order = models.PositiveIntegerField(_("排序"), default=0)
    is_active = models.BooleanField(_("是否启用"), default=True)
    is_visible_to_member = models.BooleanField(_("是否对成员展示"), default=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_app_feature_definition"
        verbose_name = _("应用能力字典")
        verbose_name_plural = _("应用能力字典")
        ordering = ["application", "sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "feature_code"],
                name="uniq_app_feat_code",
            ),
        ]
        indexes = [
            models.Index(fields=["application", "is_active", "sort_order"], name="idx_app_feat_app_act"),
        ]

    def __str__(self):
        return f"{self.application_id}:{self.feature_code} ({self.feature_name})"


class AppLevelEntitlement(models.Model):
    """L1: Entitlement matrix binding (ApplicationUserLevel x AppFeatureDefinition)."""

    PERIOD_CHOICES = [
        ("none", "无周期"),
        ("daily", "每日重置"),
        ("weekly", "每周重置"),
        ("monthly", "每月重置"),
        ("lifetime", "终身累计"),
    ]

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="app_level_entitlements",
        verbose_name=_("关联租户"),
    )
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="level_entitlements",
        verbose_name=_("关联应用"),
    )
    level = models.ForeignKey(
        "points.ApplicationUserLevel",
        on_delete=models.CASCADE,
        related_name="entitlements",
        verbose_name=_("关联应用等级"),
    )
    feature = models.ForeignKey(
        AppFeatureDefinition,
        on_delete=models.PROTECT,
        related_name="level_entitlements",
        verbose_name=_("关联能力"),
    )
    is_enabled = models.BooleanField(_("是否开启"), default=True)
    quota_limit = models.IntegerField(_("配额上限(-1=不限)"), null=True, blank=True)
    quota_period = models.CharField(_("配额周期"), max_length=16, choices=PERIOD_CHOICES, null=True, blank=True)
    params_json = models.JSONField(_("档位参数"), default=dict, blank=True)
    display_summary = models.CharField(_("权益摘要文案"), max_length=120, blank=True, default="")

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_app_level_entitlement"
        verbose_name = _("等级权益矩阵")
        verbose_name_plural = _("等级权益矩阵")
        constraints = [
            models.UniqueConstraint(
                fields=["level", "feature"],
                name="uniq_level_feature",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "application", "level"], name="idx_lvl_ent_tal"),
        ]

    def __str__(self):
        return f"LevelEnt(lvl={self.level_id}, feat={self.feature_id}, enabled={self.is_enabled})"


class AppAchievementDefinition(models.Model):
    """L1: Per-application achievement rules with finite safe evaluators."""

    CATEGORY_CHOICES = [
        ("onboarding", "入门启程"),
        ("habit", "坚持习惯"),
        ("mastery", "精进成就"),
        ("creation", "创作贡献"),
        ("social", "互动传播"),
        ("special", "限时/特殊"),
    ]
    RULE_TYPE_CHOICES = [
        ("event_count", "事件累计次数"),
        ("event_distinct_target", "事件去重目标数"),
        ("streak_days", "连续签到天数"),
        ("total_points", "累计总积分"),
        ("level_reached", "达到指定等级序号"),
        ("manual", "管理员手动颁发"),
    ]

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="app_achievements",
        verbose_name=_("关联租户"),
    )
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="achievements",
        verbose_name=_("关联应用"),
    )
    code = models.CharField(_("成就编码"), max_length=64)
    name = models.CharField(_("成就名称"), max_length=100)
    description = models.TextField(_("成就描述"), blank=True, default="")
    icon = models.CharField(_("徽章图标路径"), max_length=255, blank=True, default="")
    badge_color = models.CharField(_("徽章主题色"), max_length=16, default="#F59E0B")
    category = models.CharField(_("分类"), max_length=24, choices=CATEGORY_CHOICES, default="onboarding")

    rule_type = models.CharField(_("判定规则类型"), max_length=32, choices=RULE_TYPE_CHOICES, default="event_count")
    trigger_event_type = models.CharField(_("触发事件类型"), max_length=64, blank=True, default="")
    trigger_filter_json = models.JSONField(_("触发事件过滤条件"), default=dict, blank=True)
    target_value = models.PositiveIntegerField(_("达成目标值"), default=1)

    is_repeatable = models.BooleanField(_("是否可重复达成"), default=False)
    max_completions = models.PositiveIntegerField(_("最大达成次数"), default=1)
    reward_points = models.PositiveIntegerField(_("奖励积分"), default=0)
    entitlement_grants_json = models.JSONField(
        _("奖励权益列表"),
        default=list,
        blank=True,
        help_text=_(
            "格式: [{'feature_code':'...', 'grant_mode':'enable|quota_bonus|quota_override|params_override', "
            "'quota_value': 5, 'quota_period': 'daily', 'duration_days': 7, 'params_json': {}}]"
        ),
    )

    is_hidden = models.BooleanField(_("未解锁前隐藏"), default=False)
    is_active = models.BooleanField(_("是否启用"), default=True)
    sort_order = models.PositiveIntegerField(_("排序"), default=0)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_app_achievement_definition"
        verbose_name = _("应用成就定义")
        verbose_name_plural = _("应用成就定义")
        ordering = ["application", "sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "code"],
                name="uniq_app_ach_code",
            ),
        ]
        indexes = [
            models.Index(fields=["application", "is_active", "trigger_event_type"], name="idx_app_ach_trigger"),
        ]

    def __str__(self):
        return f"{self.application_id}:{self.code} ({self.name})"


class AppPointsRule(models.Model):
    """L1: Per-application behavior-to-points rule definition with anti-abuse caps."""

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.CASCADE,
        related_name="app_points_rules",
        verbose_name=_("关联租户"),
    )
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="points_rules",
        verbose_name=_("关联应用"),
    )
    rule_code = models.CharField(_("规则编码"), max_length=64)
    name = models.CharField(_("规则名称"), max_length=100)
    event_type = models.CharField(_("监听事件类型"), max_length=64)
    event_filter_json = models.JSONField(_("事件payload过滤条件"), default=dict, blank=True)
    points_delta = models.IntegerField(_("单次积分变动"))
    apply_multiplier = models.BooleanField(_("是否叠加等级/VIP倍率"), default=True)

    max_times_per_day = models.PositiveIntegerField(_("每日最多次数"), null=True, blank=True)
    max_times_total = models.PositiveIntegerField(_("累计最多次数"), null=True, blank=True)
    daily_points_cap = models.PositiveIntegerField(_("每日积分上限"), null=True, blank=True)
    dedup_by_target = models.BooleanField(_("同目标去重"), default=False)
    min_level_order = models.PositiveIntegerField(_("最低等级序号要求"), null=True, blank=True)

    valid_from = models.DateTimeField(_("生效开始时间"), null=True, blank=True)
    valid_until = models.DateTimeField(_("生效结束时间"), null=True, blank=True)
    priority = models.IntegerField(_("优先级(越小越先)"), default=100)
    is_active = models.BooleanField(_("是否启用"), default=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_app_points_rule"
        verbose_name = _("行为积分规则")
        verbose_name_plural = _("行为积分规则")
        ordering = ["application", "priority", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "rule_code"],
                name="uniq_app_pts_rule_code",
            ),
        ]
        indexes = [
            models.Index(fields=["application", "is_active", "event_type"], name="idx_app_rule_trigger"),
        ]

    def __str__(self):
        return f"{self.application_id}:{self.rule_code} ({self.points_delta:+d}pts)"


class MemberAppAchievement(models.Model):
    """L2: Per-member, per-application achievement progress & unlock state."""

    STATUS_CHOICES = [
        ("in_progress", "进行中"),
        ("unlocked", "已解锁"),
    ]

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, verbose_name=_("关联租户"))
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="member_achievements",
        verbose_name=_("关联应用"),
    )
    member = models.ForeignKey(
        "users.Member",
        on_delete=models.CASCADE,
        related_name="app_achievements",
        verbose_name=_("关联成员"),
    )
    app_account = models.ForeignKey(
        "points.AppUserPointsAccount",
        on_delete=models.CASCADE,
        related_name="achievements",
        verbose_name=_("关联应用积分账户"),
    )
    achievement = models.ForeignKey(
        AppAchievementDefinition,
        on_delete=models.PROTECT,
        related_name="member_records",
        verbose_name=_("成就定义"),
    )

    status = models.CharField(_("状态"), max_length=16, choices=STATUS_CHOICES, default="in_progress")
    current_value = models.PositiveIntegerField(_("当前进度值"), default=0)
    completion_count = models.PositiveIntegerField(_("已达成次数"), default=0)
    progress_state_json = models.JSONField(_("进度中间态"), default=dict, blank=True)

    first_unlocked_at = models.DateTimeField(_("首次解锁时间"), null=True, blank=True)
    last_unlocked_at = models.DateTimeField(_("最近解锁时间"), null=True, blank=True)
    reward_claimed = models.BooleanField(_("奖励是否已发放"), default=False)
    reward_claimed_at = models.DateTimeField(_("奖励发放时间"), null=True, blank=True)

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_member_app_achievement"
        verbose_name = _("成员应用成就进度")
        verbose_name_plural = _("成员应用成就进度")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "member", "achievement"],
                name="uniq_member_app_ach",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "application", "member", "status"], name="idx_mem_ach_tams"),
            models.Index(fields=["achievement", "status"], name="idx_mem_ach_def_status"),
        ]

    def __str__(self):
        return f"MemberAch(m={self.member_id}, app={self.application_id}, ach={self.achievement_id}, {self.status})"


class MemberAppEntitlementGrant(models.Model):
    """
    L2: Explicit entitlement overrides granted by achievements, admin manual grants,
    VIP tags, purchases, or promos.
    NO active_slot column (time-window filtering enforced on read + lazy expire on write).
    """

    SOURCE_TYPE_CHOICES = [
        ("achievement", "成就解锁"),
        ("admin_manual", "管理员授予"),
        ("vip_tag", "应用VIP标签"),
        ("purchase", "付费购买"),
        ("promo", "运营活动"),
    ]
    GRANT_MODE_CHOICES = [
        ("enable", "开启能力"),
        ("disable", "强制禁用"),
        ("quota_override", "覆盖配额上限"),
        ("quota_bonus", "叠加额外配额"),
        ("params_override", "覆盖参数"),
    ]
    STATUS_CHOICES = [
        ("active", "有效"),
        ("expired", "已过期"),
        ("revoked", "已撤销"),
    ]

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, verbose_name=_("关联租户"))
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="member_entitlement_grants",
        verbose_name=_("关联应用"),
    )
    member = models.ForeignKey(
        "users.Member",
        on_delete=models.CASCADE,
        related_name="app_entitlement_grants",
        verbose_name=_("关联成员"),
    )
    app_account = models.ForeignKey(
        "points.AppUserPointsAccount",
        on_delete=models.CASCADE,
        related_name="entitlement_grants",
        verbose_name=_("关联应用积分账户"),
    )
    feature = models.ForeignKey(
        AppFeatureDefinition,
        on_delete=models.PROTECT,
        related_name="member_grants",
        verbose_name=_("关联能力"),
    )

    source_type = models.CharField(_("授予来源类型"), max_length=24, choices=SOURCE_TYPE_CHOICES)
    source_key = models.CharField(_("来源幂等键"), max_length=96)
    grant_mode = models.CharField(_("授予模式"), max_length=24, choices=GRANT_MODE_CHOICES, default="enable")
    quota_value = models.IntegerField(_("配额数值(-1=不限)"), null=True, blank=True)
    quota_period = models.CharField(_("配额周期"), max_length=16, null=True, blank=True)
    params_json = models.JSONField(_("扩展参数"), default=dict, blank=True)

    effective_from = models.DateTimeField(_("生效时间"), default=timezone.now)
    expires_at = models.DateTimeField(_("过期时间(空=永久)"), null=True, blank=True)
    status = models.CharField(_("状态"), max_length=16, choices=STATUS_CHOICES, default="active")
    granted_by_id = models.PositiveBigIntegerField(_("操作管理员ID"), null=True, blank=True)
    reason = models.CharField(_("授予/撤销原因"), max_length=255, blank=True, default="")

    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)
    updated_at = models.DateTimeField(_("更新时间"), auto_now=True)

    class Meta:
        app_label = "points"
        db_table = "points_member_app_entitlement_grant"
        verbose_name = _("成员权益授予记录")
        verbose_name_plural = _("成员权益授予记录")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "member", "feature", "source_type", "source_key"],
                name="uniq_member_app_grant_src",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "application", "member", "status"], name="idx_ent_grant_tams"),
            models.Index(fields=["status", "expires_at"], name="idx_ent_grant_exp"),
        ]

    def __str__(self):
        return f"Grant(m={self.member_id}, feat={self.feature_id}, {self.source_type}:{self.grant_mode})"


class MemberAppQuotaUsage(models.Model):
    """L2: Dual-use quota counter (`bucket_key` = 'feat:{id}' or 'rule:{id}')."""

    PERIOD_TYPE_CHOICES = [
        ("daily", "日"),
        ("weekly", "周"),
        ("monthly", "月"),
        ("lifetime", "终身"),
    ]

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, verbose_name=_("关联租户"))
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="member_quota_usages",
        verbose_name=_("关联应用"),
    )
    member = models.ForeignKey(
        "users.Member",
        on_delete=models.CASCADE,
        related_name="app_quota_usages",
        verbose_name=_("关联成员"),
    )
    bucket_key = models.CharField(_("配额桶键(feat:{id}或rule:{id})"), max_length=64)
    period_type = models.CharField(_("周期类型"), max_length=16, choices=PERIOD_TYPE_CHOICES, default="daily")
    period_key = models.CharField(_("周期键(YYYY-MM-DD/YYYY-Www/YYYY-MM/lifetime)"), max_length=16)

    used_count = models.PositiveIntegerField(_("已使用次数"), default=0)
    used_points = models.PositiveIntegerField(_("已累计积分"), default=0)
    last_used_at = models.DateTimeField(_("最后使用时间"), auto_now=True)
    created_at = models.DateTimeField(_("创建时间"), auto_now_add=True)

    class Meta:
        app_label = "points"
        db_table = "points_member_app_quota_usage"
        verbose_name = _("成员配额消耗记录")
        verbose_name_plural = _("成员配额消耗记录")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "member", "bucket_key", "period_key"],
                name="uniq_member_app_quota_bucket",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "application", "period_key"], name="idx_quota_tap"),
            models.Index(fields=["tenant", "application", "member"], name="idx_quota_tam"),
        ]

    def __str__(self):
        return f"Quota(m={self.member_id}, {self.bucket_key}, {self.period_key}: {self.used_count})"


class MemberAppResourceAccess(models.Model):
    """L2: Immutable resource-level unlock/access record to prevent double quota charge."""

    ACCESS_MODE_CHOICES = [
        ("quota_consumed", "配额消费已阅"),
        ("permanent_unlock", "永久解锁"),
        ("trial", "限时体验"),
    ]

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, verbose_name=_("关联租户"))
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="member_resource_accesses",
        verbose_name=_("关联应用"),
    )
    member = models.ForeignKey(
        "users.Member",
        on_delete=models.CASCADE,
        related_name="app_resource_accesses",
        verbose_name=_("关联成员"),
    )
    feature = models.ForeignKey(
        AppFeatureDefinition,
        on_delete=models.PROTECT,
        related_name="resource_accesses",
        verbose_name=_("关联能力"),
    )
    resource_type = models.CharField(_("资源类型"), max_length=32)
    resource_id = models.CharField(_("不可变资源ID"), max_length=64)
    access_mode = models.CharField(_("访问模式"), max_length=24, choices=ACCESS_MODE_CHOICES, default="quota_consumed")
    first_accessed_at = models.DateTimeField(_("首次访问时间"), auto_now_add=True)
    expires_at = models.DateTimeField(_("过期时间(空=永久)"), null=True, blank=True)

    class Meta:
        app_label = "points"
        db_table = "points_member_app_resource_access"
        verbose_name = _("成员资源解锁记录")
        verbose_name_plural = _("成员资源解锁记录")
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "member", "feature", "resource_type", "resource_id"],
                name="uniq_member_app_res_access",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "application", "member"], name="idx_res_acc_tam"),
        ]

    def __str__(self):
        return f"ResAccess(m={self.member_id}, {self.resource_type}:{self.resource_id})"


class PointsBehaviorEvent(models.Model):
    """L3: Immutable behavior event log driving points rules & achievement evaluation."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, verbose_name=_("关联租户"))
    application = models.ForeignKey(
        "applications.Application",
        on_delete=models.CASCADE,
        related_name="behavior_events",
        verbose_name=_("关联应用"),
    )
    member = models.ForeignKey(
        "users.Member",
        on_delete=models.CASCADE,
        related_name="behavior_events",
        verbose_name=_("关联成员"),
    )
    event_type = models.CharField(_("事件类型"), max_length=64)
    target_type = models.CharField(_("目标类型"), max_length=32, blank=True, default="")
    target_id = models.CharField(_("目标ID"), max_length=64, blank=True, default="")
    idempotency_key = models.CharField(_("幂等键"), max_length=128)
    payload_json = models.JSONField(_("事件载荷"), default=dict, blank=True)

    points_awarded = models.IntegerField(_("实际发放积分"), default=0)
    matched_rule_ids = models.JSONField(_("命中的积分规则ID"), default=list, blank=True)
    unlocked_achievement_ids = models.JSONField(_("本次解锁成就ID"), default=list, blank=True)

    occurred_at = models.DateTimeField(_("事件发生时间"), default=timezone.now)
    created_at = models.DateTimeField(_("入库时间"), auto_now_add=True)

    class Meta:
        app_label = "points"
        db_table = "points_behavior_event"
        verbose_name = _("成长行为事件日志")
        verbose_name_plural = _("成长行为事件日志")
        ordering = ["-occurred_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application", "member", "idempotency_key"],
                name="uniq_behavior_event_idem",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "application", "member", "event_type", "target_type", "target_id"],
                name="idx_beh_evt_target",
            ),
            models.Index(
                fields=["tenant", "application", "occurred_at"],
                name="idx_beh_evt_time",
            ),
        ]

    def __str__(self):
        return f"Event({self.event_type}, app={self.application_id}, m={self.member_id}, pts={self.points_awarded})"
