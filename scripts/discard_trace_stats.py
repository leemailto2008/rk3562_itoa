#!/usr/bin/env python3
"""從 ftrace 的 mmc_request_start／done 紀錄算卡收到的抹除（CMD32/33/38）：筆數、大小、忙碌時間、佔多少時間。只讀紀錄檔。

用法：python discard_trace_stats.py logs/*mmctrace*.txt
忙碌時間 = CMD38 done 到「下一個命令 start」；下一個命令隔了 0.5 s 以上時視為卡早就閒了，那筆的忙碌時間列為「不明」。
"""
from __future__ import annotations

import re
import statistics as st
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
RX = re.compile(r"\s(\d+\.\d+): mmc_request_(start|done): mmc0: .*?cmd_opcode=(\d+)(?: cmd_arg=(0x[0-9a-f]+))?")


def analyse(path: Path) -> dict | None:
    a = b = None
    size: list[float] = []
    busy: list[float] = []
    unknown = 0
    t0 = t1 = None
    pend = None
    writes = 0
    starts: list[float] = []
    for ln in path.open(encoding="utf-8", errors="replace"):
        m = RX.search(ln)
        if not m:
            continue
        t, kind, op, arg = float(m[1]), m[2], int(m[3]), m[4]
        t0 = t if t0 is None else t0
        t1 = t
        if kind == "start":
            if pend is not None:
                d = t - pend
                if d < 0.5:
                    busy.append(d)
                else:
                    unknown += 1
                pend = None
            if op == 32 and arg:
                a = int(arg, 16)
            elif op == 33 and arg:
                b = int(arg, 16)
            elif op == 38 and a is not None and b is not None:
                size.append((b - a + 1) / 2048)
                starts.append(t)
            elif op == 25:
                writes += 1
        elif op == 38:
            pend = t
    if t0 is None:
        return None
    return {"span": t1 - t0, "n": len(size), "size": size, "busy": busy, "unknown": unknown, "writes": writes, "starts": starts, "t0": t0}


def main() -> int:
    print("| 紀錄 | 時間 s | 寫入筆 | 抹除筆 | 每分鐘 | 總 MiB | 中位 KiB | 最大 MiB | 忙碌合計 ms | 忙碌中位／最大 ms | 佔比 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    tot_n = tot_s = tot_b = 0.0
    for f in sys.argv[1:]:
        r = analyse(Path(f))
        if not r or r["span"] <= 0:
            print(f"| {Path(f).name} | 沒有 mmc 紀錄 |")
            continue
        s, bz = r["size"], [x * 1000 for x in r["busy"]]
        tot_n += r["n"]
        tot_s += r["span"]
        tot_b += sum(bz)
        print(f"| {Path(f).stem[:46]} | {r['span']:.0f} | {r['writes']} | {r['n']} | {60 * r['n'] / r['span']:.0f} | "
              + (f"{sum(s):.1f} | {1024 * st.median(s):.0f} | {max(s):.1f} | " if s else "- | - | - | ")
              + (f"{sum(bz):.0f} | {st.median(bz):.1f}／{max(bz):.0f} | {sum(bz) / 10 / r['span']:.2f}% |" if bz else "- | - | - |"))
    if tot_s:
        print(f"\n合計 {tot_s:.0f} s、抹除 {tot_n:.0f} 筆、每分鐘 {60 * tot_n / tot_s:.0f} 筆、忙碌 {tot_b / 1000:.2f} s，佔 {tot_b / 10 / tot_s:.2f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
