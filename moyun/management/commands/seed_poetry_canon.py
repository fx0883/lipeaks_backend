import json
import os
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from moyun.constants import CONTENT_STATUS_PUBLISHED
from moyun.models import DailyPoemCard, HanziEntry, ReadingWork, ZhuyinLexiconEntry
from moyun.services.publish_validator import validate_work_for_publish
from moyun.services.storage import promote_work_media_to_public, resolve_private_path
from moyun.services.tenant import get_moyun_tenant
from moyun.services.work_pdf import render_work_pdf

DEFAULT_DATA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "data",
    "poetry-canon-wave1.json",
)


def _build_lines_with_default_timing(raw_lines):
    lines = []
    normal_cursor = 0
    slow_cursor = 0
    prev_stanza = None
    for lidx, raw_line in enumerate(raw_lines):
        if isinstance(raw_line, dict):
            chars = raw_line.get("chars") or []
            stanza_index = raw_line.get("stanza_index")
            stanza_label_hans = raw_line.get("stanza_label_hans")
            stanza_label_hant = raw_line.get("stanza_label_hant")
            stanza_label_en = raw_line.get("stanza_label_en")
            spoken_text = raw_line.get("spoken_text")
        else:
            chars = raw_line
            stanza_index = None
            stanza_label_hans = stanza_label_hant = stanza_label_en = spoken_text = None

        if prev_stanza is not None and stanza_index is not None and stanza_index != prev_stanza:
            normal_cursor += 700  # extra stanza pause (total 1150ms vs 450ms)
            slow_cursor += 750    # extra stanza pause (total 1500ms vs 750ms)
        prev_stanza = stanza_index

        n_dur = max(1, len(chars)) * 420
        s_dur = max(1, len(chars)) * 620
        built_chars = []
        for cidx, ch in enumerate(chars):
            c_copy = dict(ch)
            c_copy["timing"] = {
                "normal": {
                    "start_ms": normal_cursor + (n_dur * cidx) // max(1, len(chars)),
                    "end_ms": normal_cursor + (n_dur * (cidx + 1)) // max(1, len(chars)),
                },
                "slow": {
                    "start_ms": slow_cursor + (s_dur * cidx) // max(1, len(chars)),
                    "end_ms": slow_cursor + (s_dur * (cidx + 1)) // max(1, len(chars)),
                },
            }
            built_chars.append(c_copy)
        line_obj = {
            "line_index": lidx,
            "timing": {
                "normal": {"start_ms": normal_cursor, "end_ms": normal_cursor + n_dur},
                "slow": {"start_ms": slow_cursor, "end_ms": slow_cursor + s_dur},
            },
            "chars": built_chars,
        }
        if stanza_index is not None:
            line_obj["stanza_index"] = stanza_index
        if stanza_label_hans:
            line_obj["stanza_label_hans"] = stanza_label_hans
        if stanza_label_hant:
            line_obj["stanza_label_hant"] = stanza_label_hant
        if stanza_label_en:
            line_obj["stanza_label_en"] = stanza_label_en
        if spoken_text:
            line_obj["spoken_text"] = spoken_text
        lines.append(line_obj)
        normal_cursor += n_dur + 450
        slow_cursor += s_dur + 750
    return lines


def _ensure_work_pdfs(work: ReadingWork) -> None:
    for variant in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
        rel = f"admin_staging/{work.id}/{variant}.pdf"
        abs_p = resolve_private_path(rel)
        render_work_pdf(work, abs_p, variant=variant, sample_pack_footer=False)
        setattr(work, f"pdf_{variant.replace('-', '_')}_path", rel)
    work.save()


