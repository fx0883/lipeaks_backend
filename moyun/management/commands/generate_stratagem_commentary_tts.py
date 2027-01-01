from __future__ import annotations

import json
import os
import tarfile
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from moyun.models import Stratagem
from moyun.services.storage import resolve_private_path, resolve_public_path
from moyun.services.tts_service import (
    STRATAGEM_COMMENTARY_CHAPTER_KEYS,
    generate_stratagem_commentary_tts,
)
from tenants.models import Tenant


def _resolve_existing_audio(rel_path: str) -> str | None:
    if not rel_path:
        return None
    pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    try:
        if rel_path.startswith(pub_prefix):
            ap = resolve_public_path(rel_path[len(pub_prefix):])
        elif rel_path.startswith("admin_staging/"):
            ap = resolve_private_path(rel_path)
        else:
            return None
    except ValueError:
        return None
    return ap if os.path.isfile(ap) else None


class Command(BaseCommand):
    help = "Generate bilingual 3-chapter audio commentary MP3s for MOYUN Thirty-Six Stratagems."

    def add_arguments(self, parser):
        parser.add_argument("--slug", action="append", help="Stratagem slug (repeatable).")
        parser.add_argument("--wave", choices=("1a", "1b", "all"), default=None)
        parser.add_argument("--all", action="store_true", help="Process all stratagems with commentary_scripts_json.")
        parser.add_argument("--lang", choices=("en", "zh", "both"), default="both")
        parser.add_argument("--chapter", choices=STRATAGEM_COMMENTARY_CHAPTER_KEYS, default=None)
        parser.add_argument("--force", action="store_true")
        parser.add_argument("--export-tar", default="", help="Optional path to write a commentary audio bundle tar.gz.")

    def handle(self, *args, **options):
        tenant = Tenant.objects.get(code=settings.MOYUN_TENANT_CODE)
        slugs = options.get("slug") or []
        wave = options.get("wave")
        if not slugs and not wave and not options.get("all"):
            raise CommandError("Specify --slug <slug>, --wave <1a|1b|all>, or --all.")

        qs = Stratagem.objects.filter(tenant=tenant).order_by("stratagem_number")
        if slugs:
            qs = qs.filter(slug__in=slugs)
        elif wave == "1a":
            qs = qs.filter(stratagem_number__in=[1, 10, 15, 19, 30, 32])
        elif wave == "1b":
            qs = qs.exclude(stratagem_number__in=[1, 10, 15, 19, 30, 32])

        rows = [s for s in qs if s.commentary_scripts_json]
        if not rows:
            raise CommandError("No matching stratagems with commentary_scripts_json found.")

        langs = ("en", "zh") if options["lang"] == "both" else (options["lang"],)
        ch_keys = [options["chapter"]] if options.get("chapter") else None

        total_gen = 0
        total_skip = 0
        failed: list[tuple[str, str]] = []
        total = len(rows)

        for idx, s in enumerate(rows, start=1):
            self.stdout.write(f"[{idx:02d}/{total:02d}] {s.slug} ({s.title_hans}) langs={langs} ...")
            self.stdout.flush()
            try:
                summary = generate_stratagem_commentary_tts(
                    s,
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
                        f"  [done] {s.slug}: gen={summary['generated']} skip={summary['skipped']} ({dur_str or 'cached'})"
                    )
                )
                self.stdout.flush()
            except Exception as exc:
                failed.append((s.slug, str(exc)))
                self.stderr.write(f"  [FAIL] {s.slug}: {exc}")
                self.stderr.flush()

        export_tar = (options.get("export_tar") or "").strip()
        if export_tar and not failed:
            manifest: dict[str, dict] = {"stratagems": {}}
            with tempfile.TemporaryDirectory(prefix="strat_comm_export_") as tmpdir:
                with tarfile.open(export_tar, "w:gz") as tf:
                    for s in rows:
                        s.refresh_from_db()
                        cmap = s.commentary_audio_map_json or {}
                        out_map: dict[str, dict] = {}
                        for key, meta in sorted(cmap.items()):
                            if not isinstance(meta, dict) or ":" not in str(key):
                                continue
                            ap = _resolve_existing_audio(str(meta.get("path") or ""))
                            if not ap:
                                continue
                            ch_key, lang = str(key).split(":", 1)
                            h12 = str(meta.get("content_hash") or "")[:12]
                            arc = f"commentary/{s.slug}/{ch_key}-{lang}.mp3"
                            tf.add(ap, arcname=arc)
                            out_map[key] = {
                                "file": arc,
                                "content_hash": h12,
                                "duration_ms": int(meta.get("duration_ms") or 0),
                                "voice_ids": meta.get("voice_ids") or [],
                            }
                        if out_map:
                            manifest["stratagems"][s.slug] = {"commentary_audio_map_json": out_map}
                    mf_path = os.path.join(tmpdir, "manifest.json")
                    with open(mf_path, "w", encoding="utf-8") as fh:
                        json.dump(manifest, fh, ensure_ascii=False, indent=2)
                    tf.add(mf_path, arcname="manifest.json")
            self.stdout.write(self.style.SUCCESS(f"Exported commentary bundle: {export_tar}"))

        if failed:
            raise CommandError(
                f"{len(failed)}/{total} stratagems failed: " + ", ".join(slug for slug, _ in failed)
            )
        self.stdout.write(
            self.style.SUCCESS(
                f"Stratagem commentary TTS finished: generated={total_gen}, skipped={total_skip}, count={total}."
            )
        )
