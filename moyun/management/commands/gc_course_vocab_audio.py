import os
import re
import time

from django.core.management.base import BaseCommand

from moyun.models import CourseLesson
from moyun.services.storage import private_root, public_media_root

_VOCAB_MP3_RE = re.compile(r"([0-9a-f]{12})\.mp3")
_DEFAULT_MAX_AGE_DAYS = 7


class Command(BaseCommand):
    help = (
        "Report or prune unreferenced MOYUN course vocab MP3 files older than 7 days "
        "in admin_staging/course_vocab/ and moyun/public/courses/vocab/. Dry-run by default."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually unlink unreferenced orphan files older than --min-age-days.",
        )
        parser.add_argument(
            "--min-age-days",
            type=int,
            default=_DEFAULT_MAX_AGE_DAYS,
            help="Minimum file age in days before eligible for GC (default: 7).",
        )

    def handle(self, *args, **options):
        apply_delete = bool(options["apply"])
        min_age_days = max(0, int(options["min_age_days"]))
        cutoff = time.time() - min_age_days * 86400

        referenced: set[str] = set()
        for vocab_map in CourseLesson.objects.values_list("vocab_audio_map_json", flat=True):
            if not isinstance(vocab_map, dict):
                continue
            for meta in vocab_map.values():
                if not isinstance(meta, dict):
                    continue
                p = str(meta.get("path") or "").strip()
                m = _VOCAB_MP3_RE.fullmatch(os.path.basename(p))
                if m:
                    referenced.add(m.group(1))

        targets = [
            ("staging", os.path.join(private_root(), "admin_staging", "course_vocab")),
            ("public", os.path.join(public_media_root(), "courses", "vocab")),
        ]
        total_scanned = 0
        total_candidates = 0
        total_deleted = 0

        for label, directory in targets:
            if not os.path.isdir(directory):
                continue
            for entry in sorted(os.listdir(directory)):
                m = _VOCAB_MP3_RE.fullmatch(entry)
                if not m:
                    continue
                total_scanned += 1
                h = m.group(1)
                full_path = os.path.join(directory, entry)
                if os.path.islink(full_path) or not os.path.isfile(full_path):
                    continue
                if h in referenced:
                    continue
                mtime = os.path.getmtime(full_path)
                if mtime > cutoff:
                    continue
                total_candidates += 1
                if apply_delete:
                    os.unlink(full_path)
                    total_deleted += 1
                    self.stdout.write(f"[deleted] {label}/{entry}")
                else:
                    self.stdout.write(f"[dry-run] {label}/{entry}")

        mode = "APPLY" if apply_delete else "DRY-RUN"
        self.stdout.write(
            self.style.SUCCESS(
                f"Course vocab audio GC ({mode}): referenced={len(referenced)}, "
                f"scanned={total_scanned}, candidates={total_candidates}, deleted={total_deleted}."
            )
        )
