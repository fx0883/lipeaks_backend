# points/api/growth_views.py
"""
Standard REST API ViewSets & Member APIViews for the multi-tenant, multi-application
Growth, Entitlement, Achievement, Points Rule, Quota Usage, and App-Scoped VIP system.

Every ViewSet inherits `AppTenantModelViewSet` (subclass of `common.viewsets.TenantModelViewSet`).
Every Member APIView inherits `AppTenantApiView` (subclass of `common.views.TenantApiView`).
Every response strictly conforms to the project standard `{success, code, message, data}`.
"""
import uuid

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import filters, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from applications.models import Application
from common.exceptions import PointsException, VipTagException
from common.utils.application_header import resolve_application
from points.api.base import AppTenantApiView, AppTenantModelViewSet
from points.api.growth_serializers import (
    AppAchievementDefinitionSerializer,
    AppFeatureDefinitionSerializer,
    AppGrowthConfigSerializer,
    AppLevelEntitlementBatchSerializer,
    AppLevelEntitlementSerializer,
    AppMemberVipGrantSerializer,
    AppMemberVipRenewSerializer,
    AppMemberVipTagSerializer,
    AppPointsRuleSerializer,
    AppVipTagCloneTemplateSerializer,
    AppVipTagSerializer,
    EntitlementSimulateSerializer,
    ManualAwardAchievementSerializer,
    MemberAppAchievementSerializer,
    MemberAppEntitlementGrantSerializer,
    MemberAppQuotaUsageSerializer,
    MemberEntitlementCheckSerializer,
    MemberEventReportSerializer,
)
from points.api.permissions import (
    AppGrowthAdminPermission,
    IsActiveMemberForTenant,
    get_user_managed_app_roles,
    is_super_admin_user,
    is_tenant_owner_user,
)
from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    AppGrowthConfig,
    ApplicationUserLevel,
    AppLevelEntitlement,
    AppPointsRule,
    AppUserPointsAccount,
    MemberAppAchievement,
    MemberAppEntitlementGrant,
    MemberAppQuotaUsage,
    TenantUserTypeTag,
    UserTypeTag,
)
from points.services.achievement_engine import AchievementEngine
from points.services.app_points_ledger import AppPointsLedgerService
from points.services.blueprint_service import BlueprintService
from points.services.checkin_service import CheckinService
from points.services.entitlement_resolver import EntitlementResolver
from points.services.growth_clock import AppGrowthClock
from points.services.growth_events import GrowthEventService
from points.services.quota_service import QuotaService
from points.services.vip_service import VipExpirationService
from tenants.models import Tenant
from users.models import Member


