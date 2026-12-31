"""Idempotent batch generator & promoter for Thirty-Six Stratagems media:
- 4-variant vector PDFs (hans-letter, hans-a4, hant-letter, hant-a4)
- MiniMax dual-speed audio (.mp3 + .opus via ffmpeg/libopus)
- Content-addressed shared vocab audio MP3s

Usage:
    python manage.py generate_stratagems_media --wave=all
    python manage.py generate_stratagems_media --wave=1a --slug=man-tian-guo-hai --force
"""

from __future__ import annotations

import os
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from moyun.constants import CONTENT_STATUS_PUBLISHED
from moyun.models import Stratagem
from moyun.services.storage import (
    promote_stratagem_media_to_public,
    resolve_private_path,
    resolve_public_path,
    verify_pdf_magic,
)
from moyun.services.stratagem_pdf import render_stratagem_pdf
from moyun.services.stratagem_validator import validate_stratagem_for_publish
from moyun.services.tts_service import (
    generate_stratagem_tts,
    generate_stratagem_vocab_tts,
)
from tenants.models import Tenant

PDF_VARIANT_ATTRS = (
    ("hans-letter", "pdf_hans_letter_path"),
    ("hans-a4", "pdf_hans_a4_path"),
    ("hant-letter", "pdf_hant_letter_path"),
    ("hant-a4", "pdf_hant_a4_path"),
)

AUDIO_ATTRS = (
    "audio_normal_path",
    "audio_slow_path",
    "audio_normal_opus_path",
    "audio_slow_opus_path",
)


def _public_file_exists(rel_path: str, *, check_pdf: bool = False) -> bool:
    if not rel_path:
        return False
    pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    if not rel_path.startswith(pub_prefix):
        return False
    try:
        abs_path = resolve_public_path(rel_path[len(pub_prefix):])
    except ValueError:
        return False
    if not os.path.isfile(abs_path):
        return False
    if check_pdf and not verify_pdf_magic(abs_path):
        return False
    return True


class Command(BaseCommand):
    help = "Idempotently generate PDFs, MiniMax dual-speed TTS (.mp3/.opus), and vocab TTS for stratagems."

    def add_arguments(self, parser):
        parser.add_argument("--wave", default="all", choices=["1a", "1b", "all"])
        parser.add_argument("--force", action="store_true", help="Regenerate even if public files already exist.")
        parser.add_argument("--skip-pdfs", action="store_true")
        parser.add_argument("--skip-tts", action="store_true")
        parser.add_argument("--skip-vocab-tts", action="store_true")
        parser.add_argument("--voice", default="Chinese (Mandarin)_Gentleman")
        parser.add_argument("--slug", default="")

    def handle(self, *args, **options):
        tenant = Tenant.objects.get(code=settings.MOYUN_TENANT_CODE)
        qs = Stratagem.objects.filter(tenant=tenant).order_by("stratagem_number")
        slug_filter = (options.get("slug") or "").strip()
        if slug_filter:
            qs = qs.filter(slug=slug_filter)
        elif options["wave"] == "1a":
            qs = qs.filter(stratagem_number__in=[1, 10, 15, 19, 30, 32])
        elif options["wave"] == "1b":
            qs = qs.exclude(stratagem_number__in=[1, 10, 15, 19, 30, 32])

        rows = list(qs)
        if not rows:
            raise CommandError("No matching stratagems found.")

        force = bool(options["force"])
        skip_pdfs = bool(options["skip_pdfs"])
        skip_tts = bool(options["skip_tts"])
        skip_vocab = bool(options["skip_vocab_tts"])
        voice_id = str(options["voice"])
        total = len(rows)
        failed: list[tuple[str, str]] = []

        for idx, obj in enumerate(rows, start=1):
            pdf_status = "skipped"
            tts_status = "skipped"
            vocab_status = "skipped"
            did_tts_call = False
            try:
                # 1. Four-variant vector PDFs
                if not skip_pdfs:
                    needs_pdfs = force or any(
                        not _public_file_exists(getattr(obj, attr) or "", check_pdf=True)
                        for _v, attr in PDF_VARIANT_ATTRS
                    )
                    if needs_pdfs:
                        updates = {}
                        for variant, attr in PDF_VARIANT_ATTRS:
                            rel = f"admin_staging/stratagems/{obj.id}/pdf-{variant}.pdf"
                            abs_dst = resolve_private_path(rel)
                            render_stratagem_pdf(obj, abs_dst, variant=variant)
                            updates[attr] = rel
                        with transaction.atomic():
                            locked = Stratagem.objects.select_for_update().get(id=obj.id)
                            for attr, val in updates.items():
                                setattr(locked, attr, val)
                            locked.save(update_fields=[*updates.keys(), "updated_at"])
                        obj.refresh_from_db()
                        pdf_status = "generated"
                    else:
                        pdf_status = "cached"

                # 2. Dual-speed TTS (.mp3 + .opus)
                if not skip_tts:
                    needs_tts = force or any(
                        not _public_file_exists(getattr(obj, attr) or "")
                        for attr in AUDIO_ATTRS
                    )
                    if needs_tts:
                        generate_stratagem_tts(obj, voice_id=voice_id)
                        obj.refresh_from_db()
                        tts_status = "generated"
                        did_tts_call = True
                    else:
                        tts_status = "cached"

                # 3. Shared vocab TTS (internally hash12 deduplicated)
                if not skip_vocab:
                    vres = generate_stratagem_vocab_tts(obj)
                    obj.refresh_from_db()
                    vocab_status = f"+{vres['generated']}/skip{vres['skipped']}"
                    if vres["generated"] > 0:
                        did_tts_call = True

                # 4. Promote staged media to public & validate
                with transaction.atomic():
                    locked = Stratagem.objects.select_for_update().get(id=obj.id)
                    promote_stratagem_media_to_public(locked)
                    locked.refresh_from_db()
                    errs = validate_stratagem_for_publish(
                        locked, require_media_files=not skip_pdfs
                    )
                    if errs:
                        raise RuntimeError(f"publish validation failed: {errs}")
                    if locked.status != CONTENT_STATUS_PUBLISHED:
                        locked.status = CONTENT_STATUS_PUBLISHED
                        locked.published_at = locked.published_at or timezone.now()
                        locked.save(update_fields=["status", "published_at", "updated_at"])

                self.stdout.write(
                    f"[{idx:02d}/{total:02d}] {obj.slug}: pdf={pdf_status} tts={tts_status} vocab={vocab_status} promoted=ok"
                )
                self.stdout.flush()
            except Exception as exc:
                failed.append((obj.slug, str(exc)))
                self.stderr.write(
                    f"[{idx:02d}/{total:02d}] {obj.slug}: FAILED ({exc})"
                )
                self.stderr.flush()

            if did_tts_call and idx < total:
                time.sleep(0.2)

        if failed:
            summary = ", ".join(s for s, _e in failed)
            raise CommandError(f"{len(failed)}/{total} stratagems failed: {summary}")
        self.stdout.write(
            self.style.SUCCESS(f"ALL {total} stratagems media generated & promoted cleanly.")
        )
