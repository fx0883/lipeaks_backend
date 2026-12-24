import html
import os
import textwrap
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

# Page sizes in pixels at 150 DPI
_PAGE_SIZES = {
    "letter": (1275, 1650),  # 8.5 x 11 in
    "a4": (1240, 1754),      # 210 x 297 mm
}

_FONT_CANDIDATES_ZH = [
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
]

_FONT_CANDIDATES_LATIN = [
    "/System/Library/Fonts/Supplemental/Georgia.ttf",
    "/System/Library/Fonts/Supplemental/Times New Roman.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]

def _pick_font(candidates: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _get_configured_fonts_dir() -> str:
    try:
        from django.conf import settings
        return (getattr(settings, "MOYUN_PDF_FONTS_DIR", "") or "").strip()
    except Exception:
        return os.getenv("MOYUN_PDF_FONTS_DIR", "").strip()


def _zh_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = list(_FONT_CANDIDATES_ZH)
    fonts_dir = _get_configured_fonts_dir()
    if fonts_dir and os.path.isdir(fonts_dir):
        for fname in sorted(os.listdir(fonts_dir)):
            if fname.lower().endswith((".ttf", ".otf", ".ttc")):
                candidates.append(os.path.join(fonts_dir, fname))
    return _pick_font(candidates, size)


def _latin_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return _pick_font(_FONT_CANDIDATES_LATIN + _FONT_CANDIDATES_ZH, size)


def _build_work_html(work, variant: str = "hans-a4", sample_pack_footer: bool = False) -> str:
    is_hant = variant.startswith("hant")
    paper = "Letter" if variant.endswith("letter") else "A4"
    char_key = "hant" if is_hant else "hans"
    title_zh = html.escape((work.title_hant if is_hant else work.title_hans) or work.title_hans or "")
    title_en = html.escape(work.title_en or "")
    author = html.escape((work.author_hant if is_hant else work.author_hans) or work.author_en or "")
    dynasty = html.escape((work.dynasty_hant if is_hant else work.dynasty_hans) or work.dynasty_en or "")
    modern_en = html.escape(work.modern_translation_en or "")
    story_obj = work.cultural_story_json or {}
    story_en = html.escape(str(story_obj.get("en") or ""))
    footer = (
        "Generated independently by MOYUN. Not linked to any user account."
        if sample_pack_footer
        else f"MOYUN Classical Reading Sheet · {paper.upper()} · {'Traditional' if is_hant else 'Simplified'}"
    )
    rows = []
    for line in (work.lines_json or [])[:16]:
        ruby_parts = []
        for ch in line.get("chars") or []:
            han = html.escape(ch.get(char_key) or ch.get("hans") or "")
            py = html.escape(ch.get("pinyin") or "")
            ruby_parts.append(f"<ruby>{han}<rt>{py}</rt></ruby>")
        rows.append(f"<p class='verse'>{''.join(ruby_parts)}</p>")
    return f"""<!DOCTYPE html>
<html lang="{'zh-Hant' if is_hant else 'zh-Hans'}">
<head>
<meta charset="utf-8" />
<style>
  @page {{ size: {paper}; margin: 22mm 18mm; }}
  body {{ font-family: "Songti SC", "Noto Serif CJK SC", "Noto Serif SC", serif; color: #141414; background: #F4EFE4; line-height: 1.85; }}
  h1 {{ font-size: 24pt; margin: 0 0 4pt 0; }}
  .meta {{ color: #5e5a52; font-size: 10pt; margin-bottom: 18pt; border-bottom: 2pt solid #141414; padding-bottom: 8pt; }}
  .verse {{ font-size: 20pt; margin: 12pt 0; }}
  ruby rt {{ font-size: 9pt; color: #b83a18; }}
  .en {{ margin-top: 20pt; padding-top: 12pt; border-top: 1pt solid #141414; font-size: 10.5pt; color: #2d2924; }}
  .footer {{ margin-top: 24pt; font-size: 8.5pt; color: #5e5a52; }}
</style>
</head>
<body>
  <h1>{title_zh} — {title_en}</h1>
  <div class="meta">{dynasty} · {author} · MOYUN ({paper})</div>
  {''.join(rows)}
  <div class="en"><strong>Modern English Reading</strong><p>{modern_en}</p></div>
  {"<div class='en'><strong>Cultural Story</strong><p>" + story_en + "</p></div>" if story_en else ""}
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

    bg = (244, 239, 228)     # #F4EFE4 Xuan paper
    ink = (20, 20, 20)       # #141414
    muted = (94, 90, 82)     # #5e5a52
    vermilion = (184, 58, 24)  # #b83a18
    rule = (212, 204, 188)

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    # Outer editorial border frame
    draw.rectangle([48, 48, width - 48, height - 48], outline=ink, width=3)
    draw.rectangle([58, 58, width - 58, height - 58], outline=rule, width=1)

    f_kicker = _latin_font(18)
    f_title_zh = _zh_font(56)
    f_title_en = _latin_font(28)
    f_meta = _zh_font(22)
    f_py = _latin_font(18)
    f_zy = _zh_font(15)
    f_char = _zh_font(44)
    f_section = _latin_font(22)
    f_body = _latin_font(21)
    f_body_zh = _zh_font(20)
    f_footer = _latin_font(17)

    x_left = 100
    y = 98

    # Header bar
    paper_label = "US LETTER" if paper_key == "letter" else "A4"
    script_label = "TRADITIONAL 繁體" if is_hant else "SIMPLIFIED 简体"
    draw.text((x_left, y), "MOYUN · 墨韻文心", fill=vermilion, font=f_meta)
    draw.text((width - 420, y + 4), f"{paper_label} · {script_label}", fill=muted, font=f_kicker)
    y += 42
    draw.line([x_left, y, width - x_left, y], fill=ink, width=2)
    y += 38

    title_zh = (work.title_hant if is_hant else work.title_hans) or work.title_hans or ""
    title_en = work.title_en or ""
    author = (work.author_hant if is_hant else work.author_hans) or work.author_en or ""
    dynasty = (work.dynasty_hant if is_hant else work.dynasty_hans) or work.dynasty_en or ""
    author_en = work.author_en or ""
    dynasty_en = work.dynasty_en or ""

    draw.text((x_left, y), title_zh, fill=ink, font=f_title_zh)
    y += 72
    draw.text((x_left, y), title_en, fill=muted, font=f_title_en)
    y += 44
    meta_line = f"{dynasty} · {author}"
    if author_en:
        meta_line += f"  ({dynasty_en} · {author_en})"
    draw.text((x_left, y), meta_line, fill=muted, font=f_meta)
    y += 48
    draw.line([x_left, y, width - x_left, y], fill=rule, width=2)
    y += 42

    # Verse rows with pinyin + zhuyin + boxed classical characters
    lines = (work.lines_json or [])[:12]
    for line in lines:
        chars = line.get("chars") or []
        if not chars:
            continue
        col_step = min(132, max(88, (width - 2 * x_left) // max(1, len(chars))))
        total_w = col_step * len(chars)
        start_x = (width - total_w) // 2
        if y + 125 > height - 340:
            break
        for cidx, ch in enumerate(chars):
            cx = start_x + cidx * col_step
            han = (ch.get(char_key) or ch.get("hans") or "").strip()
            py = (ch.get("pinyin") or "").strip()
            zy = (ch.get("zhuyin") or "").strip()

            # Center pinyin above char
            if py:
                pw = draw.textlength(py, font=f_py)
                draw.text((cx + (col_step - pw) / 2, y), py, fill=vermilion, font=f_py)

            # Soft character guide box
            box_size = 70
            bx0 = cx + (col_step - box_size) / 2
            by0 = y + 28
            draw.rectangle([bx0, by0, bx0 + box_size, by0 + box_size], outline=rule, width=1)
            draw.line([bx0 + box_size / 2, by0, bx0 + box_size / 2, by0 + box_size], fill=(230, 224, 212), width=1)
            draw.line([bx0, by0 + box_size / 2, bx0 + box_size, by0 + box_size / 2], fill=(230, 224, 212), width=1)

            cw = draw.textlength(han, font=f_char)
            draw.text((bx0 + (box_size - cw) / 2, by0 + 8), han, fill=ink, font=f_char)

            if zy:
                zw = draw.textlength(zy, font=f_zy)
                draw.text((cx + (col_step - zw) / 2, by0 + box_size + 6), zy, fill=muted, font=f_zy)
        y += 142

    y += 14
    draw.line([x_left, y, width - x_left, y], fill=ink, width=2)
    y += 30

    # Modern English Translation
    draw.text((x_left, y), "MODERN ENGLISH TRANSLATION", fill=vermilion, font=f_section)
    y += 34
    modern_en = (work.modern_translation_en or "").strip()
    for para in modern_en.splitlines() or [""]:
        for wrapped in textwrap.wrap(para, width=76):
            if y > height - 200:
                break
            draw.text((x_left, y), wrapped, fill=ink, font=f_body)
            y += 30
        y += 8

    # Cultural Story / Note
    story_obj = work.cultural_story_json or {}
    story_en = str(story_obj.get("en") or "").strip()
    if story_en and y < height - 220:
        y += 14
        draw.text((x_left, y), "CULTURAL CONTEXT", fill=vermilion, font=f_section)
        y += 34
        for wrapped in textwrap.wrap(story_en, width=76)[:5]:
            if y > height - 140:
                break
            draw.text((x_left, y), wrapped, fill=muted, font=f_body)
            y += 28

    note_obj = work.cultural_note_json or {}
    note_zh = str(note_obj.get("zh") or "").strip()
    if note_zh and y < height - 150:
        y += 10
        draw.text((x_left, y), note_zh[:48], fill=muted, font=f_body_zh)

    # Footer
    footer_y = height - 98
    draw.line([x_left, footer_y - 14, width - x_left, footer_y - 14], fill=rule, width=1)
    footer_text = (
        "Generated independently by MOYUN. Not linked to any user account."
        if sample_pack_footer
        else f"MOYUN Reading Sheet · {title_en} · {paper_label} · {'Traditional' if is_hant else 'Simplified'}"
    )
    draw.text((x_left, footer_y), footer_text, fill=muted, font=f_footer)

    tmp_path = f"{output_abs_path}.tmp"
    img.save(tmp_path, format="PDF", resolution=150.0)
    os.replace(tmp_path, output_abs_path)


def render_work_pdf(
    work,
    output_abs_path: str,
    variant: str = "hans-a4",
    sample_pack_footer: bool = False,
) -> None:
    import logging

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
