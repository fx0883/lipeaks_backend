import itertools
import json
import logging
import os
import re
from collections import Counter

from django.conf import settings

from moyun.constants import COURSE_RESERVED_SLUGS
from moyun.models import HskSyllabusItem
from moyun.services.publish_validator import _check_timing_monotonic
from moyun.services.storage import resolve_private_path, resolve_public_path, verify_pdf_magic
from moyun.services.tts_service import (
    COACH_STEP_KEYS,
    COACH_VOICE_EN,
    COACH_VOICE_ZH,
    _coach_content_hash,
    normalize_vocab_term,
)

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_PUNCT_STRIP_RE = re.compile(r"[^\u4e00-\u9fff]+")
_COURSE_PNG_URL_RE = re.compile(
    r"/images/courses/[a-z0-9]+(?:[a-z0-9._-]*[a-z0-9])?(?:/[a-z0-9]+(?:[a-z0-9._-]*[a-z0-9])?)*\.png"
)
_SLOT_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def _is_non_bool_int(val) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _resolve_asset(rel: str) -> str | None:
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


def _is_valid_course_png_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    if ".." in url or "\\" in url or "\x00" in url or "?" in url or "#" in url:
        return False
    return bool(_COURSE_PNG_URL_RE.fullmatch(url))


def _resolve_hanzi_writer_dir() -> str | None:
    env_dir = (getattr(settings, "MOYUN_HANZI_WRITER_DATA_DIR", "") or os.getenv("MOYUN_HANZI_WRITER_DATA_DIR", "")).strip()
    if env_dir:
        return env_dir if os.path.isdir(env_dir) else None
    sibling = os.path.normpath(
        os.path.join(settings.BASE_DIR, "..", "lipeaks_moyun", "public", "data", "hanzi-writer")
    )
    return sibling if os.path.isdir(sibling) else None


def _build_band_maps(tenant) -> tuple[dict[str, int], int, dict[str, int]]:
    """Build deterministic simplified -> MIN(hsk_band) maps for word and char items."""
    word_map: dict[str, int] = {}
    char_map: dict[str, int] = {}
    max_len = 1
    qs = HskSyllabusItem.objects.filter(
        tenant=tenant, item_kind__in=("word", "char")
    ).values_list("item_kind", "simplified", "hsk_band")
    for kind, raw_simp, band in qs:
        target = word_map if kind == "word" else char_map
        for variant in raw_simp.split("|"):
            term = variant.strip()
            if not term or not _CJK_RE.search(term):
                continue
            prev = target.get(term)
            if prev is None or band < prev:
                target[term] = band
            if kind == "word" and len(term) > max_len:
                max_len = len(term)
    return word_map, min(max_len, 8), char_map


def _build_word_band_map(tenant) -> tuple[dict[str, int], int]:
    word_map, max_len, _ = _build_band_maps(tenant)
    return word_map, max_len


def _longest_match_tokenize(text: str, word_map: dict[str, int], max_len: int) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        matched = None
        for length in range(min(max_len, n - i), 0, -1):
            cand = text[i : i + length]
            if cand in word_map:
                matched = cand
                break
        if matched is not None:
            tokens.append(matched)
            i += len(matched)
        else:
            tokens.append(text[i])
            i += 1
    return tokens


def _collect_exempt_terms(lesson) -> set[str]:
    exempt_terms: set[str] = set()
    for p in lesson.proper_nouns_json or []:
        if isinstance(p, dict) and (p.get("term") or "").strip() and (p.get("reason") or "").strip():
            exempt_terms.add(p["term"].strip())
    for v in lesson.vocab_json or []:
        if isinstance(v, dict) and v.get("is_proper_noun") and (v.get("override_reason") or "").strip():
            if (v.get("hans") or "").strip():
                exempt_terms.add(v["hans"].strip())
    return exempt_terms


def _split_unexempted_spans(text: str, exempt_terms: list[str]) -> list[str]:
    """Split text around exact [start, end) spans of exempted terms without merging neighbors."""
    if not text or not exempt_terms:
        return [text] if text else []
    n = len(text)
    masked = [False] * n
    for term in exempt_terms:
        tlen = len(term)
        if tlen == 0:
            continue
        start = 0
        while True:
            idx = text.find(term, start)
            if idx == -1:
                break
            if not any(masked[idx : idx + tlen]):
                for pos in range(idx, idx + tlen):
                    masked[pos] = True
            start = idx + 1
    segments: list[str] = []
    cur: list[str] = []
    for idx, ch in enumerate(text):
        if masked[idx]:
            if cur:
                segments.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        segments.append("".join(cur))
    return segments


