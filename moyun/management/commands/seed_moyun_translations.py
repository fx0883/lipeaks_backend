import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from moyun.models import (
    CourseLesson,
    CourseLevel,
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    ReadingWork,
)
from moyun.serializers.i18n import validate_translations_json
from moyun.services.revalidate import schedule_revalidate
from tenants.models import Tenant

TRANSLATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "translations"

SUPPORTED_MODELS = ("guides", "levels", "daily", "hanzi", "works", "lessons")


def _load_json(path: Path):
    if not path.is_file():
        raise CommandError(f"Translation bundle not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _merge_translations(existing: dict | None, incoming: dict) -> dict:
    merged: dict = {}
    if isinstance(existing, dict):
        for loc, bucket in existing.items():
            if isinstance(bucket, dict):
                merged[loc] = dict(bucket)
    for loc, bucket in (incoming or {}).items():
        if not isinstance(bucket, dict):
            continue
        target = dict(merged.get(loc) or {})
        for k, v in bucket.items():
            if v is None:
                continue
            if isinstance(v, str) and not v.strip():
                continue
            target[k] = v
        merged[loc] = target
    return validate_translations_json(merged)


def _resolve_tenant(tenant_code: str | None) -> Tenant:
    code = (tenant_code or "moyun").strip()
    tenant = Tenant.objects.filter(code=code).first()
    if not tenant:
        raise CommandError(f"Tenant not found for code='{code}'.")
    return tenant


class Command(BaseCommand):
    help = "Idempotently seed zh-Hans/zh-Hant translations_json and optional inline localized fields for MOYUN models."

    def add_arguments(self, parser):
        parser.add_argument(
            "--model",
            type=str,
            default="all",
            help="Comma-separated list of models: all,guides,levels,daily,hanzi,works,lessons",
        )
        parser.add_argument(
            "--tenant",
            type=str,
            default="moyun",
            help="Tenant code to scope updates (default: moyun).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report counts without modifying the database.",
        )
        parser.add_argument(
            "--no-revalidate",
            action="store_true",
            help="Skip triggering Next.js ISR revalidation webhooks.",
        )

    def handle(self, *args, **options):
        raw_models = str(options["model"] or "all").strip().lower()
        if raw_models == "all":
            targets = list(SUPPORTED_MODELS)
        else:
            targets = [m.strip() for m in raw_models.split(",") if m.strip()]
            invalid = [m for m in targets if m not in SUPPORTED_MODELS]
            if invalid:
                raise CommandError(
                    f"Unknown model(s): {', '.join(invalid)}. Allowed: all, {', '.join(SUPPORTED_MODELS)}"
                )

        tenant = _resolve_tenant(options.get("tenant"))
        dry_run = bool(options["dry_run"])
        no_revalidate = bool(options["no_revalidate"])
        tags: set[str] = set()

        for target in targets:
            if target == "guides":
                self._seed_guides(tenant, dry_run, tags)
            elif target == "levels":
                self._seed_levels(tenant, dry_run, tags)
            elif target == "daily":
                self._seed_daily(tenant, dry_run, tags)
            elif target == "hanzi":
                self._seed_hanzi(tenant, dry_run, tags)
            elif target == "works":
                self._seed_works(tenant, dry_run, tags)
            elif target == "lessons":
                self._seed_lessons(tenant, dry_run, tags)

        if not dry_run and not no_revalidate and tags:
            try:
                schedule_revalidate(sorted(tags))
            except Exception as exc:
                self.stderr.write(f"Warning: revalidate webhook skipped ({exc})")

        mode_label = "DRY RUN" if dry_run else "SEEDED"
        self.stdout.write(
            self.style.SUCCESS(
                f"seed_moyun_translations [{mode_label}] tenant={tenant.code} complete for: {', '.join(targets)}"
            )
        )

    def _seed_guides(self, tenant: Tenant, dry_run: bool, tags: set[str]) -> None:
        data = _load_json(TRANSLATIONS_DIR / "guides.json")
        if not isinstance(data, dict):
            raise CommandError("guides.json must be an object keyed by slug.")
        updated = 0
        missing = []
        with transaction.atomic():
            for slug, tr in data.items():
                obj = GuideArticle.objects.filter(tenant=tenant, slug=slug).first()
                if not obj:
                    missing.append(slug)
                    continue
                merged = _merge_translations(obj.translations_json, tr)
                if not dry_run:
                    obj.translations_json = merged
                    obj.save(update_fields=["translations_json", "updated_at"])
                tags.add(f"moyun:guide:{slug}")
                updated += 1
            if dry_run:
                transaction.set_rollback(True)
        tags.add("moyun:guides")
        self.stdout.write(f"  guides: matched={updated}, missing={len(missing)} {missing or ''}")

    def _seed_levels(self, tenant: Tenant, dry_run: bool, tags: set[str]) -> None:
        data = _load_json(TRANSLATIONS_DIR / "course_levels.json")
        if not isinstance(data, dict):
            raise CommandError("course_levels.json must be an object keyed by slug.")
        updated = 0
        missing = []
        with transaction.atomic():
            for slug, tr in data.items():
                obj = CourseLevel.objects.filter(tenant=tenant, slug=slug).first()
                if not obj:
                    missing.append(slug)
                    continue
                merged = _merge_translations(obj.translations_json, tr)
                if not dry_run:
                    obj.translations_json = merged
                    obj.save(update_fields=["translations_json", "updated_at"])
                tags.add(f"moyun:course-level:{slug}")
                updated += 1
            if dry_run:
                transaction.set_rollback(True)
        tags.add("moyun:courses")
        self.stdout.write(f"  levels: matched={updated}, missing={len(missing)} {missing or ''}")

    def _seed_daily(self, tenant: Tenant, dry_run: bool, tags: set[str]) -> None:
        data = _load_json(TRANSLATIONS_DIR / "daily_poems.json")
        by_date = data.get("by_date") or {}
        by_title_note = data.get("by_title_note") or {}
        by_title = data.get("by_title") or {}

        updated = 0
        unmatched = []
        with transaction.atomic():
            for obj in DailyPoemCard.objects.filter(tenant=tenant).order_by("display_date"):
                date_key = obj.display_date.isoformat()
                note_key = f"{obj.poem_title_hans}||{obj.micro_note_en}"
                tr = by_date.get(date_key) or by_title_note.get(note_key) or by_title.get(obj.poem_title_hans)
                if not tr:
                    unmatched.append((date_key, obj.poem_title_hans))
                    continue
                merged = _merge_translations(obj.translations_json, tr)
                if not dry_run:
                    obj.translations_json = merged
                    obj.save(update_fields=["translations_json", "updated_at"])
                updated += 1
            if dry_run:
                transaction.set_rollback(True)
        tags.add("moyun:daily")
        self.stdout.write(f"  daily: matched={updated}, unmatched={len(unmatched)} {unmatched[:5] if unmatched else ''}")

    def _seed_hanzi(self, tenant: Tenant, dry_run: bool, tags: set[str]) -> None:
        data = _load_json(TRANSLATIONS_DIR / "hanzi.json")
        if not isinstance(data, dict):
            raise CommandError("hanzi.json must be an object keyed by lowercase codepoint_hex.")
        updated = 0
        missing = []
        with transaction.atomic():
            for hex_key, tr in data.items():
                norm_hex = str(hex_key).strip().lower().lstrip("u")
                obj = HanziEntry.objects.filter(tenant=tenant, codepoint_hex=norm_hex).first()
                if not obj:
                    missing.append(norm_hex)
                    continue
                merged = _merge_translations(obj.translations_json, tr)
                if not dry_run:
                    obj.translations_json = merged
                    obj.save(update_fields=["translations_json", "updated_at"])
                tags.add(f"moyun:hanzi:u{norm_hex}")
                updated += 1
            if dry_run:
                transaction.set_rollback(True)
        tags.add("moyun:hanzi")
        self.stdout.write(f"  hanzi: matched={updated}, missing={len(missing)} {missing or ''}")

    def _seed_works(self, tenant: Tenant, dry_run: bool, tags: set[str]) -> None:
        data = _load_json(TRANSLATIONS_DIR / "works.json")
        if not isinstance(data, dict):
            raise CommandError("works.json must be an object keyed by slug (or channel/slug).")
        updated = 0
        missing = []
        with transaction.atomic():
            for raw_key, payload in data.items():
                channel = payload.get("channel") if isinstance(payload, dict) else None
                if "/" in raw_key:
                    key_channel, slug = raw_key.split("/", 1)
                    channel = channel or key_channel
                else:
                    slug = raw_key
                qs = ReadingWork.objects.filter(tenant=tenant, slug=slug)
                if channel:
                    qs = qs.filter(channel=channel)
                obj = qs.first()
                if not obj:
                    missing.append(raw_key)
                    continue

                tr_in = (
                    payload.get("translations_json")
                    if isinstance(payload, dict) and "translations_json" in payload
                    else payload
                )
                merged = _merge_translations(obj.translations_json, tr_in)
                update_fields = ["translations_json", "updated_at"]

                # Only merge zh/zh_hant into cultural_story_json when it is already a dict;
                # never clobber list-shaped cultural_story_json entries!
                zh_story = (tr_in.get("zh-Hans") or {}).get("cultural_story")
                hant_story = (tr_in.get("zh-Hant") or {}).get("cultural_story")
                if isinstance(obj.cultural_story_json, dict) and (
                    (isinstance(zh_story, str) and zh_story.strip())
                    or (isinstance(hant_story, str) and hant_story.strip())
                ):
                    story_json = dict(obj.cultural_story_json)
                    if isinstance(zh_story, str) and zh_story.strip():
                        story_json["zh"] = zh_story.strip()
                    if isinstance(hant_story, str) and hant_story.strip():
                        story_json["zh_hant"] = hant_story.strip()
                    obj.cultural_story_json = story_json
                    update_fields.append("cultural_story_json")

                lit_rows = list(obj.literal_translation_json) if isinstance(obj.literal_translation_json, list) else []
                zh_lit = (
                    payload.get("literal_lines_zh")
                    if isinstance(payload, dict)
                    else None
                )
                hant_lit = (
                    payload.get("literal_lines_hant")
                    if isinstance(payload, dict)
                    else None
                )
                if zh_lit is not None or hant_lit is not None:
                    if zh_lit is not None:
                        if not isinstance(zh_lit, list) or len(zh_lit) != len(lit_rows):
                            raise CommandError(
                                f"ReadingWork '{raw_key}': literal_lines_zh must be a list of len {len(lit_rows)}"
                            )
                    if hant_lit is not None:
                        if not isinstance(hant_lit, list) or len(hant_lit) != len(lit_rows):
                            raise CommandError(
                                f"ReadingWork '{raw_key}': literal_lines_hant must be a list of len {len(lit_rows)}"
                            )
                    new_rows = []
                    for i, row in enumerate(lit_rows):
                        r = dict(row) if isinstance(row, dict) else {"en": str(row)}
                        if zh_lit is not None:
                            r["literal_zh"] = zh_lit[i]
                        if hant_lit is not None:
                            r["literal_hant"] = hant_lit[i]
                        new_rows.append(r)
                    obj.literal_translation_json = new_rows
                    update_fields.append("literal_translation_json")

                comm_hant = (
                    payload.get("commentary_chapters_hant")
                    if isinstance(payload, dict)
                    else None
                )
                if isinstance(comm_hant, dict) and isinstance(obj.commentary_scripts_json, list):
                    changed_comm = False
                    new_scripts = []
                    for entry in obj.commentary_scripts_json:
                        if not isinstance(entry, dict):
                            new_scripts.append(entry)
                            continue
                        row = dict(entry)
                        ch_key = str(row.get("chapter_key") or "").strip()
                        hant_entry = comm_hant.get(ch_key)
                        if isinstance(hant_entry, dict):
                            th = str(hant_entry.get("title_hant") or "").strip()
                            sh = str(hant_entry.get("script_hant") or "").strip()
                            if th:
                                row["title_hant"] = th
                                changed_comm = True
                            if sh:
                                row["script_hant"] = sh
                                changed_comm = True
                        new_scripts.append(row)
                    if changed_comm:
                        obj.commentary_scripts_json = new_scripts
                        update_fields.append("commentary_scripts_json")

                if not dry_run:
                    obj.translations_json = merged
                    obj.save(update_fields=sorted(set(update_fields)))
                tags.add(f"moyun:work:{slug}")
                updated += 1
            if dry_run:
                transaction.set_rollback(True)
        tags.add("moyun:works")
        self.stdout.write(f"  works: matched={updated}, missing={len(missing)} {missing or ''}")

    def _seed_lessons(self, tenant: Tenant, dry_run: bool, tags: set[str]) -> None:
        files = sorted(TRANSLATIONS_DIR.glob("lessons_level_*.json"))
        if not files:
            raise CommandError(f"No lessons_level_*.json files found in {TRANSLATIONS_DIR}")
        updated = 0
        missing = []
        with transaction.atomic():
            for fp in files:
                level_slug = fp.stem.removeprefix("lessons_level_")
                data = _load_json(fp)
                if not isinstance(data, dict):
                    raise CommandError(f"{fp.name} must be an object keyed by lesson slug.")
                for lesson_slug, payload in data.items():
                    obj = CourseLesson.objects.filter(
                        tenant=tenant, level__slug=level_slug, slug=lesson_slug
                    ).first()
                    if not obj:
                        missing.append(f"{level_slug}/{lesson_slug}")
                        continue

                    update_fields = ["translations_json", "updated_at"]
                    tr_in = payload.get("translations_json") or {}
                    obj.translations_json = _merge_translations(obj.translations_json, tr_in)

                    for field_name in ("vocab_json", "review_vocab_json", "support_vocab_json"):
                        patch_list = payload.get(field_name)
                        if isinstance(patch_list, list):
                            cur_list = list(getattr(obj, field_name) or [])
                            if len(patch_list) != len(cur_list):
                                raise CommandError(
                                    f"Lesson '{level_slug}/{lesson_slug}' {field_name} length mismatch: {len(patch_list)} != {len(cur_list)}"
                                )
                            merged_list = []
                            for cur_item, patch_item in zip(cur_list, patch_list):
                                row = dict(cur_item) if isinstance(cur_item, dict) else {}
                                if isinstance(patch_item, dict):
                                    for k, v in patch_item.items():
                                        if k.endswith("_zh") or k.endswith("_hant"):
                                            if v is None:
                                                continue
                                            if isinstance(v, str) and not v.strip():
                                                continue
                                            row[k] = v
                                merged_list.append(row)
                            setattr(obj, field_name, merged_list)
                            update_fields.append(field_name)

                    grammar_patch = payload.get("grammar_json")
                    if isinstance(grammar_patch, list):
                        cur_g = list(obj.grammar_json or [])
                        if len(grammar_patch) != len(cur_g):
                            raise CommandError(
                                f"Lesson '{level_slug}/{lesson_slug}' grammar_json length mismatch: {len(grammar_patch)} != {len(cur_g)}"
                            )
                        merged_g = []
                        for cur_item, patch_item in zip(cur_g, grammar_patch):
                            row = dict(cur_item) if isinstance(cur_item, dict) else {}
                            if isinstance(patch_item, dict):
                                for k, v in patch_item.items():
                                    if k.endswith("_zh") or k.endswith("_hant"):
                                        if v is None:
                                            continue
                                        if isinstance(v, str) and not v.strip():
                                            continue
                                        row[k] = v
                            merged_g.append(row)
                        obj.grammar_json = merged_g
                        update_fields.append("grammar_json")

                    quiz_patch = payload.get("quiz_json")
                    if isinstance(quiz_patch, list):
                        cur_q = list(obj.quiz_json or [])
                        if len(quiz_patch) != len(cur_q):
                            raise CommandError(
                                f"Lesson '{level_slug}/{lesson_slug}' quiz_json length mismatch: {len(quiz_patch)} != {len(cur_q)}"
                            )
                        merged_q = []
                        for cur_item, patch_item in zip(cur_q, quiz_patch):
                            row = dict(cur_item) if isinstance(cur_item, dict) else {}
                            orig_ans = row.get("answer_index")
                            if isinstance(patch_item, dict):
                                if "prompt_zh" in patch_item:
                                    raise CommandError(
                                        f"Lesson '{level_slug}/{lesson_slug}' quiz patch must not include prompt_zh! Use instruction_zh/instruction_hant instead."
                                    )
                                for opt_key in ("options_zh", "options_hant"):
                                    if opt_key in patch_item:
                                        opt_val = patch_item[opt_key]
                                        if not isinstance(opt_val, list) or not isinstance(row.get("options"), list) or len(opt_val) != len(row["options"]):
                                            raise CommandError(
                                                f"Lesson '{level_slug}/{lesson_slug}' quiz {opt_key} must be a list matching options length"
                                            )
                                for arr_key, base_key in (("pairs_zh", "pairs"), ("pairs_hant", "pairs"), ("tiles_zh", "tiles"), ("tiles_hant", "tiles")):
                                    if arr_key in patch_item:
                                        arr_val = patch_item[arr_key]
                                        base_val = row.get(base_key)
                                        if not isinstance(arr_val, list) or not isinstance(base_val, list) or len(arr_val) != len(base_val):
                                            raise CommandError(
                                                f"Lesson '{level_slug}/{lesson_slug}' quiz {arr_key} must be a list matching {base_key} length"
                                            )
                                for k, v in patch_item.items():
                                    if k.endswith("_zh") or k.endswith("_hant"):
                                        if k == "prompt_zh":
                                            continue
                                        if v is None:
                                            continue
                                        if isinstance(v, str) and not v.strip():
                                            continue
                                        row[k] = v
                            if row.get("answer_index") != orig_ans:
                                raise CommandError(
                                    f"Lesson '{level_slug}/{lesson_slug}' quiz answer_index changed!"
                                )
                            merged_q.append(row)
                        obj.quiz_json = merged_q
                        update_fields.append("quiz_json")

                    lines_patch = payload.get("lines_json")
                    if isinstance(lines_patch, list):
                        cur_lines = list(obj.lines_json or [])
                        if len(lines_patch) != len(cur_lines):
                            raise CommandError(
                                f"Lesson '{level_slug}/{lesson_slug}' lines_json length mismatch: {len(lines_patch)} != {len(cur_lines)}"
                            )
                        allowed_line_keys = {
                            "scene_title_zh",
                            "scene_title_hant",
                            "scene_setting_zh",
                            "scene_setting_hant",
                            "speaker_label_zh",
                            "speaker_label_hant",
                            "sandhi_notes_zh",
                            "sandhi_notes_hant",
                        }
                        merged_lines = []
                        for cur_item, patch_item in zip(cur_lines, lines_patch):
                            row = dict(cur_item) if isinstance(cur_item, dict) else {}
                            if isinstance(patch_item, dict):
                                for k, v in patch_item.items():
                                    if k not in allowed_line_keys:
                                        continue
                                    if isinstance(v, str) and not v.strip():
                                        continue
                                    if v is None:
                                        continue
                                    row[k] = v
                            merged_lines.append(row)
                        obj.lines_json = merged_lines
                        update_fields.append("lines_json")

                    wc_patch = payload.get("writing_chars_json")
                    if isinstance(wc_patch, list):
                        cur_wc = list(obj.writing_chars_json or [])
                        if len(wc_patch) != len(cur_wc):
                            raise CommandError(
                                f"Lesson '{level_slug}/{lesson_slug}' writing_chars_json length mismatch: {len(wc_patch)} != {len(cur_wc)}"
                            )
                        allowed_wc_keys = {
                            "meaning_zh",
                            "meaning_hant",
                            "mnemonic_zh",
                            "mnemonic_hant",
                            "writing_tip_zh",
                            "writing_tip_hant",
                        }
                        merged_wc = []
                        for cur_item, patch_item in zip(cur_wc, wc_patch):
                            row = dict(cur_item) if isinstance(cur_item, dict) else {}
                            if isinstance(patch_item, dict):
                                for k, v in patch_item.items():
                                    if k not in allowed_wc_keys:
                                        continue
                                    if isinstance(v, str) and not v.strip():
                                        continue
                                    if v is None:
                                        continue
                                    row[k] = v
                            merged_wc.append(row)
                        obj.writing_chars_json = merged_wc
                        update_fields.append("writing_chars_json")

                    if not dry_run:
                        obj.save(update_fields=sorted(set(update_fields)))
                    tags.add(f"moyun:course-lesson:{level_slug}:{lesson_slug}")
                    updated += 1
            if dry_run:
                transaction.set_rollback(True)
        tags.add("moyun:courses")
        self.stdout.write(f"  lessons: matched={updated}, missing={len(missing)} {missing[:5] if missing else ''}")

