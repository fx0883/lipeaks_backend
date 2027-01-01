import copy
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
import uuid
from typing import Callable, Optional

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import transaction

from moyun.constants import CONTENT_STATUS_PUBLISHED
from moyun.exceptions import MoyunBusinessException
from moyun.services.revalidate import schedule_revalidate
from moyun.services.storage import (
    _atomic_copy,
    promote_lesson_media_to_public,
    promote_work_media_to_public,
    resolve_private_path,
    resolve_public_path,
)

logger = logging.getLogger(__name__)

RECOMMENDED_VOICES = [
    {"voice_id": "Chinese (Mandarin)_Lyrical_Voice", "label": "抒情男声 · 唐诗推荐"},
    {"voice_id": "Chinese (Mandarin)_Gentleman", "label": "温润男声 · 三字经/对话 A 推荐"},
    {"voice_id": "Chinese (Mandarin)_News_Anchor", "label": "新闻女声 · 课程导师/词卡/对话 B 推荐"},
    {"voice_id": "English_Graceful_Lady", "label": "英文导师女声 · 课程讲解推荐"},
]

DEFAULT_VOCAB_VOICE = "Chinese (Mandarin)_News_Anchor"
COACH_VOICE_EN = "English_Graceful_Lady"
COACH_VOICE_ZH = "Chinese (Mandarin)_News_Anchor"
MAX_VOCAB_TTS_PER_CALL = 10
COACH_STEP_KEYS = (
    "step_1_warmup",
    "step_2_vocab",
    "step_3_dialogue",
    "step_4_grammar",
    "step_5_strokes",
    "step_6_practice",
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class TtsLockConflictError(RuntimeError):
    """Raised when another TTS synthesis job holds the lesson lock."""


class LessonPublishedLockedError(RuntimeError):
    """Raised when a lesson was published concurrently before TTS write-back."""

DEFAULT_SPEAKER_VOICES = {
    "A": "Chinese (Mandarin)_Gentleman",
    "B": "Chinese (Mandarin)_News_Anchor",
    "xiao_lin": "Chinese (Mandarin)_Gentleman",
    "xiao_mei": "Chinese (Mandarin)_News_Anchor",
    "narrator": "Chinese (Mandarin)_Lyrical_Voice",
}

SPEED_PRESETS = {
    "normal": {"speed": 1.0, "pause_ms": 450, "stanza_pause_ms": 1150, "attr": "audio_normal_path"},
    "slow": {"speed": 0.72, "pause_ms": 750, "stanza_pause_ms": 1500, "attr": "audio_slow_path"},
}


def compute_gap_pauses_ms(lines: list[dict], line_pause_ms: int, stanza_pause_ms: int) -> list[int]:
    if len(lines) <= 1:
        return []
    gaps: list[int] = []
    for idx in range(len(lines) - 1):
        cur_s = lines[idx].get("stanza_index") if isinstance(lines[idx], dict) else None
        nxt_s = lines[idx + 1].get("stanza_index") if isinstance(lines[idx + 1], dict) else None
        is_break = (
            isinstance(cur_s, int)
            and not isinstance(cur_s, bool)
            and isinstance(nxt_s, int)
            and not isinstance(nxt_s, bool)
            and nxt_s != cur_s
        )
        gaps.append(max(50, int(stanza_pause_ms if is_break else line_pause_ms)))
    return gaps

_TRANSIENT_MINIMAX_CODES = {1002, 1026, 2013, 2039}


def default_voice_for_work(work) -> str:
    if getattr(work, "channel", "") == "mengxue":
        return settings.MINIMAX_DEFAULT_VOICE_MENGXUE
    return settings.MINIMAX_DEFAULT_VOICE_POETRY


def _measure_audio_duration_ms(file_path: str, fallback_ms: int = 0) -> int:
    ffprobe_bin = shutil.which("ffprobe")
    if ffprobe_bin and os.path.isfile(file_path):
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    file_path,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            raw = (proc.stdout or "").strip()
            if raw:
                ms = int(round(float(raw) * 1000.0))
                if ms > 0:
                    return ms
        except Exception as exc:
            logger.warning("ffprobe duration probe failed for %s: %s", os.path.basename(file_path), exc)
    return max(0, int(fallback_ms or 0))


def synthesize_line_mp3(
    text: str,
    output_path: str,
    voice_id: str,
    speed: float = 1.0,
    pronunciation_dict: Optional[list[str]] = None,
    timeout: int = 60,
) -> int:
    api_key = (getattr(settings, "MINIMAX_API_KEY", "") or "").strip()
    if not api_key:
        raise RuntimeError("MINIMAX_API_KEY is not configured in backend settings.")

    primary_url = (getattr(settings, "MINIMAX_API_URL", "") or "https://api.minimaxi.com/v1/t2a_v2").strip()
    urls = [primary_url]
    if "api.minimaxi.com" in primary_url:
        urls.append("https://api-bj.minimaxi.com/v1/t2a_v2")

    payload: dict = {
        "model": getattr(settings, "MINIMAX_MODEL", "speech-2.8-hd"),
        "text": text,
        "stream": False,
        "voice_setting": {
            "voice_id": voice_id,
            "speed": float(speed),
            "vol": 1.0,
            "pitch": 0,
        },
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
        "output_format": "hex",
    }
    if pronunciation_dict:
        payload["pronunciation_dict"] = {"tone": pronunciation_dict}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    backoffs = (1.5, 3.0, 6.0)
    last_err: Exception | None = None
    res_json: dict | None = None

    for attempt in range(len(backoffs) + 1):
        for url in urls:
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_err = RuntimeError(f"MiniMax HTTP {resp.status_code}")
                    continue
                resp.raise_for_status()
                candidate = resp.json()
                base_resp = candidate.get("base_resp") or {}
                code = base_resp.get("status_code", -1)
                msg = base_resp.get("status_msg", "")
                trace_id = candidate.get("trace_id", "")
                if code == 0:
                    res_json = candidate
                    break
                last_err = RuntimeError(f"MiniMax API error (code {code}): {msg} (trace_id: {trace_id})")
                if code not in _TRANSIENT_MINIMAX_CODES:
                    raise last_err
            except RuntimeError:
                raise
            except requests.RequestException as exc:
                last_err = RuntimeError(f"MiniMax HTTP request failed: {exc}")
                continue
        if res_json is not None:
            break
        if attempt < len(backoffs):
            time.sleep(backoffs[attempt])

    if res_json is None:
        raise last_err or RuntimeError("MiniMax TTS failed without a response.")

    data = res_json.get("data") or {}
    audio_hex = data.get("audio")
    if not audio_hex:
        raise RuntimeError("MiniMax response did not include audio payload.")

    audio_bytes = bytes.fromhex(audio_hex)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "wb") as fh:
        fh.write(audio_bytes)

    extra_info = res_json.get("extra_info") or {}
    return _measure_audio_duration_ms(output_path, fallback_ms=int(extra_info.get("audio_length") or 0))


def concat_lines_with_pauses(line_mp3s: list[str], pause_ms: int | list[int], output_path: str) -> None:
    if not line_mp3s:
        raise ValueError("line_mp3s must not be empty.")
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    if len(line_mp3s) == 1:
        shutil.copy2(line_mp3s[0], output_path)
        return

    if isinstance(pause_ms, list):
        if len(pause_ms) != len(line_mp3s) - 1:
            raise ValueError("pause_ms list length must equal len(line_mp3s) - 1.")
        gaps = [max(50, int(g)) for g in pause_ms]
    else:
        gaps = [max(50, int(pause_ms))] * (len(line_mp3s) - 1)

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg binary is required for line concatenation.")

    max_silence_sec = max(0.05, max(gaps) / 1000.0)
    cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error"]
    for mp3 in line_mp3s:
        cmd.extend(["-i", mp3])
    silence_idx = len(line_mp3s)
    cmd.extend(["-f", "lavfi", "-t", f"{max_silence_sec:.3f}", "-i", "anullsrc=r=32000:cl=mono"])

    filter_parts: list[str] = []
    concat_inputs: list[str] = []
    num_gaps = max(0, len(line_mp3s) - 1)
    if num_gaps == 1:
        filter_parts.append(
            f"[{silence_idx}:a]atrim=0:{max(0.05, gaps[0] / 1000.0):.3f},"
            f"asetpts=PTS-STARTPTS,aformat=sample_fmts=s16p:sample_rates=32000:channel_layouts=mono[s0]"
        )
    elif num_gaps > 1:
        sil_labels = "".join(f"[sil{idx}]" for idx in range(num_gaps))
        filter_parts.append(
            f"[{silence_idx}:a]aformat=sample_fmts=s16p:sample_rates=32000:channel_layouts=mono,"
            f"asplit={num_gaps}{sil_labels}"
        )
        for idx in range(num_gaps):
            silence_sec = max(0.05, gaps[idx] / 1000.0)
            filter_parts.append(f"[sil{idx}]atrim=0:{silence_sec:.3f},asetpts=PTS-STARTPTS[s{idx}]")

    for idx in range(len(line_mp3s)):
        filter_parts.append(
            f"[{idx}:a]aformat=sample_fmts=s16p:sample_rates=32000:channel_layouts=mono[a{idx}]"
        )
        concat_inputs.append(f"[a{idx}]")
        if idx < num_gaps:
            concat_inputs.append(f"[s{idx}]")

    total_segments = len(concat_inputs)
    filter_parts.append(
        f"{''.join(concat_inputs)}concat=n={total_segments}:v=0:a=1,"
        f"aformat=sample_fmts=s16p:sample_rates=32000:channel_layouts=mono,"
        f"asetnsamples=n=1152:p=1[out]"
    )
    cmd.extend([
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[out]",
        "-c:a",
        "libmp3lame",
        "-ar",
        "32000",
        "-ac",
        "1",
        "-b:a",
        "128k",
        output_path,
    ])
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60)