class AppGrowthConfigViewSet(AppTenantModelViewSet):
    """Per-application master growth configuration, blueprints, clone & simulator."""

    queryset = AppGrowthConfig.objects.select_related("tenant", "application")
    serializer_class = AppGrowthConfigSerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ["application", "is_growth_enabled", "blueprint_code"]
    ordering_fields = ["updated_at", "created_at"]
    ordering = ["-updated_at"]

    def _get_or_init_app_and_tenant(self, request, app_id: int):
        app = Application.objects.select_related("tenant").filter(id=app_id, is_deleted=False).first()
        if not app:
            raise ValidationError({"application": "应用不存在"})
        tenant_id = self._resolve_read_tenant_id()
        if tenant_id is not None and int(app.tenant_id) != int(tenant_id):
            raise ValidationError({"application": "应用不属于当前租户"})
        return app.tenant, app

    @extend_schema(summary="按应用获取或初始化成长总配置", tags=["成长与权益"])
    @action(detail=False, methods=["get"], url_path="by-app")
    def by_app(self, request):
        app_id = self._get_query_application_id()
        if not app_id:
            raise ValidationError({"application_id": "请提供 application_id"})
        tenant, app = self._get_or_init_app_and_tenant(request, app_id)
        if not (is_super_admin_user(request.user) or is_tenant_owner_user(request.user)):
            if app.id not in get_user_managed_app_roles(request.user):
                raise PermissionDenied("您没有该应用的查看权限")
        cfg, _ = AppGrowthConfig.objects.get_or_create(
            application=app,
            defaults={
                "tenant": tenant,
                "is_growth_enabled": False,
                "timezone": "Asia/Shanghai",
                "level_calc_mode": "total_points",
                "accept_tenant_vip_tags": False,
            },
        )
        return self.success_response(self.get_serializer(cfg).data)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        inst = serializer.instance
        AppGrowthClock.bump_config_version(inst.tenant_id, inst.application_id)

    @extend_schema(summary="列出预置行业蓝图", tags=["成长与权益"])
    @action(detail=False, methods=["get"], url_path="blueprints")
    def blueprints(self, request):
        return self.success_response(BlueprintService.list_blueprints())

    @extend_schema(summary="一键应用行业蓝图到应用", tags=["成长与权益"])
    @action(detail=False, methods=["post"], url_path="apply-blueprint")
    def apply_blueprint(self, request):
        app_id = request.data.get("application_id") or request.data.get("application")
        bp_code = request.data.get("blueprint_code")
        enable_growth = bool(request.data.get("enable_growth", True))
        if not app_id or not bp_code:
            raise ValidationError({"detail": "必须提供 application 和 blueprint_code"})
        tenant, app = self._get_or_init_app_and_tenant(request, int(app_id))
        self._verify_app_write_access(app, tenant.id, require_admin_role=True)
        result = BlueprintService.apply_blueprint(tenant, app, str(bp_code), enable_growth=enable_growth)
        return self.success_response(result, message="蓝图应用成功")

    @extend_schema(summary="从同租户其他应用克隆成长配置", tags=["成长与权益"])
    @action(detail=False, methods=["post"], url_path="clone-from")
    def clone_from(self, request):
        source_id = request.data.get("source_application_id")
        target_id = request.data.get("target_application_id") or request.data.get("application")
        if not source_id or not target_id:
            raise ValidationError({"detail": "必须提供 source_application_id 和 target_application_id"})
        tenant_s, src_app = self._get_or_init_app_and_tenant(request, int(source_id))
        tenant_t, dst_app = self._get_or_init_app_and_tenant(request, int(target_id))
        if tenant_s.id != tenant_t.id:
            raise PermissionDenied("不支持跨租户克隆应用配置")
        self._verify_app_write_access(dst_app, tenant_t.id, require_admin_role=True)
        result = BlueprintService.clone_from_application(tenant_t, src_app, dst_app)
        return self.success_response(result, message="配置克隆成功")

    @extend_schema(summary="导出应用成长与权益配置JSON", tags=["成长与权益"])
    @action(detail=False, methods=["get"], url_path="export")
    def export(self, request):
        app_id = self._get_query_application_id()
        if not app_id:
            raise ValidationError({"application_id": "请提供 application_id"})
        tenant, app = self._get_or_init_app_and_tenant(request, app_id)
        return self.success_response(BlueprintService.export_config(tenant, app))

    @extend_schema(summary="导入应用成长与权益配置JSON", tags=["成长与权益"])
    @action(detail=False, methods=["post"], url_path="import-config")
    def import_config(self, request):
        app_id = request.data.get("application_id") or request.data.get("application")
        payload = request.data.get("config") or request.data.get("payload")
        if not app_id or not isinstance(payload, dict):
            raise ValidationError({"detail": "必须提供 application 和 config JSON"})
        tenant, app = self._get_or_init_app_and_tenant(request, int(app_id))
        self._verify_app_write_access(app, tenant.id, require_admin_role=True)
        result = BlueprintService.apply_payload(tenant, app, payload)
        return self.success_response(result, message="配置导入成功")

    @extend_schema(request=EntitlementSimulateSerializer, summary="权益效果模拟器", tags=["成长与权益"])
    @action(detail=False, methods=["post"], url_path="simulate")
    def simulate(self, request):
        ser = EntitlementSimulateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        app = ser.validated_data["application"]
        tenant_id = self._resolve_read_tenant_id()
        if tenant_id is not None and int(app.tenant_id) != int(tenant_id):
            raise ValidationError({"application": "应用不属于当前租户"})
        result = EntitlementResolver.simulate(
            app.tenant,
            app,
            level_id=ser.validated_data.get("level_id"),
            vip_tag_ids=ser.validated_data.get("vip_tag_ids") or [],
            grant_overrides=ser.validated_data.get("grant_overrides") or [],
        )
        return self.success_response(result)