def _scan_text_out_of_level(
    raw_text: str,
    target_band: int,
    word_map: dict[str, int],
    max_len: int,
    char_map: dict[str, int],
    exempt_sorted: list[str],
    location: str | int,
    seen: set[tuple[str, str | int]],
    out_of_level: list[dict],
    *,
    allow_single_char_table: bool = False,
) -> None:
    if not raw_text:
        return
    for span in _split_unexempted_spans(raw_text, exempt_sorted):
        for segment in _PUNCT_STRIP_RE.split(span):
            seg = segment.strip()
            if not seg:
                continue
            if allow_single_char_table and len(seg) == 1:
                cband = char_map.get(seg)
                if cband is not None and cband > target_band:
                    key = (seg, location)
                    if key not in seen:
                        seen.add(key)
                        out_of_level.append({"term": seg, "band": cband, "line_index": location})
                continue
            for tok in _longest_match_tokenize(seg, word_map, max_len):
                band = word_map.get(tok)
                if band is not None and band > target_band:
                    key = (tok, location)
                    if key not in seen:
                        seen.add(key)
                        out_of_level.append({"term": tok, "band": band, "line_index": location})


def find_out_of_level_words(lesson) -> list[dict]:
    """Return un-exempted words whose MIN(GF0025-2021 band) exceeds lesson.level.hsk_band."""
    target_band = lesson.level.hsk_band
    if target_band < 1:
        return []
    word_map, max_len, char_map = _build_band_maps(lesson.tenant)
    if not word_map:
        return [{"term": "__EMPTY_SYLLABUS__", "band": 0, "line_index": -1}]

    exempt_sorted = sorted(_collect_exempt_terms(lesson), key=len, reverse=True)
    out_of_level: list[dict] = []
    seen: set[tuple[str, str | int]] = set()

    for line in lesson.lines_json or []:
        if not isinstance(line, dict):
            continue
        lidx = line.get("line_index", 0)
        raw_text = (line.get("spoken_text") or "").strip()
        if not raw_text:
            raw_text = "".join((c.get("hans") or "").strip() for c in (line.get("chars") or []))
        _scan_text_out_of_level(raw_text, target_band, word_map, max_len, char_map, exempt_sorted, lidx, seen, out_of_level)

    if getattr(lesson, "pedagogy_version", 1) == 2:
        for vidx, v in enumerate(lesson.vocab_json or []):
            if not isinstance(v, dict):
                continue
            for col in v.get("collocations") or []:
                if isinstance(col, dict):
                    _scan_text_out_of_level(
                        str(col.get("hans") or ""),
                        target_band,
                        word_map,
                        max_len,
                        char_map,
                        exempt_sorted,
                        f"vocab[{vidx}].collocation",
                        seen,
                        out_of_level,
                    )
        for ridx, rv in enumerate(lesson.review_vocab_json or []):
            if isinstance(rv, dict):
                _scan_text_out_of_level(
                    str(rv.get("hans") or ""),
                    target_band,
                    word_map,
                    max_len,
                    char_map,
                    exempt_sorted,
                    f"review_vocab[{ridx}]",
                    seen,
                    out_of_level,
                )
        for sidx, sv in enumerate(lesson.support_vocab_json or []):
            if isinstance(sv, dict):
                _scan_text_out_of_level(
                    str(sv.get("hans") or ""),
                    target_band,
                    word_map,
                    max_len,
                    char_map,
                    exempt_sorted,
                    f"support_vocab[{sidx}]",
                    seen,
                    out_of_level,
                )
        for gidx, g in enumerate(lesson.grammar_json or []):
            if not isinstance(g, dict):
                continue
            for ex in g.get("examples") or []:
                if isinstance(ex, str):
                    txt = ex
                elif isinstance(ex, dict):
                    txt = str(ex.get("hans") or ex.get("zh") or "")
                else:
                    continue
                _scan_text_out_of_level(
                    txt, target_band, word_map, max_len, char_map, exempt_sorted, f"grammar[{gidx}].example", seen, out_of_level
                )
            drill = g.get("substitution_drill")
            if isinstance(drill, dict):
                zh_tpl = str(drill.get("zh_template") or "")
                ans_tpl = str(drill.get("answer_zh_template") or "")
                fixed_zh = _SLOT_PLACEHOLDER_RE.sub(" ", zh_tpl)
                fixed_ans = _SLOT_PLACEHOLDER_RE.sub(" ", ans_tpl)
                _scan_text_out_of_level(
                    fixed_zh, target_band, word_map, max_len, char_map, exempt_sorted, f"grammar[{gidx}].drill_tpl", seen, out_of_level
                )
                _scan_text_out_of_level(
                    fixed_ans, target_band, word_map, max_len, char_map, exempt_sorted, f"grammar[{gidx}].drill_ans_tpl", seen, out_of_level
                )
                for slot in drill.get("slots") or []:
                    if not isinstance(slot, dict):
                        continue
                    for opt in slot.get("options") or []:
                        if not isinstance(opt, dict):
                            continue
                        _scan_text_out_of_level(
                            str(opt.get("hans") or ""),
                            target_band,
                            word_map,
                            max_len,
                            char_map,
                            exempt_sorted,
                            f"grammar[{gidx}].drill_opt",
                            seen,
                            out_of_level,
                        )
                        if opt.get("answer_hans"):
                            _scan_text_out_of_level(
                                str(opt.get("answer_hans") or ""),
                                target_band,
                                word_map,
                                max_len,
                                char_map,
                                exempt_sorted,
                                f"grammar[{gidx}].drill_ans_opt",
                                seen,
                                out_of_level,
                            )
        for qidx, q in enumerate(lesson.quiz_json or []):
            if not isinstance(q, dict):
                continue
            qkind = str(q.get("kind") or "")
            if q.get("prompt_zh"):
                _scan_text_out_of_level(
                    str(q["prompt_zh"]), target_band, word_map, max_len, char_map, exempt_sorted, f"quiz[{qidx}].prompt_zh", seen, out_of_level
                )
            for opt in q.get("options") or []:
                if isinstance(opt, str) and _CJK_RE.search(opt):
                    _scan_text_out_of_level(
                        opt, target_band, word_map, max_len, char_map, exempt_sorted, f"quiz[{qidx}].option", seen, out_of_level
                    )
            if qkind == "cloze_fill":
                opts = q.get("options") or []
                ans = q.get("answer_index")
                if _is_non_bool_int(ans) and 0 <= ans < len(opts) and isinstance(opts[ans], str):
                    filled = str(q.get("prompt_zh") or "").replace("___", opts[ans])
                    _scan_text_out_of_level(
                        filled, target_band, word_map, max_len, char_map, exempt_sorted, f"quiz[{qidx}].cloze_filled", seen, out_of_level
                    )
            elif qkind == "qa_match":
                for pair in q.get("pairs") or []:
                    if not isinstance(pair, dict):
                        continue
                    _scan_text_out_of_level(
                        str(pair.get("prompt_zh") or ""),
                        target_band,
                        word_map,
                        max_len,
                        char_map,
                        exempt_sorted,
                        f"quiz[{qidx}].pair_prompt",
                        seen,
                        out_of_level,
                    )
                    _scan_text_out_of_level(
                        str(pair.get("response_zh") or ""),
                        target_band,
                        word_map,
                        max_len,
                        char_map,
                        exempt_sorted,
                        f"quiz[{qidx}].pair_response",
                        seen,
                        out_of_level,
                    )
            elif qkind == "word_order":
                for order in q.get("accepted_orders") or []:
                    if isinstance(order, list):
                        joined = "".join(str(x) for x in order)
                        _scan_text_out_of_level(
                            joined,
                            target_band,
                            word_map,
                            max_len,
                            char_map,
                            exempt_sorted,
                            f"quiz[{qidx}].word_order",
                            seen,
                            out_of_level,
                        )
        # Coach scripts: DO NOT scan coach_script_zh (meta-language); scan ANY segments_en item containing CJK (defense-in-depth)
        for cs in lesson.coach_scripts_json or []:
            if not isinstance(cs, dict):
                continue
            sk = str(cs.get("step_key") or "unknown")
            for seg in cs.get("segments_en") or []:
                if not isinstance(seg, dict):
                    continue
                seg_text = str(seg.get("text") or "")
                if seg.get("lang") == "zh" or _CJK_RE.search(seg_text):
                    _scan_text_out_of_level(
                        seg_text,
                        target_band,
                        word_map,
                        max_len,
                        char_map,
                        exempt_sorted,
                        f"coach[{sk}].seg_zh",
                        seen,
                        out_of_level,
                        allow_single_char_table=True,
                    )
    return out_of_level


