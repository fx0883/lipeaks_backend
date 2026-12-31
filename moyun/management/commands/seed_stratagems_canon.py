import json
from pathlib import Path
from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone
from moyun.constants import CONTENT_STATUS_DRAFT, CONTENT_STATUS_PUBLISHED
from moyun.models import Stratagem
from moyun.services.stratagem_validator import validate_stratagem_for_publish
from tenants.models import Tenant


class Command(BaseCommand):
    help = "Idempotently seed MOYUN Thirty-Six Stratagems canonical dataset."

    def add_arguments(self, parser):
        parser.add_argument("--wave", default="1a", choices=["1a", "1b", "all"])
        parser.add_argument("--publish", action="store_true", help="Mark valid seeded records published (skipping media file check only if --no-media-check).")
        parser.add_argument("--no-media-check", action="store_true")

    def handle(self, *args, **options):
        tenant = Tenant.objects.get(code=settings.MOYUN_TENANT_CODE)
        data_file = Path(settings.BASE_DIR) / "moyun" / "data" / "stratagems-canon-wave1.json"
        payload = json.loads(data_file.read_text(encoding="utf-8"))
        items = payload.get("stratagems", [])
        if options["wave"] in ("1a", "1b"):
            items = [x for x in items if x.get("wave") == options["wave"]]

        created = 0
        updated = 0
        for row in items:
            defaults = {
                k: v
                for k, v in row.items()
                if k not in ("slug", "wave")
            }
            obj, is_new = Stratagem.objects.update_or_create(
                tenant=tenant,
                slug=row["slug"],
                defaults=defaults,
            )
            if options["publish"]:
                errs = validate_stratagem_for_publish(
                    obj, require_media_files=not options["no_media_check"]
                )
                if errs:
                    self.stderr.write(f"Validation failed for {obj.slug}: {errs}")
                else:
                    obj.status = CONTENT_STATUS_PUBLISHED
                    obj.published_at = obj.published_at or timezone.now()
                    obj.save(update_fields=["status", "published_at", "updated_at"])
            else:
                if is_new:
                    obj.status = CONTENT_STATUS_DRAFT
                    obj.save(update_fields=["status", "updated_at"])
            if is_new:
                created += 1
            else:
                updated += 1
        self.stdout.write(
            self.style.SUCCESS(f"Seeded stratagems wave={options['wave']}: created={created}, updated={updated}")
        )
