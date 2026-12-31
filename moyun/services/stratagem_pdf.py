"""4-variant study worksheet & calligraphy PDF generator for Thirty-Six Stratagems.

Strictly enforces the production vector PDF gate (work_pdf.py:473-498):
  allow_fallback = settings.DEBUG or settings.MOYUN_ALLOW_PILLOW_PDF_FALLBACK
"""

from __future__ import annotations

import html
import logging
import os
from typing import Any
from PIL import Image, ImageDraw, ImageFont

from moyun.constants import STRATAGEM_SET_NAMES

logger = logging.getLogger(__name__)

PAGE_SIZE_PX_150DPI = {
    "letter": (1275, 1650),
    "a4": (1240, 1754),
}


def _line_text(ln: dict, key: str) -> str:
    return "".join(
        str(ch.get(key) or ch.get("hans") or "") + str(ch.get("punct_after") or "")
        for ch in (ln.get("chars") or [])
        if isinstance(ch, dict)
    )


def _build_stratagem_html(stratagem, variant: str) -> str:
    is_hant = variant.startswith("hant-")
    paper = "letter" if variant.endswith("-letter") else "a4"
    page_css = "8.5in 11in" if paper == "letter" else "210mm 297mm"
    title_zh = stratagem.title_hant if is_hant else stratagem.title_hans
    ckey = "hant" if is_hant else "hans"
    set_meta = STRATAGEM_SET_NAMES.get(stratagem.set_index, ("", "", "", ""))
    set_zh = set_meta[1] if is_hant else set_meta[0]
    set_en = set_meta[2]
    folio_desc = ", ".join(
        str(p.get("folio_label") or f"p.{p.get('page_num')}")
        for p in (stratagem.nlc_1941_pages_json or [])
        if isinstance(p, dict)
    )

    maxim_rows = []
    for ln in stratagem.maxim_lines_json or []:
        if not isinstance(ln, dict):
            continue
        char_cells = "".join(
            f"<ruby>{html.escape(str(c.get(ckey) or c.get('hans') or ''))}"
            f"<rt>{html.escape(str(c.get('zhuyin') if is_hant else c.get('pinyin') or ''))}</rt></ruby>"
            f"{html.escape(str(c.get('punct_after') or ''))}"
            for c in (ln.get("chars") or [])
            if isinstance(c, dict)
        )
        maxim_rows.append(
            f"<div class='line'><div class='zh'>{char_cells}</div>"
            f"<div class='en'>{html.escape(str(ln.get('literal_en') or ''))}</div></div>"
        )

    comm_rows = [
        f"<p class='comm'>{html.escape(_line_text(ln, ckey))}</p>"
        for ln in (stratagem.commentary_lines_json or [])
        if isinstance(ln, dict)
    ]

    grid_rows = []
    for wc in stratagem.writing_chars_json or []:
        if not isinstance(wc, dict):
            continue
        glyph = html.escape(str(wc.get(ckey) or wc.get("hans") or ""))
        annot = html.escape(str(wc.get("zhuyin") if is_hant else wc.get("pinyin") or ""))
        gloss = html.escape(str(wc.get("gloss_en") or ""))
        boxes = [f"<td class='tian demo'>{glyph}</td>"]
        boxes.extend([f"<td class='tian ghost'>{glyph}</td>"] * 2)
        boxes.extend(["<td class='tian'></td>"] * 7)
        grid_rows.append(
            f"<div class='wc-block'><div class='wc-meta'><strong>{glyph}</strong> · {annot} — {gloss}</div>"
            f"<table class='tian-row'><tr>{''.join(boxes)}</tr></table></div>"
        )

    ref = stratagem.reframing_json if isinstance(stratagem.reframing_json, dict) else {}
    cp = stratagem.counterplay_json if isinstance(stratagem.counterplay_json, dict) else {}
    red_flags = "".join(f"<li>{html.escape(str(x))}</li>" for x in (cp.get("red_flags_en") or []))
    steps = "".join(f"<li>{html.escape(str(x))}</li>" for x in (cp.get("defensive_steps_en") or []))

    return f"""<!doctype html>
<html lang="{'zh-Hant' if is_hant else 'zh-Hans'}">
<head>
<meta charset="utf-8" />
<style>
  @page {{ size: {page_css}; margin: 16mm 14mm 18mm 14mm; }}
  body {{ font-family: 'LXGW WenKai TC', 'LXGW WenKai', 'Noto Serif CJK SC', 'Noto Serif CJK TC', 'Noto Sans CJK SC', 'Noto Sans CJK TC', serif; color: #181A18; background: #FFFFFF; font-size: 11pt; line-height: 1.55; }}
  .kicker {{ color: #6B4C1E; font-size: 8.5pt; letter-spacing: 0.08em; text-transform: uppercase; font-weight: 700; }}
  h1 {{ margin: 4px 0 2px; font-size: 24pt; color: #181A18; }}
  .sub {{ font-size: 10.5pt; color: #535852; margin-bottom: 12px; border-bottom: 1.5px solid #181A18; padding-bottom: 8px; }}
  h2 {{ font-size: 12pt; color: #6B4C1E; margin: 14px 0 6px; border-left: 3px solid #A32F13; padding-left: 8px; }}
  .line {{ margin-bottom: 8px; }}
  .zh {{ font-size: 15pt; line-height: 2.0; }}
  rt {{ font-size: 7pt; color: #535852; }}
  .en {{ font-size: 9.5pt; color: #3A3D39; }}
  .comm {{ font-size: 10pt; margin: 4px 0; }}
  .tian-row {{ border-collapse: collapse; margin-top: 4px; }}
  .tian {{ width: 14mm; height: 14mm; border: 1px solid #757870; text-align: center; vertical-align: middle; font-size: 20pt; }}
  .tian.ghost {{ color: #CFCAC0; }}
  .wc-block {{ margin-bottom: 10px; break-inside: avoid; }}
  .wc-meta {{ font-size: 9pt; color: #3A3D39; }}
  .reframe {{ border-left: 3px solid #1D4B6A; background: #E7F0F6; padding: 8px 12px; margin-top: 10px; font-size: 9.5pt; }}
  .footer {{ margin-top: 18px; border-top: 1px solid #757870; padding-top: 6px; font-size: 8pt; color: #535852; }}
</style>
</head>
<body>
  <div class="kicker">MOYUN · Set {stratagem.set_index} {html.escape(set_en)} ({html.escape(set_zh)}) · Stratagem #{stratagem.stratagem_number:02d}</div>
  <h1>{html.escape(title_zh)}</h1>
  <div class="sub">{html.escape(stratagem.title_pinyin)} · {html.escape(stratagem.title_zhuyin)} — {html.escape(stratagem.literal_en)}<br/><em>{html.escape(stratagem.idiomatic_en)}</em></div>
  <h2>Canonical Maxim (正语)</h2>
  {''.join(maxim_rows)}
  <h2>Original Commentary (按语)</h2>
  {''.join(comm_rows)}
  <h2>Character Writing Practice (描红字帖)</h2>
  {''.join(grid_rows)}
  <div class="reframe">
    <strong>Cultural Reframing & Counter-Play</strong>
    <p>{html.escape(str(ref.get('cultural_reframing_box_en') or ''))}</p>
    <strong>Red Flags:</strong><ul>{red_flags}</ul>
    <strong>Defensive Steps:</strong><ul>{steps}</ul>
  </div>
  <div class="footer">Source: 1941 Chengdu Ruiqinlou Edition (Public Domain, {html.escape(folio_desc)}) · MOYUN Educational Sheet · Non-commercial classroom printing permitted.</div>
</body>
</html>"""


