import os
import re
from django.conf import settings
from moyun.constants import (
    ALLOWED_BADGES,
    ALLOWED_POETRY_THEMES,
    SONG_CI_FORMS,
    TANG_SHI_FORMS,
    TRADITION_MENGXUE,
    TRADITION_SONG_CI,
    TRADITION_TANG_SHI,
)
from .storage import resolve_private_path, resolve_public_path, verify_pdf_magic

_HEX_CP_RE = re.compile(r"^[0-9a-f]{4,6}$")
_INLINE_PUNCT_RE = re.compile(r"[，。？！、；：,.?!;:'\"“”‘’（）()《》〈〉·—…]")


def _resolve_work_asset(rel: str) -> str | None:
    if not rel:
        return None
    try:
        if rel.startswith("admin_staging/"):
            return resolve_private_path(rel)
        prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
        if rel.startswith(prefix):
            return resolve_public_path(rel[len(prefix):])
    except ValueError:
        return None
    return None


def _is_real_number(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _check_timing_monotonic(lines: list[dict], speed: str) -> list[str]:
    errs = []
    prev_line_end = -1
    for idx, line in enumerate(lines):
        if not isinstance(line, dict):
            errs.append(f"Line {idx} must be an object.")
            continue
        lt = (line.get("timing") or {}).get(speed)
        if not isinstance(lt, dict):
            errs.append(f"Line {idx} missing timing.{speed}")
            continue
        ls, le = lt.get("start_ms"), lt.get("end_ms")
        if not (_is_real_number(ls) and _is_real_number(le) and 0 <= ls < le and ls >= prev_line_end):
            errs.append(f"Line {idx} invalid monotonic timing.{speed}")
            continue
        prev_line_end = le
        prev_char_end = ls
        for cidx, ch in enumerate(line.get("chars") or []):
            if not isinstance(ch, dict):
                errs.append(f"Line {idx} char {cidx} must be an object.")
                continue
            ct = (ch.get("timing") or {}).get(speed)
            if not isinstance(ct, dict):
                errs.append(f"Line {idx} char {cidx} missing timing.{speed}")
                continue
            cs, ce = ct.get("start_ms"), ct.get("end_ms")
            if not (_is_real_number(cs) and _is_real_number(ce) and prev_char_end <= cs < ce <= le):
                errs.append(f"Line {idx} char {cidx} invalid monotonic timing.{speed}")
                continue
            prev_char_end = ce
    return errs


def validate_work_for_publish(work) -> list[str]:
    errors: list[str] = []
    lines = work.lines_json or []
    if not lines:
        errors.append("lines_json must not be empty.")
    for idx, line in enumerate(lines):
        if not isinstance(line, dict):
            errors.append(f"Line {idx} must be an object.")
            continue
        chars = line.get("chars") or []
        if not chars:
            errors.append(f"Line {idx} has no chars.")
        for cidx, ch in enumerate(chars):
            if not isinstance(ch, dict):
                errors.append(f"Line {idx} char {cidx} must be an object.")
                continue
            hans_val = (ch.get("hans") or "").strip()
            hant_val = (ch.get("hant") or "").strip()
            if not hans_val or not hant_val:
                errors.append(f"Line {idx} char {cidx} missing hans/hant alignment.")
            elif _INLINE_PUNCT_RE.search(hans_val) or _INLINE_PUNCT_RE.search(hant_val):
                errors.append(f"Line {idx} char {cidx} contains punctuation; move it to punct_after.")
            if not (ch.get("pinyin") or "").strip() or not (ch.get("zhuyin") or "").strip():
                errors.append(f"Line {idx} char {cidx} missing verified pinyin/zhuyin.")
            badge = ch.get("badge")
            if badge is not None:
                if badge not in ALLOWED_BADGES:
                    errors.append(f"Line {idx} char {cidx} invalid badge '{badge}'.")
                elif not (ch.get("badge_note_en") or "").strip():
                    errors.append(f"Line {idx} char {cidx} requires badge_note_en.")

    # Channel-branched taxonomy validation
    tradition = getattr(work, "tradition", "") or ""
    literary_form = getattr(work, "literary_form", "") or ""
    if work.channel == "mengxue":
        if tradition != TRADITION_MENGXUE:
            errors.append("Mengxue works must use tradition 'mengxue'.")
        if literary_form != "primer":
            errors.append("Mengxue works must use literary_form 'primer'.")
    elif work.channel == "poetry":
        if tradition not in (TRADITION_TANG_SHI, TRADITION_SONG_CI):
            errors.append("Poetry works must use tradition 'tang_shi' or 'song_ci'.")
        elif tradition == TRADITION_TANG_SHI and literary_form not in TANG_SHI_FORMS:
            errors.append(f"Invalid literary_form '{literary_form}' for tang_shi.")
        elif tradition == TRADITION_SONG_CI:
            if literary_form not in SONG_CI_FORMS:
                errors.append(f"Invalid literary_form '{literary_form}' for song_ci.")
            if not (
                (getattr(work, "cipai_hans", "") or "").strip()
                and (getattr(work, "cipai_hant", "") or "").strip()
                and (getattr(work, "cipai_en", "") or "").strip()
            ):
                errors.append("Song Ci works require cipai_hans, cipai_hant, and cipai_en.")
            prev_stanza = 0
            for idx, line in enumerate(lines):
                if not isinstance(line, dict):
                    continue
                stanza = line.get("stanza_index")
                if not isinstance(stanza, int) or isinstance(stanza, bool) or stanza not in (1, 2):
                    errors.append(f"Song Ci line {idx} requires integer stanza_index (1 or 2).")
                elif stanza < prev_stanza:
                    errors.append(f"Song Ci line {idx} stanza_index must be monotonically non-decreasing.")
                else:
                    prev_stanza = stanza

        themes = getattr(work, "theme_tags_json", None) or []
        if not isinstance(themes, list):
            errors.append("theme_tags_json must be a list of strings.")
        else:
            for t in themes:
                if not isinstance(t, str) or t not in ALLOWED_POETRY_THEMES:
                    errors.append(f"Invalid theme tag '{t}'.")

    pron_dict = getattr(work, "pronunciation_dict_json", None) or []
    if not isinstance(pron_dict, list):
        errors.append("pronunciation_dict_json must be a list of strings.")
    else:
        for entry in pron_dict:
            if not isinstance(entry, str) or "/" not in entry or not entry.strip():
                errors.append("Each pronunciation_dict_json entry must be a 'phrase/replacement' string.")

    if not work.literal_translation_json:
        errors.append("literal_translation_json must not be empty.")
    if not (work.modern_translation_en or "").strip():
        errors.append("modern_translation_en must not be empty.")
    if not work.cultural_story_json:
        errors.append("cultural_story_json must not be empty.")
    if not work.faq_json:
        errors.append("faq_json must not be empty.")

    if work.channel == "mengxue" and work.series_slug == "san-zi-jing" and not work.cultural_note_json:
        errors.append("cultural_note_json is required for San Zi Jing works.")

    if work.audio_normal_path:
        errors.extend(_check_timing_monotonic(lines, "normal"))
    if work.audio_slow_path:
        errors.extend(_check_timing_monotonic(lines, "slow"))

    for attr in ("pdf_hans_letter_path", "pdf_hans_a4_path", "pdf_hant_letter_path", "pdf_hant_a4_path"):
        rel = getattr(work, attr) or ""
        if not rel:
            errors.append(f"{attr} is required before publishing.")
            continue
        abs_p = _resolve_work_asset(rel)
        if not abs_p or not os.path.isfile(abs_p) or not verify_pdf_magic(abs_p):
            errors.append(f"{attr} is missing or not a valid PDF.")
    return errors


def validate_hanzi_for_publish(entry) -> list[str]:
    errors: list[str] = []
    char_hans = (entry.char_hans or "").strip()
    if len(char_hans) != 1:
        errors.append("char_hans must be a single Unicode character.")
    if not _HEX_CP_RE.match(entry.codepoint_hex or ""):
        errors.append("codepoint_hex must be 4-6 lowercase hex chars.")
    elif len(char_hans) == 1:
        expected = f"{ord(char_hans):x}"
        if entry.codepoint_hex != expected:
            errors.append(f"codepoint_hex does not match char_hans ({expected}).")
    if not entry.ancient_modern_meanings_json:
        errors.append("ancient_modern_meanings_json must not be empty.")
    if not entry.components_json:
        errors.append("components_json must not be empty.")
    etym = entry.etymology_json or {}
    if any(k in etym for k in ("shuowen", "middle_chinese", "old_chinese", "ancient_forms")) and not etym.get("verified"):
        errors.append("etymology_json with historical/phonological data must set verified: true.")
    return errors


def validate_daily_poem_for_publish(card) -> list[str]:
    errors: list[str] = []
    if not card.lines_hans or not card.lines_hant or len(card.lines_hans) != len(card.lines_hant):
        errors.append("lines_hans and lines_hant must be non-empty and have matching lengths.")
    if not (card.micro_note_en or "").strip():
        errors.append("micro_note_en must not be empty.")
    return errors


def validate_guide_for_publish(guide) -> list[str]:
    errors: list[str] = []
    if not (guide.title_en or "").strip():
        errors.append("title_en must not be empty.")
    if not (guide.body_markdown or "").strip():
        errors.append("body_markdown must not be empty.")
    return errors
