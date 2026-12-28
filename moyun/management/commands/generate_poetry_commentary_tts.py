from django.core.management.base import BaseCommand, CommandError
from moyun.models import ReadingWork
from moyun.services.tenant import get_moyun_tenant
from moyun.services.tts_service import (
    WORK_COMMENTARY_CHAPTER_KEYS,
    generate_work_commentary_tts,
)


class Command(BaseCommand):
    help = "Generate bilingual 3-chapter audio commentary MP3s for MOYUN poetry/ci ReadingWork entries."

    def add_arguments(self, parser):
        parser.add_argument("--slug", action="append", help="ReadingWork slug (repeatable).")
        parser.add_argument("--all", action="store_true", help="Process all poetry works with commentary_scripts_json.")
        parser.add_argument("--lang", choices=("en", "zh", "both"), default="both")
        parser.add_argument("--chapter", choices=WORK_COMMENTARY_CHAPTER_KEYS, default=None)
        parser.add_argument("--force", action="store_true")

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        slugs = options.get("slug") or []
        if not slugs and not options.get("all"):
            raise CommandError("Specify --slug <slug> or --all.")
        qs = ReadingWork.objects.filter(tenant=tenant, channel="poetry")
        if slugs:
            qs = qs.filter(slug__in=slugs)
        works = [w for w in qs.order_by("sort_order", "slug") if w.commentary_scripts_json]
        if not works:
            raise CommandError("No matching poetry works with commentary_scripts_json found.")

        langs = ("en", "zh") if options["lang"] == "both" else (options["lang"],)
        ch_keys = [options["chapter"]] if options.get("chapter") else None

        total_gen = 0
        total_skip = 0
        for w in works:
            self.stdout.write(f"[commentary-tts] {w.tradition}/{w.slug} ({w.title_hans}) langs={langs} ...")
            summary = generate_work_commentary_tts(
                w,
                langs=langs,
                chapter_keys=ch_keys,
                force=bool(options.get("force")),
                promote_if_published=True,
            )
            total_gen += summary["generated"]
            total_skip += summary["skipped"]
            dur_str = ", ".join(f"{k}={v}ms" for k, v in sorted(summary["durations_ms"].items()))
            self.stdout.write(
                self.style.SUCCESS(
                    f"[done] {w.slug}: generated={summary['generated']} skipped={summary['skipped']} ({dur_str or 'cached'})"
                )
            )
        self.stdout.write(
            self.style.SUCCESS(f"Commentary TTS batch finished: generated={total_gen}, skipped={total_skip}.")
        )
