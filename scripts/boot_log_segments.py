#!/usr/bin/env python3
"""把 serial hub log 切成一次一次的開機，列出每次開機走到哪一關。

hub log 每行格式：``[HH:MM:SS.mmm] 內容``（serial_tcp_hub.py 產生）。
一次開機從 DDR 初始化的第一行（``DDR <hash> typ ...``）開始，到下一次的 DDR 行為止。

每次開機記錄：
  - DDR blob 的識別字（eMMC 和卡上的 IDB 可能不同版本，可以看出 BootROM 從哪裡載入）
  - SPL 版本、SPL 試了哪些開機裝置、SPL 印出的卡片錯誤
  - U-Boot 編譯時間（eMMC 和卡上的 U-Boot 不同）、Bootdev、MMC 錯誤
  - kernel 版本（5.10.157 = Android，5.10.209 = 卡上 Debian）、mmc1 訊息、最後到哪
用法：
  python boot_log_segments.py --log ../logs/20261215_154411_hub_COM99_115200.log \
      --start-date 2026-12-15 [--from "2026-12-15 15:00"] [--to "2026-12-15 19:00"]
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

LINE_RE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)(?:\.(\d{3}))?\] ?(.*)$")
# DDR 行前面常黏著上一次開機留下的字（例如 "=> "），所以用 search 不錨定開頭
DDR_RE = re.compile(r"DDR [0-9a-f]+ typ .*fwver: *(\S+)")
SPL_RE = re.compile(r"U-Boot SPL (\S+ ?\S*) .*fwver: *(\S+)")
UBOOT_RE = re.compile(r"^U-Boot 2017\.09 \((.+)\)")
KVER_RE = re.compile(r"Linux version (\S+)")

# 開機過程中值得留下的單行訊息（原文保留）
NOTE_PATTERNS = [
    re.compile(p) for p in (
        r"^Trying to boot from \S+",
        r"^Trying fit image at",
        r"^MMC: no card present",
        r"^mmc_init: -?\d+",
        r"^Card did not respond",
        r"^Bootdev\(atags\)",
        r"^MMC\d: ",
        r"Can't find dev_desc",
        r"No bootdev",
        r"^Jumping to U-Boot",
        r"^## Booting FIT",
        r"^Starting kernel",
        r"mmc1: new ",
        r"mmc1: (error|Timeout|card \w+ removed|tuning)",
        r"mmcblk1: ",
        r"Waiting for root device",
        r"VFS: Cannot open root",
        r"Kernel panic",
        r"^SPL: .*(fail|err)",
        r"(?i)^spl.*(fail|error)",
    )
]
END_PATTERNS = [
    ("debian_login", re.compile(r"root@gzpeite:|gzpeite login:")),
    ("android_console", re.compile(r"console:/ ?[#$]")),
    ("uboot_prompt", re.compile(r"^=> ?$|^=> ")),
    ("maskrom_or_silent", re.compile(r"^$a")),  # placeholder, never matches
]


@dataclass
class Boot:
    start: datetime
    line_no: int
    ddr: str = ""
    ddr_out: bool = False
    spl: str = ""
    uboot: str = ""
    kernel: str = ""
    notes: list[str] = field(default_factory=list)
    reached: set[str] = field(default_factory=set)
    last_line: str = ""
    last_time: datetime | None = None
    n_lines: int = 0

    def stage(self) -> str:
        """最後走到的關卡（從後面往前判斷）。"""
        if "debian_login" in self.reached:
            return "卡上 Debian 登入"
        if "android_console" in self.reached:
            return "eMMC Android console"
        if self.kernel:
            return f"kernel {self.kernel} 沒到登入"
        if "uboot_prompt" in self.reached:
            return "停在 U-Boot =>"
        if self.uboot:
            return "U-Boot 沒開 kernel"
        if self.spl:
            return "SPL 沒跳 U-Boot"
        if self.ddr_out:
            return "DDR out 後停住"
        return "DDR 初始化中停住"


def parse(log: Path, start_date: datetime, start_line: int = 1) -> list[tuple[datetime, int, str]]:
    """讀 hub log，回傳 (完整時間, 行號, 內容)；時間倒退超過 12 小時視為跨日。

    hub 停過好幾天時，時間不一定倒退、看不出跨了幾天；這時用 start_line 指定
    「從第幾行開始讀、那一行的日期是 start_date」，前面的行略過。
    """
    out: list[tuple[datetime, int, str]] = []
    day = start_date.date()
    prev: datetime | None = None
    with log.open(encoding="utf-8", errors="replace") as f:
        for no, raw in enumerate(f, 1):
            if no < start_line:
                continue
            m = LINE_RE.match(raw.rstrip("\r\n"))
            if not m:
                continue
            hh, mm, ss, ms, text = m.groups()
            t = datetime.combine(day, datetime.min.time()).replace(
                hour=int(hh), minute=int(mm), second=int(ss),
                microsecond=int(ms or 0) * 1000)
            if prev is not None and t < prev - timedelta(hours=12):
                day = day + timedelta(days=1)
                t = t + timedelta(days=1)
            prev = t
            out.append((t, no, text.replace("\r", "").strip()))
    return out


def segment(lines: list[tuple[datetime, int, str]]) -> list[Boot]:
    boots: list[Boot] = []
    cur: Boot | None = None
    for t, no, text in lines:
        if text.startswith("[hub]"):
            continue
        m = DDR_RE.search(text)
        if m:
            cur = Boot(start=t, line_no=no, ddr=text[m.start():].split(",")[0][:40])
            boots.append(cur)
            continue
        if cur is None:
            continue
        cur.n_lines += 1
        if text:
            cur.last_line = text[:120]
            cur.last_time = t
        if text == "out":
            cur.ddr_out = True
        if "U-Boot SPL board init" in text and (cur.spl or cur.uboot):
            # 同一段又出現 SPL：上一次開機的 DDR 行沒抓到（串口漏字），當成新的一次開機
            cur = Boot(start=t, line_no=no, ddr="(沒看到 DDR 行)", ddr_out=True)
            boots.append(cur)
        m = SPL_RE.search(text)
        if m and not cur.spl:
            cur.spl = f"{m.group(1)} {m.group(2)}"
        m2 = re.search(r"U-Boot SPL 2017\.09 \((.+?)\)", text)
        if m2 and not cur.spl:
            cur.spl = f"2017.09 ({m2.group(1)})"
        m = UBOOT_RE.match(text)
        if m and not cur.uboot:
            cur.uboot = m.group(1)
        m = KVER_RE.search(text)
        if m and not cur.kernel:
            cur.kernel = m.group(1)
        for p in NOTE_PATTERNS:
            if p.search(text):
                note = f"{t:%H:%M:%S} {text[:110]}"
                # 同一訊息連續重複只留前 3 次
                same = sum(1 for n in cur.notes if n[9:] == note[9:])
                if same < 3:
                    cur.notes.append(note)
                break
        for name, p in END_PATTERNS:
            if p.search(text):
                cur.reached.add(name)
    return boots


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", required=True, type=Path)
    ap.add_argument("--start-date", required=True,
                    help="log 第一行（或 --start-line 那一行）的日期，例如 2026-12-15")
    ap.add_argument("--start-line", type=int, default=1,
                    help="從第幾行開始讀（hub 中間停過好幾天時用）")
    ap.add_argument("--from", dest="t_from", default="",
                    help="只列這個時間之後的開機，例如 '2026-12-15 15:00'")
    ap.add_argument("--to", dest="t_to", default="",
                    help="只列這個時間之前的開機")
    ap.add_argument("--brief", action="store_true", help="每次開機只印一行")
    args = ap.parse_args()

    start = datetime.strptime(args.start_date, "%Y-%m-%d")
    t_from = datetime.strptime(args.t_from, "%Y-%m-%d %H:%M") if args.t_from else None
    t_to = datetime.strptime(args.t_to, "%Y-%m-%d %H:%M") if args.t_to else None
    boots = segment(parse(args.log, start, args.start_line))
    print(f"# {args.log.name}：共 {len(boots)} 次開機（DDR 行為起點）")
    for b in boots:
        if t_from and b.start < t_from:
            continue
        if t_to and b.start > t_to:
            continue
        print(f"\n== {b.start:%m-%d %H:%M:%S} (行 {b.line_no}) → {b.stage()}")
        print(f"   DDR: {b.ddr}  out={'有' if b.ddr_out else '無'}")
        if b.spl:
            print(f"   SPL: {b.spl}")
        if b.uboot:
            print(f"   U-Boot: {b.uboot}")
        if b.kernel:
            print(f"   kernel: {b.kernel}")
        if not args.brief:
            for n in b.notes:
                print(f"     {n}")
            if b.last_time:
                print(f"   最後一行 {b.last_time:%H:%M:%S}: {b.last_line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
