import html
import os


def _build_sample_pack_html(work) -> str:
    title_zh = html.escape(work.title_hans or "")
    title_en = html.escape(work.title_en or "")
    author = html.escape(work.author_hans or work.author_en or "")
    dynasty = html.escape(work.dynasty_hans or work.dynasty_en or "")
    modern_en = html.escape(work.modern_translation_en or "")
    rows = []
    for line in (work.lines_json or [])[:12]:
        ruby_parts = []
        for ch in line.get("chars") or []:
            han = html.escape(ch.get("hans") or "")
            py = html.escape(ch.get("pinyin") or "")
            ruby_parts.append(f"<ruby>{han}<rt>{py}</rt></ruby>")
        rows.append(f"<p class='verse'>{''.join(ruby_parts)}</p>")
    return f"""<!DOCTYPE html>
<html lang="zh-Hans">
<head>
<meta charset="utf-8" />
<style>
  @page {{ size: A4; margin: 22mm 18mm; }}
  body {{ font-family: "Noto Serif CJK SC", "Noto Serif SC", serif; color: #1E1C19; line-height: 1.85; }}
  h1 {{ font-size: 22pt; margin: 0 0 4pt 0; }}
  .meta {{ color: #6B655B; font-size: 10pt; margin-bottom: 18pt; border-bottom: 1pt solid #D9D2C4; padding-bottom: 8pt; }}
  .verse {{ font-size: 18pt; margin: 10pt 0; }}
  ruby rt {{ font-size: 9pt; color: #8A3B2D; }}
  .en {{ margin-top: 20pt; padding-top: 12pt; border-top: 1pt solid #D9D2C4; font-size: 10.5pt; color: #3D3830; }}
  .footer {{ margin-top: 24pt; font-size: 8.5pt; color: #6B655B; }}
</style>
</head>
<body>
  <h1>{title_zh} — {title_en}</h1>
  <div class="meta">{dynasty} · {author} · MOYUN Sample Pack</div>
  {''.join(rows)}
  <div class="en"><strong>Modern English Reading</strong><p>{modern_en}</p></div>
  <div class="footer">Generated independently by MOYUN. Not linked to any user account.</div>
</body>
</html>"""


def render_sample_pack_pdf(work, output_abs_path: str) -> None:
    from weasyprint import HTML

    os.makedirs(os.path.dirname(output_abs_path), exist_ok=True)
    tmp_path = f"{output_abs_path}.tmp"
    html_str = _build_sample_pack_html(work)
    HTML(string=html_str).write_pdf(tmp_path)
    os.replace(tmp_path, output_abs_path)
