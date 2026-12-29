"""Idempotently seed MOYUN Wave 2 content:
  1. 5 comprehensive bilingual Markdown guides (upgrading 3 stubs + adding 2 new)
  2. 95 scholarly bilingual Hanzi monographs (upgrading 5 stubs + adding 90 core chars)
  3. 91 consecutive days of scheduled DailyPoemCard entries (2026-12-28 .. 2027-03-28)
"""

from __future__ import annotations

import os
from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from moyun.constants import CHANNEL_POETRY, CONTENT_STATUS_PUBLISHED
from moyun.data.guides_wave2 import GUIDES_WAVE2
from moyun.data.hanzi_wave2 import HANZI_WAVE2
from moyun.models import DailyPoemCard, GuideArticle, HanziEntry, ReadingWork, ZhuyinLexiconEntry
from moyun.services.publish_validator import (
    validate_daily_poem_for_publish,
    validate_guide_for_publish,
    validate_hanzi_for_publish,
)
from moyun.services.tenant import get_moyun_tenant

DEFAULT_HANZI_WRITER_DIR = "/Volumes/MOVESPEED/Github/lipeaks_moyun/public/data/hanzi-writer"

DAILY_MICRO_NOTES = [
    "Listen once before translating; let the rhythm of each syllable settle into memory.",
    "Pause on the key image word in line two—classical verse hides emotion inside scenery.",
    "Compare Simplified and Traditional characters to spot shared picture roots.",
    "Read this card aloud twice at a calm walking pace before starting the day.",
    "Notice the quiet shift between nature's vast horizon and one small human moment.",
    "Try hiding Pinyin or Zhuyin for one line and recall the cadence purely by ear.",
    "Trace one favorite character from today's lines in the Worksheet Studio.",
    "Share the closing couplet at dinner—two short lines are easy to keep alive together.",
]


def _extract_work_chars(work: ReadingWork) -> set[str]:
    found: set[str] = set()
    for ln in work.lines_json or []:
        if not isinstance(ln, dict):
            continue
        for ch in ln.get("chars") or []:
            if isinstance(ch, dict):
                h = (ch.get("hans") or "").strip()
                if len(h) == 1:
                    found.add(h)
    return found


def _extract_card_lines(work: ReadingWork, script: str) -> list[str]:
    key = "hans" if script == "hans" else "hant"
    out: list[str] = []
    for ln in (work.lines_json or [])[:4]:
        if not isinstance(ln, dict):
            continue
        segs = []
        for ch in ln.get("chars") or []:
            if not isinstance(ch, dict):
                continue
            glyph = (ch.get(key) or ch.get("hans") or "").strip()
            punct = (ch.get("punct_after") or "").strip()
            segs.append(f"{glyph}{punct}")
        line_str = "".join(segs).strip()
        if line_str:
            out.append(line_str)
    return out