def _validate_substitution_drill(gidx: int, drill, errors: list[str]) -> bool:
    if not isinstance(drill, dict):
        errors.append(f"grammar_json[{gidx}].substitution_drill must be an object.")
        return False
    mode = drill.get("mode")
    if mode not in ("single", "qa_pair"):
        errors.append(f"grammar_json[{gidx}].substitution_drill.mode must be 'single' or 'qa_pair'.")
        return False
    slots = drill.get("slots")
    if not isinstance(slots, list) or not slots:
        errors.append(f"grammar_json[{gidx}].substitution_drill.slots must be a non-empty list.")
        return False
    if not (drill.get("zh_template") or "").strip():
        errors.append(f"grammar_json[{gidx}].substitution_drill.zh_template is required.")
        return False
    if mode == "qa_pair" and not (drill.get("answer_zh_template") or "").strip():
        errors.append(f"grammar_json[{gidx}].substitution_drill.answer_zh_template is required for qa_pair.")
        return False

    slot_ranges = []
    slot_ids = []
    seen_slot_ids: set[str] = set()
    for sidx, slot in enumerate(slots):
        if not isinstance(slot, dict) or not (slot.get("id") or "").strip():
            errors.append(f"grammar_json[{gidx}].substitution_drill.slots[{sidx}] missing id.")
            return False
        sid = slot["id"].strip()
        if sid in seen_slot_ids:
            errors.append(f"grammar_json[{gidx}].substitution_drill.slots[{sidx}] duplicate id '{sid}'.")
            return False
        seen_slot_ids.add(sid)
        opts = slot.get("options")
        if not isinstance(opts, list) or not opts:
            errors.append(f"grammar_json[{gidx}].substitution_drill.slots[{sidx}] must have non-empty options.")
            return False
        slot_ids.append(sid)
        slot_ranges.append(range(len(opts)))

    en_overrides = drill.get("en_overrides")
    if en_overrides is not None:
        if not isinstance(en_overrides, dict):
            errors.append(f"grammar_json[{gidx}].substitution_drill.en_overrides must be an object.")
            return False
        missing_keys = []
        for combo in itertools.product(*slot_ranges):
            key = "|".join(f"{sid}={idx}" for sid, idx in zip(slot_ids, combo))
            val = en_overrides.get(key)
            if not isinstance(val, str) or not val.strip():
                missing_keys.append(key)
        if missing_keys:
            errors.append(
                f"grammar_json[{gidx}].substitution_drill.en_overrides missing {len(missing_keys)} key(s), e.g. '{missing_keys[0]}'."
            )
            return False
    elif not (drill.get("en_template") or "").strip():
        errors.append(f"grammar_json[{gidx}].substitution_drill requires en_overrides or en_template.")
        return False
    return True


