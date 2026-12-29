#!/usr/bin/env python3
"""列出 mmc ftrace 紀錄裡每一筆 CMD38（抹除）的大小、忙碌時間和所在行號。只讀紀錄檔。

用法：python discard_op_list.py [--min-mib 1] logs/a.txt logs/b.txt ...
忙碌時間 = CMD38 done 到下一個命令 start（下一個命令隔太久時是上限），有 block_rq_complete 就用它。
「離上次寫入」= 這段範圍裡最後一筆 CMD25 寫入結束，到 CMD38 開始；紀錄裡沒有寫過就寫「紀錄內沒寫」。
"""
from __future__ import annotations

import argparse
import re
import statistics as st
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
MMC = re.compile(r"\s(\d+\.\d+): mmc_request_(start|done): mmc\d: .*?cmd_opcode=(\d+)(?: cmd_arg=(0x[0-9a-f]+))?")
BLKS = re.compile(r"blocks=(\d+)")
RQ = re.compile(r"\s(\d+\.\d+): block_rq_complete: \S+ (\S+) \(\) (\d+) \+ (\d+)")


def ops(path: Path) -> list[dict]:
    a = b = None
    out: list[dict] = []
    wr: list[tuple[int, int, float]] = []
    cur = None
    cur_w = None
    for no, ln in enumerate(path.open(encoding="utf-8", errors="replace"), 1):
        q = RQ.search(ln)
        if q and q[2].startswith("D"):
            for o in reversed(out):
                if o["a"] == int(q[3]) and "end" not in o:
                    o["end"], o["exact"] = float(q[1]), True
                    break
            continue
        m = MMC.search(ln)
        if not m:
            continue
        t, kind, op, arg = float(m[1]), m[2], int(m[3]), m[4]
        if kind == "start":
            if cur is not None:
                cur.setdefault("next", t)
                cur = None
            if op == 32:
                a = int(arg, 16)
            elif op == 33:
                b = int(arg, 16)
            elif op == 38 and a is not None and b is not None:
                last = max((w[2] for w in wr if w[0] <= b and w[0] + w[1] > a), default=None)
                got = sum(min(w[0] + w[1], b + 1) - max(w[0], a) for w in wr if w[0] <= b and w[0] + w[1] > a)
                out.append({"line": no, "t": t, "a": a, "mib": (b - a + 1) / 2048, "age": None if last is None else t - last,
                            "fresh": min(1.0, got / (b - a + 1))})
            elif op == 25:
                n = BLKS.search(ln)
                cur_w = (int(arg, 16), int(n[1]) if n else 0)
        elif op == 38 and out:
            out[-1]["done"] = t
            cur = out[-1]
        elif op == 25 and cur_w:
            wr.append((*cur_w, t))
    for o in out:
        e = o.get("end", o.get("next"))
        o["ms"] = None if e is None or "done" not in o else (e - o["done"]) * 1000
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("logs", nargs="+", type=Path)
    ap.add_argument("--min-mib", type=float, default=1.0)
    a = ap.parse_args()
    for f in a.logs:
        o = ops(f)
        small = [x["ms"] for x in o if x["mib"] < 1 and x["ms"] is not None]
        print(f"## {f.name}：{len(o)} 筆，合計 {sum(x['mib'] for x in o):.1f} MiB；小於 1 MiB 的 {len(small)} 筆"
              + (f"，中位 {st.median(small):.1f}、最大 {max(small):.0f} ms" if small else ""))
        for x in o:
            if x["mib"] < a.min_mib:
                continue
            age = "紀錄內沒寫" if x["age"] is None else f"離寫入 {x['age']:.1f} s，範圍內 {100 * x['fresh']:.0f}% 是紀錄內寫的"
            ms = "量不到（最後一筆）" if x["ms"] is None else f"{x['ms']:.0f} ms" + ("" if x.get("exact") else "（到下一個命令，是上限）")
            print(f"  L{x['line']}  {x['mib']:.1f} MiB  {ms}  {age}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
