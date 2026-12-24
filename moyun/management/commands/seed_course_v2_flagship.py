import os

from django.conf import settings
from django.core.management.base import BaseCommand

from moyun.management.commands.seed_course_v2_lesson import (
    _add_common_seed_arguments,
    seed_v2_lesson_from_mock,
)


class Command(BaseCommand):
    help = (
        "Seed the flagship Phase V2-A lesson (hsk-1/greetings-and-names) from "
        "docs/anti/curriculum/hsk1-l1-greetings-and-names.mock.json via the shared v2 seeder."
    )

    def add_arguments(self, parser):
        _add_common_seed_arguments(parser, mock_path_required=False)

    def handle(self, *args, **options):
        mock_path = (options.get("mock_path") or "").strip()
        if not mock_path:
            mock_path = os.path.normpath(
                os.path.join(
                    settings.BASE_DIR,
                    "..",
                    "lipeaks_moyun",
                    "docs",
                    "anti",
                    "curriculum",
                    "hsk1-l1-greetings-and-names.mock.json",
                )
            )
        unit_override = 1 if options.get("unit") is None else options["unit"]
        order_override = 1 if options.get("order") is None else options["order"]
        seed_v2_lesson_from_mock(
            self.stdout,
            self.style,
            mock_path=mock_path,
            unit_override=unit_override,
            order_override=order_override,
            unit_title_override=options.get("unit_title"),
            run_tts=bool(options["run_tts"]),
            force_tts=bool(options["force_tts"]),
            render_pdfs=bool(options["render_pdfs"]),
            publish=bool(options["publish"]),
            allow_overwrite_published=bool(options["allow_overwrite_published"]),
            max_new_vocab_tts=100,
        )
