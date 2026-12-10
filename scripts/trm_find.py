# wk_claude/scripts/trm_find.py
"""在 doc_msic 的 RK3562 TRM PDF 裡找關鍵字，列出頁碼與該頁含關鍵字的幾行（唯讀）。

用法：python trm_find.py "SDMMC0_CON" ["另一個關鍵字" ...] [--part 1|2] [--context 2] [--max 12]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import fitz  # pymupdf

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DOC_DIR = Path(__file__).resolve().parents[2] / "doc_msic" / "PET-RK3562-P04_開發板文件"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("keywords", nargs="+")
    ap.add_argument("--part", choices=["1", "2"], default=None)
    ap.add_argument("--context", type=int, default=2, help="關鍵字所在行的前後各幾行")
    ap.add_argument("--max", type=int, default=12, help="每個關鍵字最多列幾頁")
    ap.add_argument("--page", type=int, default=None, help="只印這一頁的全文（1 起算）")
    args = ap.parse_args()

    pdfs = sorted(p for p in DOC_DIR.glob("Rockchip RK3562 TRM*.pdf") if not args.part or f"Part{args.part}" in p.name)
    if not pdfs:
        print(f"[ERR] 找不到 TRM：{DOC_DIR}")
        return 2
    for pdf in pdfs:
        doc = fitz.open(pdf)
        print(f"=== {pdf.name}（{doc.page_count} 頁）")
        if args.page:
            print(doc[args.page - 1].get_text())
            continue
        for kw in args.keywords:
            hits = 0
            for i in range(doc.page_count):
                lines = doc[i].get_text().splitlines()
                idx = [n for n, ln in enumerate(lines) if kw.lower() in ln.lower()]
                if not idx:
                    continue
                hits += 1
                if hits > args.max:
                    print(f"  …（{kw} 還有更多頁，略）")
                    break
                print(f"--- [{kw}] p.{i + 1}")
                shown: set[int] = set()
                for n in idx[:4]:
                    for m in range(max(0, n - args.context), min(len(lines), n + args.context + 1)):
                        if m not in shown:
                            shown.add(m)
                            print(f"    {lines[m][:150]}")
            if hits == 0:
                print(f"--- [{kw}] 沒有找到")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
