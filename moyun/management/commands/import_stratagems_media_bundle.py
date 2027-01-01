"""Safely import pre-built stratagem audio (.mp3/.opus + vocab .mp3) and/or
4-variant vector PDF bundles into MOYUN media roots and promote to public.

Usage:
    python manage.py import_stratagems_media_bundle \
      --audio-tar /tmp/stratagems-audio-bundle.tar.gz \
      --pdf-tar /tmp/stratagems-pdfs-bundle.tar.gz
"""

from __future__ import annotations

import json
import os
import re
import tarfile
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from moyun.constants import CONTENT_STATUS_PUBLISHED
from moyun.models import Stratagem
from moyun.services.storage import (
    _atomic_copy,
    promote_stratagem_media_to_public,
    resolve_private_path,
    verify_pdf_magic,
)
from moyun.services.stratagem_validator import validate_stratagem_for_publish
from tenants.models import Tenant

PDF_VARIANT_ATTRS = (
    ("hans-letter", "pdf_hans_letter_path"),
    ("hans-a4", "pdf_hans_a4_path"),
    ("hant-letter", "pdf_hant_letter_path"),
    ("hant-a4", "pdf_hant_a4_path"),
)

AUDIO_FIELD_MAP = (
    ("audio_normal", "audio_normal_path", "normal.mp3"),
    ("audio_slow", "audio_slow_path", "slow.mp3"),
    ("audio_normal_opus", "audio_normal_opus_path", "normal.opus"),
    ("audio_slow_opus", "audio_slow_opus_path", "slow.opus"),
)

_HASH12_RE = re.compile(r"^[0-9a-f]{12}$")


def _safe_extract_tar(tar_path: str, dest_dir: str) -> None:
    base = os.path.realpath(dest_dir)
    with tarfile.open(tar_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                raise CommandError(f"Symlink/hardlink forbidden in tarball: {member.name}")
            if member.name.startswith("/") or ".." in member.name.split("/"):
                raise CommandError(f"Unsafe path in tarball: {member.name}")
            target = os.path.realpath(os.path.join(base, member.name))
            if target != base and not target.startswith(base + os.sep):
                raise CommandError(f"Tarball path traversal blocked: {member.name}")
        tf.extractall(path=base, members=tf.getmembers())


def _safe_resolve_extracted(root: str, rel: str) -> str:
    if not rel or rel.startswith("/") or "\\" in rel or ".." in rel.split("/"):
        raise CommandError(f"Unsafe manifest path: {rel!r}")
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, rel))
    if full != base and not full.startswith(base + os.sep):
        raise CommandError(f"Manifest traversal blocked: {rel!r}")
    return full


