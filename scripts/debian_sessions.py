#!/usr/bin/env python3
"""從串口 hub log 列出每次 Debian 開機：日期用板子 RTC（setting system clock to …UTC），開了多久用 log 的時刻差。只讀。

用途：fstrim.timer 是 Persistent=true，錯過的週一會在之後的開機補跑（開機後隨機 0～100 分鐘，加 AccuracySec 最多 1 小時）。
"""
from __future__ import annotations

import datetime as dt
import glob
import re
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
T = re.compile(r"\[(\d\d):(\d\d):(\d\d)\.\d+\]")
RTC = re.compile(r"setting system clock to (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) UTC")
CARD = re.compile(r"mmcblk\d: mmc\d:\w+ (\w+) ([\d.]+) GiB")


def sessions() -> list[dict]:
    out: list[dict] = []
    for f in sorted(glob.glob("2026*hub_COM*.log")):
        cur, prev, acc = None, None, 0
        for ln in open(f, encoding="utf-8", errors="replace"):
            m = T.match(ln)
            if m:
                t = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
                if prev is not None:
                    acc += (t - prev) % 86400
                prev = t
            if "U-Boot SPL" in ln or "Linux version" in ln or "reboot: " in ln:
                if cur:
                    cur["end"] = acc
                    out.append(cur)
                cur = {"f": f, "start": acc, "deb": "5.10.209" in ln, "card": "", "rtc": None, "late": []} if "Linux version" in ln else None
            if not cur:
                continue
            m = RTC.search(ln)
            if m and not cur["rtc"]:
                cur["rtc"] = dt.datetime.fromisoformat(m[1]) + dt.timedelta(hours=8)
            m = CARD.search(ln)
            if m and not cur["card"]:
                cur["card"] = m[1]
            if acc - cur["start"] > 180 and re.search(r"Starting .*\.\.\.|\] (Started|Finished) ", ln):
                cur["late"].append(re.sub(r"\x1b\[[0-9;]*m", "", ln.strip())[:110])
        if cur:
            cur["end"] = acc
            out.append(cur)
    return [s for s in out if s["deb"]]


def main() -> int:
    s = sessions()
    print(len(s), "次 Debian 開機；RTC 讀到", sum(1 for x in s if x["rtc"]))
    late = [(x["rtc"], y) for x in s for y in x["late"]]
    print("開機 3 分鐘之後，串口還印出的 systemd 訊息：", len(late))
    for r, y in late[:8]:
        print("   ", r, y)
    print("開了 3 分鐘以上的：")
    for x in s:
        d = x["end"] - x["start"]
        if d >= 180:
            print(f"  {x['rtc']}  {('一二三四五六日')[x['rtc'].weekday()] if x['rtc'] else '?'}  {d / 60:7.0f} 分  {x['card']:7s} {x['f'][:27]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