class Command(BaseCommand):
    help = "Idempotently seed MOYUN Wave 2 guides, 95 Hanzi monographs, and 91-day Daily Poem schedule."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--hanzi-writer-dir",
            default=DEFAULT_HANZI_WRITER_DIR,
            help="Directory containing <char>.json stroke files.",
        )
        parser.add_argument("--start-date", default="2026-12-28")
        parser.add_argument("--days", type=int, default=91)

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        hw_dir = options["hanzi_writer_dir"]
        start_date = date.fromisoformat(options["start_date"])
        num_days = max(1, int(options["days"]))
        now = timezone.now()

        tenant = get_moyun_tenant()

        # 1. Guides
        guide_objs: dict[str, GuideArticle] = {}
        for item in GUIDES_WAVE2:
            guide, created = GuideArticle.objects.get_or_create(
                tenant=tenant,
                slug=item["slug"],
                defaults={"title_en": item["title_en"]},
            )
            guide.title_en = item["title_en"]
            guide.title_zh = item["title_zh"]
            guide.summary_en = item["summary_en"]
            guide.body_markdown = item["body_markdown"].strip()
            guide.status = CONTENT_STATUS_PUBLISHED
            guide.unpublish_reason = ""
            if not guide.published_at:
                guide.published_at = now
            errs = validate_guide_for_publish(guide)
            if errs:
                raise CommandError(f"Guide {item['slug']} failed validation: {errs}")
            if not dry_run:
                guide.save()
            guide_objs[item["slug"]] = guide
            self.stdout.write(
                f"[guide] {'CREATE' if created else 'UPDATE'} {item['slug']} ({len(guide.body_markdown)} chars)"
            )

        if not dry_run:
            for item in GUIDES_WAVE2:
                g = guide_objs[item["slug"]]
                rels = [guide_objs[s] for s in item.get("related_slugs", []) if s in guide_objs and s != g.slug]
                g.related_guides.set(rels)

        # 2. Hanzi Monographs
        all_works = list(ReadingWork.objects.filter(tenant=tenant, status=CONTENT_STATUS_PUBLISHED))
        work_char_sets = {w.id: _extract_work_chars(w) for w in all_works}

        hanzi_created = 0
        hanzi_updated = 0
        zhuyin_synced = 0
        for row in HANZI_WAVE2:
            (
                char_hans,
                char_hant,
                primary_pinyin,
                primary_zhuyin,
                summary_en,
                radical,
                structure,
                parts,
                stroke_count,
                ancient_en,
                modern_en,
                examples,
                etym_origin,
                etym_note,
                cultural_en,
                cultural_zh,
                alt_readings,
            ) = row
            cp_hex = f"{ord(char_hans):x}"
            stroke_ok = os.path.isfile(os.path.join(hw_dir, f"{char_hans}.json")) or (
                bool(char_hant) and os.path.isfile(os.path.join(hw_dir, f"{char_hant}.json"))
            )
            readings = [
                {"pinyin": primary_pinyin, "zhuyin": primary_zhuyin, "gloss_en": summary_en.split(".")[0]}
            ]
            for ap, az, ag in alt_readings:
                readings.append({"pinyin": ap, "zhuyin": az, "gloss_en": ag})

            entry, created = HanziEntry.objects.get_or_create(
                tenant=tenant,
                codepoint_hex=cp_hex,
                defaults={"char_hans": char_hans, "char_hant": char_hant},
            )
            entry.char_hans = char_hans
            entry.char_hant = char_hant
            entry.primary_pinyin = primary_pinyin
            entry.primary_zhuyin = primary_zhuyin
            entry.readings_json = readings
            entry.ancient_modern_meanings_json = {
                "ancient": ancient_en,
                "modern": modern_en,
                "examples": examples,
            }
            entry.components_json = {
                "radical": radical,
                "structure": structure,
                "parts": parts,
                "stroke_count": stroke_count,
            }
            entry.stroke_available = stroke_ok
            entry.stroke_note = "" if stroke_ok else "Stroke order JSON not bundled for this variant."
            entry.etymology_json = {
                "verified": True,
                "origin_type": etym_origin,
                "note": etym_note,
            }
            entry.summary_en = summary_en
            entry.cultural_note_en = cultural_en
            entry.cultural_note_zh = cultural_zh
            entry.status = CONTENT_STATUS_PUBLISHED
            entry.unpublish_reason = ""
            if not entry.published_at:
                entry.published_at = now

            errs = validate_hanzi_for_publish(entry)
            if errs:
                raise CommandError(f"Hanzi {char_hans} (u{cp_hex}) failed validation: {errs}")

            if not dry_run:
                entry.save()
                matching_works = [w for w in all_works if char_hans in work_char_sets[w.id]]
                if matching_works:
                    entry.related_works.set(matching_works)
                # Sync verified ZhuyinLexiconEntry for hans (and hant if distinct)
                for key in dict.fromkeys([char_hans, char_hant]):
                    if not key or len(key) != 1:
                        continue
                    zobj = ZhuyinLexiconEntry.objects.filter(tenant=tenant, char=key).first()
                    if zobj is None:
                        ZhuyinLexiconEntry.objects.create(
                            tenant=tenant,
                            char=key,
                            script="both" if char_hans == char_hant else ("hans" if key == char_hans else "hant"),
                            primary_zhuyin=primary_zhuyin,
                            readings_json=list(dict.fromkeys([primary_zhuyin, *(az for _, az, _ in alt_readings)])),
                            source_tag="hanzi_entry",
                            lexicon_version="wave2",
                            is_verified=True,
                        )
                        zhuyin_synced += 1
                    elif not zobj.is_verified:
                        zobj.primary_zhuyin = primary_zhuyin
                        zobj.readings_json = list(dict.fromkeys([primary_zhuyin, *(zobj.readings_json or [])]))
                        zobj.is_verified = True
                        zobj.save(update_fields=["primary_zhuyin", "readings_json", "is_verified", "updated_at"])
                        zhuyin_synced += 1

            if created:
                hanzi_created += 1
            else:
                hanzi_updated += 1

        self.stdout.write(
            f"[hanzi] created={hanzi_created} updated={hanzi_updated} zhuyin_synced={zhuyin_synced}"
        )

        # 3. Daily Poem Calendar (91 consecutive days)
        poetry_works = list(
            ReadingWork.objects.filter(
                tenant=tenant, channel=CHANNEL_POETRY, status=CONTENT_STATUS_PUBLISHED
            ).order_by("sort_order", "slug")
        )
        if not poetry_works:
            raise CommandError("No published poetry works found to schedule DailyPoemCard entries.")

        dp_created = 0
        dp_updated = 0
        for offset in range(num_days):
            target_date = start_date + timedelta(days=offset)
            work = poetry_works[offset % len(poetry_works)]
            lines_hans = _extract_card_lines(work, "hans")
            lines_hant = _extract_card_lines(work, "hant")
            if not lines_hans or len(lines_hans) != len(lines_hant):
                continue
            note_tip = DAILY_MICRO_NOTES[offset % len(DAILY_MICRO_NOTES)]
            micro_note = (
                f"{work.summary_en.strip()} {note_tip}".strip()
                if work.summary_en
                else note_tip
            )
            card, created = DailyPoemCard.objects.get_or_create(
                tenant=tenant,
                display_date=target_date,
                defaults={"poem_title_hans": work.title_hans},
            )
            card.poem_title_hans = work.title_hans
            card.poem_title_hant = work.title_hant or work.title_hans
            card.poem_title_en = work.title_en
            card.dynasty_hans = work.dynasty_hans
            card.dynasty_hant = work.dynasty_hant or work.dynasty_hans
            card.dynasty_en = work.dynasty_en
            card.author_hans = work.author_hans
            card.author_hant = work.author_hant or work.author_hans
            card.author_en = work.author_en
            card.lines_hans = lines_hans
            card.lines_hant = lines_hant
            card.micro_note_en = micro_note
            card.linked_work = work
            card.status = CONTENT_STATUS_PUBLISHED
            card.unpublish_reason = ""
            errs = validate_daily_poem_for_publish(card)
            if errs:
                raise CommandError(f"DailyPoem {target_date} failed validation: {errs}")
            if not dry_run:
                card.save()
            if created:
                dp_created += 1
            else:
                dp_updated += 1

        self.stdout.write(
            f"[daily-poem] created={dp_created} updated={dp_updated} range={start_date}..{start_date + timedelta(days=num_days - 1)}"
        )
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY RUN: no DB changes written."))
        else:
            self.stdout.write(self.style.SUCCESS("MOYUN Wave 2 content seeded successfully."))
