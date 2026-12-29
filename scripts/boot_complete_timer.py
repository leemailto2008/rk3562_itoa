#!/usr/bin/env python3
"""量「上電／重置 → sys.boot_completed=1」的實際時間（電腦時鐘）。

起點：hub log 出現這次開機的 DDR banner（`DDR <hash> typ`，SoC 重置後第一行輸出）的時間戳。
終點：電腦每 0.2 s 用 adb 查 sys.boot_completed，第一次是 1 的時刻；另記開機動畫結束
（init.svc.bootanim=stopped）的時刻。
--trigger reboot：用 adb reboot 觸發（重開機）；--trigger none：等人上電（冷開機）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

WK = Path(__file__).resolve().parent.parent
ADB = WK / "tmp" / "adb_tools" / "adb" / "adb.exe"
DDR_RE = re.compile(rb"\[(\d\d):(\d\d):(\d\d)\.(\d{3})\][^\n]*DDR [0-9a-f]{8,} typ")
# kernel 時間戳是 SoC 重置起算的 arch counter。hub 收到 kernel 前幾行的時間會延後（console 晚一點才吐），
# 所以用 U-Boot「Starting kernel」的 hub 時間 − kernel 第一行（Booting Linux）的 kernel 時間 = 重置時刻
LINUX_RE = re.compile(rb"\[\s*(\d+\.\d+)\]\[\s*T0\] Booting Linux")
# 每次開完檢查：mmc0 時脈切換（kernel 時間:Hz）、mmc 錯誤行數、目前時脈
CHECK_CMD = (r"dmesg | grep 'mmc_host mmc0: Bus speed' | grep -v 400000Hz | "
             r"sed 's/^\[ *\([0-9.]*\)\].*= \([0-9]*\)Hz.*/\1s:\2/' | tr '\n' ' '; "
             r"echo -n '| err='; dmesg | grep -iE 'mmc0|mmcblk0|blk_update|I/O error' | "
             r"grep -viE 'Bus speed|high speed|mmcblk0: mmc0|mmcblk0: p1|pinctrl|IDMAC|DMA|Version ID|DW MMC|F2FS|FAT-fs' | wc -l; "
             r"echo -n '| clk='; cat /sys/kernel/debug/mmc0/clock")
START_RE = re.compile(rb"\[(\d\d):(\d\d):(\d\d)\.(\d{3})\] Starting kernel")


def adb(serial: str, *args: str, timeout: float = 10) -> str:
    try:
        sel = [] if serial == "any" else ["-s", serial]  # any：只接一台 adb 時不指定序號
        r = subprocess.run([str(ADB), *sel, *args], capture_output=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return r.stdout
    except subprocess.TimeoutExpired:
        return ""


def ddr_time(log: Path, start_size: int) -> dt.datetime | None:
    with log.open("rb") as f:
        f.seek(start_size)
        m = DDR_RE.search(f.read())
    if not m:
        return None
    h, mi, s, ms = (int(x) for x in m.groups())
    now = dt.datetime.now()
    t = now.replace(hour=h, minute=mi, second=s, microsecond=ms * 1000)
    return t - dt.timedelta(days=1) if t > now + dt.timedelta(minutes=5) else t


def reset_time(log: Path, start_size: int) -> dt.datetime | None:
    with log.open("rb") as f:
        f.seek(start_size)
        d = f.read()
    ms, ml = START_RE.search(d), LINUX_RE.search(d)
    if not (ms and ml):
        return None
    h, mi, sec, msec = (int(x) for x in ms.groups())
    t = dt.datetime.now().replace(hour=h, minute=mi, second=sec, microsecond=msec * 1000)
    return t - dt.timedelta(seconds=float(ml.group(1)))


def one(serial: str, log: Path, trigger: str, limit: float) -> str:
    size0 = log.stat().st_size
    if trigger == "reboot":
        adb(serial, "reboot")
        time.sleep(3)  # 等 adb 斷線，免得讀到舊的 boot_completed=1
    t_end = time.monotonic() + limit
    t_done = t_anim = None
    while time.monotonic() < t_end and t_done is None:
        out = adb(serial, "shell", "getprop sys.boot_completed; getprop init.svc.bootanim", timeout=5).split()
        now = dt.datetime.now()
        if len(out) >= 2 and out[1] == "stopped" and t_anim is None and ddr_time(log, size0):
            t_anim = now
        if out[:1] == ["1"] and ddr_time(log, size0):
            t_done = now
        time.sleep(0.2)
    t0 = ddr_time(log, size0)
    if t0 is None or t_done is None:
        return f"沒量到（DDR={t0} done={t_done}）"
    card = " ".join(adb(serial, "shell", "getprop ro.boot.storagemedia; "
                        "for b in /sys/block/mmcblk?; do echo ${b##*/}=$(cat $b/device/name); done").split())
    tr = reset_time(log, size0)
    rst = f"  （由 kernel 時鐘推算的重置時刻起 {(t_done - tr).total_seconds():5.1f} s）" if tr else ""
    anim = f"  開機動畫結束 {(t_anim - t0).total_seconds():5.1f} s" if t_anim else ""
    time.sleep(2)  # 等 boot_completed 那段 rc（切回 50 MHz）跑完
    chk = " ".join(adb(serial, "shell", CHECK_CMD).split())
    return (f"card={card}  DDR {t0:%H:%M:%S.%f}"[:-3] +
            f"  boot_completed {(t_done - t0).total_seconds():5.1f} s{anim}{rst}  [{chk}]")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--hub-log", type=Path, required=True)
    ap.add_argument("--trigger", choices=["reboot", "none"], default="reboot")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--limit", type=float, default=300)
    a = ap.parse_args()
    for i in range(a.runs):
        print(f"[{time.strftime('%H:%M:%S')}] run {i + 1}: {one(a.serial, a.hub_log, a.trigger, a.limit)}", flush=True)
        time.sleep(20)  # 開完後讓背景工作稍微平靜再重開
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
