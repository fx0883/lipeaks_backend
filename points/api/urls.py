# points/api/urls.py
"""
多租户多应用积分、等级、成就、权益与VIP系统API路由配置
"""

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from points.api.growth_views import (
    AppAchievementDefinitionViewSet,
    AppFeatureDefinitionViewSet,
    AppGrowthConfigViewSet,
    AppLevelEntitlementViewSet,
    AppMemberVipTagViewSet,
    AppPointsRuleViewSet,
    AppVipTagViewSet,
    MemberAppAchievementViewSet,
    MemberAppEntitlementGrantViewSet,
    MemberAppQuotaUsageViewSet,
    MemberGrowthAchievementsView,
    MemberGrowthEntitlementCheckView,
    MemberGrowthEntitlementsView,
    MemberGrowthEventReportView,
    MemberGrowthOverviewView,
)
from points.api.views import (
    ApplicationUserLevelViewSet,
    AppUserPointsAccountViewSet,
    CheckinConfigViewSet,
    MemberCheckinViewSet,
    PointsStatisticsViewSet,
    TenantUserPointsViewSet,
    TenantUserProfileViewSet,
    TenantUserTypeTagViewSet,
    UserCheckinRecordViewSet,
    UserCheckinStreakViewSet,
    UserLevelViewSet,
    UserTypeTagViewSet,
)

router = DefaultRouter()

# Legacy & Core Points / Level / Checkin endpoints
router.register(r'user-levels', UserLevelViewSet, basename='user-levels')
router.register(r'user-type-tags', UserTypeTagViewSet, basename='user-type-tags')
router.register(r'profiles', TenantUserProfileViewSet, basename='tenant-user-profiles')
router.register(r'points-records', TenantUserPointsViewSet, basename='tenant-user-points')
router.register(r'vip-tags', TenantUserTypeTagViewSet, basename='tenant-user-type-tags')
router.register(r'statistics', PointsStatisticsViewSet, basename='points-statistics')
router.register(r'app-levels', ApplicationUserLevelViewSet, basename='app-levels')
router.register(r'app-accounts', AppUserPointsAccountViewSet, basename='app-accounts')
router.register(r'checkin-configs', CheckinConfigViewSet, basename='checkin-configs')
router.register(r'checkin-streaks', UserCheckinStreakViewSet, basename='checkin-streaks')
router.register(r'checkin-records', UserCheckinRecordViewSet, basename='checkin-records')
router.register(r'checkin', MemberCheckinViewSet, basename='checkin')

# New Multi-App Growth, Entitlement, Achievement, Rule, Quota & App-Scoped VIP endpoints
router.register(r'growth-configs', AppGrowthConfigViewSet, basename='growth-configs')
router.register(r'app-features', AppFeatureDefinitionViewSet, basename='app-features')
router.register(r'app-level-entitlements', AppLevelEntitlementViewSet, basename='app-level-entitlements')
router.register(r'app-vip-tags', AppVipTagViewSet, basename='app-vip-tags')
router.register(r'app-member-vip-tags', AppMemberVipTagViewSet, basename='app-member-vip-tags')
router.register(r'app-achievements', AppAchievementDefinitionViewSet, basename='app-achievements')
router.register(r'app-member-achievements', MemberAppAchievementViewSet, basename='app-member-achievements')
router.register(r'app-points-rules', AppPointsRuleViewSet, basename='app-points-rules')
router.register(r'app-entitlement-grants', MemberAppEntitlementGrantViewSet, basename='app-entitlement-grants')
router.register(r'app-quota-usages', MemberAppQuotaUsageViewSet, basename='app-quota-usages')

urlpatterns = [
    path('my/overview/', MemberGrowthOverviewView.as_view(), name='my-growth-overview'),
    path('my/entitlements/', MemberGrowthEntitlementsView.as_view(), name='my-growth-entitlements'),
    path('my/entitlements/check/', MemberGrowthEntitlementCheckView.as_view(), name='my-growth-entitlements-check'),
    path('my/achievements/', MemberGrowthAchievementsView.as_view(), name='my-growth-achievements'),
    path('my/events/', MemberGrowthEventReportView.as_view(), name='my-growth-events'),
    path('', include(router.urls)),
]

app_name = 'points-api'
