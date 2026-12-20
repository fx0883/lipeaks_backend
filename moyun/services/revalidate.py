import logging
import requests
from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)


def post_revalidate_webhook(tags: list[str]) -> None:
    url = f"{settings.MOYUN_WEB_INTERNAL_URL.rstrip('/')}/api/revalidate/"
    headers = {
        "X-Moyun-Revalidate-Secret": settings.MOYUN_REVALIDATE_SECRET,
        "Content-Type": "application/json",
    }
    resp = requests.post(url, json={"tags": sorted(set(tags))}, headers=headers, timeout=5)
    resp.raise_for_status()


def schedule_revalidate(tags: list[str]) -> None:
    unique_tags = sorted(set(t for t in tags if t))
    if not unique_tags:
        return

    def _dispatch():
        from moyun.tasks import send_revalidate_webhook
        try:
            send_revalidate_webhook.delay(unique_tags)
        except Exception as exc:
            logger.warning("Failed to enqueue revalidate webhook (%s): %s", unique_tags, exc)

    transaction.on_commit(_dispatch)
