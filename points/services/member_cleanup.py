"""Cleanup helper for member deletion (gdpr/account deletion)."""
import logging

logger = logging.getLogger(__name__)


def purge_member_growth_data(member) -> dict:
    from points.models import (
        MemberAppAchievement,
        MemberAppEntitlementGrant,
        MemberAppQuotaUsage,
        MemberAppResourceAccess,
        PointsBehaviorEvent,
        TenantUserTypeTag,
    )

    counts = {}
    for model, key in [
        (MemberAppEntitlementGrant, "grants"),
        (MemberAppAchievement, "achievements"),
        (MemberAppQuotaUsage, "quota_usages"),
        (MemberAppResourceAccess, "resource_accesses"),
        (PointsBehaviorEvent, "events"),
        (TenantUserTypeTag, "vip_tags"),
    ]:
        deleted, _ = model.objects.filter(member=member).delete()
        counts[key] = deleted
    logger.info("Purged growth data for member=%s: %s", getattr(member, "id", None), counts)
    return counts