class Command(BaseCommand):
    help = "Import pre-built audio & PDF tarballs for Thirty-Six Stratagems and promote to public media."

    def add_arguments(self, parser):
        parser.add_argument("--audio-tar", default="")
        parser.add_argument("--pdf-tar", default="")

    def handle(self, *args, **options):
        audio_tar = (options.get("audio_tar") or "").strip()
        pdf_tar = (options.get("pdf_tar") or "").strip()
        if not audio_tar and not pdf_tar:
            raise CommandError("Provide at least one of --audio-tar or --pdf-tar.")
        if audio_tar and not os.path.isfile(audio_tar):
            raise CommandError(f"Audio tarball not found: {audio_tar}")
        if pdf_tar and not os.path.isfile(pdf_tar):
            raise CommandError(f"PDF tarball not found: {pdf_tar}")

        tenant = Tenant.objects.get(code=settings.MOYUN_TENANT_CODE)
        strat_by_slug = {
            s.slug: s
            for s in Stratagem.objects.filter(tenant=tenant).order_by("stratagem_number")
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            audio_root = ""
            audio_manifest = {}
            if audio_tar:
                audio_root = os.path.join(tmpdir, "audio")
                os.makedirs(audio_root, exist_ok=True)
                _safe_extract_tar(audio_tar, audio_root)
                mf_path = _safe_resolve_extracted(audio_root, "manifest.json")
                if not os.path.isfile(mf_path):
                    raise CommandError("Audio tarball missing manifest.json.")
                with open(mf_path, "r", encoding="utf-8") as fh:
                    audio_manifest = json.load(fh).get("stratagems") or {}

            pdf_root = ""
            if pdf_tar:
                pdf_root = os.path.join(tmpdir, "pdfs")
                os.makedirs(pdf_root, exist_ok=True)
                _safe_extract_tar(pdf_tar, pdf_root)

            touched_slugs: list[str] = []
            for slug, obj in sorted(strat_by_slug.items(), key=lambda kv: kv[1].stratagem_number):
                did_audio = False
                did_pdf = False
                if audio_root and slug in audio_manifest:
                    entry = audio_manifest[slug]
                    audio_updates: dict[str, object] = {}
                    for mkey, attr, fname in AUDIO_FIELD_MAP:
                        rel_in = str(entry.get(mkey) or "")
                        if not rel_in:
                            continue
                        src = _safe_resolve_extracted(audio_root, rel_in)
                        if not os.path.isfile(src):
                            raise CommandError(f"{slug}: missing audio file {rel_in}")
                        dst_rel = f"admin_staging/stratagems/{obj.id}/{fname}"
                        _atomic_copy(src, resolve_private_path(dst_rel))
                        audio_updates[attr] = dst_rel

                    if "audio_alignment_json" in entry:
                        audio_updates["audio_alignment_json"] = entry["audio_alignment_json"]
                    if "maxim_lines_json" in entry:
                        audio_updates["maxim_lines_json"] = entry["maxim_lines_json"]
                    if "commentary_lines_json" in entry:
                        audio_updates["commentary_lines_json"] = entry["commentary_lines_json"]

                    vocab_in = entry.get("vocab_audio_map_json") or {}
                    if isinstance(vocab_in, dict) and vocab_in:
                        vocab_out = {}
                        for term, meta in vocab_in.items():
                            if not isinstance(meta, dict):
                                continue
                            h12 = str(meta.get("hash12") or "")
                            vfile = str(meta.get("file") or "")
                            if not _HASH12_RE.match(h12) or not vfile:
                                raise CommandError(f"{slug}: invalid vocab entry for {term!r}")
                            vsrc = _safe_resolve_extracted(audio_root, vfile)
                            if not os.path.isfile(vsrc):
                                raise CommandError(f"{slug}: missing vocab mp3 {vfile}")
                            vdst_rel = f"admin_staging/stratagems_vocab/{h12}.mp3"
                            vdst_abs = resolve_private_path(vdst_rel)
                            if not os.path.isfile(vdst_abs):
                                _atomic_copy(vsrc, vdst_abs)
                            vocab_out[term] = {
                                "hash12": h12,
                                "path": vdst_rel,
                                "duration_ms": int(meta.get("duration_ms") or 0),
                            }
                        audio_updates["vocab_audio_map_json"] = vocab_out

                    comm_in = entry.get("commentary_audio_map_json") or {}
                    if isinstance(comm_in, dict) and comm_in:
                        comm_out = {}
                        for key, meta in comm_in.items():
                            if not isinstance(meta, dict) or ":" not in str(key):
                                continue
                            ch_key, lang = str(key).split(":", 1)
                            if ch_key not in ("origin", "text", "practice") or lang not in ("en", "zh"):
                                raise CommandError(f"{slug}: invalid commentary key {key!r}")
                            cfile = str(meta.get("file") or "")
                            h12 = str(meta.get("content_hash") or "")[:12]
                            if not cfile or (h12 and not _HASH12_RE.match(h12)):
                                raise CommandError(f"{slug}: invalid commentary entry for {key!r}")
                            csrc = _safe_resolve_extracted(audio_root, cfile)
                            if not os.path.isfile(csrc):
                                raise CommandError(f"{slug}: missing commentary mp3 {cfile}")
                            suffix = f"-{h12}" if h12 else ""
                            cdst_rel = f"admin_staging/stratagems/{obj.id}/commentary-{ch_key}-{lang}{suffix}.mp3"
                            _atomic_copy(csrc, resolve_private_path(cdst_rel))
                            comm_out[key] = {
                                "path": cdst_rel,
                                "content_hash": h12,
                                "duration_ms": int(meta.get("duration_ms") or 0),
                                "voice_ids": meta.get("voice_ids") or [],
                            }
                        if comm_out:
                            audio_updates["commentary_audio_map_json"] = comm_out

                    with transaction.atomic():
                        locked = Stratagem.objects.select_for_update().get(id=obj.id)
                        for attr, val in audio_updates.items():
                            setattr(locked, attr, val)
                        locked.save(update_fields=[*audio_updates.keys(), "updated_at"])
                    did_audio = True

                if pdf_root:
                    slug_pdf_dir = os.path.join(pdf_root, "pdfs", slug)
                    if os.path.isdir(slug_pdf_dir):
                        pdf_updates: dict[str, str] = {}
                        for variant, attr in PDF_VARIANT_ATTRS:
                            src = _safe_resolve_extracted(pdf_root, f"pdfs/{slug}/{variant}.pdf")
                            if not os.path.isfile(src):
                                raise CommandError(f"{slug}: missing PDF variant {variant}")
                            if not verify_pdf_magic(src):
                                raise CommandError(f"{slug}: PDF variant {variant} failed %PDF- check")
                            dst_rel = f"admin_staging/stratagems/{obj.id}/pdf-{variant}.pdf"
                            _atomic_copy(src, resolve_private_path(dst_rel))
                            pdf_updates[attr] = dst_rel
                        with transaction.atomic():
                            locked = Stratagem.objects.select_for_update().get(id=obj.id)
                            for attr, val in pdf_updates.items():
                                setattr(locked, attr, val)
                            locked.save(update_fields=[*pdf_updates.keys(), "updated_at"])
                        did_pdf = True

                if did_audio or did_pdf:
                    with transaction.atomic():
                        locked = Stratagem.objects.select_for_update().get(id=obj.id)
                        promote_stratagem_media_to_public(locked)
                        locked.refresh_from_db()
                        errs = validate_stratagem_for_publish(
                            locked, require_media_files=bool(pdf_tar)
                        )
                        if errs:
                            raise CommandError(f"{slug}: publish validation failed: {errs}")
                        if locked.status != CONTENT_STATUS_PUBLISHED:
                            locked.status = CONTENT_STATUS_PUBLISHED
                            locked.published_at = locked.published_at or timezone.now()
                            locked.save(update_fields=["status", "published_at", "updated_at"])
                    touched_slugs.append(slug)
                    self.stdout.write(
                        f"[{len(touched_slugs):02d}/{len(strat_by_slug):02d}] {slug}: audio={did_audio} pdf={did_pdf} promoted=ok"
                    )
                    self.stdout.flush()

        if not touched_slugs:
            raise CommandError("No stratagems were updated by the provided bundle(s).")
        self.stdout.write(
            self.style.SUCCESS(f"Imported & promoted media for {len(touched_slugs)} stratagems cleanly.")
        )