def _validate_v2_fields(lesson, errors: list[str]) -> None:
    band = lesson.level.hsk_band
    vocab = lesson.vocab_json or []
    lines = lesson.lines_json or []
    grammar = lesson.grammar_json or []
    writing_chars = lesson.writing_chars_json or []
    quiz = lesson.quiz_json or []
    vocab_audio_map = lesson.vocab_audio_map_json or {}
    coach_scripts = lesson.coach_scripts_json or []
    coach_audio_map = lesson.coach_audio_map_json or {}
    scene_media = lesson.scene_media_json or []

    # 1. Bounds
    vmin, vmax = (4, 8) if band == 0 else (6, 12)
    if not (vmin <= len(vocab) <= vmax):
        errors.append(f"v2 vocab_json count {len(vocab)} out of bounds [{vmin}, {vmax}] for hsk_band={band}.")

    min_lines = 4 if band == 0 else 6
    if len(lines) < min_lines:
        errors.append(f"v2 lines_json must have at least {min_lines} lines (got {len(lines)}).")

    scene_indices: list[int] = []
    for idx, line in enumerate(lines):
        if not isinstance(line, dict):
            continue
        si = line.get("scene_index")
        if not _is_non_bool_int(si) or si < 0:
            errors.append(f"v2 line {idx} must have non-negative integer scene_index.")
            continue
        if scene_indices and si < scene_indices[-1]:
            errors.append(f"v2 line {idx} scene_index={si} must be monotonic non-decreasing.")
        scene_indices.append(si)
    if scene_indices and (scene_indices[0] != 0 or len(set(scene_indices)) < 2):
        errors.append("v2 lines_json must start at scene_index=0 and include at least 2 distinct scenes.")

    review_vocab = lesson.review_vocab_json or []
    if lesson.lesson_order > 1:
        rmin = 2 if band == 0 else 3
        if len(review_vocab) < rmin:
            errors.append(f"v2 review_vocab_json requires at least {rmin} items for lesson_order > 1.")
    elif len(review_vocab) > 3:
        errors.append("v2 review_vocab_json allows 0..3 items for lesson_order=1.")

    # 2. Grammar & substitution drill
    if len(grammar) < 2:
        errors.append(f"v2 grammar_json must contain at least 2 cards (got {len(grammar)}).")
    valid_drill_count = 0
    for gidx, g in enumerate(grammar):
        if isinstance(g, dict) and g.get("substitution_drill") is not None:
            if _validate_substitution_drill(gidx, g["substitution_drill"], errors):
                valid_drill_count += 1
    if band >= 1 and valid_drill_count < 1:
        errors.append("v2 HSK >= 1 lesson must include at least 1 grammar card with a valid substitution_drill.")

    # 3. Writing chars (GF0025-2021 item_kind="char" + local hanzi-writer JSON)
    if len(writing_chars) < 3:
        errors.append(f"v2 writing_chars_json must contain at least 3 characters (got {len(writing_chars)}).")
    hw_dir = _resolve_hanzi_writer_dir()
    require_hw = os.getenv("MOYUN_REQUIRE_HANZI_WRITER_DATA", "false").lower() == "true"
    char_map: dict[str, int] = {}
    if band >= 1:
        _, _, char_map = _build_band_maps(lesson.tenant)
    prev_strokes = 0
    for widx, wc in enumerate(writing_chars):
        if not isinstance(wc, dict):
            errors.append(f"v2 writing_chars_json[{widx}] must be an object.")
            continue
        ch = str(wc.get("char") or "").strip()
        sc = wc.get("stroke_count")
        if len(ch) != 1 or not _CJK_RE.match(ch):
            errors.append(f"v2 writing_chars_json[{widx}].char ('{ch}') must be a single CJK character.")
            continue
        if not _is_non_bool_int(sc) or sc <= 0:
            errors.append(f"v2 writing_chars_json[{widx}] ('{ch}') stroke_count must be a positive integer.")
            continue
        if sc < prev_strokes:
            errors.append(f"v2 writing_chars_json[{widx}] ('{ch}') stroke_count={sc} must be ascending (>= {prev_strokes}).")
        prev_strokes = sc
        if band >= 1 and char_map:
            cband = char_map.get(ch)
            if cband is not None and cband > band:
                errors.append(f"v2 writing_chars_json[{widx}] ('{ch}') char band {cband} > lesson band {band}.")
        if hw_dir:
            hw_path = os.path.join(hw_dir, f"{ch}.json")
            if not os.path.isfile(hw_path):
                errors.append(f"v2 writing_chars_json[{widx}] ('{ch}') missing local hanzi-writer JSON.")
            else:
                try:
                    with open(hw_path, "r", encoding="utf-8") as fh:
                        hw_data = json.load(fh)
                    strokes_len = len(hw_data.get("strokes") or [])
                    if strokes_len != sc:
                        errors.append(
                            f"v2 writing_chars_json[{widx}] ('{ch}') stroke_count={sc} != hanzi-writer strokes={strokes_len}."
                        )
                except Exception as exc:
                    errors.append(f"v2 writing_chars_json[{widx}] ('{ch}') failed reading hanzi-writer JSON: {exc}")
        elif require_hw:
            errors.append("MOYUN_HANZI_WRITER_DATA_DIR is missing or not found.")
        else:
            logger.warning("hanzi-writer data directory not found; skipping stroke-file validation for '%s'.", ch)

    # 4. Polymorphic quiz validation & tiers
    min_quiz = 4 if band == 0 else 5
    if len(quiz) < min_quiz:
        errors.append(f"v2 quiz_json must contain at least {min_quiz} items (got {len(quiz)}).")
    tiers_seen: set[int] = set()
    for qidx, q in enumerate(quiz):
        if not isinstance(q, dict):
            continue
        tier = q.get("tier")
        if _is_non_bool_int(tier) and tier in (1, 2, 3):
            tiers_seen.add(tier)
        qkind = str(q.get("kind") or "")
        if qkind in ("audio_mcq", "tone_id"):
            audio_term = normalize_vocab_term(str(q.get("audio_term") or ""))
            audio_line_index = q.get("audio_line_index")
            if audio_term:
                meta = vocab_audio_map.get(audio_term)
                if not isinstance(meta, dict) or not _resolve_asset(str(meta.get("path") or "")):
                    errors.append(f"v2 quiz_json[{qidx}] audio_term '{audio_term}' missing synthesized audio file.")
            elif audio_line_index is not None:
                if not _is_non_bool_int(audio_line_index) or not (0 <= audio_line_index < len(lines)):
                    errors.append(f"v2 quiz_json[{qidx}] audio_line_index out of bounds.")
                elif not lesson.audio_normal_path or not _resolve_asset(lesson.audio_normal_path):
                    errors.append(f"v2 quiz_json[{qidx}] requires lesson audio_normal_path on disk.")
            else:
                errors.append(f"v2 quiz_json[{qidx}] ({qkind}) requires audio_term or audio_line_index.")
        elif qkind == "cloze_fill":
            if "___" not in str(q.get("prompt_zh") or ""):
                errors.append(f"v2 quiz_json[{qidx}] (cloze_fill) prompt_zh must contain '___'.")
        elif qkind == "qa_match":
            pairs = q.get("pairs")
            if not isinstance(pairs, list) or len(pairs) < 2:
                errors.append(f"v2 quiz_json[{qidx}] (qa_match) requires at least 2 pairs.")
            else:
                pids, prompts, responses = set(), set(), set()
                for pidx, pair in enumerate(pairs):
                    if not isinstance(pair, dict):
                        errors.append(f"v2 quiz_json[{qidx}].pairs[{pidx}] must be an object.")
                        continue
                    pid = str(pair.get("id") or "").strip()
                    pr = str(pair.get("prompt_zh") or "").strip()
                    rp = str(pair.get("response_zh") or "").strip()
                    if not pid or not pr or not rp:
                        errors.append(f"v2 quiz_json[{qidx}].pairs[{pidx}] id/prompt_zh/response_zh required.")
                        continue
                    if pid in pids or pr in prompts or rp in responses:
                        errors.append(f"v2 quiz_json[{qidx}].pairs[{pidx}] must have unique id/prompt_zh/response_zh.")
                    pids.add(pid)
                    prompts.add(pr)
                    responses.add(rp)
        elif qkind == "word_order":
            tiles = q.get("tiles")
            accepted = q.get("accepted_orders")
            if not isinstance(tiles, list) or len(tiles) < 2 or any(not isinstance(t, str) or not t.strip() for t in tiles):
                errors.append(f"v2 quiz_json[{qidx}] (word_order) tiles must contain >= 2 non-empty strings.")
            elif not isinstance(accepted, list) or not accepted:
                errors.append(f"v2 quiz_json[{qidx}] (word_order) accepted_orders must be a non-empty list.")
            else:
                tile_counter = Counter(t.strip() for t in tiles)
                for oidx, order in enumerate(accepted):
                    if not isinstance(order, list) or not all(isinstance(x, str) for x in order) or Counter(x.strip() for x in order) != tile_counter:
                        errors.append(f"v2 quiz_json[{qidx}] accepted_orders[{oidx}] must be a permutation of tiles.")
    if band >= 1 and not ({1, 2, 3} <= tiers_seen):
        errors.append(f"v2 HSK >= 1 quiz_json must cover Tiers 1, 2, and 3 (found {sorted(tiers_seen)}).")

    # 5. Visual asset path safety
    for smidx, sm in enumerate(scene_media):
        if isinstance(sm, dict) and sm.get("backdrop_url"):
            if not _is_valid_course_png_url(sm["backdrop_url"]):
                errors.append(f"v2 scene_media_json[{smidx}].backdrop_url invalid: '{sm['backdrop_url']}'.")
    for bucket_name, bucket in (("vocab_json", vocab), ("review_vocab_json", review_vocab)):
        for bidx, item in enumerate(bucket):
            if isinstance(item, dict) and item.get("illustration_url"):
                if not _is_valid_course_png_url(item["illustration_url"]):
                    errors.append(f"v2 {bucket_name}[{bidx}].illustration_url invalid: '{item['illustration_url']}'.")

    # 6. Coach scripts & bilingual audio files
    found_steps: dict[str, dict] = {}
    for cidx, cs in enumerate(coach_scripts):
        if not isinstance(cs, dict):
            errors.append(f"v2 coach_scripts_json[{cidx}] must be an object.")
            continue
        sk = str(cs.get("step_key") or "").strip()
        found_steps[sk] = cs
    for sk in COACH_STEP_KEYS:
        entry = found_steps.get(sk)
        if not entry:
            errors.append(f"v2 coach_scripts_json missing required step_key '{sk}'.")
            continue
        if not (entry.get("coach_script_en") or "").strip():
            errors.append(f"v2 coach_scripts_json '{sk}' missing coach_script_en.")
        if not (entry.get("coach_script_zh") or "").strip():
            errors.append(f"v2 coach_scripts_json '{sk}' missing coach_script_zh.")
        segs = entry.get("segments_en")
        if not isinstance(segs, list) or not segs:
            errors.append(f"v2 coach_scripts_json '{sk}' missing non-empty segments_en.")
            segs = []
        else:
            for sidx, seg in enumerate(segs):
                if not isinstance(seg, dict):
                    errors.append(f"v2 coach_scripts_json '{sk}' segments_en[{sidx}] must be an object.")
                    continue
                slang = seg.get("lang")
                stext = seg.get("text")
                if slang not in ("en", "zh"):
                    errors.append(f"v2 coach_scripts_json '{sk}' segments_en[{sidx}].lang must be 'en' or 'zh'.")
                    continue
                if not isinstance(stext, str) or not stext.strip():
                    errors.append(f"v2 coach_scripts_json '{sk}' segments_en[{sidx}].text must be a non-empty string.")
                    continue
                if slang == "en" and _CJK_RE.search(stext):
                    errors.append(f"v2 coach_scripts_json '{sk}' segments_en[{sidx}] tagged 'en' must not contain CJK characters.")
        pdict = lesson.pronunciation_dict_json or []
        for lang in ("en", "zh"):
            meta = coach_audio_map.get(f"{sk}:{lang}")
            if not isinstance(meta, dict):
                errors.append(f"v2 coach_audio_map_json missing '{sk}:{lang}'.")
                continue
            abs_c = _resolve_asset(str(meta.get("path") or ""))
            if not abs_c or not os.path.isfile(abs_c):
                errors.append(f"v2 coach_audio_map_json '{sk}:{lang}' file missing on disk.")
            elif segs and (entry.get("coach_script_zh") or "").strip():
                if lang == "en":
                    expected_hash = _coach_content_hash(
                        sk,
                        "en",
                        json.dumps(segs, ensure_ascii=False, sort_keys=True),
                        [COACH_VOICE_EN, COACH_VOICE_ZH],
                        pronunciation_dict=pdict,
                    )
                else:
                    expected_hash = _coach_content_hash(
                        sk,
                        "zh",
                        str(entry.get("coach_script_zh") or "").strip(),
                        [COACH_VOICE_ZH],
                        pronunciation_dict=pdict,
                    )
                stored_hash = str(meta.get("content_hash") or "")
                if stored_hash and stored_hash != expected_hash:
                    errors.append(
                        f"v2 coach_audio_map_json '{sk}:{lang}' content_hash stale (got {stored_hash}, expected {expected_hash}); regenerate coach audio."
                    )