class AppFeatureDefinitionViewSet(AppTenantModelViewSet):
    """Per-application feature/capability dictionary CRUD."""

    queryset = AppFeatureDefinition.objects.select_related("tenant", "application")
    serializer_class = AppFeatureDefinitionSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "category", "feature_type", "is_active"]
    search_fields = ["feature_code", "feature_name", "description"]
    ordering_fields = ["sort_order", "id", "created_at"]
    ordering = ["sort_order", "id"]

    def perform_create(self, serializer):
        super().perform_create(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_destroy(self, instance):
        tid, aid = instance.tenant_id, instance.application_id
        super().perform_destroy(instance)
        AppGrowthClock.bump_config_version(tid, aid)


class AppLevelEntitlementViewSet(AppTenantModelViewSet):
    """Level x Feature entitlement matrix CRUD & atomic batch save."""

    queryset = AppLevelEntitlement.objects.select_related("tenant", "application", "level", "feature")
    serializer_class = AppLevelEntitlementSerializer
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ["application", "level", "feature", "is_enabled"]
    ordering = ["level__level_order", "feature__sort_order"]

    def perform_create(self, serializer):
        super().perform_create(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    @extend_schema(request=AppLevelEntitlementBatchSerializer, summary="批量保存等级权益矩阵", tags=["成长与权益"])
    @action(detail=False, methods=["post"], url_path="batch-save")
    def batch_save(self, request):
        ser = AppLevelEntitlementBatchSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        app = ser.validated_data["application"]
        tenant_id = self._effective_tenant_id_for_write()
        self._verify_app_write_access(app, tenant_id, require_admin_role=False)

        saved = 0
        with transaction.atomic():
            for row in ser.validated_data["items"]:
                lvl_id = row.get("level") or row.get("level_id")
                feat_id = row.get("feature") or row.get("feature_id")
                if not lvl_id or not feat_id:
                    continue
                lvl = ApplicationUserLevel.objects.filter(id=lvl_id, application=app).first()
                feat = AppFeatureDefinition.objects.filter(id=feat_id, application=app).first()
                if not lvl or not feat:
                    raise ValidationError({"items": "等级或能力不存在于当前应用中"})
                AppLevelEntitlement.objects.update_or_create(
                    level=lvl,
                    feature=feat,
                    defaults={
                        "tenant_id": tenant_id,
                        "application": app,
                        "is_enabled": bool(row.get("is_enabled", False)),
                        "quota_limit": row.get("quota_limit"),
                        "quota_period": row.get("quota_period") or None,
                        "params_json": row.get("params_json") or {},
                        "display_summary": row.get("display_summary", ""),
                    },
                )
                saved += 1
        ver = AppGrowthClock.bump_config_version(tenant_id, app.id)
        return self.success_response({"saved": saved, "config_version": ver}, message="权益矩阵保存成功")


class AppVipTagViewSet(AppTenantModelViewSet):
    """
    Application-scoped VIP & identity tag definitions CRUD.
    Keeps the 5 global preset tags (`scope_key='global'`) read-only as templates
    that any application can clone and customize independently.
    """

    queryset = UserTypeTag.objects.select_related("tenant", "application")
    serializer_class = AppVipTagSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "tag_type", "is_active", "is_assignable", "requires_payment"]
    search_fields = ["tag_name", "tag_code", "tag_description"]
    ordering_fields = ["tag_level", "created_at"]
    ordering = ["-tag_level", "id"]

    def get_queryset(self):
        # Strictly return app-scoped tags (never mix global templates into app tag CRUD list)
        qs = super().get_queryset().filter(application__isnull=False)
        return qs

    @extend_schema(summary="获取全局预置VIP标签模板", tags=["应用VIP标签"])
    @action(detail=False, methods=["get"], url_path="global-templates")
    def global_templates(self, request):
        templates = UserTypeTag.objects.filter(scope_key="global", tenant__isnull=True, application__isnull=True)
        return self.success_response(self.get_serializer(templates, many=True).data)

    @extend_schema(request=AppVipTagCloneTemplateSerializer, summary="从全局模板复制VIP标签到当前应用", tags=["应用VIP标签"])
    @action(detail=False, methods=["post"], url_path="clone-from-template")
    def clone_from_template(self, request):
        ser = AppVipTagCloneTemplateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        app = ser.validated_data["application"]
        tenant_id = self._effective_tenant_id_for_write()
        self._verify_app_write_access(app, tenant_id, require_admin_role=False)

        tpl = UserTypeTag.objects.filter(
            id=ser.validated_data["template_tag_id"], scope_key="global"
        ).first()
        if not tpl:
            raise VipTagException(detail="未找到指定的全局 VIP 模板")

        tag_code = (ser.validated_data.get("tag_code") or tpl.tag_code).strip()[:40]
        tag_name = (ser.validated_data.get("tag_name") or f"{app.name}-{tpl.tag_name}").strip()[:50]
        scope_key = f"t{tenant_id}:a{app.id}"
        tag, created = UserTypeTag.objects.get_or_create(
            scope_key=scope_key,
            tag_code=tag_code,
            defaults={
                "tenant_id": tenant_id,
                "application": app,
                "tag_name": tag_name,
                "tag_type": tpl.tag_type,
                "tag_color": tpl.tag_color,
                "tag_icon": tpl.tag_icon,
                "tag_description": tpl.tag_description,
                "permission_modifiers": tpl.permission_modifiers or {},
                "quota_modifiers": tpl.quota_modifiers or {},
                "feature_grants_json": [],
                "points_multiplier": tpl.points_multiplier or 1,
                "price_config": tpl.price_config or {},
                "default_duration_days": tpl.default_duration_days or 30,
                "max_duration_days": tpl.max_duration_days,
                "tag_level": tpl.tag_level,
                "is_active": True,
                "is_assignable": True,
                "requires_payment": tpl.requires_payment,
            },
        )
        AppGrowthClock.bump_config_version(tenant_id, app.id)
        return self.success_response(
            self.get_serializer(tag).data,
            message="已复制到当前应用" if created else "该标签编码已在当前应用存在",
            status_code=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    def perform_create(self, serializer):
        super().perform_create(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_update(self, serializer):
        if serializer.instance.scope_key == "global" and not is_super_admin_user(self.request.user):
            raise PermissionDenied("非超级管理员不可修改全局 VIP 模板")
        super().perform_update(serializer)
        if serializer.instance.application_id:
            AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_destroy(self, instance):
        if instance.scope_key == "global" and not is_super_admin_user(self.request.user):
            raise PermissionDenied("非超级管理员不可删除全局 VIP 模板")
        tid, aid = instance.tenant_id, instance.application_id
        super().perform_destroy(instance)
        if aid:
            AppGrowthClock.bump_config_version(tid, aid)


class AppMemberVipTagViewSet(AppTenantModelViewSet):
    """Application-scoped member VIP tag assignments (list, grant, renew, revoke)."""

    queryset = TenantUserTypeTag.objects.select_related("tenant", "application", "member", "tag")
    serializer_class = AppMemberVipTagSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "member", "tag", "status", "is_active"]
    search_fields = ["member__username", "member__email", "tag__tag_name", "tag__tag_code"]
    ordering_fields = ["granted_at", "expires_at", "created_at"]
    ordering = ["-granted_at"]
    admin_only_actions = ("grant", "renew", "revoke", "destroy")

    def get_queryset(self):
        return super().get_queryset().filter(application__isnull=False)

    @extend_schema(request=AppMemberVipGrantSerializer, summary="向成员授予应用VIP标签", tags=["应用VIP标签"])
    @action(detail=False, methods=["post"], url_path="grant")
    def grant(self, request):
        ser = AppMemberVipGrantSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        app = ser.validated_data["application"]
        member = ser.validated_data["member"]
        tag = ser.validated_data["tag"]
        tenant_id = self._effective_tenant_id_for_write()
        self._verify_app_write_access(app, tenant_id, require_admin_role=True)
        if int(member.tenant_id) != int(tenant_id):
            raise ValidationError({"member": "成员不属于当前租户"})
        assignment = VipExpirationService.grant_app_vip_tag(
            tenant=app.tenant,
            application=app,
            member=member,
            tag=tag,
            duration_days=ser.validated_data.get("duration_days"),
            grant_method=ser.validated_data.get("grant_method", "manual"),
            reason=ser.validated_data.get("reason", ""),
            operator_id=request.user.id,
        )
        return self.success_response(
            AppMemberVipTagSerializer(assignment, context={"request": request}).data,
            message=f"已授予应用 VIP 标签「{tag.tag_name}」",
            status_code=status.HTTP_201_CREATED,
        )

    @extend_schema(request=AppMemberVipRenewSerializer, summary="续期应用VIP标签", tags=["应用VIP标签"])
    @action(detail=True, methods=["post"], url_path="renew")
    def renew(self, request, pk=None):
        assignment = self.get_object()
        self._verify_tenant_ownership(assignment)
        ser = AppMemberVipRenewSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        updated = VipExpirationService.renew_app_vip_tag(
            assignment=assignment,
            duration_days=ser.validated_data["duration_days"],
            renewal_method=ser.validated_data.get("renewal_method", "manual"),
            reason=ser.validated_data.get("reason", ""),
            operator_id=request.user.id,
        )
        return self.success_response(
            AppMemberVipTagSerializer(updated, context={"request": request}).data,
            message="续期成功",
        )

    @extend_schema(summary="撤销应用VIP标签", tags=["应用VIP标签"])
    @action(detail=True, methods=["post"], url_path="revoke")
    def revoke(self, request, pk=None):
        assignment = self.get_object()
        self._verify_tenant_ownership(assignment)
        reason = request.data.get("reason", "管理员撤销")
        updated = VipExpirationService.revoke_app_vip_tag(
            assignment=assignment, reason=reason, operator_id=request.user.id
        )
        return self.success_response(
            AppMemberVipTagSerializer(updated, context={"request": request}).data,
            message="已撤销 VIP 标签",
        )


class AppAchievementDefinitionViewSet(AppTenantModelViewSet):
    """Per-application achievement rules CRUD."""

    queryset = AppAchievementDefinition.objects.select_related("tenant", "application")
    serializer_class = AppAchievementDefinitionSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "category", "rule_type", "is_active", "is_hidden"]
    search_fields = ["code", "name", "description", "trigger_event_type"]
    ordering_fields = ["sort_order", "created_at", "target_value"]
    ordering = ["sort_order", "id"]

    def perform_create(self, serializer):
        super().perform_create(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)


class MemberAppAchievementViewSet(AppTenantModelViewSet):
    """Member achievement progress query + admin manual award."""

    queryset = MemberAppAchievement.objects.select_related("tenant", "application", "member", "achievement")
    serializer_class = MemberAppAchievementSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "member", "achievement", "status"]
    search_fields = ["member__username", "member__email", "achievement__name", "achievement__code"]
    ordering_fields = ["last_unlocked_at", "current_value", "updated_at"]
    ordering = ["-updated_at"]
    admin_only_actions = ("manual_award", "destroy")
    http_method_names = ["get", "post", "head", "options"]

    @extend_schema(request=ManualAwardAchievementSerializer, summary="管理员手动颁发成就", tags=["成长与权益"])
    @action(detail=False, methods=["post"], url_path="manual-award")
    def manual_award(self, request):
        ser = ManualAwardAchievementSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        app = ser.validated_data["application"]
        member = ser.validated_data["member"]
        ach = ser.validated_data["achievement"]
        tenant_id = self._effective_tenant_id_for_write()
        self._verify_app_write_access(app, tenant_id, require_admin_role=True)
        if int(member.tenant_id) != int(tenant_id) or int(ach.application_id) != int(app.id):
            raise ValidationError({"detail": "成员或成就与当前租户/应用不匹配"})
        result = AchievementEngine.manual_award(
            app.tenant,
            app,
            member,
            ach,
            operator_id=request.user.id,
            reason=ser.validated_data.get("reason", "管理员手动颁发"),
        )
        return self.success_response(result, message=f"已颁发成就「{ach.name}」", status_code=status.HTTP_201_CREATED)


