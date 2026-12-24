from django.core.management.base import BaseCommand, CommandError

from moyun.models import CourseLesson
from moyun.services.tenant import get_moyun_tenant
from moyun.services.tts_service import (
    all_coach_audio_present,
    all_terms_present_in_map,
    generate_lesson_coach_tts,
    generate_lesson_tts,
    generate_lesson_vocab_tts,
)


class Command(BaseCommand):
    help = "Generate dual-speed multi-speaker, vocab, and bilingual coach MiniMax T2A V2 audio for MOYUN course lessons."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Process all course lessons.")
        parser.add_argument("--slug", type=str, default="", help="Process a single lesson by slug.")
        parser.add_argument("--force", action="store_true", help="Regenerate even if audio already exists.")
        parser.add_argument("--include-vocab", action="store_true", help="Also generate deduplicated vocab MP3s.")
        parser.add_argument("--include-coach", action="store_true", help="Also generate bilingual EN/ZH coach MP3s.")

    def handle(self, *args, **options):
        run_all = options["all"]
        slug = (options.get("slug") or "").strip()
        force = options["force"]
        include_vocab = bool(options["include_vocab"])
        include_coach = bool(options["include_coach"])
        if not run_all and not slug:
            raise CommandError("Pass --all or --slug <slug>.")

        tenant = get_moyun_tenant()
        qs = CourseLesson.objects.select_related("level").filter(tenant=tenant).order_by(
            "level__sort_order", "unit_number", "lesson_order"
        )
        if slug:
            qs = qs.filter(slug=slug)
        lessons = list(qs)
        if not lessons:
            raise CommandError("No matching CourseLesson records found.")

        generated = skipped = 0
        for lesson in lessons:
            dialogue_ready = bool(lesson.audio_normal_path and lesson.audio_slow_path)
            vocab_ready = (not include_vocab) or all_terms_present_in_map(lesson)
            coach_ready = (not include_coach) or all_coach_audio_present(lesson)
            if not force and dialogue_ready and vocab_ready and coach_ready:
                skipped += 1
                continue

            if force or not dialogue_ready:
                self.stdout.write(f"[tts]   {lesson.level.slug}/{lesson.slug} dialogue ...")
                summary = generate_lesson_tts(lesson, promote_if_published=True)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[done]  {lesson.level.slug}/{lesson.slug} "
                        f"normal={summary.get('normal_duration_ms')}ms slow={summary.get('slow_duration_ms')}ms"
                    )
                )

            if include_vocab and (force or not vocab_ready):
                self.stdout.write(f"[vocab] {lesson.level.slug}/{lesson.slug} ...")
                vsum = generate_lesson_vocab_tts(lesson, max_new=100, force=force)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[done]  vocab synthesized={vsum['synthesized']} "
                        f"cache_hits={vsum['cache_hits']} skipped={vsum['skipped']}"
                    )
                )

            if include_coach and (force or not coach_ready):
                self.stdout.write(f"[coach] {lesson.level.slug}/{lesson.slug} ...")
                csum = generate_lesson_coach_tts(lesson, force=force)
                self.stdout.write(
                    self.style.SUCCESS(
                        f"[done]  coach generated={csum['generated']} skipped={csum['skipped']}"
                    )
                )

            generated += 1

        self.stdout.write(self.style.SUCCESS(f"Course TTS batch finished: generated={generated}, skipped={skipped}."))
