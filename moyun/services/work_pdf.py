import html
import logging
import os
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Page sizes in pixels at 150 DPI
_PAGE_SIZES = {
    "letter": (1275, 1650),  # 8.5 x 11 in
    "a4": (1240, 1754),      # 210 x 297 mm
}

_FONT_CANDIDATES_ZH_SC: list[tuple[str, int]] = [
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 6),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 4),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 1),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
    ("/System/Library/Fonts/STHeiti Light.ttc", 1),
]
_FONT_CANDIDATES_ZH_TC: list[tuple[str, int]] = [
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 7),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 2),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/System/Library/Fonts/Supplemental/Songti.ttc", 4),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
]

_FONT_CANDIDATES_LATIN = [
    "/System/Library/Fonts/Supplemental/Georgia.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def _get_configured_fonts_dir() -> str:
    try:
        from django.conf import settings
        return (getattr(settings, "MOYUN_PDF_FONTS_DIR", "") or "").strip()
    except Exception:
        return os.getenv("MOYUN_PDF_FONTS_DIR", "").strip()


def _fonts_dir_files(prefer_tc: bool = False) -> list[str]:
    fonts_dir = _get_configured_fonts_dir()
    if not fonts_dir or not os.path.isdir(fonts_dir):
        return []
    files = [
        os.path.join(fonts_dir, fname)
        for fname in sorted(os.listdir(fonts_dir))
        if fname.lower().endswith((".ttf", ".otf", ".ttc"))
    ]
    if not files:
        return []
    preferred_tag = "tc" if prefer_tc else "sc"
    primary = [p for p in files if preferred_tag in os.path.basename(p).lower()]
    secondary = [p for p in files if p not in primary]
    return primary + secondary


def _pick_font_indexed(
    candidates: list[tuple[str, int]],
    size: int,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path, index in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size, index=index)
            except Exception:
                try:
                    return ImageFont.truetype(path, size=size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _zh_font(size: int, is_hant: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: list[tuple[str, int]] = [(p, 0) for p in _fonts_dir_files(prefer_tc=is_hant)]
    candidates.extend(_FONT_CANDIDATES_ZH_TC if is_hant else _FONT_CANDIDATES_ZH_SC)
    return _pick_font_indexed(candidates, size)


def _latin_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: list[tuple[str, int]] = [(p, 0) for p in _fonts_dir_files(prefer_tc=False)]
    candidates.extend((p, 0) for p in _FONT_CANDIDATES_LATIN)
    candidates.extend(_FONT_CANDIDATES_ZH_SC)
    return _pick_font_indexed(candidates, size)


def _font_face_css(is_hant: bool) -> str:
    rules: list[str] = []
    for fpath in _fonts_dir_files(prefer_tc=is_hant):
        fname = os.path.basename(fpath).lower()
        uri = Path(fpath).as_uri()
        if "tc" in fname or "hant" in fname:
            rules.append(f'@font-face {{ font-family: "MoyunSerifTC"; src: url("{uri}"); font-weight: 400; }}')
        elif "sc" in fname or "hans" in fname:
            rules.append(f'@font-face {{ font-family: "MoyunSerifSC"; src: url("{uri}"); font-weight: 400; }}')
    return "\n".join(rules)


def _extract_story_en(story_obj) -> str:
    if isinstance(story_obj, list):
        parts = []
        for item in story_obj:
            if isinstance(item, dict):
                aud = str(item.get("audience") or "").strip()
                body = str(item.get("body") or "").strip()
                if body:
                    parts.append(f"{aud}: {body}" if aud else body)
        return "\n".join(parts)
    if isinstance(story_obj, dict):
        return str(story_obj.get("en") or story_obj.get("body_en") or "").strip()
    return ""


def _extract_cultural_note(note_obj) -> tuple[str, str, str]:
    if not isinstance(note_obj, dict):
        return ("", "", "")
    title = str(note_obj.get("title_en") or "Cultural Note").strip()
    body_en = str(note_obj.get("body_en") or note_obj.get("en") or "").strip()
    body_zh = str(note_obj.get("body_zh") or note_obj.get("zh") or "").strip()
    return (title, body_en, body_zh)


def _build_work_html(work, variant: str = "hans-a4", sample_pack_footer: bool = False) -> str:
    is_hant = variant.startswith("hant")
    paper = "Letter" if variant.endswith("letter") else "A4"
    char_key = "hant" if is_hant else "hans"
    cipai = (getattr(work, "cipai_hant", "") if is_hant else getattr(work, "cipai_hans", "")) or ""
    subtitle = (getattr(work, "subtitle_hant", "") if is_hant else getattr(work, "subtitle_hans", "")) or ""
    preface_zh = (getattr(work, "preface_hant", "") if is_hant else getattr(work, "preface_hans", "")) or ""
    preface_en = (getattr(work, "preface_en", "") or "").strip()
    title_zh = html.escape((work.title_hant if is_hant else work.title_hans) or work.title_hans or "")
    title_en = html.escape(work.title_en or "")
    author = html.escape((work.author_hant if is_hant else work.author_hans) or work.author_en or "")
    dynasty = html.escape((work.dynasty_hant if is_hant else work.dynasty_hans) or work.dynasty_en or "")
    modern_en = html.escape(work.modern_translation_en or "").replace("\n", "<br/>")
    story_en = html.escape(_extract_story_en(work.cultural_story_json)).replace("\n", "<br/>")
    note_title, note_en, note_zh = _extract_cultural_note(work.cultural_note_json)
    footer = (
        "Generated independently by MOYUN. Not linked to any user account."
        if sample_pack_footer
        else f"MOYUN Classical Reading Sheet · {paper.upper()} · {'Traditional' if is_hant else 'Simplified'}"
    )
    zh_stack = (
        '"MoyunSerifTC", "Noto Serif TC", "Songti TC", "PMingLiU", serif'
        if is_hant
        else '"MoyunSerifSC", "Noto Serif SC", "Noto Serif CJK SC", "Songti SC", serif'
    )
    accent = "#185443" if getattr(work, "tradition", "") == "song_ci" else "#A32F13"

    rows: list[str] = []
    lines = work.lines_json or []
    prev_stanza = None
    is_ci = getattr(work, "tradition", "") == "song_ci"
    for line in lines:
        if not isinstance(line, dict):
            continue
        stanza = line.get("stanza_index")
        if is_ci and stanza in (1, 2) and stanza != prev_stanza:
            if stanza == 1 and any(isinstance(l, dict) and l.get("stanza_index") == 2 for l in lines):
                rows.append("<div class='stanza-label'>上闋 · Opening Stanza</div>" if is_hant else "<div class='stanza-label'>上阕 · Opening Stanza</div>")
            elif stanza == 2:
                rows.append("<div class='stanza-label'>下闋 · Closing Stanza</div>" if is_hant else "<div class='stanza-label'>下阕 · Closing Stanza</div>")
            prev_stanza = stanza
        parts = []
        for ch in line.get("chars") or []:
            if not isinstance(ch, dict):
                continue
            han = html.escape(ch.get(char_key) or ch.get("hans") or "")
            py = html.escape(ch.get("pinyin") or "")
            punct = html.escape((ch.get("punct_after") or "").strip())
            parts.append(f"<ruby>{han}<rt>{py}</rt></ruby>")
            if punct:
                parts.append(f"<span class='punct'>{punct}</span>")
        rows.append(f"<p class='verse'>{''.join(parts)}</p>")

    heading_html = (
        f"<div class='cipai'>{html.escape(cipai)}</div><h1>{html.escape(subtitle or title_zh)} — {title_en}</h1>"
        if cipai
        else f"<h1>{title_zh} — {title_en}</h1>"
    )
    preface_html = ""
    if preface_zh:
        preface_html = (
            f"<div class='preface'><p>{html.escape(preface_zh)}</p>"
            + (f"<p class='preface-en'>{html.escape(preface_en)}</p>" if preface_en else "")
            + "</div>"
        )
    note_html = ""
    if note_en or note_zh:
        note_html = (
            f"<div class='en'><strong>{html.escape(note_title)}</strong>"
            + (f"<p>{html.escape(note_en)}</p>" if note_en else "")
            + (f"<p>{html.escape(note_zh)}</p>" if note_zh else "")
            + "</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="{'zh-Hant' if is_hant else 'zh-Hans'}">
<head>
<meta charset="utf-8" />
<style>
  {_font_face_css(is_hant)}
  @page {{ size: {paper}; margin: 20mm 16mm; }}
  body {{ font-family: {zh_stack}; color: #141414; background: #F4EFE4; line-height: 1.75; }}
  .cipai {{ display: inline-block; font-size: 9.5pt; color: {accent}; border: 1pt solid {accent}; padding: 2pt 6pt; margin-bottom: 6pt; letter-spacing: 0.08em; }}
  h1 {{ font-size: 21pt; margin: 0 0 4pt 0; }}
  .meta {{ color: #5e5a52; font-size: 9.5pt; margin-bottom: 14pt; border-bottom: 2pt solid #141414; padding-bottom: 8pt; }}
  .preface {{ margin: 10pt 0 14pt 0; padding: 8pt 12pt; border-left: 3pt solid {accent}; background: #ECE6D9; font-size: 10pt; }}
  .preface-en {{ color: #5e5a52; font-size: 9pt; margin-top: 4pt; }}
  .stanza-label {{ font-size: 8.5pt; text-transform: uppercase; letter-spacing: 0.1em; color: {accent}; margin: 14pt 0 4pt 0; }}
  .verse {{ font-size: 18pt; margin: 9pt 0; break-inside: avoid; }}
  ruby rt {{ font-size: 8pt; color: {accent}; }}
  .punct {{ margin-right: 4pt; color: #5e5a52; }}
  .en {{ margin-top: 16pt; padding-top: 10pt; border-top: 1pt solid #141414; font-size: 10pt; color: #2d2924; break-inside: avoid; }}
  .footer {{ margin-top: 20pt; font-size: 8pt; color: #5e5a52; }}
</style>
</head>
<body>
  {heading_html}
  <div class="meta">{dynasty} · {author} · MOYUN ({paper})</div>
  {preface_html}
  {''.join(rows)}
  <div class="en"><strong>Modern English Reading</strong><p>{modern_en}</p></div>
  {"<div class='en'><strong>Cultural Story</strong><p>" + story_en + "</p></div>" if story_en else ""}
  {note_html}
  <div class="footer">{html.escape(footer)}</div>
</body>
</html>"""


def _render_with_pillow(
    work,
    output_abs_path: str,
    variant: str = "hans-a4",
    sample_pack_footer: bool = False,
) -> None:
    is_hant = variant.startswith("hant")
    paper_key = "letter" if variant.endswith("letter") else "a4"
    char_key = "hant" if is_hant else "hans"
    width, height = _PAGE_SIZES[paper_key]
    is_ci = getattr(work, "tradition", "") == "song_ci"

    bg = (244, 239, 228)
    ink = (20, 20, 20)
    muted = (94, 90, 82)
    accent = (24, 84, 67) if is_ci else (163, 47, 19)
    rule = (212, 204, 188)

    f_kicker = _latin_font(17)
    f_title_zh = _zh_font(46, is_hant=is_hant)
    f_title_en = _latin_font(25)
    f_meta = _zh_font(21, is_hant=is_hant)
    f_py = _latin_font(16)
    f_zy = _zh_font(14, is_hant=is_hant)
    f_char = _zh_font(40, is_hant=is_hant)
    f_section = _latin_font(20)
    f_body = _latin_font(19)
    f_body_zh = _zh_font(19, is_hant=is_hant)
    f_footer = _latin_font(16)

    x_left = 86
    content_w = width - 2 * x_left
    paper_label = "US LETTER" if paper_key == "letter" else "A4"
    script_label = "TRADITIONAL 繁體" if is_hant else "SIMPLIFIED 简体"
    title_en = work.title_en or ""

    pages: list[Image.Image] = []

    def new_page(is_first: bool = False):
        img = Image.new("RGB", (width, height), bg)
        draw = ImageDraw.Draw(img)
        draw.rectangle([42, 42, width - 42, height - 42], outline=ink, width=3)
        draw.rectangle([52, 52, width - 52, height - 52], outline=rule, width=1)
        y0 = 84
        draw.text((x_left, y0), "MOYUN · 墨韻文心" if is_hant else "MOYUN · 墨韵文心", fill=accent, font=f_meta)
        draw.text((width - 420, y0 + 3), f"{paper_label} · {script_label}", fill=muted, font=f_kicker)
        y0 += 38
        draw.line([x_left, y0, width - x_left, y0], fill=ink, width=2)
        y0 += 28
        if not is_first:
            draw.text((x_left, y0), f"{title_en} (cont.)", fill=muted, font=f_kicker)
            y0 += 32
        pages.append(img)
        return draw, y0

    def draw_footer(draw, page_num: int):
        footer_y = height - 86
        draw.line([x_left, footer_y - 12, width - x_left, footer_y - 12], fill=rule, width=1)
        footer_text = (
            "Generated independently by MOYUN. Not linked to any user account."
            if sample_pack_footer
            else f"MOYUN Reading Sheet · {title_en} · {paper_label} · p.{page_num}"
        )
        draw.text((x_left, footer_y), footer_text, fill=muted, font=f_footer)

    draw, y = new_page(is_first=True)

    title_zh = (work.title_hant if is_hant else work.title_hans) or work.title_hans or ""
    cipai = (getattr(work, "cipai_hant", "") if is_hant else getattr(work, "cipai_hans", "")) or ""
    subtitle = (getattr(work, "subtitle_hant", "") if is_hant else getattr(work, "subtitle_hans", "")) or ""
    if cipai:
        draw.text((x_left, y), cipai, fill=accent, font=f_meta)
        y += 30
        title_display = subtitle or title_zh
    else:
        title_display = title_zh

    for chunk in [title_display[i : i + 12] for i in range(0, max(1, len(title_display)), 12)]:
        draw.text((x_left, y), chunk, fill=ink, font=f_title_zh)
        y += 58
    draw.text((x_left, y), title_en, fill=muted, font=f_title_en)
    y += 38
    author = (work.author_hant if is_hant else work.author_hans) or work.author_en or ""
    dynasty = (work.dynasty_hant if is_hant else work.dynasty_hans) or work.dynasty_en or ""
    meta_line = f"{dynasty} · {author}" + (f"  ({work.dynasty_en} · {work.author_en})" if work.author_en else "")
    draw.text((x_left, y), meta_line, fill=muted, font=f_meta)
    y += 40
    draw.line([x_left, y, width - x_left, y], fill=rule, width=2)
    y += 26

    # Preface block (Song Ci 小序)
    preface_zh = (getattr(work, "preface_hant", "") if is_hant else getattr(work, "preface_hans", "")) or ""
    preface_en = (getattr(work, "preface_en", "") or "").strip()
    if preface_zh:
        draw.text((x_left, y), "PREFACE · 小序", fill=accent, font=f_kicker)
        y += 24
        for seg in textwrap.wrap(preface_zh, width=38):
            draw.text((x_left + 12, y), seg, fill=ink, font=f_body_zh)
            y += 28
        if preface_en:
            for seg in textwrap.wrap(preface_en, width=78):
                draw.text((x_left + 12, y), seg, fill=muted, font=f_body)
                y += 24
        y += 16

    def ensure_space(needed: int):
        nonlocal draw, y
        if y + needed > height - 125:
            draw_footer(draw, len(pages))
            draw, y = new_page(is_first=False)

    # Verse lines: max 10 chars per visual row, full pagination (no [:12] truncation)
    lines = work.lines_json or []
    has_two_stanzas = any(isinstance(l, dict) and l.get("stanza_index") == 2 for l in lines)
    prev_stanza = None
    max_cols = 10
    box_size = 62
    cell_step = min(104, max(82, content_w // max_cols))

    for line in lines:
        if not isinstance(line, dict):
            continue
        chars = [c for c in (line.get("chars") or []) if isinstance(c, dict)]
        if not chars:
            continue
        stanza = line.get("stanza_index")
        if is_ci and stanza in (1, 2) and stanza != prev_stanza:
            if has_two_stanzas:
                ensure_space(40)
                lbl = (
                    ("上闋 · Opening Stanza" if is_hant else "上阕 · Opening Stanza")
                    if stanza == 1
                    else ("下闋 · Closing Stanza" if is_hant else "下阕 · Closing Stanza")
                )
                draw.text((x_left, y), lbl, fill=accent, font=f_kicker)
                y += 28
            prev_stanza = stanza

        for start in range(0, len(chars), max_cols):
            row_chars = chars[start : start + max_cols]
            ensure_space(132)
            row_width = 0
            widths: list[int] = []
            for ch in row_chars:
                punct = (ch.get("punct_after") or "").strip()
                w = cell_step + (18 if punct else 0)
                widths.append(w)
                row_width += w
            cursor_x = x_left + max(0, (content_w - row_width) // 2)
            for c_idx, ch in enumerate(row_chars):
                cw_slot = widths[c_idx]
                han = (ch.get(char_key) or ch.get("hans") or "").strip()
                py = (ch.get("pinyin") or "").strip()
                zy = (ch.get("zhuyin") or "").strip()
                punct = (ch.get("punct_after") or "").strip()
                box_x = cursor_x + (cell_step - box_size) / 2
                box_y = y + 24

                if py:
                    pw = draw.textlength(py, font=f_py)
                    draw.text((cursor_x + (cell_step - pw) / 2, y), py, fill=accent, font=f_py)
                draw.rectangle([box_x, box_y, box_x + box_size, box_y + box_size], outline=rule, width=1)
                draw.line([box_x + box_size / 2, box_y, box_x + box_size / 2, box_y + box_size], fill=(230, 224, 212), width=1)
                draw.line([box_x, box_y + box_size / 2, box_x + box_size, box_y + box_size / 2], fill=(230, 224, 212), width=1)
                hw = draw.textlength(han, font=f_char)
                draw.text((box_x + (box_size - hw) / 2, box_y + 7), han, fill=ink, font=f_char)
                if zy:
                    zw = draw.textlength(zy, font=f_zy)
                    draw.text((cursor_x + (cell_step - zw) / 2, box_y + box_size + 4), zy, fill=muted, font=f_zy)
                if punct:
                    draw.text((cursor_x + cell_step - 4, box_y + 18), punct, fill=muted, font=f_body_zh)
                cursor_x += cw_slot
            y += 126

    # Modern English Translation
    ensure_space(80)
    y += 8
    draw.line([x_left, y, width - x_left, y], fill=ink, width=2)
    y += 24
    draw.text((x_left, y), "MODERN ENGLISH TRANSLATION", fill=accent, font=f_section)
    y += 30
    modern_en = (work.modern_translation_en or "").strip()
    for para in modern_en.splitlines() or [""]:
        for wrapped in textwrap.wrap(para, width=78):
            ensure_space(32)
            draw.text((x_left, y), wrapped, fill=ink, font=f_body)
            y += 26
        y += 6

    story_en = _extract_story_en(work.cultural_story_json)
    if story_en:
        ensure_space(70)
        y += 10
        draw.text((x_left, y), "CULTURAL CONTEXT", fill=accent, font=f_section)
        y += 30
        for para in story_en.splitlines():
            for wrapped in textwrap.wrap(para, width=78):
                ensure_space(30)
                draw.text((x_left, y), wrapped, fill=muted, font=f_body)
                y += 25

    note_title, note_en, note_zh = _extract_cultural_note(work.cultural_note_json)
    if note_en or note_zh:
        ensure_space(70)
        y += 10
        draw.text((x_left, y), note_title.upper(), fill=accent, font=f_section)
        y += 28
        if note_en:
            for wrapped in textwrap.wrap(note_en, width=78):
                ensure_space(30)
                draw.text((x_left, y), wrapped, fill=muted, font=f_body)
                y += 25
        if note_zh:
            for wrapped in textwrap.wrap(note_zh, width=40):
                ensure_space(30)
                draw.text((x_left, y), wrapped, fill=muted, font=f_body_zh)
                y += 26

    draw_footer(draw, len(pages))

    tmp_path = f"{output_abs_path}.tmp"
    pages[0].save(
        tmp_path,
        format="PDF",
        resolution=150.0,
        save_all=len(pages) > 1,
        append_images=pages[1:] if len(pages) > 1 else [],
    )
    os.replace(tmp_path, output_abs_path)


def render_work_pdf(
    work,
    output_abs_path: str,
    variant: str = "hans-a4",
    sample_pack_footer: bool = False,
) -> None:
    logger = logging.getLogger(__name__)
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

        html_str = _build_work_html(work, variant=variant, sample_pack_footer=sample_pack_footer)
        HTML(string=html_str).write_pdf(tmp_path)
        os.replace(tmp_path, output_abs_path)
        return
    except Exception as exc:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        if not allow_fallback:
            logger.error("WeasyPrint work PDF rendering failed (fallback disabled in prod): %s", exc)
            raise
        logger.warning("WeasyPrint unavailable (%s); using Pillow fallback for work PDF.", exc)
    _render_with_pillow(work, output_abs_path, variant=variant, sample_pack_footer=sample_pack_footer)