def _assign_line_timing(line: dict, speed_key: str, start_ms: int, duration_ms: int) -> int:
    chars = line.get("chars") or []
    n_chars = max(1, len(chars))
    safe_dur = max(int(duration_ms), n_chars * 50)
    end_ms = start_ms + safe_dur

    timing = line.get("timing")
    if not isinstance(timing, dict):
        timing = {}
    timing[speed_key] = {"start_ms": start_ms, "end_ms": end_ms}
    line["timing"] = timing

    prev_char_end = start_ms
    for cidx, ch in enumerate(chars):
        cs = start_ms + (safe_dur * cidx) // n_chars
        ce = start_ms + (safe_dur * (cidx + 1)) // n_chars
        if cs < prev_char_end:
            cs = prev_char_end
        if ce <= cs:
            ce = cs + 1
        if ce > end_ms:
            ce = end_ms
        ct = ch.get("timing")
        if not isinstance(ct, dict):
            ct = {}
        ct[speed_key] = {"start_ms": cs, "end_ms": ce}
        ch["timing"] = ct
        prev_char_end = ce

    return end_ms


def _default_pronunciation_dict_for_work(work) -> Optional[list[str]]:
    slug = getattr(work, "slug", "")
    if slug == "xi-meng-mu":
        return ["窦燕山/窦(yan1)山"]
    if slug == "deng-guan-que-lou":
        return ["更上一层楼/(geng4)上一层楼"]
    return None


_TERMINAL_OR_CLAUSE_PUNCT = ("。", "？", "！", "?", "!", "；", ";", "，", "、", ",")


def _line_spoken_text_for_work(work, line: dict) -> str:
    explicit = (line.get("spoken_text") or "").strip()
    if explicit:
        return explicit if explicit[-1] in _TERMINAL_OR_CLAUSE_PUNCT else f"{explicit}。"
    chars = line.get("chars") or []
    raw = "".join((ch.get("hans") or "").strip() for ch in chars).strip()
    if not raw:
        raise ValueError("Encountered empty line in lines_json.")
    has_punct = any((ch.get("punct_after") or "").strip() for ch in chars)
    # Apply 3+3 rhythmic comma split strictly to Mengxue San Zi Jing works without explicit punctuation
    if getattr(work, "channel", "") == "mengxue" and not has_punct and len(raw) == 6:
        return f"{raw[:3]}，{raw[3:]}。"
    joined = "".join(
        f"{(ch.get('hans') or '').strip()}{(ch.get('punct_after') or '').strip()}" for ch in chars
    ).strip()
    if not joined:
        raise ValueError("Encountered empty line in lines_json.")
    return joined if joined[-1] in _TERMINAL_OR_CLAUSE_PUNCT else f"{joined}。"


def _line_spoken_text_for_lesson(line: dict) -> str:
    explicit = (line.get("spoken_text") or "").strip()
    if explicit:
        return explicit
    chars = line.get("chars") or []
    joined = "".join(
        f"{(ch.get('hans') or '').strip()}{(ch.get('punct_after') or '').strip()}"
        for ch in chars
    ).strip()
    if not joined:
        raise ValueError("Encountered empty line in CourseLesson lines_json.")
    if joined[-1] not in ("。", "？", "！", "?", "!"):
        joined += "。"
    return joined


def generate_entity_dual_speed_tts(
    entity,
    *,
    spoken_text_fn: Callable[[dict], str],
    staging_prefix: str,
    promote_fn: Callable,
    revalidate_tags: list[str],
    default_voice_id: Optional[str] = None,
    speaker_voices: Optional[dict[str, str]] = None,
    speeds: tuple[str, ...] = ("normal", "slow"),
    pronunciation_dict: Optional[list[str]] = None,
    promote_if_published: bool = False,
    use_stanza_pauses: bool = False,
) -> dict:
    if not (getattr(settings, "MINIMAX_API_KEY", "") or "").strip():
        raise RuntimeError("MINIMAX_API_KEY is not configured in backend settings.")

    lines = copy.deepcopy(entity.lines_json or [])
    if not lines:
        raise ValueError("Entity has no lines_json to synthesize.")

    resolved_default_voice = (default_voice_id or "").strip() or DEFAULT_SPEAKER_VOICES["narrator"]
    speaker_map = dict(DEFAULT_SPEAKER_VOICES)
    speaker_map["narrator"] = resolved_default_voice
    if speaker_voices:
        for k, v in speaker_voices.items():
            if isinstance(v, str) and v.strip():
                speaker_map[k] = v.strip()

    staging_norm = staging_prefix.strip("/")
    summary: dict = {"voice_id": resolved_default_voice, "speaker_voices": speaker_map}
    new_paths: dict[str, str] = {}
    old_staging_to_delete: list[str] = []

    lock_key = f"moyun:tts-lock:{entity.id}"
    lock_token = uuid.uuid4().hex
    if not cache.add(lock_key, lock_token, timeout=300):
        raise TtsLockConflictError("Another TTS synthesis job is already running for this entity.")

    try:
        with tempfile.TemporaryDirectory(prefix="moyun_tts_") as tmpdir:
            for speed_key in speeds:
                if speed_key not in SPEED_PRESETS:
                    raise ValueError(f"Unsupported speed preset: {speed_key}")
                preset = SPEED_PRESETS[speed_key]
                speed_val = preset["speed"]
                pause_ms = preset["pause_ms"]
                stanza_pause_ms = preset.get("stanza_pause_ms", pause_ms)
                attr = preset["attr"]
                gap_pauses = (
                    compute_gap_pauses_ms(lines, pause_ms, stanza_pause_ms)
                    if use_stanza_pauses
                    else [max(50, int(pause_ms))] * max(0, len(lines) - 1)
                )

                line_mp3s: list[str] = []
                cursor_ms = 0
                for idx, line in enumerate(lines):
                    if idx > 0:
                        time.sleep(0.35)
                    spoken = spoken_text_fn(line)
                    spk = (line.get("speaker") or "").strip()
                    line_voice = speaker_map.get(spk, resolved_default_voice) if spk else resolved_default_voice
                    line_file = os.path.join(tmpdir, f"{speed_key}_line_{idx}.mp3")
                    dur_ms = synthesize_line_mp3(
                        text=spoken,
                        output_path=line_file,
                        voice_id=line_voice,
                        speed=speed_val,
                        pronunciation_dict=pronunciation_dict,
                    )
                    line_mp3s.append(line_file)
                    line_end_ms = _assign_line_timing(line, speed_key, cursor_ms, dur_ms)
                    cursor_ms = line_end_ms + (gap_pauses[idx] if idx < len(gap_pauses) else 0)

                merged_tmp = os.path.join(tmpdir, f"{speed_key}_merged.mp3")
                concat_lines_with_pauses(
                    line_mp3s,
                    gap_pauses if use_stanza_pauses else pause_ms,
                    merged_tmp,
                )
                total_ms = _measure_audio_duration_ms(merged_tmp, fallback_ms=cursor_ms)

                rel_staging = f"{staging_norm}/{entity.id}/audio-{speed_key}-{uuid.uuid4().hex[:8]}.mp3"
                abs_dst = resolve_private_path(rel_staging)
                os.makedirs(os.path.dirname(abs_dst), exist_ok=True)
                _atomic_copy(merged_tmp, abs_dst)

                old_path = getattr(entity, attr) or ""
                if old_path.startswith(f"{staging_norm}/") and old_path != rel_staging:
                    old_staging_to_delete.append(old_path)

                new_paths[attr] = rel_staging
                summary[f"{speed_key}_duration_ms"] = total_ms
                summary[attr] = rel_staging

        def _unlink_staging_files(paths: list[str]) -> None:
            for old_rel in paths:
                try:
                    old_abs = resolve_private_path(old_rel)
                    if os.path.isfile(old_abs):
                        os.unlink(old_abs)
                except (ValueError, OSError):
                    pass

        with transaction.atomic():
            locked = type(entity).objects.select_for_update().get(id=entity.id)
            if not promote_if_published and locked.status == CONTENT_STATUS_PUBLISHED:
                _unlink_staging_files(list(new_paths.values()))
                raise LessonPublishedLockedError("Entity was published concurrently; refusing to overwrite audio.")
            locked.lines_json = lines
            update_fields = ["lines_json", "updated_at"]
            for attr, rel_path in new_paths.items():
                setattr(locked, attr, rel_path)
                update_fields.append(attr)
            locked.save(update_fields=update_fields)

            if promote_if_published and locked.status == CONTENT_STATUS_PUBLISHED:
                promote_fn(locked)
                schedule_revalidate(revalidate_tags)

            entity.lines_json = locked.lines_json
            for attr in new_paths:
                setattr(entity, attr, getattr(locked, attr))
            entity.asset_version = locked.asset_version

            if old_staging_to_delete:
                transaction.on_commit(lambda paths=list(old_staging_to_delete): _unlink_staging_files(paths))

        summary["audio_normal_path"] = entity.audio_normal_path
        summary["audio_slow_path"] = entity.audio_slow_path
        return summary
    finally:
        if cache.get(lock_key) == lock_token:
            cache.delete(lock_key)