def _load_cjk_font(size: int, is_hant: bool):
    candidates = [
        ("/System/Library/Fonts/Supplemental/Songti.ttc", 7 if is_hant else 6),
        ("/System/Library/Fonts/Supplemental/Songti.ttc", 0),
        ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ]
    for path, idx in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size, index=idx)
            except OSError:
                continue
    return ImageFont.load_default()


def _render_with_pillow(stratagem, output_abs_path: str, variant: str) -> None:
    is_hant = variant.startswith("hant-")
    paper = "letter" if variant.endswith("-letter") else "a4"
    w, h = PAGE_SIZE_PX_150DPI[paper]
    ckey = "hant" if is_hant else "hans"
    title_zh = stratagem.title_hant if is_hant else stratagem.title_hans
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_kicker = _load_cjk_font(20, is_hant)
    f_title = _load_cjk_font(56, is_hant)
    f_body = _load_cjk_font(26, is_hant)
    f_small = _load_cjk_font(19, is_hant)
    f_glyph = _load_cjk_font(52, is_hant)

    x, y = 80, 72
    draw.text((x, y), f"MOYUN · STRATAGEM #{stratagem.stratagem_number:02d} · {variant.upper()}", fill=(107, 76, 30), font=f_kicker)
    y += 38
    draw.text((x, y), title_zh, fill=(24, 26, 24), font=f_title)
    y += 78
    draw.text((x, y), f"{stratagem.title_pinyin}  |  {stratagem.literal_en}", fill=(83, 88, 82), font=f_small)
    y += 40
    draw.line((x, y, w - 80, y), fill=(24, 26, 24), width=2)
    y += 28

    draw.text((x, y), "Canonical Maxim (正语):", fill=(163, 47, 19), font=f_kicker)
    y += 34
    for ln in (stratagem.maxim_lines_json or [])[:4]:
        if isinstance(ln, dict):
            draw.text((x, y), _line_text(ln, ckey)[:42], fill=(24, 26, 24), font=f_body)
            y += 38
            draw.text((x, y), str(ln.get("literal_en") or "")[:90], fill=(83, 88, 82), font=f_small)
            y += 34

    y += 22
    draw.text((x, y), "Writing Practice (描红字帖):", fill=(107, 76, 30), font=f_kicker)
    y += 36
    cell = 92
    for wc in (stratagem.writing_chars_json or [])[:6]:
        if not isinstance(wc, dict):
            continue
        glyph = str(wc.get(ckey) or wc.get("hans") or "")
        draw.text((x, y), f"{glyph}  {wc.get('pinyin', '')} — {wc.get('gloss_en', '')}", fill=(58, 61, 57), font=f_small)
        y += 28
        for col in range(10):
            bx = x + col * cell
            draw.rectangle((bx, y, bx + cell, y + cell), outline=(117, 120, 112), width=2)
            draw.line((bx + cell // 2, y, bx + cell // 2, y + cell), fill=(215, 210, 200), width=1)
            draw.line((bx, y + cell // 2, bx + cell, y + cell // 2), fill=(215, 210, 200), width=1)
            if col == 0:
                draw.text((bx + 20, y + 16), glyph, fill=(24, 26, 24), font=f_glyph)
            elif col in (1, 2):
                draw.text((bx + 20, y + 16), glyph, fill=(207, 202, 192), font=f_glyph)
        y += cell + 24

    folio_desc = ", ".join(str(p.get("folio_label") or f"p.{p.get('page_num')}") for p in (stratagem.nlc_1941_pages_json or []) if isinstance(p, dict))
    draw.line((x, h - 96, w - 80, h - 96), fill=(117, 120, 112), width=1)
    draw.text(
        (x, h - 78),
        f"Source: 1941 Chengdu Ruiqinlou Edition (Public Domain, {folio_desc}) · MOYUN Educational Sheet",
        fill=(83, 88, 82),
        font=f_small,
    )
    os.makedirs(os.path.dirname(output_abs_path), exist_ok=True)
    tmp_path = f"{output_abs_path}.tmp"
    img.save(tmp_path, format="PDF", resolution=150.0)
    os.replace(tmp_path, output_abs_path)


def render_stratagem_pdf(stratagem, output_abs_path: str, variant: str = "hans-a4") -> None:
    os.makedirs(os.path.dirname(output_abs_path), exist_ok=True)
    tmp_path = f"{output_abs_path}.tmp"
    allow_fallback = False
    try:
        from django.conf import settings
        allow_fallback = bool(
            getattr(settings, "DEBUG", False)
            or getattr(settings, "MOYUN_ALLOW_PILLOW_PDF_FALLBACK", False)
        )
    except Exception:
        allow_fallback = False
    try:
        from weasyprint import HTML

        html_str = _build_stratagem_html(stratagem, variant=variant)
        HTML(string=html_str).write_pdf(tmp_path)
        os.replace(tmp_path, output_abs_path)
        return
    except Exception as exc:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        if not allow_fallback:
            logger.error("WeasyPrint stratagem PDF failed (fallback disabled in prod): %s", exc)
            raise
        logger.warning("WeasyPrint unavailable (%s); using Pillow fallback for stratagem PDF.", exc)
    _render_with_pillow(stratagem, output_abs_path, variant=variant)