def validate_course_lesson_for_publish(lesson) -> tuple[list[str], list[dict]]:
    errors: list[str] = []
    out_of_level: list[dict] = []

    if lesson.slug in COURSE_RESERVED_SLUGS or not _SLUG_RE.fullmatch(lesson.slug or ""):
        errors.append(f"Invalid or reserved lesson slug: '{lesson.slug}'.")
    if lesson.level.slug in COURSE_RESERVED_SLUGS or not _SLUG_RE.fullmatch(lesson.level.slug or ""):
        errors.append(f"Invalid or reserved level slug: '{lesson.level.slug}'.")

    if not lesson.objectives_json:
        errors.append("objectives_json must not be empty.")
    if not lesson.vocab_json:
        errors.append("vocab_json must not be empty.")
    lines = lesson.lines_json or []
    if not lines:
        errors.append("lines_json must not be empty.")

    for idx, line in enumerate(lines):
        if not isinstance(line, dict):
            errors.append(f"Line {idx} must be an object.")
            continue
        if line.get("line_index") != idx:
            errors.append(f"Line {idx} must have contiguous 0-based line_index={idx}.")
        chars = line.get("chars") or []
        if not chars:
            errors.append(f"Line {idx} has no chars.")
        for cidx, ch in enumerate(chars):
            if not isinstance(ch, dict):
                errors.append(f"Line {idx} char {cidx} must be an object.")
                continue
            hans = (ch.get("hans") or "").strip()
            hant = (ch.get("hant") or "").strip()
            if not hans or not hant:
                errors.append(f"Line {idx} char {cidx} missing hans/hant.")
            if len(hans) != 1 or not _CJK_RE.match(hans) or len(hant) != 1 or not _CJK_RE.match(hant):
                errors.append(
                    f"Line {idx} char {cidx} ('{hans}'/'{hant}') must each be a single CJK character (put punctuation in punct_after/spoken_text)."
                )
            if not (ch.get("pinyin") or "").strip():
                errors.append(f"Line {idx} char {cidx} missing pinyin.")

    grammar = lesson.grammar_json or []
    if not grammar:
        errors.append("grammar_json must not be empty.")
    allowed_kinds = (
        {"phonology_rule", "stroke_rule", "grammar_point"}
        if lesson.level.hsk_band == 0
        else {"grammar_point"}
    )
    for gidx, g in enumerate(grammar):
        if not isinstance(g, dict):
            errors.append(f"grammar_json[{gidx}] must be an object.")
            continue
        ck = g.get("card_kind", "grammar_point")
        if ck not in allowed_kinds:
            errors.append(f"grammar_json[{gidx}] invalid card_kind '{ck}' for hsk_band={lesson.level.hsk_band}.")

    quiz = lesson.quiz_json or []
    if not quiz:
        errors.append("quiz_json must not be empty.")
    for qidx, q in enumerate(quiz):
        if not isinstance(q, dict):
            errors.append(f"quiz_json[{qidx}] must be an object.")
            continue
        qkind = str(q.get("kind") or "")
        # v2 interactive kinds without multiple-choice options
        if getattr(lesson, "pedagogy_version", 1) == 2 and qkind in ("qa_match", "word_order"):
            continue
        opts = q.get("options")
        ans = q.get("answer_index")
        if not isinstance(opts, list) or len(opts) < 2:
            errors.append(f"quiz_json[{qidx}] must provide at least 2 options.")
        elif not _is_non_bool_int(ans) or ans < 0 or ans >= len(opts):
            errors.append(f"quiz_json[{qidx}] answer_index out of bounds.")

    if lesson.audio_normal_path:
        errors.extend(_check_timing_monotonic(lines, "normal"))
    if lesson.audio_slow_path:
        errors.extend(_check_timing_monotonic(lines, "slow"))

    for attr in ("pdf_hans_letter_path", "pdf_hans_a4_path", "pdf_hant_letter_path", "pdf_hant_a4_path"):
        rel = getattr(lesson, attr) or ""
        if not rel:
            errors.append(f"{attr} is required before publishing.")
            continue
        abs_p = _resolve_asset(rel)
        if not abs_p or not os.path.isfile(abs_p) or not verify_pdf_magic(abs_p):
            errors.append(f"{attr} is missing or not a valid PDF.")

    if getattr(lesson, "pedagogy_version", 1) == 2:
        _validate_v2_fields(lesson, errors)

    out_of_level = find_out_of_level_words(lesson)
    for item in out_of_level:
        if item["term"] == "__EMPTY_SYLLABUS__":
            errors.append(
                "HSK syllabus word table is empty; import GF0025-2021 syllabus before publishing HSK >= 1 lessons."
            )
        else:
            errors.append(
                f"Out-of-level word '{item['term']}' (GF0025-2021 band {item['band']} > lesson band {lesson.level.hsk_band}) at line {item['line_index']}."
            )

    return errors, out_of_level