def generate_work_tts(
    work,
    voice_id: Optional[str] = None,
    speeds: tuple[str, ...] = ("normal", "slow"),
    pronunciation_dict: Optional[list[str]] = None,
    promote_if_published: bool = False,
) -> dict:
    resolved_voice = (voice_id or "").strip() or default_voice_for_work(work)
    if pronunciation_dict is not None:
        effective_tone = pronunciation_dict
    else:
        effective_tone = getattr(work, "pronunciation_dict_json", None) or _default_pronunciation_dict_for_work(work)
    tags = [
        "moyun:works",
        f"moyun:work:{work.channel}:{work.slug}",
        "moyun:daily-poem",
    ]
    return generate_entity_dual_speed_tts(
        work,
        spoken_text_fn=lambda line: _line_spoken_text_for_work(work, line),
        staging_prefix="admin_staging",
        promote_fn=promote_work_media_to_public,
        revalidate_tags=tags,
        default_voice_id=resolved_voice,
        speeds=speeds,
        pronunciation_dict=effective_tone,
        promote_if_published=promote_if_published,
        use_stanza_pauses=True,
    )


def generate_lesson_tts(
    lesson,
    default_voice_id: Optional[str] = None,
    speaker_voices: Optional[dict[str, str]] = None,
    speeds: tuple[str, ...] = ("normal", "slow"),
    pronunciation_dict: Optional[list[str]] = None,
    promote_if_published: bool = False,
) -> dict:
    effective_tone = (
        pronunciation_dict
        if pronunciation_dict is not None
        else (lesson.pronunciation_dict_json or None)
    )
    tags = [
        "moyun:courses",
        f"moyun:course-level:{lesson.level.slug}",
        f"moyun:course-lesson:{lesson.level.slug}:{lesson.slug}",
        "moyun:status",
    ]
    return generate_entity_dual_speed_tts(
        lesson,
        spoken_text_fn=_line_spoken_text_for_lesson,
        staging_prefix="admin_staging/course_lessons",
        promote_fn=promote_lesson_media_to_public,
        revalidate_tags=tags,
        default_voice_id=default_voice_id or "Chinese (Mandarin)_Gentleman",
        speaker_voices=speaker_voices,
        speeds=speeds,
        pronunciation_dict=effective_tone,
        promote_if_published=promote_if_published,
    )


def normalize_vocab_term(term: str) -> str:
    return unicodedata.normalize("NFC", (term or "")).strip()


def _matching_pronunciation_rules(norm_term: str, pronunciation_dict: Optional[list[str]]) -> list[str]:
    if not pronunciation_dict or not norm_term:
        return []
    matched: list[str] = []
    for rule in pronunciation_dict:
        if not isinstance(rule, str) or "/" not in rule:
            continue
        lhs, rhs = rule.split("/", 1)
        lhs_norm = normalize_vocab_term(lhs)
        rhs_clean = rhs.strip()
        if lhs_norm and rhs_clean and lhs_norm in norm_term:
            matched.append(f"{lhs_norm}/{rhs_clean}")
    return matched


def _term_override_rhs(norm_term: str, pronunciation_dict: Optional[list[str]]) -> str:
    if not pronunciation_dict:
        return ""
    for rule in pronunciation_dict:
        if not isinstance(rule, str) or "/" not in rule:
            continue
        lhs, rhs = rule.split("/", 1)
        if normalize_vocab_term(lhs) == norm_term:
            return rhs.strip()
    rules = _matching_pronunciation_rules(norm_term, pronunciation_dict)
    if rules:
        return "|".join(sorted(rules))
    return ""


def vocab_term_hash(norm_term: str, override: str, voice_id: str) -> str:
    raw = f"{norm_term}|{override}|{voice_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _is_valid_vocab_term(term: str) -> bool:
    return bool(term and 1 <= len(term) <= 24 and _CJK_RE.search(term))


def collect_lesson_vocab_terms(lesson) -> list[str]:
    """Collect deduplicated NFC-normalized CJK terms needed for lesson audio."""
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(raw):
        norm = normalize_vocab_term(str(raw or ""))
        if _is_valid_vocab_term(norm) and norm not in seen:
            seen.add(norm)
            ordered.append(norm)

    for bucket in (
        lesson.review_vocab_json or [],
        lesson.vocab_json or [],
        lesson.support_vocab_json or [],
    ):
        for item in bucket:
            if isinstance(item, dict):
                _add(item.get("audio_term") or item.get("hans"))
                for col in item.get("collocations") or []:
                    if isinstance(col, dict):
                        _add(col.get("audio_term") or col.get("hans"))

    for g in lesson.grammar_json or []:
        if not isinstance(g, dict):
            continue
        for ex in g.get("examples") or []:
            if isinstance(ex, dict) and ex.get("hans"):
                _add(ex.get("hans"))
        drill = g.get("substitution_drill")
        if isinstance(drill, dict):
            for t in drill.get("audio_terms") or []:
                _add(t)
            for slot in drill.get("slots") or []:
                if isinstance(slot, dict):
                    for opt in slot.get("options") or []:
                        if isinstance(opt, dict) and (opt.get("audio_term") or opt.get("hans")):
                            _add(opt.get("audio_term") or opt.get("hans"))

    for wc in lesson.writing_chars_json or []:
        if isinstance(wc, dict) and wc.get("char"):
            _add(wc.get("char"))

    for q in lesson.quiz_json or []:
        if isinstance(q, dict) and q.get("audio_term"):
            _add(q.get("audio_term"))

    return ordered


def _resolve_vocab_or_coach_file(rel: str) -> Optional[str]:
    if not rel:
        return None
    try:
        if rel.startswith("admin_staging/"):
            p = resolve_private_path(rel)
        elif rel.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            p = resolve_public_path(rel[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :])
        else:
            return None
        return p if os.path.isfile(p) else None
    except ValueError:
        return None


def all_terms_present_in_map(lesson, voice_id: str = DEFAULT_VOCAB_VOICE) -> bool:
    terms = collect_lesson_vocab_terms(lesson)
    if not terms:
        return True
    vmap = lesson.vocab_audio_map_json or {}
    pdict = lesson.pronunciation_dict_json or []
    for term in terms:
        meta = vmap.get(term)
        if not isinstance(meta, dict):
            return False
        override = _term_override_rhs(term, pdict)
        expected_hash = vocab_term_hash(term, override, voice_id)
        cur_path = str(meta.get("path") or "")
        if expected_hash not in os.path.basename(cur_path):
            return False
        if not _resolve_vocab_or_coach_file(cur_path):
            return False
    return True


