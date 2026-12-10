# wk_claude/scripts/boot_timeline.py
"""把串口 hub 的 log（logs/*_hub_COMx_115200.log）整理成「每次開機一列」的表。

每次開機從 DDR 那一行（`DDR ... fwver`）算起，抓：
  SPL 是哪一份（eMMC 上 v1.07 #lxh／卡上 Nov 03 2026）、找 U-Boot 的過程（MMC2=SD、MMC1=eMMC、no card）、
  U-Boot 版本與 Bootdev、kernel（Debian 5.10.209／Android 5.10.157）、SD 卡名、eMMC 有沒有認到、
  rootfs 掛載、I/O error、kernel panic、是否進到 shell，以及兩次開機之間的斷電（hub 串口錯誤）。

用法：python boot_timeline.py <hub log> [--last N] [--detail]
例：  python boot_timeline.py ../logs/20261210_094857_hub_COM17_115200.log
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TS = re.compile(r"^\[(\d\d:\d\d:\d\d)(?:\.\d+)?\]\s?(.*)$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
KMSG = re.compile(r"^\[\s*\d+\.\d+\]")   # kernel 訊息（排除串口回顯的指令）


@dataclass
class Boot:
    start: str
    line: int
    power_cut_before: bool = False
    spl: str = "?"
    tries: list[str] = field(default_factory=list)
    uboot: str = "?"
    bootdev: str = "?"
    os: str = "?"
    storagemedia: str = "?"
    sd_card: str = "-"
    emmc_seen: bool = False
    rootfs: str = "?"
    io_errors: int = 0
    cd_drops: int = 0
    in_uboot: bool = False
    uboot_nocard: bool = False
    panic: str = ""
    shell: str = ""
    notes: list[str] = field(default_factory=list)


def parse(path: Path) -> list[Boot]:
    boots: list[Boot] = []
    cut_pending = False
    cur: Boot | None = None
    for n, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        m = TS.match(raw)
        if not m:
            continue
        t, text = m.group(1), ANSI.sub("", m.group(2))
        if "[hub]" in text and ("串口錯誤" in text or "serial error" in text.lower()):
            cut_pending = True
            continue
        if "DDR " in text and "fwver" in text:
            cur = Boot(start=t, line=n, power_cut_before=cut_pending)
            cut_pending = False
            boots.append(cur)
            continue
        if cur is None:
            continue
        if "U-Boot SPL 20" in text:
            cur.spl = "eMMC 的 SPL v1.07" if ("#lxh" in text or "v1.07" in text) else "卡上的 SPL"
            if "Nov 03 2026" in text and "#lxh" not in text:
                cur.spl = "卡上的 SPL"
        elif "Trying to boot from MMC2" in text:
            cur.tries.append("SD")
        elif "Trying to boot from MMC1" in text:
            cur.tries.append("eMMC")
        elif "MMC: no card present" in text:
            if cur.in_uboot:
                cur.uboot_nocard = True
            else:
                cur.tries.append("(沒卡)")
        elif re.search(r"^U-Boot 20\d\d\.\d\d \(", text):
            cur.uboot = "卡上的" if "20:22:37" in text else ("eMMC 的" if "19:16:21" in text else text[:40])
            cur.in_uboot = True
        elif "Bootdev(atags):" in text:
            cur.bootdev = text.split("Bootdev(atags):", 1)[1].strip()
        elif "Linux version 5.10.209" in text:
            cur.os = "Debian"
        elif "Linux version 5.10.157" in text:
            cur.os = "Android"
        elif "Kernel command line:" in text:
            mm = re.search(r"\bstoragemedia=(\S+)", text)
            if mm:
                cur.storagemedia = mm.group(1)
        if re.search(r"mmcblk\d: mmc\d:\w+ (\S+)", text) and "mmcblk" in text:
            mm = re.search(r"(mmcblk\d): mmc\d:\w+ (\S+) ([\d.]+ \w+)", text)
            if mm and mm.group(2) not in ("AJNB4R",):
                cur.sd_card = f"{mm.group(2)} {mm.group(3)}"
            elif mm:
                cur.emmc_seen = True
        if "new HS400" in text:
            cur.emmc_seen = True
        if re.search(r"EXT4-fs \(mmcblk\dp8\): mounted", text):
            cur.rootfs = "掛上"
        elif "VFS: Cannot open root device" in text or "Unable to mount root fs" in text:
            cur.rootfs = "掛不上"
        is_k = bool(KMSG.match(text))
        if is_k and "I/O error" in text and "blk_update_request" in text:
            cur.io_errors += 1
        if is_k and ("error -123" in text or "card is not present" in text):
            cur.cd_drops += 1
        if is_k and "Kernel panic - not syncing" in text and not cur.panic:
            cur.panic = text.split("not syncing:", 1)[1].strip()[:60]
        if not cur.shell:
            if re.search(r"root@gzpeite:\S*#", text):
                cur.shell = "Debian shell"
            elif "console:/ #" in text:
                cur.shell = "Android shell"
        if text.rstrip().endswith("=>") and cur.os == "?":
            cur.shell = "停在 U-Boot"
    return boots


def show(boots: list[Boot], detail: bool) -> None:
    hdr = ("#", "時間", "斷電", "SPL", "SPL 找 U-Boot", "U-Boot", "Bootdev", "系統", "SD 卡", "eMMC", "rootfs",
           "I/O err", "掉卡", "結果")
    rows = []
    for i, b in enumerate(boots, 1):
        result = f"panic：{b.panic}" if b.panic else (b.shell or "（沒看到 shell）")
        if b.uboot_nocard:
            result += "；U-Boot 讀卡時沒卡"
        emmc = "有" if b.emmc_seen else ("?（Android 串口不印）" if b.os == "Android" else "沒有")
        rows.append((str(i), b.start, "是" if b.power_cut_before else "", b.spl, "→".join(b.tries) or "?",
                     b.uboot, b.bootdev, b.os, b.sd_card, emmc,
                     b.rootfs, str(b.io_errors) if b.io_errors else "", str(b.cd_drops) if b.cd_drops else "", result))
    print("| " + " | ".join(hdr) + " |")
    print("|" + "---|" * len(hdr))
    for r in rows:
        print("| " + " | ".join(r) + " |")
    if detail:
        for i, b in enumerate(boots, 1):
            print(f"#{i} 從 log 第 {b.line} 行開始；storagemedia={b.storagemedia}")
    # 開機設定的推斷：BootROM 從哪裡拿第一階段
    print()
    print("判讀：SPL 是「eMMC 的 SPL v1.07」→ BootROM 從 eMMC 開（Config7）；「卡上的 SPL」→ BootROM 從 SD 卡開（Config8）。")
    print("     「掉卡」= 卡槽偵測到沒卡（error -123 / card is not present），通常是卡沒插緊或被碰到，不是時序問題。")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log", type=Path)
    ap.add_argument("--last", type=int, default=0, help="只列最後 N 次開機")
    ap.add_argument("--detail", action="store_true")
    a = ap.parse_args()
    if not a.log.is_file():
        print(f"[ERR] 找不到 {a.log}")
        return 2
    boots = parse(a.log)
    if a.last:
        boots = boots[-a.last:]
    if not boots:
        print("（這份 log 裡沒有開機紀錄）")
        return 1
    show(boots, a.detail)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
