# wk_claude/scripts/pdf_render.py
"""將 PDF 指定頁（可選裁切區域）渲染為 PNG，輸出至指定目錄（唯讀來源檔）。"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

import fitz  # pymupdf

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def render(pdf: Path, page_no: int, out: Path, dpi: int, clip: tuple[float, float, float, float] | None) -> None:
    doc = fitz.open(pdf)
    try:
        page = doc[page_no - 1]
        rect = page.rect
        clip_rect = None
        if clip is not None:
            x0, y0, x1, y1 = clip  # 以 0~1 比例表示
            clip_rect = fitz.Rect(rect.x0 + rect.width * x0, rect.y0 + rect.height * y0,
                                  rect.x0 + rect.width * x1, rect.y0 + rect.height * y1)
        pix = page.get_pixmap(dpi=dpi, clip=clip_rect)
        out.parent.mkdir(parents=True, exist_ok=True)
        pix.save(out)
        print(f"[OK] {pdf.name} p.{page_no} -> {out} ({pix.width}x{pix.height})")
    finally:
        doc.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("page", type=int, help="1-based 頁碼")
    parser.add_argument("out", type=Path)
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--clip", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"),
                        help="裁切區域（0~1 比例）")
    args = parser.parse_args()
    try:
        render(args.pdf, args.page, args.out, args.dpi, tuple(args.clip) if args.clip else None)
    except (IndexError, RuntimeError, ValueError) as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
