from django.core.management.base import BaseCommand, CommandError

from moyun.models import ReadingWork
from moyun.services.tenant import get_moyun_tenant
from moyun.services.tts_service import default_voice_for_work, generate_work_tts


class Command(BaseCommand):
    help = "Generate dual-speed MiniMax T2A V2 MP3 audio and exact line/char timings for MOYUN works."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Process all works in the MOYUN tenant.")
        parser.add_argument("--slug", type=str, help="Process a single work by slug.")
        parser.add_argument("--voice-id", type=str, default="", help="Optional MiniMax voice_id override.")
        parser.add_argument("--force", action="store_true", help="Regenerate even if both audio files already exist.")

    def handle(self, *args, **options):
        run_all = options["all"]
        slug = (options.get("slug") or "").strip()
        voice_override = (options.get("voice_id") or "").strip() or None
        force = options["force"]

        if not run_all and not slug:
            raise CommandError("Pass --all or --slug <slug>.")

        tenant = get_moyun_tenant()
        qs = ReadingWork.objects.filter(tenant=tenant).order_by("channel", "slug")
        if slug:
            qs = qs.filter(slug=slug)
        works = list(qs)
        if not works:
            raise CommandError("No matching MOYUN works found.")

        generated = 0
        skipped = 0
        for work in works:
            if not force and work.audio_normal_path and work.audio_slow_path:
                self.stdout.write(f"[skip] {work.channel}/{work.slug} already has dual-speed audio.")
                skipped += 1
                continue
            voice = voice_override or default_voice_for_work(work)
            self.stdout.write(f"[tts]  {work.channel}/{work.slug} ({work.title_hans}) voice={voice} ...")
            summary = generate_work_tts(
                work,
                voice_id=voice,
                speeds=("normal", "slow"),
                promote_if_published=True,
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"[done] {work.channel}/{work.slug} "
                    f"normal={summary.get('normal_duration_ms')}ms "
                    f"slow={summary.get('slow_duration_ms')}ms"
                )
            )
            generated += 1

        self.stdout.write(self.style.SUCCESS(f"TTS batch finished: generated={generated}, skipped={skipped}."))
