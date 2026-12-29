"""Idempotently ingest all 6 curated San Zi Jing (Mengxue) passages into ReadingWork:
  - Preserves/promotes dual-speed MiniMax recitation MP3s and monotonic timings
  - Copies all 24 bilingual companion commentary MP3s from lipeaks_moyun/public/audio/
  - Sets water-ink scroll illustration_url (/images/mengxue/<slug>.webp)
  - Generates all 4 printable PDF variants (hans/hant × letter/a4) via render_work_pdf
  - Links related_works (sequence neighbors) and related_hanzi (matching published HanziEntry)
  - Runs validate_work_for_publish before publishing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from moyun.constants import CHANNEL_MENGXUE, CONTENT_STATUS_PUBLISHED, TRADITION_MENGXUE
from moyun.models import HanziEntry, ReadingWork
from moyun.services.publish_validator import validate_work_for_publish
from moyun.services.storage import (
    promote_work_media_to_public,
    resolve_private_path,
    resolve_public_path,
)
from moyun.services.tenant import get_moyun_tenant
from moyun.services.work_pdf import render_work_pdf

DEFAULT_FRONTEND_ROOT = "/Volumes/MOVESPEED/Github/lipeaks_moyun"

ILLUSTRATION_META = {
    "ren-zhi-chu": (
        "Morning light over a wooden study pavilion with budding plum blossoms and misty mountains",
        "晨光书阁与初绽梅枝",
    ),
    "xi-meng-mu": (
        "Quiet timber courtyard beside a schoolhouse with willow branches framing a wooden weaving loom",
        "垂柳庭院与织机梭影",
    ),
    "yang-bu-jiao": (
        "Old pine tree shading a scholar terrace with bamboo slips, thread-bound booklets, and brushes",
        "古松石案与竹简书卷",
    ),
    "yu-bu-zhuo": (
        "Uncut celadon jade river stone resting beside a polished circular jade bi disc and carving chisels",
        "璞玉原石与琢成玉璧",
    ),
    "xiang-jiu-ling": (
        "Warm paper lantern illuminating a celadon dish of three ripe pears beside a neatly folded silk quilt",
        "寒灯温席与青瓷分梨",
    ),
    "shou-xiao-ti": (
        "Riverside bamboo garden courtyard with a wooden abacus, counting rods, and two steaming teacups",
        "竹影河庭与算筹清茶",
    ),
}

SORT_ORDER = {
    "ren-zhi-chu": 10,
    "xi-meng-mu": 20,
    "yang-bu-jiao": 30,
    "yu-bu-zhuo": 40,
    "xiang-jiu-ling": 50,
    "shou-xiao-ti": 60,
}


def _extract_frontend_mengxue(frontend_root: str) -> dict:
    js_code = r"""
