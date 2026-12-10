# wk_claude/scripts/pdf_grep.py
"""在 PDF 中以正規表示式搜尋文字，列出頁碼與命中行（唯讀，不修改來源檔）。"""
from __future__ import annotations

import argparse
import io
import re
import sys

import fitz  # pymupdf

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")


def grep_pdf(path: str, pattern: str, max_hits_per_page: int) -> None:
    regex = re.compile(pattern, re.IGNORECASE)
    try:
        doc = fitz.open(path)
    except (fitz.FileDataError, RuntimeError) as exc:
        print(f"[ERR] 無法開啟 {path}: {exc}", file=sys.stderr)
        return
    print(f"## {path} ({doc.page_count} pages)")
    for page in doc:
        lines = page.get_text("text").splitlines()
        hits = [ln.strip() for ln in lines if regex.search(ln)]
        if hits:
            shown = hits[:max_hits_per_page]
            more = f" (+{len(hits) - len(shown)} more)" if len(hits) > len(shown) else ""
            print(f"p.{page.number + 1}: " + " | ".join(shown) + more)
    doc.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pattern")
    parser.add_argument("pdfs", nargs="+")
    parser.add_argument("--max", type=int, default=12, help="每頁最多顯示命中數")
    args = parser.parse_args()
    for pdf in args.pdfs:
        grep_pdf(pdf, args.pattern, args.max)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
