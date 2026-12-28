import json
import os
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError

from moyun.models import ReadingWork, ZhuyinLexiconEntry
from moyun.services.tenant import get_moyun_tenant


class Command(BaseCommand):
    help = "Export verified ZhuyinLexiconEntry rows into frontend public/data/zhuyin/<hex2>.json shards."

    def add_arguments(self, parser):
        parser.add_argument("--out-dir", required=True, help="Target public/data/zhuyin directory.")
        parser.add_argument(
            "--sync-from-works",
            action="store_true",
            help="First upsert verified zhuyin readings from all published ReadingWork chars.",
        )

    def handle(self, *args, **options):
        out_dir = os.path.abspath(options["out_dir"])
        os.makedirs(out_dir, exist_ok=True)
        tenant = get_moyun_tenant()

        synced = 0
        if options["sync_from_works"]:
            for work in ReadingWork.objects.filter(tenant=tenant, status="published"):
                for line in work.lines_json or []:
                    if not isinstance(line, dict):
                        continue
                    for ch in line.get("chars") or []:
                        if not isinstance(ch, dict):
                            continue
                        zy = (ch.get("zhuyin") or "").strip()
                        if not zy:
                            continue
                        hans = (ch.get("hans") or "").strip()
                        hant = (ch.get("hant") or "").strip()
                        for key in (hans, hant):
                            if not key or len(key) != 1:
                                continue
                            obj = ZhuyinLexiconEntry.objects.filter(tenant=tenant, char=key).first()
                            if obj is None:
                                ZhuyinLexiconEntry.objects.create(
                                    tenant=tenant,
                                    char=key,
                                    script="both" if hans == hant else ("hans" if key == hans else "hant"),
                                    primary_zhuyin=zy,
                                    readings_json=[zy],
                                    source_tag="editorial_work",
                                    lexicon_version="v2-poetry",
                                    is_verified=True,
                                )
                                synced += 1
                            elif not obj.is_verified:
                                obj.primary_zhuyin = zy
                                obj.is_verified = True
                                obj.save(update_fields=["primary_zhuyin", "is_verified", "updated_at"])
                                synced += 1

        entries = list(
            ZhuyinLexiconEntry.objects.filter(tenant=tenant, is_verified=True).order_by("char")
        )
        if not entries:
            raise CommandError("No verified ZhuyinLexiconEntry rows found.")

        shards: dict[str, dict[str, str]] = defaultdict(dict)
        for e in entries:
            ch = (e.char or "").strip()
            zy = (e.primary_zhuyin or "").strip()
            if len(ch) != 1 or not zy:
                continue
            hex_code = f"{ord(ch):04x}"
            shard_key = hex_code[:2]
            shards[shard_key][ch] = zy

        written = 0
        for shard_key, mapping in sorted(shards.items()):
            path = os.path.join(out_dir, f"{shard_key}.json")
            existing_map = {}
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as rf:
                        loaded = json.load(rf)
                        if isinstance(loaded, dict):
                            existing_map = loaded
                except Exception:
                    existing_map = {}
            merged = dict(sorted({**existing_map, **mapping}.items()))
            tmp_path = f"{path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as wf:
                json.dump(merged, wf, ensure_ascii=False, indent=2)
                wf.write("\n")
            os.replace(tmp_path, path)
            written += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Exported {written} zhuyin shard files ({len(entries)} verified entries, synced={synced}) to {out_dir}."
            )
        )