class AppPointsRuleViewSet(AppTenantModelViewSet):
    """Per-application behavior-to-points rules CRUD."""

    queryset = AppPointsRule.objects.select_related("tenant", "application")
    serializer_class = AppPointsRuleSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "event_type", "is_active"]
    search_fields = ["rule_code", "name", "event_type"]
    ordering_fields = ["priority", "points_delta", "created_at"]
    ordering = ["priority", "id"]

    def perform_create(self, serializer):
        super().perform_create(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)

    def perform_update(self, serializer):
        super().perform_update(serializer)
        AppGrowthClock.bump_config_version(serializer.instance.tenant_id, serializer.instance.application_id)


class MemberAppEntitlementGrantViewSet(AppTenantModelViewSet):
    """Manual/temporary entitlement grant management & revocation."""

    queryset = MemberAppEntitlementGrant.objects.select_related("tenant", "application", "member", "feature")
    serializer_class = MemberAppEntitlementGrantSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "member", "feature", "source_type", "grant_mode", "status"]
    search_fields = ["member__username", "feature__feature_name", "source_key", "reason"]
    ordering_fields = ["created_at", "expires_at"]
    ordering = ["-created_at"]
    admin_only_actions = ("create", "revoke", "destroy")

    def perform_create(self, serializer):
        app = serializer.validated_data["application"]
        member = serializer.validated_data["member"]
        tenant_id = self._effective_tenant_id_for_write()
        self._verify_app_write_access(app, tenant_id, require_admin_role=True)
        if int(member.tenant_id) != int(tenant_id):
            raise ValidationError({"member": "成员不属于当前租户"})
        _, account = AppPointsLedgerService.ensure_account(app.tenant, app, member)
        source_key = serializer.validated_data.get("source_key") or f"manual:{uuid.uuid4().hex[:12]}"
        serializer.save(
            tenant_id=tenant_id,
            app_account=account,
            source_type=serializer.validated_data.get("source_type") or "admin_manual",
            source_key=source_key,
            granted_by_id=self.request.user.id,
        )
        AppGrowthClock.bump_account_entitlement_version(account)

    @extend_schema(summary="撤销临时权益授予", tags=["成长与权益"])
    @action(detail=True, methods=["post"], url_path="revoke")
    def revoke(self, request, pk=None):
        grant = self.get_object()
        self._verify_tenant_ownership(grant)
        grant.status = "revoked"
        reason = request.data.get("reason")
        if reason:
            grant.reason = str(reason)[:255]
        grant.save(update_fields=["status", "reason", "updated_at"])
        AppGrowthClock.bump_account_entitlement_version(grant.app_account)
        return self.success_response(
            MemberAppEntitlementGrantSerializer(grant, context={"request": request}).data,
            message="已撤销权益授予",
        )


