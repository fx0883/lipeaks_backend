"""Nine-point publish validator and zero-eval deterministic game solvability verifier
for MOYUN Thirty-Six Stratagems (PRD v2.1 §6.5.3).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from django.conf import settings
from moyun.constants import (
    PDF_VARIANTS,
    RESERVED_STRATAGEM_SLUGS,
    STRATAGEM_ALLOWED_BADGES,
    STRATAGEM_GAME_ENGINE_IDS,
    STRATAGEM_VARIANT_TO_STD_HANT,
)
from moyun.services.storage import resolve_private_path, resolve_public_path, verify_pdf_magic

_INLINE_PUNCT_RE = re.compile(r"[，。！？；：、,.!?;:\"'“”‘’（）()《》〈〉—…·]")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MINIMAX_DICT_RE = re.compile(r"^[^/]+/.*\([a-z]+[1-5]\).*$")

# High-risk polyphonic phrases (PRD §4.2.2 / §4.2.3) requiring explicit tone override
_HIGH_RISK_POLYPHONES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("调虎离山", re.compile(r"调虎离山|調虎離山")),
    ("笑里藏刀", re.compile(r"笑里藏刀|笑裡藏刀|笑裏藏刀")),
    ("空城计", re.compile(r"空城计|空城計")),
    ("反间计", re.compile(r"反间计|反間計")),
    ("数中有术", re.compile(r"数中有术|數中有術")),
    ("以杀其势", re.compile(r"以杀其势|以殺其勢")),
    ("云雷屯", re.compile(r"云雷屯|雲雷屯")),
    ("假痴不癫", re.compile(r"假痴不癫|假癡不癲")),
    ("欲擒故纵", re.compile(r"欲擒故纵|欲擒故縱|欲擒姑縱")),
    ("借刀杀人", re.compile(r"借刀杀人|借刀殺人")),
    ("混水摸鱼", re.compile(r"混水摸鱼|混水摸魚|渾水摸魚")),
    ("上屋抽梯", re.compile(r"上屋抽梯")),
    ("间者", re.compile(r"間者|间者")),
    ("间以待行", re.compile(r"間以待行|间以待行")),
)


def _check_timing_monotonic(lines: list[dict], speed: str) -> str | None:
    prev_end = -1
    for i, ln in enumerate(lines):
        if not isinstance(ln, dict):
            return f"Line {i} is not an object."
        t = (ln.get("timing") or {}).get(speed)
        if not isinstance(t, dict):
            return f"Line {i} missing timing.{speed}."
        s, e = t.get("start_ms"), t.get("end_ms")
        if not (isinstance(s, (int, float)) and isinstance(e, (int, float)) and e >= s and s >= prev_end):
            return f"Line {i} non-monotonic timing.{speed}: {s}..{e} (prev_end={prev_end})."
        prev_end = e
        c_prev = s
        for j, ch in enumerate(ln.get("chars") or []):
            ct = (ch.get("timing") or {}).get(speed)
            if ct is None:
                continue
            cs, ce = ct.get("start_ms"), ct.get("end_ms")
            if not (isinstance(cs, (int, float)) and isinstance(ce, (int, float)) and ce >= cs and cs >= c_prev):
                return f"Line {i} char {j} non-monotonic timing.{speed}: {cs}..{ce}."
            c_prev = ce
    return None


def _validate_lines(lines: Any, label: str) -> list[str]:
    errs: list[str] = []
    if not isinstance(lines, list) or not lines:
        return [f"{label} must be a non-empty list."]
    for li, ln in enumerate(lines):
        if not isinstance(ln, dict):
            errs.append(f"{label}[{li}] must be an object.")
            continue
        chars = ln.get("chars")
        if not isinstance(chars, list) or not chars:
            errs.append(f"{label}[{li}].chars must be a non-empty list.")
            continue
        for ci, ch in enumerate(chars):
            if not isinstance(ch, dict):
                errs.append(f"{label}[{li}].chars[{ci}] must be an object.")
                continue
            for fk in ("hans", "hant", "pinyin", "zhuyin"):
                val = str(ch.get(fk) or "").strip()
                if not val:
                    errs.append(f"{label}[{li}].chars[{ci}].{fk} is required.")
            for fk in ("hans", "hant"):
                val = str(ch.get(fk) or "")
                if _INLINE_PUNCT_RE.search(val):
                    errs.append(f"{label}[{li}].chars[{ci}].{fk} contains inline punctuation; use punct_after.")
            badge = ch.get("badge")
            if badge:
                if badge not in STRATAGEM_ALLOWED_BADGES:
                    errs.append(f"{label}[{li}].chars[{ci}].badge '{badge}' not in {sorted(STRATAGEM_ALLOWED_BADGES)}.")
                if not str(ch.get("badge_note_en") or "").strip():
                    errs.append(f"{label}[{li}].chars[{ci}].badge_note_en is required when badge is set.")
    return errs


def _check_seals_declarative(seals: Any, scoring_mode: str) -> list[str]:
    errs: list[str] = []
    if not isinstance(seals, dict):
        return ["mastery_seals must be an object."]
    if seals.get("scoring_mode") != scoring_mode:
        errs.append(f"mastery_seals.scoring_mode must be '{scoring_mode}'.")
    tiers = seals.get("tiers")
    if not isinstance(tiers, list) or len(tiers) < 3:
        return ["mastery_seals.tiers must define 1, 2, and 3 seal criteria."]
    seen = {t.get("seals") for t in tiers if isinstance(t, dict)}
    if seen != {1, 2, 3}:
        errs.append("mastery_seals.tiers must cover exact seal counts {1, 2, 3}.")
    # Reject any code-like strings / eval attempts
    for key, val in seals.items():
        if isinstance(val, str) and any(tok in val for tok in ("eval(", "=>", "function(", "__import__")):
            errs.append(f"mastery_seals.{key} contains forbidden expression syntax.")
    return errs


def _simulate_camouflage_route(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    actions = {a["id"]: a for a in cfg.get("actions", []) if isinstance(a, dict) and "id" in a}
    for step in steps:
        aid = step if isinstance(step, str) else step.get("action")
        if aid not in actions:
            return "ILLEGAL", 0, None
        act = actions[aid]
        pre = act.get("precondition") or {}
        if "flagship_masked" in pre and state.get("flagship_masked") != pre["flagship_masked"]:
            return "ILLEGAL", 0, None
        res_rule = act.get("resolution_rule") or {}
        if "always_anti_pattern" in res_rule:
            return "FAIL_ANTI_PATTERN", 0, res_rule["always_anti_pattern"]
        eff = act.get("effects") or {}
        if "vigilance_delta" in eff:
            lo, hi = eff.get("vigilance_clamp", [0, 100])
            state["vigilance"] = max(lo, min(hi, state["vigilance"] + eff["vigilance_delta"]))
        if "routine_streak_delta" in eff:
            state["routine_streak"] = state.get("routine_streak", 0) + eff["routine_streak_delta"]
        if "set_flagship_masked" in eff:
            state["flagship_masked"] = bool(eff["set_flagship_masked"])
        state["moves_used"] = state.get("moves_used", 0) + eff.get("advance_moves", 0)
        if "win_conditions" in res_rule:
            wc = res_rule["win_conditions"]
            ok_mask = (not wc.get("flagship_masked")) or bool(state.get("flagship_masked"))
            ok_vig = state.get("vigilance", 999) <= wc.get("max_vigilance", 100)
            if ok_mask and ok_vig:
                state["status"] = "WIN"
                break
            delta = res_rule.get("else_telemetry_delta") or {}
            telemetry["peak_alert_events"] = telemetry.get("peak_alert_events", 0) + delta.get("peak_alert_events", 0)
            return "FAIL_ANTI_PATTERN", 0, res_rule.get("else_anti_pattern")
    if state.get("status") != "WIN":
        return "INCOMPLETE", 0, None
    seals = _eval_moves_seals(cfg["mastery_seals"], state["moves_used"], telemetry)
    return "WIN", seals, None


def _eval_moves_seals(ms: dict, moves: int, telemetry: dict) -> int:
    best = 1
    for tier in sorted(ms.get("tiers", []), key=lambda t: t.get("seals", 0)):
        if moves > tier.get("max_moves", 10**9):
            continue
        if "max_peak_alert_events" in tier and telemetry.get("peak_alert_events", 0) > tier["max_peak_alert_events"]:
            continue
        if "max_undos_used" in tier and telemetry.get("undos_used", 0) > tier["max_undos_used"]:
            continue
        best = max(best, int(tier["seals"]))
    return best


def _eval_credibility_seals(ms: dict, credibility: int, telemetry: dict) -> int:
    best = 1
    for tier in sorted(ms.get("tiers", []), key=lambda t: t.get("seals", 0)):
        if credibility < tier.get("min_credibility", 0):
            continue
        if "max_undos_used" in tier and telemetry.get("undos_used", 0) > tier["max_undos_used"]:
            continue
        best = max(best, int(tier["seals"]))
    return best


def _eval_budget_seals(ms: dict, used: int, telemetry: dict) -> int:
    best = 1
    for tier in sorted(ms.get("tiers", []), key=lambda t: t.get("seals", 0)):
        if used > tier.get("max_budget_used", 10**9):
            continue
        if "max_wasted_actions" in tier and telemetry.get("wasted_actions", 0) > tier["max_wasted_actions"]:
            continue
        best = max(best, int(tier["seals"]))
    return best


def _simulate_clue_deduction(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    rounds = {r["round"]: r for r in cfg.get("rounds", [])}
    decision = cfg.get("final_decision") or {}
    for step in steps:
        if not isinstance(step, dict):
            return "ILLEGAL", 0, None
        if "decision" in step:
            opt_map = {o["id"]: o for o in decision.get("options", [])}
            opt = opt_map.get(step["decision"])
            if not opt:
                return "ILLEGAL", 0, None
            if opt.get("is_correct"):
                state["status"] = "WIN"
                break
            return "FAIL_ANTI_PATTERN", 0, opt.get("anti_pattern_id")
        rnum = step.get("round", state.get("round", 1))
        r = rounds.get(rnum)
        pair = step.get("pair")
        if not r or not isinstance(pair, list) or len(pair) != 2:
            return "ILLEGAL", 0, None
        s_id, l_id = pair[0], pair[1]
        if [s_id, l_id] == r.get("contradiction_pair"):
            state["blades_exposed"] = state.get("blades_exposed", 0) + 1
            state["round"] = rnum + 1
        elif [s_id, l_id] == r.get("courtesy_pair"):
            state["credibility"] = max(0, state.get("credibility", 0) - 1)
            return "FAIL_ANTI_PATTERN", 0, r.get("false_alarm_anti_pattern")
        else:
            return "FAIL_ANTI_PATTERN", 0, r.get("unrelated_pair_anti_pattern")
    if state.get("status") != "WIN":
        return "INCOMPLETE", 0, None
    return "WIN", _eval_credibility_seals(cfg["mastery_seals"], state["credibility"], telemetry), None


def _simulate_node_attraction(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    target_pos = list(state.get("target_pos", [2, 0]))
    lures = set()
    trap_actions = cfg.get("trap_actions") or {}
    for step in steps:
        if not isinstance(step, dict):
            return "ILLEGAL", 0, None
        atype = step.get("action")
        if atype in trap_actions:
            return "FAIL_ANTI_PATTERN", 0, trap_actions[atype]
        state["moves_used"] = state.get("moves_used", 0) + 1
        if atype == "place_bait":
            pos = tuple(step["pos"])
            lures.add(pos)
            # Deterministic pull: move target 1 step toward nearest bait if within lure_range
            lr = cfg.get("lure_range", 3)
            dist = abs(target_pos[0] - pos[0]) + abs(target_pos[1] - pos[1])
            if 0 < dist <= lr:
                if target_pos[0] != pos[0]:
                    target_pos[0] += 1 if pos[0] > target_pos[0] else -1
                elif target_pos[1] != pos[1]:
                    target_pos[1] += 1 if pos[1] > target_pos[1] else -1
        elif atype == "surround":
            win_rows = cfg.get("win_zone_rows") or []
            if target_pos[0] in win_rows or [target_pos[0], target_pos[1]] in cfg.get("win_cells", []):
                state["status"] = "WIN"
                break
            return "FAIL_ANTI_PATTERN", 0, cfg.get("direct_attack_anti_pattern", "premature_assault")
        else:
            return "ILLEGAL", 0, None
    if state.get("status") != "WIN":
        return "INCOMPLETE", 0, None
    return "WIN", _eval_moves_seals(cfg["mastery_seals"], state["moves_used"], telemetry), None


def _simulate_causal_graph_cut(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    sources = set(cfg.get("source_nodes") or [])
    cut_nodes: set[str] = set()
    budget_used = 0
    decoy_nodes = set(cfg.get("decoy_nodes") or [])
    mode = cfg.get("mode", "cut_source")
    for step in steps:
        if not isinstance(step, dict):
            return "ILLEGAL", 0, None
        node = step.get("node")
        cost = int(step.get("cost", 1))
        budget_used += cost
        if node in decoy_nodes:
            telemetry["wasted_actions"] = telemetry.get("wasted_actions", 0) + 1
            return "FAIL_ANTI_PATTERN", 0, cfg.get("decoy_anti_pattern", "treat_symptom")
        if mode == "cut_source":
            if node not in sources:
                return "ILLEGAL", 0, None
            cut_nodes.add(node)
            if sources.issubset(cut_nodes):
                state["status"] = "WIN"
                break
        else:
            order = cfg.get("chain_order") or []
            if node not in order:
                return "ILLEGAL", 0, None
            if len(cut_nodes) == order.index(node):
                cut_nodes.add(node)
                if len(cut_nodes) == len(order):
                    state["status"] = "WIN"
                    break
            else:
                return "FAIL_ANTI_PATTERN", 0, cfg.get("out_of_order_anti_pattern", "broken_chain")
    if state.get("status") != "WIN":
        return "INCOMPLETE", 0, None
    return "WIN", _eval_budget_seals(cfg["mastery_seals"], budget_used, telemetry), None


def _simulate_influence_reversal(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    owned = set(state.get("owned_seats") or [])
    overreach = int(state.get("overreach", 0))
    goal_seat = cfg.get("goal_seat")
    seats = {s["id"]: s for s in cfg.get("seats", [])}
    for step in steps:
        if not isinstance(step, dict):
            return "ILLEGAL", 0, None
        sid = step.get("seat")
        seat = seats.get(sid)
        if not seat:
            return "ILLEGAL", 0, None
        reqs = set(seat.get("requires") or [])
        state["moves_used"] = state.get("moves_used", 0) + 1
        if not reqs.issubset(owned):
            overreach += int(seat.get("premature_overreach", 60))
            if overreach >= int(cfg.get("max_overreach", 100)):
                return "FAIL_ANTI_PATTERN", 0, cfg.get("overreach_anti_pattern", "premature_takeover")
            continue
        overreach += int(seat.get("overreach_delta", 10))
        if overreach >= int(cfg.get("max_overreach", 100)):
            return "FAIL_ANTI_PATTERN", 0, cfg.get("overreach_anti_pattern", "premature_takeover")
        owned.add(sid)
        if sid == goal_seat:
            state["status"] = "WIN"
            break
    if state.get("status") != "WIN":
        return "INCOMPLETE", 0, None
    return "WIN", _eval_moves_seals(cfg["mastery_seals"], state["moves_used"], telemetry), None


def _simulate_psych_bluff_meter(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    doubt = int(state.get("doubt", 0))
    boldness = int(state.get("boldness", 0))
    signals = {s["id"]: s for s in cfg.get("signals", [])}
    band = cfg.get("target_band") or {}
    for step in steps:
        sig_id = step if isinstance(step, str) else step.get("signal")
        sig = signals.get(sig_id)
        if not sig:
            return "ILLEGAL", 0, None
        state["moves_used"] = state.get("moves_used", 0) + 1
        if sig.get("anti_pattern_id"):
            return "FAIL_ANTI_PATTERN", 0, sig["anti_pattern_id"]
        doubt = max(0, min(100, doubt + int(sig.get("doubt_delta", 0))))
        boldness = max(0, min(100, boldness + int(sig.get("boldness_delta", 0))))
    in_doubt = band.get("doubt_min", 0) <= doubt <= band.get("doubt_max", 100)
    in_bold = band.get("boldness_min", 0) <= boldness <= band.get("boldness_max", 100)
    if in_doubt and in_bold:
        return "WIN", _eval_moves_seals(cfg["mastery_seals"], state["moves_used"], telemetry), None
    return "FAIL_ANTI_PATTERN", 0, cfg.get("miss_band_anti_pattern", "signal_mismatch")


def _simulate_timing_window_flow(cfg: dict, steps: list[Any]) -> tuple[str, int, str | None]:
    state = dict(cfg["initial_board_state"])
    telemetry = dict(cfg["session_telemetry_init"])
    beats = cfg.get("beats") or []
    max_beats = len(beats) or int(cfg.get("max_beats", 6))
    optimal_beats = list(cfg.get("optimal_beats") or [])
    actions = {a["id"]: a for a in cfg.get("actions", []) if isinstance(a, dict) and "id" in a}
    for step in steps:
        beat = int(state.get("beat", 0)) + 1
        state["beat"] = beat
        state["moves_used"] = int(state.get("moves_used", 0)) + 1
        aid = step if isinstance(step, str) else step.get("action")
        if actions:
            if aid not in actions:
                return "ILLEGAL", 0, None
            act = actions[aid]
            role = str(act.get("role", "wait"))
            if role == "trap" or act.get("anti_pattern_id"):
                return "FAIL_ANTI_PATTERN", 0, act.get("anti_pattern_id") or cfg.get("bad_timing_anti_pattern", "mistimed_action")
        else:
            role = "act" if aid == "strike" else "wait"
        if role == "act":
            if beat in optimal_beats:
                return "WIN", _eval_moves_seals(cfg["mastery_seals"], state["moves_used"], telemetry), None
            if optimal_beats and beat < min(optimal_beats):
                return "FAIL_ANTI_PATTERN", 0, cfg.get("early_anti_pattern") or cfg.get("bad_timing_anti_pattern", "premature_action")
            return "FAIL_ANTI_PATTERN", 0, cfg.get("late_anti_pattern") or cfg.get("bad_timing_anti_pattern", "missed_window")
        if role == "wait" and beat >= max_beats:
            return "FAIL_ANTI_PATTERN", 0, cfg.get("late_anti_pattern") or cfg.get("bad_timing_anti_pattern", "missed_window")
    return "INCOMPLETE", 0, None


_ENGINE_SIMULATORS = {
    "CAMOUFLAGE_ROUTE": (_simulate_camouflage_route, "moves"),
    "CLUE_DEDUCTION": (_simulate_clue_deduction, "credibility"),
    "NODE_ATTRACTION": (_simulate_node_attraction, "moves"),
    "CAUSAL_GRAPH_CUT": (_simulate_causal_graph_cut, "budget"),
    "INFLUENCE_REVERSAL": (_simulate_influence_reversal, "moves"),
    "PSYCH_BLUFF_METER": (_simulate_psych_bluff_meter, "moves"),
    "TIMING_WINDOW_FLOW": (_simulate_timing_window_flow, "moves"),
}


def verify_game_config_solvable(engine_id: str, cfg: Any) -> list[str]:
    if engine_id not in STRATAGEM_GAME_ENGINE_IDS:
        return [f"Unknown game_engine_id '{engine_id}'."]
    if not isinstance(cfg, dict):
        return ["game_config_json must be an object."]
    errs: list[str] = []
    for req_key in ("initial_board_state", "session_telemetry_init", "mastery_seals", "validation"):
        if req_key not in cfg:
            errs.append(f"game_config_json missing required key '{req_key}'.")
    if errs:
        return errs

    sim, expected_mode = _ENGINE_SIMULATORS[engine_id]
    errs.extend(_check_seals_declarative(cfg["mastery_seals"], expected_mode))
    validation = cfg.get("validation") or {}
    ref_sol = validation.get("reference_solution")
    if not isinstance(ref_sol, list) or not ref_sol:
        errs.append("validation.reference_solution must be a non-empty list.")
    else:
        outcome, seals, ap = sim(cfg, ref_sol)
        if outcome != "WIN" or seals != 3:
            errs.append(
                f"validation.reference_solution must deterministically WIN with 3 seals "
                f"(got outcome={outcome}, seals={seals}, anti_pattern={ap})."
            )

    anti_patterns = {a["id"] for a in cfg.get("anti_patterns", []) if isinstance(a, dict) and a.get("id")}
    probes = validation.get("anti_pattern_probes") or []
    probed: set[str] = set()
    for pr in probes:
        if not isinstance(pr, dict):
            continue
        ap_id = pr.get("anti_pattern_id")
        steps = pr.get("steps") or []
        outcome, _seals, got_ap = sim(cfg, steps)
        if outcome != "FAIL_ANTI_PATTERN" or got_ap != ap_id:
            errs.append(
                f"anti_pattern_probe '{ap_id}' did not trigger expected anti-pattern "
                f"(got outcome={outcome}, anti_pattern={got_ap})."
            )
        else:
            probed.add(ap_id)
    missing_probes = anti_patterns - probed
    if missing_probes:
        errs.append(f"validation.anti_pattern_probes missing coverage for: {sorted(missing_probes)}.")
    return errs


def _resolve_hanzi_writer_dir() -> Path | None:
    cand = getattr(settings, "MOYUN_HANZI_WRITER_DIR", None)
    if cand:
        p = Path(cand)
        if p.is_dir():
            return p
    sibling = Path(settings.BASE_DIR).parent / "lipeaks_moyun" / "public" / "data" / "hanzi-writer"
    return sibling if sibling.is_dir() else None


def validate_stratagem_for_publish(stratagem, *, require_media_files: bool = True) -> list[str]:
    errors: list[str] = []

    # 1. Number, set, title & slug integrity
    if not (1 <= stratagem.set_index <= 6):
        errors.append("Rule 1: set_index must be in 1..6.")
    if not (1 <= stratagem.stratagem_number <= 36):
        errors.append("Rule 1: stratagem_number must be in 1..36.")
    elif (stratagem.stratagem_number - 1) // 6 + 1 != stratagem.set_index:
        errors.append("Rule 1: (stratagem_number - 1) // 6 + 1 must equal set_index.")
    for fk in ("title_hans", "title_hant", "title_pinyin", "title_zhuyin", "literal_en", "idiomatic_en"):
        if not str(getattr(stratagem, fk, "") or "").strip():
            errors.append(f"Rule 1: {fk} is required.")
    if stratagem.slug in RESERVED_STRATAGEM_SLUGS:
        errors.append(f"Rule 1: slug '{stratagem.slug}' is reserved.")

    # 2. Maxim & Commentary char annotations
    errors.extend(f"Rule 2: {e}" for e in _validate_lines(stratagem.maxim_lines_json, "maxim_lines_json"))
    errors.extend(f"Rule 2: {e}" for e in _validate_lines(stratagem.commentary_lines_json, "commentary_lines_json"))

    # 3. 1941 Ruiqinlou folio provenance
    pages = stratagem.nlc_1941_pages_json
    if not isinstance(pages, list) or not pages:
        errors.append("Rule 3: nlc_1941_pages_json must be non-empty.")
    else:
        for i, pg in enumerate(pages):
            if not isinstance(pg, dict):
                errors.append(f"Rule 3: nlc_1941_pages_json[{i}] must be an object.")
                continue
            pn = pg.get("page_num")
            if not (isinstance(pn, int) and 1 <= pn <= 38):
                errors.append(f"Rule 3: page_num must be 1..38 (got {pn!r}).")
            if not str(pg.get("folio_label") or "").strip():
                errors.append(f"Rule 3: nlc_1941_pages_json[{i}].folio_label is required.")
            wp = str(pg.get("webp_path") or "")
            if not wp.startswith("/images/stratagems/nlc1941/") or "://" in wp:
                errors.append(f"Rule 3: nlc_1941_pages_json[{i}].webp_path must be local /images/stratagems/nlc1941/ path.")
            if not _SHA256_RE.match(str(pg.get("sha256") or "")):
                errors.append(f"Rule 3: nlc_1941_pages_json[{i}].sha256 must be 64-char lowercase hex.")
    if not str(stratagem.source_edition or "").strip():
        errors.append("Rule 3: source_edition is required.")

    # 4. Cultural reframing & counterplay
    ref = stratagem.reframing_json if isinstance(stratagem.reframing_json, dict) else {}
    box_en = str(ref.get("cultural_reframing_box_en") or "").strip()
    if len(box_en) < 60:
        errors.append("Rule 4: reframing_json.cultural_reframing_box_en must be >= 60 chars.")
    scenarios = ref.get("modern_scenarios")
    if not isinstance(scenarios, list) or len(scenarios) < 2:
        errors.append("Rule 4: reframing_json.modern_scenarios must contain >= 2 items.")
    cp = stratagem.counterplay_json if isinstance(stratagem.counterplay_json, dict) else {}
    if not (isinstance(cp.get("red_flags_en"), list) and len(cp["red_flags_en"]) >= 1):
        errors.append("Rule 4: counterplay_json.red_flags_en must contain >= 1 item.")
    if not (isinstance(cp.get("defensive_steps_en"), list) and len(cp["defensive_steps_en"]) >= 1):
        errors.append("Rule 4: counterplay_json.defensive_steps_en must contain >= 1 item.")

    # 5. Historical cases & optional I Ching hexagram
    cases = stratagem.historical_cases_json
    if not isinstance(cases, list) or not cases:
        errors.append("Rule 5: historical_cases_json must contain >= 1 case.")
    else:
        for i, c in enumerate(cases):
            for fk in ("title_zh", "title_en", "source_book", "narrative_en"):
                if not isinstance(c, dict) or not str(c.get(fk) or "").strip():
                    errors.append(f"Rule 5: historical_cases_json[{i}].{fk} is required.")
    iching = stratagem.iching_hexagram_json
    if iching is not None and iching != {}:
        if not isinstance(iching, dict):
            errors.append("Rule 5: iching_hexagram_json must be null or an object.")
        else:
            hn = iching.get("hexagram_number")
            if not (isinstance(hn, int) and 1 <= hn <= 64):
                errors.append("Rule 5: iching_hexagram_json.hexagram_number must be 1..64.")
            if not str(iching.get("name_hans") or "").strip() or not str(iching.get("name_en") or "").strip():
                errors.append("Rule 5: iching_hexagram_json requires name_hans and name_en.")

    # 6. Writing chars & two-tier hanzi-writer existence
    wc = stratagem.writing_chars_json
    if not isinstance(wc, list) or not (5 <= len(wc) <= 6):
        errors.append("Rule 6: writing_chars_json must contain 5..6 core characters.")
    else:
        hw_dir = _resolve_hanzi_writer_dir()
        for i, item in enumerate(wc):
            if not isinstance(item, dict):
                errors.append(f"Rule 6: writing_chars_json[{i}] must be an object.")
                continue
            hans = str(item.get("hans") or "").strip()
            hant = str(item.get("hant") or "").strip()
            if not hans or not hant:
                errors.append(f"Rule 6: writing_chars_json[{i}] requires hans and hant.")
                continue
            if hw_dir is not None:
                std_hant = STRATAGEM_VARIANT_TO_STD_HANT.get(hant, hant)
                fallback = str(item.get("stroke_fallback_char") or "").strip()
                candidates = [c for c in (hans, hant, std_hant, fallback) if c]
                if not any((hw_dir / f"{c}.json").is_file() for c in candidates):
                    errors.append(f"Rule 6: no hanzi-writer JSON found for '{hans}'/'{hant}'.")

    # 7. Quiz (branching on kind incl. qa_match) & mandatory polyphone dict
    quiz = stratagem.quiz_json
    vocab_map = stratagem.vocab_audio_map_json if isinstance(stratagem.vocab_audio_map_json, dict) else {}
    if not isinstance(quiz, list) or len(quiz) != 5:
        errors.append("Rule 7: quiz_json must contain exactly 5 questions.")
    else:
        for i, q in enumerate(quiz):
            if not isinstance(q, dict):
                errors.append(f"Rule 7: quiz_json[{i}] must be an object.")
                continue
            kind = q.get("kind")
            if not str(q.get("explanation_en") or "").strip():
                errors.append(f"Rule 7: quiz_json[{i}].explanation_en is required.")
            if kind == "qa_match":
                pairs = q.get("pairs")
                if not isinstance(pairs, list) or len(pairs) < 3:
                    errors.append(f"Rule 7: quiz_json[{i}] (qa_match) requires >= 3 pairs.")
                else:
                    lefts = [p.get("left") for p in pairs if isinstance(p, dict)]
                    rights = [p.get("right") for p in pairs if isinstance(p, dict)]
                    if len(set(lefts)) != len(pairs) or len(set(rights)) != len(pairs):
                        errors.append(f"Rule 7: quiz_json[{i}] (qa_match) left/right items must be unique.")
            elif kind in ("audio_mcq", "scenario_mcq", "counter_play_mcq"):
                opts = q.get("options")
                if not isinstance(opts, list) or len(opts) < 3:
                    errors.append(f"Rule 7: quiz_json[{i}] ({kind}) requires >= 3 options.")
                else:
                    opt_ids = {o.get("id") for o in opts if isinstance(o, dict)}
                    if q.get("answer_id") not in opt_ids:
                        errors.append(f"Rule 7: quiz_json[{i}].answer_id must match an option id.")
                if kind == "audio_mcq":
                    aterm = str(q.get("audio_term") or "").strip()
                    if aterm and vocab_map and aterm not in vocab_map:
                        errors.append(f"Rule 7: quiz_json[{i}].audio_term '{aterm}' missing from vocab_audio_map_json.")
            else:
                errors.append(f"Rule 7: quiz_json[{i}].kind '{kind}' is invalid.")

    pdict = stratagem.pronunciation_dict_json
    if not isinstance(pdict, list):
        errors.append("Rule 7: pronunciation_dict_json must be a list.")
        pdict = []
    for i, entry in enumerate(pdict):
        if not isinstance(entry, str) or not _MINIMAX_DICT_RE.match(entry.strip()):
            errors.append(f"Rule 7: pronunciation_dict_json[{i}] invalid MiniMax tone format: {entry!r}.")
    full_text = (
        f"{stratagem.title_hans} {stratagem.title_hant} "
        + "".join(c.get("hans", "") for ln in (stratagem.maxim_lines_json or []) for c in ln.get("chars", []))
        + " "
        + "".join(c.get("hant", "") for ln in (stratagem.maxim_lines_json or []) for c in ln.get("chars", []))
        + " "
        + "".join(c.get("hans", "") for ln in (stratagem.commentary_lines_json or []) for c in ln.get("chars", []))
    )
    dict_text = "\n".join(str(x) for x in pdict)
    for phrase_label, rx in _HIGH_RISK_POLYPHONES:
        if rx.search(full_text) and not rx.search(dict_text):
            errors.append(
                f"Rule 7: high-risk polyphone '{phrase_label}' detected in text without pronunciation_dict_json override."
            )

    # 8. Deterministic zero-eval game_config_json solvability
    errors.extend(f"Rule 8: {e}" for e in verify_game_config_solvable(stratagem.game_engine_id, stratagem.game_config_json))

    # 9. Dual-speed audio timing/files & 4 PDF magic bytes
    if require_media_files:
        pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
        def _abs_media(rel: str) -> str | None:
            if not rel:
                return None
            try:
                if rel.startswith("admin_staging/"):
                    return resolve_private_path(rel)
                if rel.startswith(pub_prefix):
                    return resolve_public_path(rel[len(pub_prefix):])
            except ValueError:
                return None
            return None

        has_any_audio = any([
            stratagem.audio_normal_path,
            stratagem.audio_slow_path,
            stratagem.audio_normal_opus_path,
            stratagem.audio_slow_opus_path,
        ])
        if has_any_audio:
            for speed in ("normal", "slow"):
                err_m = _check_timing_monotonic(stratagem.maxim_lines_json or [], speed)
                if err_m:
                    errors.append(f"Rule 9: maxim {err_m}")
                err_c = _check_timing_monotonic(stratagem.commentary_lines_json or [], speed)
                if err_c:
                    errors.append(f"Rule 9: commentary {err_c}")
            for attr in ("audio_normal_path", "audio_slow_path", "audio_normal_opus_path", "audio_slow_opus_path"):
                rel = getattr(stratagem, attr) or ""
                ap = _abs_media(rel)
                if not ap or not os.path.isfile(ap):
                    errors.append(f"Rule 9: {attr} file missing on disk ({rel!r}).")

        pdf_attrs = [
            "pdf_hans_letter_path", "pdf_hans_a4_path",
            "pdf_hant_letter_path", "pdf_hant_a4_path",
        ]
        for attr in pdf_attrs:
            rel = getattr(stratagem, attr) or ""
            ap = _abs_media(rel)
            if not ap or not os.path.isfile(ap):
                errors.append(f"Rule 9: {attr} missing on disk ({rel!r}).")
            elif not verify_pdf_magic(ap):
                errors.append(f"Rule 9: {attr} failed %PDF- magic check.")

    return errors
