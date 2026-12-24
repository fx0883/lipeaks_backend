import time

from django.core.management.base import BaseCommand

from moyun.models import PinyinAudioClip
from moyun.services.tenant import get_moyun_tenant
from moyun.services.tts_service import pinyin_clip_source_hash, synthesize_pinyin_clip


class Command(BaseCommand):
    help = "Generate MiniMax T2A V2 audio clips for Pinyin & 4-tone minimal pairs with cost guardrails."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--max-clips", type=int, default=200)
        parser.add_argument("--force", action="store_true")
        parser.add_argument("--voice-id", type=str, default="Chinese (Mandarin)_News_Anchor")

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        dry_run = options["dry_run"]
        max_clips = max(0, int(options["max_clips"]))
        force = options["force"]
        voice_id = options["voice_id"].strip()

        clips = list(
            PinyinAudioClip.objects.filter(tenant=tenant).order_by("category", "canonical_syllable", "tone")[:max_clips]
        )
        generated = skipped = 0
        for clip in clips:
            h = pinyin_clip_source_hash(clip, voice_id)
            if dry_run:
                hit = (not force) and clip.source_text_hash == h and bool(clip.audio_path)
                if hit:
                    skipped += 1
                else:
                    generated += 1
                continue
            if generated > 0:
                time.sleep(0.25)
            res = synthesize_pinyin_clip(clip, voice_id=voice_id, force=force)
            if res.get("skipped"):
                skipped += 1
            else:
                generated += 1
                self.stdout.write(f"[pinyin] {clip.canonical_syllable}-t{clip.tone} ({clip.carrier_text}) {res.get('duration_ms')}ms")

        label = "[dry-run] " if dry_run else ""
        self.stdout.write(self.style.SUCCESS(f"{label}Pinyin TTS batch finished: generated={generated}, skipped={skipped}."))
