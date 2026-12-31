#!/usr/bin/env python3
"""Render all 36 x 4 = 144 WeasyPrint CJK vector PDFs in parallel without a DB.

Designed to run cleanly on a GitHub Actions ubuntu-latest runner (16 GB RAM, 4 vCPUs)
so production Django containers never suffer WeasyPrint OOM pressure.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tarfile
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

VARIANTS = ("hans-letter", "hans-a4", "hant-letter", "hant-a4")


def _render_one(args: tuple[dict, str, str]) -> tuple[str, str, int]:
    row, variant, out_path = args
    from moyun.services.stratagem_pdf import _build_stratagem_html
    from weasyprint import HTML

    ns = SimpleNamespace(
        set_index=row["set_index"],
        stratagem_number=row["stratagem_number"],
        slug=row["slug"],
        title_hans=row["title_hans"],
        title_hant=row["title_hant"],
        title_pinyin=row["title_pinyin"],
        title_zhuyin=row["title_zhuyin"],
        literal_en=row["literal_en"],
        idiomatic_en=row["idiomatic_en"],
        nlc_1941_pages_json=row.get("nlc_1941_pages_json") or [],
        maxim_lines_json=row.get("maxim_lines_json") or [],
        commentary_lines_json=row.get("commentary_lines_json") or [],
        writing_chars_json=row.get("writing_chars_json") or [],
        reframing_json=row.get("reframing_json") or {},
        counterplay_json=row.get("counterplay_json") or {},
    )
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    html_str = _build_stratagem_html(ns, variant=variant)
    HTML(string=html_str).write_pdf(out_path)
    with open(out_path, "rb") as fh:
        if fh.read(5) != b"%PDF-":
            raise RuntimeError(f"Generated file failed %PDF- check: {out_path}")
    return row["slug"], variant, os.path.getsize(out_path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--canon",
        type=Path,
        default=ROOT / "moyun" / "data" / "stratagems-canon-wave1.json",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    payload = json.loads(args.canon.read_text(encoding="utf-8"))
    rows = sorted(payload["stratagems"], key=lambda r: r["stratagem_number"])
    assert len(rows) == 36, f"Expected 36 stratagems, got {len(rows)}"

    with tempfile.TemporaryDirectory() as tmpdir:
        tasks = []
        for row in rows:
            for variant in VARIANTS:
                out_pdf = os.path.join(tmpdir, "pdfs", row["slug"], f"{variant}.pdf")
                tasks.append((row, variant, out_pdf))

        done = 0
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(_render_one, t) for t in tasks]
            for fut in as_completed(futs):
                slug, variant, sz = fut.result()
                done += 1
                if done % 16 == 0 or done == len(tasks):
                    print(f"[{done:03d}/{len(tasks)}] rendered {slug}/{variant}.pdf ({sz // 1024} KB)", flush=True)

        assert done == 144, f"Expected 144 PDFs, rendered {done}"
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(args.out, "w:gz") as tf:
            tf.add(os.path.join(tmpdir, "pdfs"), arcname="pdfs")

    print(f"Bundle written: {args.out} ({args.out.stat().st_size / (1024 * 1024):.2f} MB, 144 PDFs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