class MemberAppQuotaUsageViewSet(AppTenantModelViewSet):
    """Member quota usage inspection & admin reset."""

    queryset = MemberAppQuotaUsage.objects.select_related("tenant", "application", "member")
    serializer_class = MemberAppQuotaUsageSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["application", "member", "period_type", "period_key", "bucket_key"]
    search_fields = ["member__username", "member__email", "bucket_key", "period_key"]
    ordering_fields = ["last_used_at", "used_count", "used_points"]
    ordering = ["-last_used_at"]
    admin_only_actions = ("reset",)
    http_method_names = ["get", "post", "head", "options"]

    @extend_schema(summary="重置指定成员的周期配额", tags=["成长与权益"])
    @action(detail=True, methods=["post"], url_path="reset")
    def reset(self, request, pk=None):
        usage = self.get_object()
        self._verify_tenant_ownership(usage)
        QuotaService.reset_usage(usage)
        return self.success_response(
            MemberAppQuotaUsageSerializer(usage, context={"request": request}).data,
            message="配额已重置",
        )


# ==================== C-Side Member Growth APIs (Standard Envelope + Cache-Control: private, no-store) ====================

class _BaseMemberGrowthView(AppTenantApiView):
    permission_classes = [IsAuthenticated, IsActiveMemberForTenant]

    def finalize_response(self, request, response, *args, **kwargs):
        resp = super().finalize_response(request, response, *args, **kwargs)
        resp["Cache-Control"] = "private, no-store"
        return resp

    def _get_context(self, request):
        tenant = request.user.tenant
        app = resolve_application(request, tenant=tenant, required=True, allow_body=True, allow_query=True)
        return tenant, app, request.user