const fs = require('fs');
const ts = require('typescript');
const src = fs.readFileSync('src/lib/mengxue-companion.ts', 'utf8');
const manifest = JSON.parse(fs.readFileSync('src/lib/mengxue-audio-manifest.json', 'utf8'));
const transpiled = ts.transpileModule(src, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, resolveJsonModule: true, esModuleInterop: true }
}).outputText;
const mod = { exports: {} };
const fakeRequire = (id) => {
  if (id.includes('mengxue-audio-manifest.json')) return manifest;
  return require(id);
};
new Function('exports', 'require', 'module', transpiled)(mod.exports, fakeRequire, mod);
console.log(JSON.stringify({
  companion: mod.exports.MENGXUE_COMPANION_BY_SLUG,
  curated: mod.exports.MENGXUE_CURATED_WORKS,
  manifest,
}));
"""
    proc = subprocess.run(
        ["node", "-e", js_code],
        cwd=frontend_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _normalize_cultural_note(raw) -> dict:
    if isinstance(raw, dict):
        en = raw.get("en") or raw.get("body_en") or ""
        zh = raw.get("zh") or raw.get("body_zh") or ""
        title_en = raw.get("title_en") or ""
        out = dict(raw)
        if en and not out.get("en"):
            out["en"] = en
        if zh and not out.get("zh"):
            out["zh"] = zh
        if title_en and not out.get("en"):
            out["en"] = f"{title_en}: {en}".strip(": ")
        return out
    return {}


def _apply_recite_timings(lines: list[dict], recite_entry: dict | None) -> list[dict]:
    if not recite_entry:
        return lines
    lt_list = recite_entry.get("line_timings") or []
    out = []
    for lidx, ln in enumerate(lines):
        ln_copy = dict(ln)
        lt = lt_list[lidx] if lidx < len(lt_list) else None
        if lt:
            ln_copy["timing"] = {
                "normal": lt["normal"],
                "slow": lt["slow"],
            }
            new_chars = []
            for cidx, ch in enumerate(ln.get("chars") or []):
                c_copy = dict(ch)
                c_copy.pop("badge", None) if c_copy.get("badge") is None else None
                c_copy.pop("badge_note_en", None) if c_copy.get("badge_note_en") is None else None
                ct = (lt.get("chars") or [])[cidx] if cidx < len(lt.get("chars") or []) else None
                if ct:
                    c_copy["timing"] = {"normal": ct["normal"], "slow": ct["slow"]}
                new_chars.append(c_copy)
            ln_copy["chars"] = new_chars
        out.append(ln_copy)
    return out


def _work_chars(work: ReadingWork) -> set[str]:
    out = set()
    for ln in work.lines_json or []:
        for ch in ln.get("chars") or []:
            if isinstance(ch, dict):
                h = (ch.get("hans") or "").strip()
                if len(h) == 1:
                    out.add(h)
    return out


class Command(BaseCommand):
    help = "Idempotently seed all 6 San Zi Jing Mengxue passages with illustrations, MiniMax audio, commentary & 4 PDFs."

    def add_arguments(self, parser):
        parser.add_argument("--frontend-root", default=DEFAULT_FRONTEND_ROOT)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        frontend_root = Path(options["frontend_root"])
        dry_run = options["dry_run"]
        now = timezone.now()

        if not frontend_root.is_dir():
            raise CommandError(f"Frontend root not found: {frontend_root}")

        bundle = _extract_frontend_mengxue(str(frontend_root))
        companion_map: dict = bundle["companion"]
        curated_list: list[dict] = bundle["curated"]
        manifest: dict = bundle["manifest"]
        curated_by_slug = {w["slug"]: w for w in curated_list}

        tenant = get_moyun_tenant()
        slugs = ["ren-zhi-chu", "xi-meng-mu", "yang-bu-jiao", "yu-bu-zhuo", "xiang-jiu-ling", "shou-xiao-ti"]
        works_by_slug: dict[str, ReadingWork] = {}

        for slug in slugs:
            comp = companion_map.get(slug)
            if not comp:
                raise CommandError(f"Missing companion data for {slug}")
            curated = curated_by_slug.get(slug)

            work, created = ReadingWork.objects.get_or_create(
                tenant=tenant,
                channel=CHANNEL_MENGXUE,
                slug=slug,
                defaults={
                    "series_slug": "san-zi-jing",
                    "tradition": TRADITION_MENGXUE,
                    "literary_form": "primer",
                    "title_hans": curated["title_hans"] if curated else slug,
                },
            )
            work.series_slug = "san-zi-jing"
            work.tradition = TRADITION_MENGXUE
            work.literary_form = "primer"
            work.sort_order = SORT_ORDER[slug]
            work.difficulty_tier = 1 if slug in ("ren-zhi-chu", "xiang-jiu-ling", "shou-xiao-ti") else 2

            if curated:
                work.title_hans = curated["title_hans"]
                work.title_hant = curated["title_hant"]
                work.title_en = curated["title_en"]
                work.author_hans = curated["author_hans"]
                work.author_hant = curated["author_hant"]
                work.author_en = curated["author_en"]
                work.dynasty_hans = curated["dynasty_hans"]
                work.dynasty_hant = curated["dynasty_hant"]
                work.dynasty_en = curated["dynasty_en"]
                work.summary_en = curated["summary_en"]
                work.summary_zh = curated.get("summary_zh") or ""
                work.reading_card_json = curated.get("reading_card_json") or {}
                work.literal_translation_json = curated.get("literal_translation_json") or []
                work.modern_translation_en = curated.get("modern_translation_en") or ""
                work.cultural_story_json = curated.get("cultural_story_json") or []
                work.cultural_note_json = _normalize_cultural_note(curated.get("cultural_note_json"))
                work.faq_json = curated.get("faq_json") or []
                work.academic_extension_json = curated.get("academic_extension_json") or {}
                work.source_edition = work.source_edition or "San Zi Jing (Song Dynasty standard primer)"
                work.provenance_json = {
                    "source": "San Zi Jing (public domain classical primer)",
                    "commentary": "MOYUN original bilingual companion guide",
                    "tts_model": manifest.get("model", "speech-2.8-hd"),
                }
                recite_entry = (manifest.get("recite") or {}).get(slug)
                work.lines_json = _apply_recite_timings(curated["lines_json"], recite_entry)

            # Set water-ink scroll illustration (check file exists on frontend public dir)
            img_rel = f"/images/mengxue/{slug}.webp"
            img_abs = frontend_root / "public" / img_rel.lstrip("/")
            if img_abs.is_file():
                alt_en, cap_zh = ILLUSTRATION_META[slug]
                work.illustration_url = img_rel
                work.illustration_alt_en = alt_en
                work.illustration_caption_zh = cap_zh
                work.illustration_focal_point = "60% 50%"

            # Copy & wire bilingual commentary chapters + MP3s
            comm_manifest = (manifest.get("commentary") or {}).get(slug) or {}
            comm_scripts = []
            comm_audio_map = {}
            for ch in comp.get("study_chapters") or []:
                ch_key = ch["chapter_key"]
                cm = comm_manifest.get(ch_key) or {}
                zh_src = frontend_root / "public" / (cm.get("audio_zh_url") or "").lstrip("/")
                en_src = frontend_root / "public" / (cm.get("audio_en_url") or "").lstrip("/")
                if zh_src.is_file():
                    zh_rel = f"commentary/{slug}/{ch_key}-zh.mp3"
                    zh_dst = resolve_public_path(zh_rel)
                    if not dry_run:
                        os.makedirs(os.path.dirname(zh_dst), exist_ok=True)
                        shutil.copy2(zh_src, zh_dst)
                    comm_audio_map[f"{ch_key}:zh"] = {
                        "path": f"moyun/public/{zh_rel}",
                        "duration_ms": int(cm.get("duration_zh_ms") or 0),
                    }
                if en_src.is_file():
                    en_rel = f"commentary/{slug}/{ch_key}-en.mp3"
                    en_dst = resolve_public_path(en_rel)
                    if not dry_run:
                        os.makedirs(os.path.dirname(en_dst), exist_ok=True)
                        shutil.copy2(en_src, en_dst)
                    comm_audio_map[f"{ch_key}:en"] = {
                        "path": f"moyun/public/{en_rel}",
                        "duration_ms": int(cm.get("duration_en_ms") or 0),
                    }
                comm_scripts.append({
                    "chapter_key": ch_key,
                    "title_zh": ch["title_zh"],
                    "title_en": ch["title_en"],
                    "line_indices": ch.get("line_indices") or [],
                    "script_zh": ch["script_zh"],
                    "script_en": ch["script_en"],
                })
            work.commentary_scripts_json = comm_scripts
            work.commentary_audio_map_json = comm_audio_map

            if not dry_run:
                work.save()

            # Stage dual-speed recitation MP3s for curated passages
            if curated:
                for speed_key, attr in (("normal", "audio_normal_path"), ("slow", "audio_slow_path")):
                    src_mp3 = frontend_root / "public" / "audio" / "mengxue" / "recite" / slug / f"{speed_key}.mp3"
                    if not src_mp3.is_file():
                        raise CommandError(f"Missing recitation MP3: {src_mp3}")
                    stage_rel = f"admin_staging/{work.id}/{speed_key}.mp3"
                    stage_abs = resolve_private_path(stage_rel)
                    if not dry_run:
                        os.makedirs(os.path.dirname(stage_abs), exist_ok=True)
                        shutil.copy2(src_mp3, stage_abs)
                    setattr(work, attr, stage_rel)

            # Generate all 4 printable PDF variants
            if not dry_run:
                for variant in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
                    pdf_rel = f"admin_staging/{work.id}/{variant}.pdf"
                    pdf_abs = resolve_private_path(pdf_rel)
                    render_work_pdf(work, pdf_abs, variant=variant, sample_pack_footer=False)
                    setattr(work, f"pdf_{variant.replace('-', '_')}_path", pdf_rel)
                work.save()
                promote_work_media_to_public(work)
                work.refresh_from_db()

                errs = validate_work_for_publish(work)
                if errs:
                    raise CommandError(f"Mengxue {slug} failed publish validation: {errs}")
                work.status = CONTENT_STATUS_PUBLISHED
                work.unpublish_reason = ""
                if not work.published_at:
                    work.published_at = now
                work.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])

            works_by_slug[slug] = work
            self.stdout.write(
                f"[mengxue] {'CREATE' if created else 'UPDATE'} {slug} "
                f"(img={bool(work.illustration_url)}, comm={len(comm_scripts)}, pdfs=4)"
            )

        # Link neighboring related_works & matching published related_hanzi
        if not dry_run:
            all_hanzi = list(HanziEntry.objects.filter(tenant=tenant, status=CONTENT_STATUS_PUBLISHED))
            for i, slug in enumerate(slugs):
                w = works_by_slug[slug]
                neighbors = [
                    works_by_slug[slugs[(i - 1) % len(slugs)]],
                    works_by_slug[slugs[(i + 1) % len(slugs)]],
                ]
                w.related_works.set(neighbors)
                chars = _work_chars(w)
                matched = [h for h in all_hanzi if h.char_hans in chars]
                if matched:
                    w.related_hanzi.set(matched)

            self.stdout.write(self.style.SUCCESS("All 6 San Zi Jing Mengxue passages published cleanly."))
        else:
            self.stdout.write(self.style.WARNING("DRY RUN: no DB/media changes written."))
