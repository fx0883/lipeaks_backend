"""Signal handlers for the multi-tenant application-scoped points & growth system."""
import logging

from django.db.models.signals import post_delete
from django.dispatch import receiver

from points.services.member_cleanup import purge_member_growth_data

logger = logging.getLogger(__name__)


@receiver(post_delete, sender="users.Member", dispatch_uid="points_purge_member_growth_data")
def handle_member_post_delete(sender, instance, **kwargs):
    """Clean up application-scoped growth/entitlement records when a Member is hard-deleted."""
    try:
        purge_member_growth_data(instance)
    except Exception:
        logger.exception("Failed to purge growth data on Member post_delete (member_id=%s)", getattr(instance, "pk", None))