class MemberGrowthOverviewView(_BaseMemberGrowthView):
    @extend_schema(summary="获取当前成员在当前应用的成长总览", tags=["成员成长中心"])
    def get(self, request):
        tenant, app, member = self._get_context(request)
        snapshot = EntitlementResolver.resolve(tenant, app, member)
        checkin = CheckinService.get_checkin_status(member, tenant, application=app)
        unlocked_count = MemberAppAchievement.objects.filter(
            tenant=tenant, application=app, member=member, status="unlocked"
        ).count()
        total_ach = AppAchievementDefinition.objects.filter(
            tenant=tenant, application=app, is_active=True, is_hidden=False
        ).count()
        return self.success_response({
            "overview": {
                "is_growth_enabled": snapshot["is_growth_enabled"],
                "points": snapshot["points"],
                "level": snapshot["level"],
                "next_level": snapshot["next_level"],
                "active_vip_tags": snapshot["active_vip_tags"],
                "checkin": checkin,
                "achievements": {"unlocked": unlocked_count, "total": total_ach},
                "versions": snapshot["versions"],
            }
        })


class MemberGrowthEntitlementsView(_BaseMemberGrowthView):
    @extend_schema(summary="获取当前成员在当前应用的有效权益快照", tags=["成员成长中心"])
    def get(self, request):
        tenant, app, member = self._get_context(request)
        snapshot = EntitlementResolver.resolve(tenant, app, member)
        return self.success_response(snapshot)


