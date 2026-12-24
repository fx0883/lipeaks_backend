import json
import os
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from moyun.constants import CONTENT_STATUS_DRAFT, CONTENT_STATUS_PUBLISHED, PDF_VARIANTS
from moyun.models import CourseLesson, CourseLevel, PresetWordlist, ReadingWork
from moyun.services.course_pdf import render_course_lesson_pdf
from moyun.services.course_validator import validate_course_lesson_for_publish
from moyun.services.storage import promote_lesson_media_to_public, resolve_private_path
from moyun.services.tenant import get_moyun_tenant
from moyun.services.tts_service import (
    all_coach_audio_present,
    all_terms_present_in_map,
    generate_lesson_coach_tts,
    generate_lesson_tts,
    generate_lesson_vocab_tts,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_REQUIRED_STRING_FIELDS = (
    "level_slug",
    "slug",
    "title_en",
    "title_hans",
    "title_hant",
    "summary_en",
)


def _strip_mock_urls(items: list[dict], keys_to_drop: tuple[str, ...]) -> list[dict]:
    cleaned: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        row = {k: v for k, v in item.items() if k not in keys_to_drop}
        cleaned.append(row)
    return cleaned


def _extract_unique_cjk(lesson: CourseLesson) -> str:
    seen: list[str] = []
    seen_set: set[str] = set()
    for v in lesson.vocab_json or []:
        for ch in str(v.get("hans") or ""):
            if _CJK_RE.match(ch) and ch not in seen_set:
                seen_set.add(ch)
                seen.append(ch)
    for line in lesson.lines_json or []:
        for c in line.get("chars") or []:
            ch = str(c.get("hans") or "").strip()
            if len(ch) == 1 and _CJK_RE.match(ch) and ch not in seen_set:
                seen_set.add(ch)
                seen.append(ch)
    return "".join(seen)


def _load_skills_env_if_present(stdout=None, style=None) -> None:
    """Silently load local skills .env without overriding already-set env vars."""
    env_path = os.path.normpath(
        os.path.join(settings.BASE_DIR, "..", "lipeaks_moyun", ".agents", "skills", ".env")
    )
    if not os.path.isfile(env_path):
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except Exception as exc:
        if stdout is not None and style is not None:
            stdout.write(style.WARNING(f"[env]  Skipped optional local .env ({type(exc).__name__})."))


def _validate_positive_int(raw_value, flag_name: str) -> int:
    if isinstance(raw_value, bool):
        raise CommandError(f"{flag_name} must be an integer >= 1.")
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise CommandError(f"{flag_name} must be an integer >= 1.") from exc
    if value < 1:
        raise CommandError(f"{flag_name} must be >= 1.")
    return value


def _load_and_validate_mock_data(mock_path: str) -> dict:
    if not mock_path or not os.path.isfile(mock_path):
        raise CommandError(f"Mock JSON not found: {mock_path}")
    try:
        with open(mock_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise CommandError(f"Invalid JSON in {mock_path}: {exc.msg} (line {exc.lineno})") from exc

    if not isinstance(data, dict):
        raise CommandError("Mock JSON root must be an object.")

    pv = data.get("pedagogy_version", 2)
    if isinstance(pv, bool) or pv != 2:
        raise CommandError(f"Mock JSON pedagogy_version must be 2 (got {pv!r}).")

    missing = [
        field
        for field in _REQUIRED_STRING_FIELDS
        if not isinstance(data.get(field), str) or not data[field].strip()
    ]
    if missing:
        raise CommandError(f"Mock JSON missing required non-empty fields: {', '.join(missing)}")

    return data


def _add_common_seed_arguments(parser, *, mock_path_required: bool) -> None:
    parser.add_argument(
        "--mock-path",
        type=str,
        required=mock_path_required,
        default="" if not mock_path_required else None,
        help="Path to the lesson mock JSON file (absolute or relative to cwd).",
    )
    parser.add_argument(
        "--unit",
        type=int,
        default=None,
        help="Optional override for unit_number (>= 1).",
    )
    parser.add_argument(
        "--order",
        type=int,
        default=None,
        help="Optional override for lesson_order (>= 1).",
    )
    parser.add_argument(
        "--unit-title",
        type=str,
        default=None,
        help="Optional override for unit_title_en.",
    )
    parser.add_argument(
        "--run-tts",
        action="store_true",
        help="Generate real MiniMax dialogue, vocab, and bilingual coach audio.",
    )
    parser.add_argument(
        "--force-tts",
        action="store_true",
        help="Force regenerate all MiniMax TTS audio even if cached.",
    )
    parser.add_argument(
        "--render-pdfs",
        action="store_true",
        help="Render all 4 printable PDF variants.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Validate, promote all media to public, and publish lesson.",
    )
    parser.add_argument(
        "--allow-overwrite-published",
        action="store_true",
        help="Allow overwriting a published lesson without --publish (demotes it to draft).",
    )


def seed_v2_lesson_from_mock(
    stdout,
    style,
    *,
    mock_path: str,
    unit_override: int | None = None,
    order_override: int | None = None,
    unit_title_override: str | None = None,
    run_tts: bool = False,
    force_tts: bool = False,
    render_pdfs: bool = False,
    publish: bool = False,
    allow_overwrite_published: bool = False,
    max_new_vocab_tts: int = 120,
) -> CourseLesson:
    data = _load_and_validate_mock_data((mock_path or "").strip())

    raw_unit = unit_override if unit_override is not None else data.get("unit_number")
    raw_order = order_override if order_override is not None else data.get("lesson_order")
    unit_number = _validate_positive_int(1 if raw_unit is None else raw_unit, "--unit")
    lesson_order = _validate_positive_int(1 if raw_order is None else raw_order, "--order")

    if unit_title_override and unit_title_override.strip():
        unit_title_en = unit_title_override.strip()
    elif unit_override is not None and unit_override != data.get("unit_number"):
        unit_title_en = f"Unit {unit_number}"
    else:
        unit_title_en = data.get("unit_title_en") or f"Unit {unit_number}"

    wants_media_regen = bool(run_tts or force_tts or render_pdfs)
    if run_tts or force_tts:
        _load_skills_env_if_present(stdout=stdout, style=style)

    tenant = get_moyun_tenant()
    level = CourseLevel.objects.filter(tenant=tenant, slug=data["level_slug"]).first()
    if not level:
        raise CommandError(
            f"CourseLevel '{data['level_slug']}' not found; run seed_courses_phase1 first."
        )

    existing = CourseLesson.objects.filter(
        tenant=tenant, level=level, slug=data["slug"]
    ).first()
    if (
        existing
        and existing.status == CONTENT_STATUS_PUBLISHED
        and not publish
        and not allow_overwrite_published
        and not wants_media_regen
    ):
        raise CommandError(
            f"Refusing to overwrite published lesson '{level.slug}/{existing.slug}' "
            "without --publish (to re-validate & re-promote) or --allow-overwrite-published "
            "(to demote to draft)."
        )

    # Strip mock-only preview URLs/estimates; backend serializer injects live public URLs from maps.
    review_vocab = _strip_mock_urls(data.get("review_vocab_json") or [], ("audio_url",))
    core_vocab = _strip_mock_urls(data.get("vocab_json") or [], ("audio_url",))
    support_vocab = _strip_mock_urls(data.get("support_vocab_json") or [], ("audio_url",))
    quiz_items = _strip_mock_urls(data.get("quiz_json") or [], ("audio_url", "audio_clip_ms"))
    coach_scripts = _strip_mock_urls(
        data.get("coach_scripts_json") or [],
        (
            "coach_audio_en_url",
            "coach_audio_zh_url",
            "estimated_duration_ms_en",
            "estimated_duration_ms_zh",
        ),
    )
    writing_chars = _strip_mock_urls(
        data.get("writing_chars_json") or [],
        ("published_codepoint_hex", "audio_url", "audio_duration_ms"),
    )

    with transaction.atomic():
        lesson, created = CourseLesson.objects.get_or_create(
            tenant=tenant,
            level=level,
            slug=data["slug"],
            defaults={
                "unit_number": unit_number,
                "lesson_order": lesson_order,
                "status": CONTENT_STATUS_DRAFT,
            },
        )
        lesson.unit_number = unit_number
        lesson.unit_title_en = unit_title_en
        lesson.lesson_order = lesson_order
        lesson.pedagogy_version = 2
        lesson.default_scaffold = data.get("default_scaffold") or "full"
        lesson.review_label_en = data.get("review_label_en") or "Review"
        lesson.title_en = data["title_en"]
        lesson.title_hans = data["title_hans"]
        lesson.title_hant = data["title_hant"]
        lesson.summary_en = data["summary_en"]
        lesson.estimated_minutes = int(data.get("estimated_minutes") or 12)
        lesson.objectives_json = data.get("objectives_json") or []
        lesson.review_vocab_json = review_vocab
        lesson.vocab_json = core_vocab
        lesson.support_vocab_json = support_vocab
        lesson.proper_nouns_json = data.get("proper_nouns_json") or []
        lesson.pronunciation_dict_json = data.get("pronunciation_dict_json") or []
        lesson.lines_json = data.get("lines_json") or []
        lesson.grammar_json = data.get("grammar_json") or []
        lesson.writing_chars_json = writing_chars
        lesson.quiz_json = quiz_items
        lesson.scene_media_json = data.get("scene_media_json") or []
        lesson.coach_scripts_json = coach_scripts

        # Never leave unvalidated changes live as published.
        if lesson.status == CONTENT_STATUS_PUBLISHED and (
            wants_media_regen or allow_overwrite_published or not publish
        ):
            lesson.status = CONTENT_STATUS_DRAFT
        lesson.save()

        # Culture bridge work linking (best effort)
        works_meta = data.get("culture_bridge_works") or []
        if works_meta:
            slugs = []
            for wm in works_meta:
                href = str(wm.get("href") or "").strip("/")
                if href:
                    slugs.append(href.split("/")[-1])
            if slugs:
                matched_works = ReadingWork.objects.filter(tenant=tenant, slug__in=slugs)
                lesson.culture_bridge_works.set(matched_works)

        # Sync linked PresetWordlist
        chars_text = _extract_unique_cjk(lesson)
        if chars_text:
            code = f"course-{level.slug}-{lesson.slug}"
            wl, _ = PresetWordlist.objects.update_or_create(
                tenant=tenant,
                code=code,
                defaults={
                    "textbook_name": level.title_en[:120],
                    "volume_name": f"Unit {lesson.unit_number}",
                    "unit_name": f"L{lesson.lesson_order} · {lesson.title_en}"[:120],
                    "scope_label": f"{len(chars_text)} chars",
                    "characters_text": chars_text,
                    "unique_char_count": len(chars_text),
                    "is_available": lesson.status == CONTENT_STATUS_PUBLISHED,
                    "unavailable_reason": (
                        "" if lesson.status == CONTENT_STATUS_PUBLISHED else "Lesson updating."
                    ),
                    "sort_order": 100 + level.hsk_band * 100 + lesson.lesson_order,
                },
            )
            lesson.linked_wordlist = wl
            lesson.save(update_fields=["linked_wordlist", "updated_at"])

    action = "Created" if created else "Updated"
    stdout.write(
        f"[seed] {action} {level.slug}/{lesson.slug} "
        f"(id={lesson.id}, U{lesson.unit_number} L{lesson.lesson_order}, "
        f"title={lesson.unit_title_en!r}, status={lesson.status}, v2)"
    )

    if run_tts or force_tts:
        stdout.write("[tts]  Synthesizing dual-speed dialogue audio ...")
        dsum = generate_lesson_tts(lesson, promote_if_published=False)
        stdout.write(
            style.SUCCESS(
                f"[done] dialogue normal={dsum.get('normal_duration_ms')}ms slow={dsum.get('slow_duration_ms')}ms"
            )
        )
        if force_tts or not all_terms_present_in_map(lesson):
            stdout.write("[tts]  Synthesizing deduplicated vocab audio ...")
            vsum = generate_lesson_vocab_tts(lesson, max_new=max_new_vocab_tts, force=force_tts)
            stdout.write(
                style.SUCCESS(
                    f"[done] vocab total={vsum['total_terms']} synth={vsum['synthesized']} "
                    f"cache={vsum['cache_hits']} skipped={vsum['skipped']}"
                )
            )
        if force_tts or not all_coach_audio_present(lesson):
            stdout.write("[tts]  Synthesizing bilingual EN/ZH coach voiceovers ...")
            csum = generate_lesson_coach_tts(lesson, force=force_tts)
            stdout.write(
                style.SUCCESS(
                    f"[done] coach generated={csum['generated']} skipped={csum['skipped']}"
                )
            )

    if render_pdfs:
        renderers = {}
        for variant in PDF_VARIANTS:
            rel = f"admin_staging/course_lessons/{lesson.id}/{variant}.pdf"
            abs_p = resolve_private_path(rel)
            renderers[variant] = render_course_lesson_pdf(lesson, abs_p, variant=variant)
            setattr(lesson, f"pdf_{variant.replace('-', '_')}_path", rel)
        lesson.save(
            update_fields=[
                "pdf_hans_letter_path",
                "pdf_hans_a4_path",
                "pdf_hant_letter_path",
                "pdf_hant_a4_path",
                "updated_at",
            ]
        )
        stdout.write(style.SUCCESS(f"[done] pdfs rendered: {renderers}"))

    if publish:
        errors, ool = validate_course_lesson_for_publish(lesson)
        if ool:
            preview = ", ".join(
                f"{item.get('term')}@{item.get('line_index')}" for item in ool[:10]
            )
            suffix = f" (+{len(ool) - 10} more)" if len(ool) > 10 else ""
            stdout.write(
                style.WARNING(f"[warn] out-of-level terms ({len(ool)}): {preview}{suffix}")
            )
        if errors:
            raise CommandError(
                "Publish validation failed:\n" + "\n".join(f"  - {e}" for e in errors)
            )
        stdout.write(f"[check] publish validation passed (ool={len(ool)})")
        with transaction.atomic():
            lesson.status = CONTENT_STATUS_PUBLISHED
            lesson.unpublish_reason = ""
            lesson.published_at = lesson.published_at or timezone.now()
            lesson.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
            version = promote_lesson_media_to_public(lesson)
            if lesson.linked_wordlist:
                lesson.linked_wordlist.is_available = True
                lesson.linked_wordlist.unavailable_reason = ""
                lesson.linked_wordlist.save(
                    update_fields=["is_available", "unavailable_reason", "updated_at"]
                )
        stdout.write(
            style.SUCCESS(
                f"[done] published {level.slug}/{lesson.slug} asset_version={version}"
            )
        )

    return lesson


class Command(BaseCommand):
    help = (
        "Seed any pedagogy_version=2 course lesson from a validated mock JSON file, "
        "optionally synthesizing MiniMax TTS audio, rendering all 4 PDF variants, and publishing."
    )

    def add_arguments(self, parser):
        _add_common_seed_arguments(parser, mock_path_required=True)

    def handle(self, *args, **options):
        seed_v2_lesson_from_mock(
            self.stdout,
            self.style,
            mock_path=options["mock_path"],
            unit_override=options.get("unit"),
            order_override=options.get("order"),
            unit_title_override=options.get("unit_title"),
            run_tts=bool(options["run_tts"]),
            force_tts=bool(options["force_tts"]),
            render_pdfs=bool(options["render_pdfs"]),
            publish=bool(options["publish"]),
            allow_overwrite_published=bool(options["allow_overwrite_published"]),
            max_new_vocab_tts=120,
        )