def _coach_content_hash(
    step_key: str,
    lang: str,
    canonical_payload: str,
    voices: list[str],
    *,
    pronunciation_dict: Optional[list[str]] = None,
    pause_ms: int = 220,
) -> str:
    pdict_norm = json.dumps(list(pronunciation_dict or []), ensure_ascii=False, sort_keys=True)
    raw = f"{step_key}|{lang}|{canonical_payload}|{','.join(voices)}|{pdict_norm}|{int(pause_ms)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def all_coach_audio_present(lesson, *, pause_ms: int = 220) -> bool:
    scripts = lesson.coach_scripts_json or []
    if not scripts:
        return True
    cmap = lesson.coach_audio_map_json or {}
    pdict = lesson.pronunciation_dict_json or []
    for entry in scripts:
        if not isinstance(entry, dict):
            continue
        sk = str(entry.get("step_key") or "").strip()
        if sk not in COACH_STEP_KEYS:
            continue
        segs = entry.get("segments_en") or []
        en_hash = _coach_content_hash(
            sk,
            "en",
            json.dumps(segs, ensure_ascii=False, sort_keys=True),
            [COACH_VOICE_EN, COACH_VOICE_ZH],
            pronunciation_dict=pdict,
            pause_ms=pause_ms,
        )
        zh_text = str(entry.get("coach_script_zh") or "").strip()
        zh_hash = _coach_content_hash(
            sk, "zh", zh_text, [COACH_VOICE_ZH], pronunciation_dict=pdict, pause_ms=pause_ms
        )
        for lang, expected_hash in (("en", en_hash), ("zh", zh_hash)):
            meta = cmap.get(f"{sk}:{lang}")
            if not isinstance(meta, dict):
                return False
            if meta.get("content_hash") != expected_hash:
                return False
            if not _resolve_vocab_or_coach_file(str(meta.get("path") or "")):
                return False
    return True


def generate_lesson_vocab_tts(
    lesson,
    *,
    voice_id: Optional[str] = None,
    terms: Optional[list[str]] = None,
    max_new: int = MAX_VOCAB_TTS_PER_CALL,
    force: bool = False,
    pronunciation_dict: Optional[list[str]] = None,
) -> dict:
    """Synthesize content-addressed per-term MiniMax MP3s into admin_staging/course_vocab/{h}.mp3."""
    if not (getattr(settings, "MINIMAX_API_KEY", "") or "").strip():
        raise RuntimeError("MINIMAX_API_KEY is not configured in backend settings.")
    if lesson.status == CONTENT_STATUS_PUBLISHED:
        raise LessonPublishedLockedError("Unpublish this lesson before regenerating vocab audio.")

    from moyun.models import CourseLesson

    lock_key = f"moyun:tts-lock:{lesson.id}"
    lock_token = uuid.uuid4().hex
    if not cache.add(lock_key, lock_token, timeout=300):
        raise TtsLockConflictError("Another TTS synthesis job is already running for this lesson.")

    resolved_voice = (voice_id or "").strip() or DEFAULT_VOCAB_VOICE
    pdict = pronunciation_dict if pronunciation_dict is not None else (lesson.pronunciation_dict_json or [])

    try:
        if terms is not None:
            all_terms = []
            seen: set[str] = set()
            for raw in terms:
                norm = normalize_vocab_term(str(raw or ""))
                if _is_valid_vocab_term(norm) and norm not in seen:
                    seen.add(norm)
                    all_terms.append(norm)
        else:
            all_terms = collect_lesson_vocab_terms(lesson)

        existing_map = dict(lesson.vocab_audio_map_json or {})
        synthesized = 0
        cache_hits = 0
        skipped = 0
        remaining_terms: list[str] = []
        updates: dict[str, dict] = {}
        staging_prefix = "admin_staging/course_vocab"
        pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/vocab"

        for term in all_terms:
            override = _term_override_rhs(term, pdict)
            h = vocab_term_hash(term, override, resolved_voice)
            rel_staging = f"{staging_prefix}/{h}.mp3"
            rel_pub = f"{pub_prefix}/{h}.mp3"
            abs_staging = resolve_private_path(rel_staging)
            abs_pub = resolve_public_path(f"courses/vocab/{h}.mp3")

            cached_file = None
            cached_rel = ""
            if not force:
                if os.path.isfile(abs_staging):
                    cached_file, cached_rel = abs_staging, rel_staging
                elif os.path.isfile(abs_pub):
                    cached_file, cached_rel = abs_pub, rel_pub

            if cached_file:
                dur_ms = _measure_audio_duration_ms(cached_file, fallback_ms=0)
                prev_meta = existing_map.get(term)
                if (
                    isinstance(prev_meta, dict)
                    and prev_meta.get("path") in (rel_staging, rel_pub)
                    and int(prev_meta.get("duration_ms") or 0) > 0
                ):
                    skipped += 1
                else:
                    updates[term] = {
                        "path": cached_rel,
                        "hash": h,
                        "duration_ms": dur_ms,
                        "voice_id": resolved_voice,
                    }
                    cache_hits += 1
                continue

            if synthesized >= max_new:
                remaining_terms.append(term)
                continue

            if synthesized > 0:
                time.sleep(0.35)

            rule_list = _matching_pronunciation_rules(term, pdict) or None
            tmp_path = f"{abs_staging}.tmp-{uuid.uuid4().hex}"
            os.makedirs(os.path.dirname(abs_staging), exist_ok=True)
            try:
                dur_ms = synthesize_line_mp3(
                    text=term,
                    output_path=tmp_path,
                    voice_id=resolved_voice,
                    speed=0.92,
                    pronunciation_dict=rule_list,
                )
                os.replace(tmp_path, abs_staging)
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

            updates[term] = {
                "path": rel_staging,
                "hash": h,
                "duration_ms": dur_ms,
                "voice_id": resolved_voice,
            }
            synthesized += 1

        with transaction.atomic():
            locked = CourseLesson.objects.select_for_update().get(id=lesson.id)
            if locked.status == CONTENT_STATUS_PUBLISHED:
                raise LessonPublishedLockedError("Lesson was published concurrently; refusing to overwrite vocab audio.")
            merged_map = dict(locked.vocab_audio_map_json or {})
            merged_map.update(updates)
            locked.vocab_audio_map_json = merged_map
            locked.save(update_fields=["vocab_audio_map_json", "updated_at"])
            lesson.vocab_audio_map_json = merged_map

        return {
            "total_terms": len(all_terms),
            "synthesized": synthesized,
            "cache_hits": cache_hits,
            "skipped": skipped,
            "remaining_count": len(remaining_terms),
            "remaining_terms": remaining_terms,
            "voice_id": resolved_voice,
        }
    finally:
        if cache.get(lock_key) == lock_token:
            cache.delete(lock_key)