class MemberGrowthEntitlementCheckView(_BaseMemberGrowthView):
    @extend_schema(request=MemberEntitlementCheckSerializer, summary="校验并扣减能力配额", tags=["成员成长中心"])
    def post(self, request):
        tenant, app, member = self._get_context(request)
        ser = MemberEntitlementCheckSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        res = QuotaService.check_and_consume(
            tenant,
            app,
            member,
            ser.validated_data["feature_code"],
            resource_type=ser.validated_data.get("resource_type") or None,
            resource_id=ser.validated_data.get("resource_id") or None,
            amount=ser.validated_data["amount"],
            consume=ser.validated_data["consume"],
        )
        return self.success_response(res)


class MemberGrowthAchievementsView(_BaseMemberGrowthView):
    @extend_schema(summary="获取当前成员在当前应用的成就列表", tags=["成员成长中心"])
    def get(self, request):
        tenant, app, member = self._get_context(request)
        defs = list(
            AppAchievementDefinition.objects.filter(
                tenant=tenant, application=app, is_active=True
            ).order_by("sort_order", "id")
        )
        records = {
            r.achievement_id: r
            for r in MemberAppAchievement.objects.filter(tenant=tenant, application=app, member=member)
        }
        items = []
        for d in defs:
            rec = records.get(d.id)
            if d.is_hidden and (not rec or rec.status != "unlocked"):
                continue
            icon_url = None
            if d.icon:
                if d.icon.startswith(("http://", "https://")):
                    icon_url = d.icon
                else:
                    icon_path = d.icon if d.icon.startswith("/") else f"/media/{d.icon}"
                    icon_url = request.build_absolute_uri(icon_path)
            items.append({
                "id": d.id,
                "code": d.code,
                "name": d.name,
                "description": d.description,
                "icon": d.icon,
                "icon_url": icon_url,
                "badge_color": d.badge_color,
                "category": d.category,
                "target_value": d.target_value,
                "reward_points": d.reward_points,
                "entitlement_grants": d.entitlement_grants_json or [],
                "status": rec.status if rec else "in_progress",
                "current_value": rec.current_value if rec else 0,
                "completion_count": rec.completion_count if rec else 0,
                "first_unlocked_at": rec.first_unlocked_at.isoformat() if (rec and rec.first_unlocked_at) else None,
            })
        return self.success_response({"results": items})


from rest_framework.response import Response


SERVER_ONLY_EVENT_TYPES = frozenset({
    "stratagem_studied",
    "stratagem_game_cleared",
    "stratagem_set_mastered",
})


class MemberGrowthEventReportView(_BaseMemberGrowthView):
    @extend_schema(request=MemberEventReportSerializer, summary="上报成员行为事件", tags=["成员成长中心"])
    def post(self, request):
        tenant, app, member = self._get_context(request)
        ser = MemberEventReportSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        event_type = ser.validated_data["event_type"]
        if event_type in SERVER_ONLY_EVENT_TYPES:
            return Response(
                {
                    "code": 4003,
                    "msg": f"Event type '{event_type}' can only be emitted by the server.",
                    "data": {"error_code": "SERVER_ONLY_EVENT"},
                },
                status=403,
            )
        res = GrowthEventService.emit(
            tenant=tenant,
            application=app,
            member=member,
            event_type=event_type,
            target_type=ser.validated_data.get("target_type", ""),
            target_id=ser.validated_data.get("target_id", ""),
            idempotency_key=ser.validated_data["idempotency_key"],
            payload=ser.validated_data.get("payload") or {},
        )
        return self.success_response(res)
