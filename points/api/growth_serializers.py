# points/api/growth_serializers.py
"""
Serializers for the multi-tenant, multi-application growth, entitlement,
achievement, points rule, quota usage, and app-scoped VIP identity tag APIs.
"""
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field

from applications.models import Application
from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    AppGrowthConfig,
    AppLevelEntitlement,
    AppPointsRule,
    MemberAppAchievement,
    MemberAppEntitlementGrant,
    MemberAppQuotaUsage,
    TenantUserTypeTag,
    UserTypeTag,
)
from users.models import Member


def _validate_app_tenant_match(context, application):
    request = context.get("request")
    if application and request and hasattr(request, "user") and request.user.is_authenticated:
        user = request.user
        if not getattr(user, "is_super_admin", False) and not getattr(user, "is_superuser", False):
            user_tid = getattr(user, "tenant_id", None)
            if user_tid and int(application.tenant_id) != int(user_tid):
                raise serializers.ValidationError({"application": "应用不存在或不属于当前租户"})


class AppGrowthConfigSerializer(serializers.ModelSerializer):
    application_name = serializers.CharField(source="application.name", read_only=True)
    application_code = serializers.CharField(source="application.code", read_only=True)

    class Meta:
        model = AppGrowthConfig
        fields = [
            "id",
            "tenant",
            "application",
            "application_name",
            "application_code",
            "is_growth_enabled",
            "blueprint_code",
            "timezone",
            "level_calc_mode",
            "allow_auto_downgrade",
            "accept_tenant_vip_tags",
            "points_expire_days",
            "config_version",
            "extra_config",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "tenant",
            "application_name",
            "application_code",
            "config_version",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        _validate_app_tenant_match(self.context, attrs.get("application"))
        return attrs


class AppFeatureDefinitionSerializer(serializers.ModelSerializer):
    application_name = serializers.CharField(source="application.name", read_only=True)

    class Meta:
        model = AppFeatureDefinition
        fields = [
            "id",
            "tenant",
            "application",
            "application_name",
            "feature_code",
            "feature_name",
            "category",
            "feature_type",
            "description",
            "default_enabled",
            "default_quota_limit",
            "default_quota_period",
            "default_params_json",
            "prerequisites_json",
            "upgrade_hint_template",
            "sort_order",
            "is_active",
            "is_visible_to_member",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "tenant", "application_name", "created_at", "updated_at"]

    def validate(self, attrs):
        _validate_app_tenant_match(self.context, attrs.get("application"))
        return attrs


class AppLevelEntitlementSerializer(serializers.ModelSerializer):
    level_name = serializers.CharField(source="level.level_name", read_only=True)
    level_code = serializers.CharField(source="level.level_code", read_only=True)
    level_order = serializers.IntegerField(source="level.level_order", read_only=True)
    feature_code = serializers.CharField(source="feature.feature_code", read_only=True)
    feature_name = serializers.CharField(source="feature.feature_name", read_only=True)

    class Meta:
        model = AppLevelEntitlement
        fields = [
            "id",
            "tenant",
            "application",
            "level",
            "level_name",
            "level_code",
            "level_order",
            "feature",
            "feature_code",
            "feature_name",
            "is_enabled",
            "quota_limit",
            "quota_period",
            "params_json",
            "display_summary",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "tenant",
            "level_name",
            "level_code",
            "level_order",
            "feature_code",
            "feature_name",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        app = attrs.get("application") or getattr(self.instance, "application", None)
        lvl = attrs.get("level") or getattr(self.instance, "level", None)
        feat = attrs.get("feature") or getattr(self.instance, "feature", None)
        _validate_app_tenant_match(self.context, app)
        if lvl and app and int(lvl.application_id) != int(app.id):
            raise serializers.ValidationError({"level": "等级不属于当前应用"})
        if feat and app and int(feat.application_id) != int(app.id):
            raise serializers.ValidationError({"feature": "能力不属于当前应用"})
        return attrs


class AppLevelEntitlementBatchSerializer(serializers.Serializer):
    application = serializers.PrimaryKeyRelatedField(queryset=Application.objects.filter(is_deleted=False))
    items = serializers.ListField(child=serializers.DictField(), allow_empty=False)


class AppVipTagSerializer(serializers.ModelSerializer):
    """App-scoped UserTypeTag (VIP / Identity Tag) serializer."""

    application_name = serializers.CharField(source="application.name", read_only=True, default=None)
    tag_icon_url = serializers.SerializerMethodField()

    class Meta:
        model = UserTypeTag
        fields = [
            "id",
            "tenant",
            "application",
            "application_name",
            "scope_key",
            "tag_name",
            "tag_code",
            "tag_type",
            "tag_color",
            "tag_icon",
            "tag_icon_url",
            "tag_description",
            "permission_modifiers",
            "quota_modifiers",
            "feature_grants_json",
            "points_multiplier",
            "price_config",
            "default_duration_days",
            "max_duration_days",
            "tag_level",
            "is_active",
            "is_assignable",
            "requires_payment",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "tenant", "scope_key", "application_name", "tag_icon_url", "created_at", "updated_at"]

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_tag_icon_url(self, obj):
        if not obj.tag_icon:
            return None
        if obj.tag_icon.startswith(("http://", "https://")):
            return obj.tag_icon
        request = self.context.get("request")
        icon_path = obj.tag_icon if obj.tag_icon.startswith("/") else f"/media/{obj.tag_icon}"
        return request.build_absolute_uri(icon_path) if request else icon_path

    def validate(self, attrs):
        app = attrs.get("application") or getattr(self.instance, "application", None)
        _validate_app_tenant_match(self.context, app)
        grants = attrs.get("feature_grants_json")
        if grants is not None and not isinstance(grants, list):
            raise serializers.ValidationError({"feature_grants_json": "必须是数组列表格式"})
        return attrs


class AppVipTagCloneTemplateSerializer(serializers.Serializer):
    application = serializers.PrimaryKeyRelatedField(queryset=Application.objects.filter(is_deleted=False))
    template_tag_id = serializers.IntegerField(min_value=1)
    tag_code = serializers.CharField(max_length=40, required=False, allow_blank=True)
    tag_name = serializers.CharField(max_length=50, required=False, allow_blank=True)


class AppMemberVipTagSerializer(serializers.ModelSerializer):
    """App-scoped member VIP tag assignment serializer."""

    application_name = serializers.CharField(source="application.name", read_only=True, default=None)
    member_username = serializers.CharField(source="member.username", read_only=True)
    member_email = serializers.CharField(source="member.email", read_only=True)
    tag_name = serializers.CharField(source="tag.tag_name", read_only=True)
    tag_code = serializers.CharField(source="tag.tag_code", read_only=True)
    tag_type = serializers.CharField(source="tag.tag_type", read_only=True)
    tag_color = serializers.CharField(source="tag.tag_color", read_only=True)
    days_remaining = serializers.SerializerMethodField()

    class Meta:
        model = TenantUserTypeTag
        fields = [
            "id",
            "tenant",
            "application",
            "application_name",
            "scope_key",
            "app_account",
            "member",
            "member_username",
            "member_email",
            "tag",
            "tag_name",
            "tag_code",
            "tag_type",
            "tag_color",
            "granted_at",
            "granted_by_id",
            "grant_reason",
            "grant_method",
            "expires_at",
            "original_duration_days",
            "extended_days",
            "renewal_count",
            "is_active",
            "status",
            "notes",
            "days_remaining",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_days_remaining(self, obj):
        st = obj.calculate_vip_status()
        return st.get("days_remaining")


class AppMemberVipGrantSerializer(serializers.Serializer):
    application = serializers.PrimaryKeyRelatedField(queryset=Application.objects.filter(is_deleted=False))
    member = serializers.PrimaryKeyRelatedField(queryset=Member.objects.filter(is_deleted=False))
    tag = serializers.PrimaryKeyRelatedField(queryset=UserTypeTag.objects.filter(is_active=True))
    duration_days = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    grant_method = serializers.ChoiceField(choices=TenantUserTypeTag.GRANT_METHOD_CHOICES, default="manual")
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class AppMemberVipRenewSerializer(serializers.Serializer):
    duration_days = serializers.IntegerField(min_value=1)
    renewal_method = serializers.ChoiceField(choices=["manual", "auto"], default="manual")
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class AppAchievementDefinitionSerializer(serializers.ModelSerializer):
    application_name = serializers.CharField(source="application.name", read_only=True)
    icon_url = serializers.SerializerMethodField()

    class Meta:
        model = AppAchievementDefinition
        fields = [
            "id",
            "tenant",
            "application",
            "application_name",
            "code",
            "name",
            "description",
            "icon",
            "icon_url",
            "badge_color",
            "category",
            "rule_type",
            "trigger_event_type",
            "trigger_filter_json",
            "target_value",
            "is_repeatable",
            "max_completions",
            "reward_points",
            "entitlement_grants_json",
            "is_hidden",
            "is_active",
            "sort_order",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "tenant", "application_name", "icon_url", "created_at", "updated_at"]

    def validate(self, attrs):
        _validate_app_tenant_match(self.context, attrs.get("application"))
        grants = attrs.get("entitlement_grants_json")
        if grants is not None and not isinstance(grants, list):
            raise serializers.ValidationError({"entitlement_grants_json": "必须是数组列表格式"})
        return attrs

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_icon_url(self, obj):
        if not obj.icon:
            return None
        if obj.icon.startswith(("http://", "https://")):
            return obj.icon
        request = self.context.get("request")
        icon_path = obj.icon if obj.icon.startswith("/") else f"/media/{obj.icon}"
        return request.build_absolute_uri(icon_path) if request else icon_path


class MemberAppAchievementSerializer(serializers.ModelSerializer):
    member_username = serializers.CharField(source="member.username", read_only=True)
    member_email = serializers.CharField(source="member.email", read_only=True)
    achievement_code = serializers.CharField(source="achievement.code", read_only=True)
    achievement_name = serializers.CharField(source="achievement.name", read_only=True)
    target_value = serializers.IntegerField(source="achievement.target_value", read_only=True)
    badge_color = serializers.CharField(source="achievement.badge_color", read_only=True)
    reward_points = serializers.IntegerField(source="achievement.reward_points", read_only=True)

    class Meta:
        model = MemberAppAchievement
        fields = [
            "id",
            "tenant",
            "application",
            "member",
            "member_username",
            "member_email",
            "app_account",
            "achievement",
            "achievement_code",
            "achievement_name",
            "target_value",
            "badge_color",
            "reward_points",
            "status",
            "current_value",
            "completion_count",
            "first_unlocked_at",
            "last_unlocked_at",
            "reward_claimed",
            "reward_claimed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ManualAwardAchievementSerializer(serializers.Serializer):
    application = serializers.PrimaryKeyRelatedField(queryset=Application.objects.filter(is_deleted=False))
    member = serializers.PrimaryKeyRelatedField(queryset=Member.objects.filter(is_deleted=False))
    achievement = serializers.PrimaryKeyRelatedField(queryset=AppAchievementDefinition.objects.filter(is_active=True))
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="管理员手动颁发")


class AppPointsRuleSerializer(serializers.ModelSerializer):
    application_name = serializers.CharField(source="application.name", read_only=True)

    class Meta:
        model = AppPointsRule
        fields = [
            "id",
            "tenant",
            "application",
            "application_name",
            "rule_code",
            "name",
            "event_type",
            "event_filter_json",
            "points_delta",
            "apply_multiplier",
            "max_times_per_day",
            "max_times_total",
            "daily_points_cap",
            "dedup_by_target",
            "min_level_order",
            "valid_from",
            "valid_until",
            "priority",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "tenant", "application_name", "created_at", "updated_at"]

    def validate(self, attrs):
        _validate_app_tenant_match(self.context, attrs.get("application"))
        return attrs


class MemberAppEntitlementGrantSerializer(serializers.ModelSerializer):
    member_username = serializers.CharField(source="member.username", read_only=True)
    feature_code = serializers.CharField(source="feature.feature_code", read_only=True)
    feature_name = serializers.CharField(source="feature.feature_name", read_only=True)

    class Meta:
        model = MemberAppEntitlementGrant
        fields = [
            "id",
            "tenant",
            "application",
            "member",
            "member_username",
            "app_account",
            "feature",
            "feature_code",
            "feature_name",
            "source_type",
            "source_key",
            "grant_mode",
            "quota_value",
            "quota_period",
            "params_json",
            "effective_from",
            "expires_at",
            "status",
            "granted_by_id",
            "reason",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "tenant",
            "app_account",
            "member_username",
            "feature_code",
            "feature_name",
            "granted_by_id",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        app = attrs.get("application") or getattr(self.instance, "application", None)
        feat = attrs.get("feature") or getattr(self.instance, "feature", None)
        _validate_app_tenant_match(self.context, app)
        if feat and app and int(feat.application_id) != int(app.id):
            raise serializers.ValidationError({"feature": "能力不属于当前应用"})
        return attrs


class MemberAppQuotaUsageSerializer(serializers.ModelSerializer):
    member_username = serializers.CharField(source="member.username", read_only=True)
    member_email = serializers.CharField(source="member.email", read_only=True)
    bucket_label = serializers.SerializerMethodField()

    class Meta:
        model = MemberAppQuotaUsage
        fields = [
            "id",
            "tenant",
            "application",
            "member",
            "member_username",
            "member_email",
            "bucket_key",
            "bucket_label",
            "period_type",
            "period_key",
            "used_count",
            "used_points",
            "last_used_at",
            "created_at",
        ]
        read_only_fields = fields

    @extend_schema_field(serializers.CharField())
    def get_bucket_label(self, obj):
        if obj.bucket_key.startswith("feat:"):
            fid = obj.bucket_key.split(":", 1)[1]
            feat = AppFeatureDefinition.objects.filter(id=fid).values_list("feature_name", flat=True).first()
            return f"能力: {feat}" if feat else obj.bucket_key
        if obj.bucket_key.startswith("rule:"):
            rid = obj.bucket_key.split(":", 1)[1]
            rule = AppPointsRule.objects.filter(id=rid).values_list("name", flat=True).first()
            return f"规则: {rule}" if rule else obj.bucket_key
        return obj.bucket_key


class EntitlementSimulateSerializer(serializers.Serializer):
    application = serializers.PrimaryKeyRelatedField(queryset=Application.objects.filter(is_deleted=False))
    level_id = serializers.IntegerField(required=False, allow_null=True)
    vip_tag_ids = serializers.ListField(child=serializers.IntegerField(), required=False, default=list)
    grant_overrides = serializers.ListField(child=serializers.DictField(), required=False, default=list)


class MemberEventReportSerializer(serializers.Serializer):
    event_type = serializers.CharField(max_length=64)
    target_type = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    target_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    idempotency_key = serializers.CharField(max_length=128)
    payload = serializers.DictField(required=False, default=dict)


class MemberEntitlementCheckSerializer(serializers.Serializer):
    feature_code = serializers.CharField(max_length=64)
    resource_type = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    resource_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    amount = serializers.IntegerField(min_value=1, default=1)
    consume = serializers.BooleanField(default=True)