def generate_lesson_coach_tts(
    lesson,
    *,
    langs: tuple[str, ...] = ("en", "zh"),
    step_keys: Optional[list[str]] = None,
    force: bool = False,
    pause_ms: int = 220,
    pronunciation_dict: Optional[list[str]] = None,
) -> dict:
    """Synthesize bilingual per-step coach voiceovers.

    - EN track splices English_Graceful_Lady (0.96) + Chinese (Mandarin)_News_Anchor (0.92) via ffmpeg.
    - ZH track uses Chinese (Mandarin)_News_Anchor (0.94) directly with pronunciation_dict.
    """
    if not (getattr(settings, "MINIMAX_API_KEY", "") or "").strip():
        raise RuntimeError("MINIMAX_API_KEY is not configured in backend settings.")
    if lesson.status == CONTENT_STATUS_PUBLISHED:
        raise LessonPublishedLockedError("Unpublish this lesson before regenerating coach audio.")

    from moyun.models import CourseLesson

    valid_langs = tuple(lg for lg in langs if lg in ("en", "zh"))
    if not valid_langs:
        raise ValueError("langs must include 'en' and/or 'zh'.")

    lock_key = f"moyun:tts-lock:{lesson.id}"
    lock_token = uuid.uuid4().hex
    if not cache.add(lock_key, lock_token, timeout=300):
        raise TtsLockConflictError("Another TTS synthesis job is already running for this lesson.")

    pdict = pronunciation_dict if pronunciation_dict is not None else (lesson.pronunciation_dict_json or [])
    scripts = lesson.coach_scripts_json or []
    allowed_steps = set(step_keys) if step_keys else set(COACH_STEP_KEYS)
    staging_dir_rel = f"admin_staging/course_lessons/{lesson.id}"

    try:
        existing_map = dict(lesson.coach_audio_map_json or {})
        updates: dict[str, dict] = {}
        old_staging_to_delete: list[str] = []
        generated = 0
        skipped = 0

        with tempfile.TemporaryDirectory(prefix="moyun_coach_") as tmpdir:
            for entry in scripts:
                if not isinstance(entry, dict):
                    continue
                sk = str(entry.get("step_key") or "").strip()
                if sk not in COACH_STEP_KEYS or sk not in allowed_steps:
                    continue

                for lang in valid_langs:
                    map_key = f"{sk}:{lang}"
                    if lang == "en":
                        segs = entry.get("segments_en") or []
                        if not isinstance(segs, list) or not segs:
                            raise ValueError(f"Coach step '{sk}' missing segments_en.")
                        voices = [COACH_VOICE_EN, COACH_VOICE_ZH]
                        content_hash = _coach_content_hash(
                            sk,
                            "en",
                            json.dumps(segs, ensure_ascii=False, sort_keys=True),
                            voices,
                            pronunciation_dict=pdict,
                            pause_ms=pause_ms,
                        )
                    else:
                        zh_text = str(entry.get("coach_script_zh") or "").strip()
                        if not zh_text:
                            raise ValueError(f"Coach step '{sk}' missing coach_script_zh.")
                        voices = [COACH_VOICE_ZH]
                        content_hash = _coach_content_hash(
                            sk, "zh", zh_text, voices, pronunciation_dict=pdict, pause_ms=pause_ms
                        )

                    rel_staging = f"{staging_dir_rel}/coach-{sk}-{lang}-{content_hash}.mp3"
                    prev_meta = existing_map.get(map_key)
                    if (
                        not force
                        and isinstance(prev_meta, dict)
                        and prev_meta.get("content_hash") == content_hash
                        and _resolve_vocab_or_coach_file(str(prev_meta.get("path") or ""))
                    ):
                        skipped += 1
                        continue

                    abs_dst = resolve_private_path(rel_staging)
                    os.makedirs(os.path.dirname(abs_dst), exist_ok=True)

                    if lang == "en":
                        seg_mp3s: list[str] = []
                        for sidx, seg in enumerate(entry["segments_en"]):
                            if sidx > 0:
                                time.sleep(0.25)
                            if not isinstance(seg, dict):
                                raise ValueError(f"Coach step '{sk}' segment {sidx} must be an object.")
                            seg_lang = seg.get("lang")
                            if seg_lang not in ("en", "zh"):
                                raise ValueError(f"Coach step '{sk}' segment {sidx} has invalid lang '{seg_lang}'.")
                            seg_text = str(seg.get("text") or "").strip()
                            if not seg_text:
                                continue
                            if seg_lang == "zh":
                                seg_voice = COACH_VOICE_ZH
                                seg_speed = 0.92
                                seg_pdict = pdict or None
                            else:
                                if _CJK_RE.search(seg_text):
                                    raise ValueError(f"Coach step '{sk}' English segment {sidx} must not contain CJK characters.")
                                seg_voice = COACH_VOICE_EN
                                seg_speed = 0.96
                                seg_pdict = None
                            seg_file = os.path.join(tmpdir, f"{sk}_en_{sidx}.mp3")
                            synthesize_line_mp3(
                                text=seg_text,
                                output_path=seg_file,
                                voice_id=seg_voice,
                                speed=seg_speed,
                                pronunciation_dict=seg_pdict,
                            )
                            seg_mp3s.append(seg_file)
                        if not seg_mp3s:
                            raise ValueError(f"Coach step '{sk}' has empty segments_en text.")
                        merged_tmp = os.path.join(tmpdir, f"{sk}_en_merged.mp3")
                        concat_lines_with_pauses(seg_mp3s, pause_ms, merged_tmp)
                        _atomic_copy(merged_tmp, abs_dst)
                        dur_ms = _measure_audio_duration_ms(abs_dst, fallback_ms=0)
                    else:
                        if generated > 0:
                            time.sleep(0.25)
                        zh_tmp = os.path.join(tmpdir, f"{sk}_zh.mp3")
                        dur_ms = synthesize_line_mp3(
                            text=entry["coach_script_zh"].strip(),
                            output_path=zh_tmp,
                            voice_id=COACH_VOICE_ZH,
                            speed=0.94,
                            pronunciation_dict=pdict or None,
                        )
                        _atomic_copy(zh_tmp, abs_dst)

                    if isinstance(prev_meta, dict):
                        old_p = str(prev_meta.get("path") or "")
                        if old_p.startswith(f"{staging_dir_rel}/") and old_p != rel_staging:
                            old_staging_to_delete.append(old_p)

                    updates[map_key] = {
                        "path": rel_staging,
                        "content_hash": content_hash,
                        "duration_ms": dur_ms,
                        "voice_ids": voices,
                    }
                    generated += 1

        with transaction.atomic():
            locked = CourseLesson.objects.select_for_update().get(id=lesson.id)
            if locked.status == CONTENT_STATUS_PUBLISHED:
                raise LessonPublishedLockedError("Lesson was published concurrently; refusing to overwrite coach audio.")
            merged_map = dict(locked.coach_audio_map_json or {})
            merged_map.update(updates)
            locked.coach_audio_map_json = merged_map
            locked.save(update_fields=["coach_audio_map_json", "updated_at"])
            lesson.coach_audio_map_json = merged_map

            if old_staging_to_delete:
                def _cleanup_old_coach(paths=list(old_staging_to_delete)):
                    for old_rel in paths:
                        try:
                            old_abs = resolve_private_path(old_rel)
                            if os.path.isfile(old_abs):
                                os.unlink(old_abs)
                        except (ValueError, OSError):
                            pass

                transaction.on_commit(_cleanup_old_coach)

        return {
            "generated": generated,
            "skipped": skipped,
            "langs": list(valid_langs),
            "step_keys": sorted(updates.keys()),
        }
    finally:
        if cache.get(lock_key) == lock_token:
            cache.delete(lock_key)


def pinyin_clip_source_hash(clip, voice_id: str) -> str:
    raw = f"{clip.canonical_syllable}|{clip.tone}|{clip.carrier_text}|{clip.pronunciation_override}|{voice_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def synthesize_pinyin_clip(clip, voice_id: Optional[str] = None, force: bool = False) -> dict:
    import re as _re

    if not _re.fullmatch(r"[a-z]+", clip.canonical_syllable or ""):
        raise ValueError("Invalid canonical_syllable: must match ^[a-z]+$.")
    resolved_voice = (voice_id or "").strip() or "Chinese (Mandarin)_News_Anchor"
    new_hash = pinyin_clip_source_hash(clip, resolved_voice)
    if (
        not force
        and clip.audio_path
        and clip.source_text_hash == new_hash
        and clip.audio_path.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/")
    ):
        rel_pub = clip.audio_path[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :]
        try:
            if os.path.isfile(resolve_public_path(rel_pub)):
                return {"skipped": True, "audio_path": clip.audio_path, "duration_ms": clip.duration_ms}
        except ValueError:
            pass

    tone_list = [clip.pronunciation_override] if clip.pronunciation_override else None
    rel_pub = f"pinyin/{clip.canonical_syllable}-t{clip.tone}-{new_hash[:8]}.mp3"
    abs_dst = resolve_public_path(rel_pub)
    dur_ms = synthesize_line_mp3(
        text=clip.carrier_text,
        output_path=abs_dst,
        voice_id=resolved_voice,
        speed=0.92,
        pronunciation_dict=tone_list,
    )
    old_audio_path = clip.audio_path or ""
    new_audio_path = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/{rel_pub}"
    clip.audio_path = new_audio_path
    clip.source_text_hash = new_hash
    clip.voice_id = resolved_voice
    clip.duration_ms = dur_ms
    clip.save(update_fields=["audio_path", "source_text_hash", "voice_id", "duration_ms"])
    if (
        old_audio_path
        and old_audio_path != new_audio_path
        and old_audio_path.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/pinyin/")
    ):
        old_rel = old_audio_path[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :]
        try:
            old_abs = resolve_public_path(old_rel)
            if os.path.isfile(old_abs):
                os.unlink(old_abs)
        except ValueError:
            pass
    return {"skipped": False, "audio_path": clip.audio_path, "duration_ms": dur_ms}


WORK_COMMENTARY_CHAPTER_KEYS = ("background", "meaning", "imagery")