def _sync_zhuyin_from_work(tenant, work: ReadingWork) -> int:
    count = 0
    for line in work.lines_json or []:
        if not isinstance(line, dict):
            continue
        for ch in line.get("chars") or []:
            if not isinstance(ch, dict):
                continue
            zy = (ch.get("zhuyin") or "").strip()
            if not zy:
                continue
            for key in ((ch.get("hans") or "").strip(), (ch.get("hant") or "").strip()):
                if not key or len(key) != 1:
                    continue
                obj = ZhuyinLexiconEntry.objects.filter(tenant=tenant, char=key).first()
                if obj is None:
                    ZhuyinLexiconEntry.objects.create(
                        tenant=tenant,
                        char=key,
                        script="both" if ch.get("hans") == ch.get("hant") else ("hans" if key == ch.get("hans") else "hant"),
                        primary_zhuyin=zy,
                        readings_json=[zy],
                        source_tag="editorial_work",
                        lexicon_version="wave1a",
                        is_verified=True,
                    )
                    count += 1
                elif not obj.is_verified:
                    obj.primary_zhuyin = zy
                    obj.readings_json = list(dict.fromkeys([zy, *(obj.readings_json or [])]))
                    obj.is_verified = True
                    obj.save(update_fields=["primary_zhuyin", "readings_json", "is_verified", "updated_at"])
                    count += 1
    return count


