import json
from django.core.management.base import BaseCommand
from moyun.constants import CONTENT_STATUS_DRAFT
from moyun.models import HanziEntry, ReadingWork, ZhuyinLexiconEntry
from moyun.services.tenant import get_moyun_tenant


class Command(BaseCommand):
    help = "Import PRD §1.3 allowlisted corpus JSON strictly as draft records."

    def add_arguments(self, parser):
        parser.add_argument("--source", required=True, help="Path to JSON corpus file.")

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        with open(options["source"], "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        w_cnt = h_cnt = z_cnt = 0
        for item in payload.get("works") or []:
            ReadingWork.objects.update_or_create(
                tenant=tenant,
                channel=item["channel"],
                slug=item["slug"],
                defaults={
                    "title_hans": item["title_hans"],
                    "title_hant": item.get("title_hant", item["title_hans"]),
                    "title_en": item.get("title_en", ""),
                    "status": CONTENT_STATUS_DRAFT,
                },
            )
            w_cnt += 1
        for item in payload.get("hanzi") or []:
            HanziEntry.objects.update_or_create(
                tenant=tenant,
                codepoint_hex=item["codepoint_hex"].lower(),
                defaults={
                    "char_hans": item["char_hans"],
                    "char_hant": item.get("char_hant", item["char_hans"]),
                    "status": CONTENT_STATUS_DRAFT,
                },
            )
            h_cnt += 1
        for item in payload.get("zhuyin") or []:
            ZhuyinLexiconEntry.objects.update_or_create(
                tenant=tenant,
                char=item["char"],
                defaults={
                    "primary_zhuyin": item["primary_zhuyin"],
                    "readings_json": item.get("readings_json", []),
                    "source_tag": "audited_moe_baseline",
                    "lexicon_version": item.get("lexicon_version", "v1"),
                    "is_verified": bool(item.get("is_verified", False)),
                },
            )
            z_cnt += 1
        self.stdout.write(self.style.SUCCESS(f"Imported draft corpus: {w_cnt} works, {h_cnt} hanzi, {z_cnt} zhuyin."))