def generate_work_commentary_tts(
    work,
    *,
    langs: tuple[str, ...] = ("en", "zh"),
    chapter_keys: Optional[list[str]] = None,
    force: bool = False,
    pause_ms: int = 220,
    pronunciation_dict: Optional[list[str]] = None,
    promote_if_published: bool = False,
) -> dict:
    """Synthesize bilingual 3-chapter audio commentary for a ReadingWork.

    - EN track splices English_Graceful_Lady (0.96) + Chinese (Mandarin)_News_Anchor (0.92) via ffmpeg.
    - ZH track uses Chinese (Mandarin)_News_Anchor (0.94) directly with pronunciation_dict.
    """
    if not (getattr(settings, "MINIMAX_API_KEY", "") or "").strip():
        raise RuntimeError("MINIMAX_API_KEY is not configured in backend settings.")
    if not promote_if_published and work.status == CONTENT_STATUS_PUBLISHED:
        raise LessonPublishedLockedError("Unpublish this work before regenerating commentary audio.")

    from moyun.models import ReadingWork
    from moyun.services.revalidate import schedule_revalidate
    from moyun.services.storage import promote_work_commentary_audio_map

    valid_langs = tuple(lg for lg in langs if lg in ("en", "zh"))
    if not valid_langs:
        raise ValueError("langs must include 'en' and/or 'zh'.")

    lock_key = f"moyun:commentary-tts-lock:{work.id}"
    lock_token = uuid.uuid4().hex
    if not cache.add(lock_key, lock_token, timeout=300):
        raise TtsLockConflictError("Another commentary TTS job is already running for this work.")

    pdict = (
        pronunciation_dict
        if pronunciation_dict is not None
        else (work.pronunciation_dict_json or _default_pronunciation_dict_for_work(work))
    )
    scripts = work.commentary_scripts_json or []
    allowed_chapters = set(chapter_keys) if chapter_keys else set(WORK_COMMENTARY_CHAPTER_KEYS)
    staging_dir_rel = f"admin_staging/{work.id}"

    try:
        existing_map = dict(work.commentary_audio_map_json or {})
        updates: dict[str, dict] = {}
        old_staging_to_delete: list[str] = []
        generated = 0
        skipped = 0

        with tempfile.TemporaryDirectory(prefix="moyun_work_commentary_") as tmpdir:
            for entry in scripts:
                if not isinstance(entry, dict):
                    continue
                ch_key = str(entry.get("chapter_key") or "").strip()
                if ch_key not in WORK_COMMENTARY_CHAPTER_KEYS or ch_key not in allowed_chapters:
                    continue

                for lang in valid_langs:
                    map_key = f"{ch_key}:{lang}"
                    if lang == "en":
                        segs = entry.get("segments_en") or []
                        if not isinstance(segs, list) or not segs:
                            raise ValueError(f"Commentary chapter '{ch_key}' missing segments_en.")
                        voices = [COACH_VOICE_EN, COACH_VOICE_ZH]
                        content_hash = _coach_content_hash(
                            ch_key,
                            "en",
                            json.dumps(segs, ensure_ascii=False, sort_keys=True),
                            voices,
                            pronunciation_dict=pdict,
                            pause_ms=pause_ms,
                        )
                    else:
                        zh_text = str(entry.get("script_zh") or "").strip()
                        if not zh_text:
                            raise ValueError(f"Commentary chapter '{ch_key}' missing script_zh.")
                        voices = [COACH_VOICE_ZH]
                        content_hash = _coach_content_hash(
                            ch_key, "zh", zh_text, voices, pronunciation_dict=pdict, pause_ms=pause_ms
                        )

                    rel_staging = f"{staging_dir_rel}/commentary-{ch_key}-{lang}-{content_hash}.mp3"
                    prev_meta = existing_map.get(map_key)
                    if (
                        not force
                        and isinstance(prev_meta, dict)
                        and prev_meta.get("content_hash") == content_hash
                        and _resolve_vocab_or_coach_file(str(prev_meta.get("path") or ""))
                    ):
                        skipped += 1
                        continue

                    abs_dst = resolve_private_path(rel_staging)
                    os.makedirs(os.path.dirname(abs_dst), exist_ok=True)

                    if lang == "en":
                        seg_mp3s: list[str] = []
                        for sidx, seg in enumerate(entry["segments_en"]):
                            if sidx > 0:
                                time.sleep(0.25)
                            if not isinstance(seg, dict):
                                raise ValueError(f"Commentary chapter '{ch_key}' segment {sidx} must be an object.")
                            seg_lang = seg.get("lang")
                            if seg_lang not in ("en", "zh"):
                                raise ValueError(
                                    f"Commentary chapter '{ch_key}' segment {sidx} has invalid lang '{seg_lang}'."
                                )
                            seg_text = str(seg.get("text") or "").strip()
                            if not seg_text:
                                continue
                            if seg_lang == "zh":
                                seg_voice = COACH_VOICE_ZH
                                seg_speed = 0.92
                                seg_pdict = pdict or None
                            else:
                                if _CJK_RE.search(seg_text):
                                    raise ValueError(
                                        f"Commentary chapter '{ch_key}' English segment {sidx} must not contain CJK characters."
                                    )
                                seg_voice = COACH_VOICE_EN
                                seg_speed = 0.96
                                seg_pdict = None
                            seg_file = os.path.join(tmpdir, f"{ch_key}_en_{sidx}.mp3")
                            synthesize_line_mp3(
                                text=seg_text,
                                output_path=seg_file,
                                voice_id=seg_voice,
                                speed=seg_speed,
                                pronunciation_dict=seg_pdict,
                            )
                            seg_mp3s.append(seg_file)
                        if not seg_mp3s:
                            raise ValueError(f"Commentary chapter '{ch_key}' has empty segments_en text.")
                        merged_tmp = os.path.join(tmpdir, f"{ch_key}_en_merged.mp3")
                        concat_lines_with_pauses(seg_mp3s, pause_ms, merged_tmp)
                        _atomic_copy(merged_tmp, abs_dst)
                        dur_ms = _measure_audio_duration_ms(abs_dst, fallback_ms=0)
                    else:
                        if generated > 0:
                            time.sleep(0.25)
                        zh_tmp = os.path.join(tmpdir, f"{ch_key}_zh.mp3")
                        dur_ms = synthesize_line_mp3(
                            text=entry["script_zh"].strip(),
                            output_path=zh_tmp,
                            voice_id=COACH_VOICE_ZH,
                            speed=0.94,
                            pronunciation_dict=pdict or None,
                        )
                        _atomic_copy(zh_tmp, abs_dst)

                    # Also reuse already-staged file on resume if DB write was interrupted earlier
                    if isinstance(prev_meta, dict):
                        old_p = str(prev_meta.get("path") or "")
                        if old_p.startswith(f"{staging_dir_rel}/") and old_p != rel_staging:
                            old_staging_to_delete.append(old_p)

                    updates[map_key] = {
                        "path": rel_staging,
                        "content_hash": content_hash,
                        "duration_ms": dur_ms,
                        "voice_ids": voices,
                    }
                    generated += 1

        with transaction.atomic():
            locked = ReadingWork.objects.select_for_update().get(id=work.id)
            if not promote_if_published and locked.status == CONTENT_STATUS_PUBLISHED:
                raise LessonPublishedLockedError("Work was published concurrently; refusing to overwrite commentary audio.")
            merged_map = dict(locked.commentary_audio_map_json or {})
            merged_map.update(updates)
            locked.commentary_audio_map_json = merged_map
            locked.save(update_fields=["commentary_audio_map_json", "updated_at"])
            work.commentary_audio_map_json = merged_map

            if old_staging_to_delete:
                def _cleanup_old_commentary(paths=list(old_staging_to_delete)):
                    for old_rel in paths:
                        try:
                            old_abs = resolve_private_path(old_rel)
                            if os.path.isfile(old_abs):
                                os.unlink(old_abs)
                        except (ValueError, OSError):
                            pass

                transaction.on_commit(_cleanup_old_commentary)

        if promote_if_published and work.status == CONTENT_STATUS_PUBLISHED:
            version = getattr(work, "asset_version", "") or uuid.uuid4().hex[:12]
            promote_work_commentary_audio_map(work, version)
            schedule_revalidate([f"moyun:work:{work.channel}:{work.slug}", "moyun:works"])

        return {
            "generated": generated,
            "skipped": skipped,
            "langs": list(valid_langs),
            "chapter_keys": sorted(updates.keys()),
            "durations_ms": {k: v["duration_ms"] for k, v in updates.items()},
        }
    finally:
        if cache.get(lock_key) == lock_token:
            cache.delete(lock_key)


STRATAGEM_SPEED_PRESETS = {
    "normal": {"speed": 1.0, "pause_ms": 450, "stanza_pause_ms": 1150, "mp3_attr": "audio_normal_path", "opus_attr": "audio_normal_opus_path"},
    "slow": {"speed": 0.72, "pause_ms": 750, "stanza_pause_ms": 1500, "mp3_attr": "audio_slow_path", "opus_attr": "audio_slow_opus_path"},
}


def check_libopus_available() -> bool:
    """Return True if system ffmpeg reports libopus encoder support."""
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=10)
        return r.returncode == 0 and ("libopus" in r.stdout)
    except Exception:
        return False