class Command(BaseCommand):
    help = "Idempotently seed MOYUN Tang Poetry & Song Ci Dual-Core canon from poetry-canon-wave1.json."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=DEFAULT_DATA_PATH, help="Path to poetry canon JSON.")
        parser.add_argument("--wave", choices=("1a", "1b", "all"), default="1a")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--reset-audio", action="store_true")
        parser.add_argument("--skip-pdfs", action="store_true")

    def handle(self, *args, **options):
        source = options["source"]
        if not os.path.isfile(source):
            raise CommandError(f"Canon JSON not found: {source}")
        with open(source, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        if not isinstance(payload, dict) or not isinstance(payload.get("works"), list):
            raise CommandError("Canon JSON must be a top-level object with a 'works' array.")

        wave_filter = options["wave"]
        dry_run = options["dry_run"]
        reset_audio = options["reset_audio"]
        skip_pdfs = options["skip_pdfs"]

        selected = [
            w for w in payload["works"]
            if wave_filter == "all" or str(w.get("wave", "1a")).lower() == wave_filter
        ]
        if not selected:
            raise CommandError(f"No works matched wave={wave_filter}.")

        tenant = get_moyun_tenant()
        now = timezone.now()
        seeded = {}
        zy_added = 0

        for spec in selected:
            slug = spec["slug"]
            existing = ReadingWork.objects.filter(
                tenant=tenant, channel=spec.get("channel", "poetry"), slug=slug
            ).first()
            has_audio = bool(existing and existing.audio_normal_path and existing.audio_slow_path)
            keep_audio = has_audio and not reset_audio

            if dry_run:
                char_total = sum(len(l.get("chars") or []) for l in spec.get("lines") or [])
                self.stdout.write(f"[dry-run] {spec['tradition']}/{slug} ({spec['title_hans']}) chars={char_total} lines={len(spec.get('lines') or [])}")
                continue

            lines_payload = (
                existing.lines_json
                if keep_audio and existing.lines_json
                else _build_lines_with_default_timing(spec["lines"])
            )
            defaults = {
                "series_slug": spec.get("series_slug", ""),
                "tradition": spec["tradition"],
                "literary_form": spec["literary_form"],
                "cipai_hans": spec.get("cipai_hans", ""),
                "cipai_hant": spec.get("cipai_hant", ""),
                "cipai_en": spec.get("cipai_en", ""),
                "subtitle_hans": spec.get("subtitle_hans", ""),
                "subtitle_hant": spec.get("subtitle_hant", ""),
                "subtitle_en": spec.get("subtitle_en", ""),
                "preface_hans": spec.get("preface_hans", ""),
                "preface_hant": spec.get("preface_hant", ""),
                "preface_en": spec.get("preface_en", ""),
                "title_hans": spec["title_hans"],
                "title_hant": spec["title_hant"],
                "title_en": spec["title_en"],
                "author_hans": spec["author_hans"],
                "author_hant": spec["author_hant"],
                "author_en": spec["author_en"],
                "dynasty_hans": spec["dynasty_hans"],
                "dynasty_hant": spec["dynasty_hant"],
                "dynasty_en": spec["dynasty_en"],
                "theme_tags_json": spec.get("theme_tags_json", []),
                "difficulty_tier": int(spec.get("difficulty_tier", 1)),
                "sort_order": int(spec.get("sort_order", 100)),
                "pronunciation_dict_json": spec.get("pronunciation_dict_json", []),
                "source_edition": spec.get("source_edition", ""),
                "provenance_json": spec.get("provenance_json", payload.get("provenance", {})),
                "illustration_url": spec.get("illustration_url", ""),
                "illustration_alt_en": spec.get("illustration_alt_en", ""),
                "illustration_caption_zh": spec.get("illustration_caption_zh", ""),
                "illustration_focal_point": spec.get("illustration_focal_point", "60% 50%"),
                "commentary_scripts_json": spec.get("commentary_scripts_json", []),
                "summary_en": spec["summary_en"],
                "summary_zh": spec.get("summary_zh", ""),
                "reading_card_json": spec.get("reading_card_json", []),
                "lines_json": lines_payload,
                "literal_translation_json": spec.get("literal_translation_json", []),
                "modern_translation_en": spec["modern_translation_en"],
                "cultural_story_json": spec.get("cultural_story_json", {}),
                "cultural_note_json": spec.get("cultural_note_json", {}),
                "faq_json": spec.get("faq_json", []),
                "academic_extension_json": spec.get("academic_extension_json", {}),
                "status": CONTENT_STATUS_PUBLISHED,
                "published_at": existing.published_at if existing and existing.published_at else now,
            }
            if reset_audio:
                defaults["audio_normal_path"] = ""
                defaults["audio_slow_path"] = ""

            work, _ = ReadingWork.objects.update_or_create(
                tenant=tenant,
                channel=spec.get("channel", "poetry"),
                slug=slug,
                defaults=defaults,
            )
            if not skip_pdfs:
                _ensure_work_pdfs(work)
                errors = validate_work_for_publish(work)
                if errors:
                    raise CommandError(f"Validation failed for {slug}: {errors}")
                promote_work_media_to_public(work)
            zy_added += _sync_zhuyin_from_work(tenant, work)
            seeded[slug] = work
            self.stdout.write(self.style.SUCCESS(f"[ok] {work.tradition}/{slug} ({work.char_count} chars)"))

        if dry_run:
            return

        # Wire cross-work and hanzi relations for seeded works
        hanzi_by_char = {
            h.char_hans: h
            for h in HanziEntry.objects.filter(tenant=tenant, status="published")
        }
        for spec in selected:
            work = seeded.get(spec["slug"])
            if not work:
                continue
            rel_slugs = spec.get("related_work_slugs") or []
            if rel_slugs:
                rel_qs = ReadingWork.objects.filter(tenant=tenant, slug__in=rel_slugs, status="published")
                work.related_works.set(list(rel_qs))
            rel_chars = spec.get("related_hanzi_chars") or []
            if rel_chars:
                matched_h = [hanzi_by_char[c] for c in rel_chars if c in hanzi_by_char]
                if matched_h:
                    work.related_hanzi.set(matched_h)

        # Ensure at least one Song Ci DailyPoemCard is scheduled for tomorrow/past without colliding today's card
        shui_diao = seeded.get("shui-diao-ge-tou-ming-yue-ji-shi-you")
        if shui_diao:
            DailyPoemCard.objects.update_or_create(
                tenant=tenant,
                display_date=now.date() - timedelta(days=1),
                defaults={
                    "poem_title_hans": "水调歌头·明月几时有",
                    "poem_title_hant": "水調歌頭·明月幾時有",
                    "poem_title_en": "Prelude to Water Melody",
                    "dynasty_hans": "宋",
                    "dynasty_hant": "宋",
                    "dynasty_en": "Song",
                    "author_hans": "苏轼",
                    "author_hant": "蘇軾",
                    "author_en": "Su Shi",
                    "lines_hans": ["明月几时有？把酒问青天。", "不知天上宫阙，今夕是何年。", "但愿人长久，千里共婵娟。"],
                    "lines_hant": ["明月幾時有？把酒問青天。", "不知天上宮闕，今夕是何年。", "但願人長久，千里共嬋娟。"],
                    "micro_note_en": "Su Shi's iconic Mid-Autumn lyric pairing cosmic wonder with enduring kinship across distance.",
                    "linked_work": shui_diao,
                    "status": CONTENT_STATUS_PUBLISHED,
                },
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {len(seeded)} poetry/ci works (wave={wave_filter}), synced {zy_added} zhuyin entries."
            )
        )
