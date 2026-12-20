import logging
import os
from django.apps import AppConfig
from django.conf import settings

logger = logging.getLogger(__name__)


class MoyunConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "moyun"
    verbose_name = "MOYUN (墨韵文心)"

    def ready(self):
        # Startup same-filesystem check (prevents EXDEV on atomic quarantine moves)
        priv_root = getattr(settings, "MOYUN_PRIVATE_MEDIA_ROOT", None)
        if not priv_root:
            return
        subdirs = ("uploads_staging", "worksheets", "exports", "quarantine", "admin_staging", "sample_packs")
        devs = set()
        for sub in subdirs:
            path = os.path.join(priv_root, sub)
            if os.path.exists(path):
                devs.add(os.stat(path).st_dev)
        if len(devs) > 1:
            logger.error(
                "MOYUN_PRIVATE_MEDIA_ROOT subdirectories span multiple devices (%s); atomic os.replace will fall back to copy+fsync.",
                devs,
            )