def _line_spoken_text_for_stratagem(line: dict) -> str:
    parts: list[str] = []
    for ch in line.get("chars") or []:
        if not isinstance(ch, dict):
            continue
        glyph = str(ch.get("hans") or "").strip()
        punct = str(ch.get("punct_after") or "").strip()
        parts.append(glyph + punct)
    text = "".join(parts).strip()
    # Collapse duplicate sentence-final punctuation like ？。 or ！。
    text = re.sub(r"([？！])。", r"\1", text)
    return text


def _encode_opus_from_mp3(mp3_path: str, opus_path: str) -> None:
    cmd = [
        "ffmpeg", "-y", "-i", mp3_path,
        "-c:a", "libopus", "-b:a", "32k", "-vbr", "on", "-application", "voip", "-ar", "48000",
        opus_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0 or not os.path.isfile(opus_path):
        raise RuntimeError(f"ffmpeg libopus encoding failed: {(res.stderr or '')[-300:]}")


def generate_stratagem_tts(
    stratagem,
    *,
    voice_id: str = "Chinese (Mandarin)_Gentleman",
    pronunciation_dict: Optional[list[str]] = None,
) -> dict:
    """Standalone dual-speed (.mp3 + .opus) TTS synthesizer merging maxim + commentary lines."""
    from moyun.models import Stratagem

    if not check_libopus_available():
        raise RuntimeError("ffmpeg with libopus encoder is required for stratagem dual-codec TTS.")

    lock_key = f"moyun:tts-lock:stratagem:{stratagem.id}"
    lock_token = uuid.uuid4().hex
    if not cache.add(lock_key, lock_token, timeout=300):
        raise MoyunBusinessException("CONFLICT", "TTS generation already in progress for this stratagem.", status_code=409)

    try:
        maxim_lines = copy.deepcopy(stratagem.maxim_lines_json or [])
        comm_lines = copy.deepcopy(stratagem.commentary_lines_json or [])
        combined: list[tuple[str, int, dict]] = []
        for idx, ln in enumerate(maxim_lines):
            d = dict(ln)
            d["stanza_index"] = 1
            combined.append(("maxim", idx, d))
        for idx, ln in enumerate(comm_lines):
            d = dict(ln)
            d["stanza_index"] = 2
            combined.append(("commentary", idx, d))
        if not combined:
            raise MoyunBusinessException("EMPTY_LINES", "Maxim/commentary lines are required for TTS.", status_code=400)

        pdict = pronunciation_dict if pronunciation_dict is not None else (stratagem.pronunciation_dict_json or None)
        staging_rel_dir = f"admin_staging/stratagems/{stratagem.id}"
        alignment: dict[str, dict] = {}
        new_paths: dict[str, str] = {}

        with tempfile.TemporaryDirectory() as tmpdir:
            for speed_key, preset in STRATAGEM_SPEED_PRESETS.items():
                line_mp3s: list[str] = []
                durs: list[int] = []
                for pos, (_sec, _idx, ln) in enumerate(combined):
                    spoken = _line_spoken_text_for_stratagem(ln)
                    mp3_seg = os.path.join(tmpdir, f"{speed_key}_{pos:02d}.mp3")
                    dur = synthesize_line_mp3(
                        text=spoken,
                        output_path=mp3_seg,
                        voice_id=voice_id,
                        speed=preset["speed"],
                        pronunciation_dict=pdict,
                    )
                    line_mp3s.append(mp3_seg)
                    durs.append(dur)

                gaps = compute_gap_pauses_ms([c[2] for c in combined], preset["pause_ms"], preset["stanza_pause_ms"])
                suffix = uuid.uuid4().hex[:8]
                mp3_tmp = os.path.join(tmpdir, f"audio-{speed_key}-{suffix}.mp3")
                opus_tmp = os.path.join(tmpdir, f"audio-{speed_key}-{suffix}.opus")
                concat_lines_with_pauses(line_mp3s, gaps, mp3_tmp)
                _encode_opus_from_mp3(mp3_tmp, opus_tmp)

                mp3_rel = f"{staging_rel_dir}/audio-{speed_key}-{suffix}.mp3"
                opus_rel = f"{staging_rel_dir}/audio-{speed_key}-{suffix}.opus"
                _atomic_copy(mp3_tmp, resolve_private_path(mp3_rel))
                _atomic_copy(opus_tmp, resolve_private_path(opus_rel))
                new_paths[preset["mp3_attr"]] = mp3_rel
                new_paths[preset["opus_attr"]] = opus_rel

                cursor = 0
                maxim_end_ms = 0
                segments = []
                for pos, (sec, idx, _ln) in enumerate(combined):
                    target = maxim_lines[idx] if sec == "maxim" else comm_lines[idx]
                    end_ms = _assign_line_timing(target, speed_key, cursor, durs[pos])
                    segments.append({"section": sec, "line_index": idx, "start_ms": cursor, "end_ms": end_ms})
                    if sec == "maxim":
                        maxim_end_ms = end_ms
                    cursor = end_ms + (gaps[pos] if pos < len(gaps) else 0)
                alignment[speed_key] = {
                    "duration_ms": _measure_audio_duration_ms(mp3_tmp, fallback_ms=cursor),
                    "maxim_end_ms": maxim_end_ms,
                    "segments": segments,
                }

        with transaction.atomic():
            locked = Stratagem.objects.select_for_update().get(id=stratagem.id)
            locked.maxim_lines_json = maxim_lines
            locked.commentary_lines_json = comm_lines
            locked.audio_alignment_json = alignment
            for attr, val in new_paths.items():
                setattr(locked, attr, val)
            locked.save(update_fields=[
                "maxim_lines_json", "commentary_lines_json", "audio_alignment_json",
                *new_paths.keys(), "updated_at",
            ])
        return {"paths": new_paths, "alignment": alignment}
    finally:
        if cache.get(lock_key) == lock_token:
            cache.delete(lock_key)


def generate_stratagem_vocab_tts(
    stratagem,
    *,
    voice_id: str = DEFAULT_VOCAB_VOICE,
) -> dict:
    """Synthesize deduplicated content-addressed MP3s for title, lexicon terms, and Q1 blind audio."""
    from moyun.models import Stratagem

    terms: list[str] = [stratagem.title_hans]
    for lx in stratagem.classical_lexicon_json or []:
        if isinstance(lx, dict) and str(lx.get("term_hans") or "").strip():
            terms.append(str(lx["term_hans"]).strip())
    for q in stratagem.quiz_json or []:
        if isinstance(q, dict) and q.get("kind") == "audio_mcq" and str(q.get("audio_term") or "").strip():
            terms.append(str(q["audio_term"]).strip())

    pdict = stratagem.pronunciation_dict_json or None
    vocab_map = dict(stratagem.vocab_audio_map_json or {})
    generated = 0
    skipped = 0
    with tempfile.TemporaryDirectory() as tmpdir:
        for raw in dict.fromkeys(terms):
            norm = normalize_vocab_term(raw)
            if not norm:
                continue
            override = _term_override_rhs(norm, pdict)
            h12 = vocab_term_hash(norm, override, voice_id)
            existing = vocab_map.get(raw)
            if isinstance(existing, dict) and existing.get("hash12") == h12 and _resolve_vocab_or_coach_file(existing.get("path", "")):
                skipped += 1
                continue
            rel = f"admin_staging/stratagems_vocab/{h12}.mp3"
            abs_dst = resolve_private_path(rel)
            if not os.path.isfile(abs_dst):
                tmp_mp3 = os.path.join(tmpdir, f"{h12}.mp3")
                dur_ms = synthesize_line_mp3(
                    text=raw,
                    output_path=tmp_mp3,
                    voice_id=voice_id,
                    speed=0.95,
                    pronunciation_dict=pdict,
                )
                _atomic_copy(tmp_mp3, abs_dst)
            else:
                dur_ms = _measure_audio_duration_ms(abs_dst, 0)
            vocab_map[raw] = {"hash12": h12, "path": rel, "duration_ms": dur_ms}
            generated += 1

    with transaction.atomic():
        locked = Stratagem.objects.select_for_update().get(id=stratagem.id)
        locked.vocab_audio_map_json = vocab_map
        locked.save(update_fields=["vocab_audio_map_json", "updated_at"])
    return {"generated": generated, "skipped": skipped, "count": len(vocab_map)}


STRATAGEM_COMMENTARY_CHAPTER_KEYS = ("origin", "text", "practice")


def generate_stratagem_commentary_tts(
    stratagem,
    *,
    langs: tuple[str, ...] = ("en", "zh"),
    chapter_keys: Optional[list[str]] = None,
    force: bool = False,
    pause_ms: int = 220,
    pronunciation_dict: Optional[list[str]] = None,
    promote_if_published: bool = False,
) -> dict:
    """Synthesize bilingual 3-chapter audio commentary for a Thirty-Six Stratagems entry.

    - EN track splices English_Graceful_Lady (0.96) + Chinese (Mandarin)_News_Anchor (0.92) via ffmpeg.
    - ZH track uses Chinese (Mandarin)_News_Anchor (0.94) directly with pronunciation_dict.
    """
    if not (getattr(settings, "MINIMAX_API_KEY", "") or "").strip():
        raise RuntimeError("MINIMAX_API_KEY is not configured in backend settings.")

    from moyun.models import Stratagem
    from moyun.services.revalidate import schedule_revalidate
    from moyun.services.storage import promote_stratagem_commentary_audio_map

    valid_langs = tuple(lg for lg in langs if lg in ("en", "zh"))
    if not valid_langs:
        raise ValueError("langs must include 'en' and/or 'zh'.")

    lock_key = f"moyun:stratagem-commentary-tts-lock:{stratagem.id}"
    lock_token = uuid.uuid4().hex
    if not cache.add(lock_key, lock_token, timeout=300):
        raise TtsLockConflictError("Another commentary TTS job is already running for this stratagem.")

    pdict = pronunciation_dict if pronunciation_dict is not None else (stratagem.pronunciation_dict_json or [])
    scripts = stratagem.commentary_scripts_json or []
    allowed_chapters = set(chapter_keys) if chapter_keys else set(STRATAGEM_COMMENTARY_CHAPTER_KEYS)
    staging_dir_rel = f"admin_staging/stratagems/{stratagem.id}"

    try:
        existing_map = dict(stratagem.commentary_audio_map_json or {})
        updates: dict[str, dict] = {}
        old_staging_to_delete: list[str] = []
        generated = 0
        skipped = 0

        with tempfile.TemporaryDirectory(prefix="moyun_strat_commentary_") as tmpdir:
            for entry in scripts:
                if not isinstance(entry, dict):
                    continue
                ch_key = str(entry.get("chapter_key") or "").strip()
                if ch_key not in STRATAGEM_COMMENTARY_CHAPTER_KEYS or ch_key not in allowed_chapters:
                    continue

                for lang in valid_langs:
                    map_key = f"{ch_key}:{lang}"
                    if lang == "en":
                        segs = entry.get("segments_en") or []
                        if not isinstance(segs, list) or not segs:
                            raise ValueError(f"Stratagem commentary chapter '{ch_key}' missing segments_en.")
                        voices = [COACH_VOICE_EN, COACH_VOICE_ZH]
                        content_hash = _coach_content_hash(
                            ch_key,
                            "en",
                            json.dumps(segs, ensure_ascii=False, sort_keys=True),
                            voices,
                            pronunciation_dict=pdict,
                            pause_ms=pause_ms,
                        )
                    else:
                        zh_text = str(entry.get("script_zh") or "").strip()
                        if not zh_text:
                            raise ValueError(f"Stratagem commentary chapter '{ch_key}' missing script_zh.")
                        voices = [COACH_VOICE_ZH]
                        content_hash = _coach_content_hash(
                            ch_key, "zh", zh_text, voices, pronunciation_dict=pdict, pause_ms=pause_ms
                        )

                    rel_staging = f"{staging_dir_rel}/commentary-{ch_key}-{lang}-{content_hash}.mp3"
                    prev_meta = existing_map.get(map_key)
                    if (
                        not force
                        and isinstance(prev_meta, dict)
                        and prev_meta.get("content_hash") == content_hash
                        and _resolve_vocab_or_coach_file(str(prev_meta.get("path") or ""))
                    ):
                        skipped += 1
                        continue

                    abs_dst = resolve_private_path(rel_staging)
                    os.makedirs(os.path.dirname(abs_dst), exist_ok=True)

                    if lang == "en":
                        seg_mp3s: list[str] = []
                        for sidx, seg in enumerate(entry["segments_en"]):
                            if sidx > 0:
                                time.sleep(0.25)
                            if not isinstance(seg, dict):
                                raise ValueError(f"Stratagem commentary chapter '{ch_key}' segment {sidx} must be an object.")
                            seg_lang = seg.get("lang")
                            if seg_lang not in ("en", "zh"):
                                raise ValueError(
                                    f"Stratagem commentary chapter '{ch_key}' segment {sidx} has invalid lang '{seg_lang}'."
                                )
                            seg_text = str(seg.get("text") or "").strip()
                            if not seg_text:
                                continue
                            if seg_lang == "zh":
                                seg_voice = COACH_VOICE_ZH
                                seg_speed = 0.92
                                seg_pdict = pdict or None
                            else:
                                if _CJK_RE.search(seg_text):
                                    raise ValueError(
                                        f"Stratagem commentary chapter '{ch_key}' English segment {sidx} must not contain CJK characters."
                                    )
                                seg_voice = COACH_VOICE_EN
                                seg_speed = 0.96
                                seg_pdict = None
                            seg_file = os.path.join(tmpdir, f"{ch_key}_en_{sidx}.mp3")
                            synthesize_line_mp3(
                                text=seg_text,
                                output_path=seg_file,
                                voice_id=seg_voice,
                                speed=seg_speed,
                                pronunciation_dict=seg_pdict,
                            )
                            seg_mp3s.append(seg_file)
                        if not seg_mp3s:
                            raise ValueError(f"Stratagem commentary chapter '{ch_key}' has empty segments_en text.")
                        merged_tmp = os.path.join(tmpdir, f"{ch_key}_en_merged.mp3")
                        concat_lines_with_pauses(seg_mp3s, pause_ms, merged_tmp)
                        _atomic_copy(merged_tmp, abs_dst)
                        dur_ms = _measure_audio_duration_ms(abs_dst, fallback_ms=0)
                    else:
                        if generated > 0:
                            time.sleep(0.25)
                        zh_tmp = os.path.join(tmpdir, f"{ch_key}_zh.mp3")
                        dur_ms = synthesize_line_mp3(
                            text=entry["script_zh"].strip(),
                            output_path=zh_tmp,
                            voice_id=COACH_VOICE_ZH,
                            speed=0.94,
                            pronunciation_dict=pdict or None,
                        )
                        _atomic_copy(zh_tmp, abs_dst)

                    # Also reuse already-staged file on resume if DB write was interrupted earlier
                    if isinstance(prev_meta, dict):
                        old_p = str(prev_meta.get("path") or "")
                        if old_p.startswith(f"{staging_dir_rel}/") and old_p != rel_staging:
                            old_staging_to_delete.append(old_p)

                    updates[map_key] = {
                        "path": rel_staging,
                        "content_hash": content_hash,
                        "duration_ms": dur_ms,
                        "voice_ids": voices,
                    }
                    generated += 1
                    # Persist incrementally so quota/network interruptions never lose already-synthesized MP3s
                    with transaction.atomic():
                        locked = Stratagem.objects.select_for_update().get(id=stratagem.id)
                        merged_map = dict(locked.commentary_audio_map_json or {})
                        merged_map[map_key] = updates[map_key]
                        locked.commentary_audio_map_json = merged_map
                        locked.save(update_fields=["commentary_audio_map_json", "updated_at"])
                        stratagem.commentary_audio_map_json = merged_map

        with transaction.atomic():
            locked = Stratagem.objects.select_for_update().get(id=stratagem.id)
            merged_map = dict(locked.commentary_audio_map_json or {})
            merged_map.update(updates)
            locked.commentary_audio_map_json = merged_map
            locked.save(update_fields=["commentary_audio_map_json", "updated_at"])
            stratagem.commentary_audio_map_json = merged_map

            if old_staging_to_delete:
                def _cleanup_old_strat_commentary(paths=list(old_staging_to_delete)):
                    for old_rel in paths:
                        try:
                            old_abs = resolve_private_path(old_rel)
                            if os.path.isfile(old_abs):
                                os.unlink(old_abs)
                        except (ValueError, OSError):
                            pass

                transaction.on_commit(_cleanup_old_strat_commentary)

        if promote_if_published and stratagem.status == CONTENT_STATUS_PUBLISHED:
            version = getattr(stratagem, "asset_version", "") or uuid.uuid4().hex[:12]
            if not getattr(stratagem, "asset_version", ""):
                stratagem.asset_version = version
                stratagem.save(update_fields=["asset_version", "updated_at"])
            promote_stratagem_commentary_audio_map(stratagem, version)
            schedule_revalidate([f"moyun:stratagem:{stratagem.slug}", "moyun:stratagems"])

        return {
            "generated": generated,
            "skipped": skipped,
            "langs": list(valid_langs),
            "chapter_keys": sorted(updates.keys()),
            "durations_ms": {k: v["duration_ms"] for k, v in updates.items()},
        }
    finally:
        if cache.get(lock_key) == lock_token:
            cache.delete(lock_key)
