#!/usr/bin/env python3
"""readahead A/B：在已開機的 Android 上重啟 framework（stop/start），比較不同 read_ahead_kb 下
從 start 到 boot_progress_enable_screen 的時間，以及這段期間 SD 卡（mmcblk0）讀了多少。

不寫卡、不改任何檔案：只改 sysfs 的 read_ahead_kb（重開機就恢復），結束時把 dm-*、mmcblk0 設回 128。
用法：python ra_ab_test.py --serial <adb serial> --modes 2048,128,2048,128
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

WK = Path(__file__).resolve().parent.parent
ADB = WK / "tmp" / "adb_tools" / "adb" / "adb.exe"
DM_BOOT = ["dm-0", "dm-1", "dm-2", "dm-3"]  # init.tune_io.rc 開機時調成 2048 的那幾個


def sh(serial: str, cmd: str, timeout: float = 60) -> str:
    try:
        r = subprocess.run([str(ADB), "-s", serial, "shell", cmd], capture_output=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return f"<timeout {cmd}>"
    return r.stdout


def read_sectors(serial: str) -> int:
    for line in sh(serial, "cat /proc/diskstats").splitlines():
        f = line.split()
        if len(f) > 6 and f[2] == "mmcblk0":
            return int(f[5])
    raise RuntimeError("diskstats 沒有 mmcblk0")


def one_run(serial: str, ra_kb: int, limit_s: float) -> str:
    sets = "; ".join(f"echo {ra_kb} > /sys/block/{d}/queue/read_ahead_kb" for d in DM_BOOT)
    sh(serial, f"{sets}; logcat -b events -c")
    s0 = read_sectors(serial)
    out = sh(serial, "stop; sleep 3; sync; echo 3 > /proc/sys/vm/drop_caches; "
                     "cut -d' ' -f1 /proc/uptime; start", timeout=60)
    t0 = float(out.split()[0])
    t_end = time.monotonic() + limit_s
    while time.monotonic() < t_end:
        ev = sh(serial, "logcat -b events -d | grep -E 'boot_progress_(system_run|enable_screen)'")
        m = re.search(r"boot_progress_enable_screen: (\d+)", ev)
        if m:
            t1 = int(m.group(1)) / 1000
            sr = re.search(r"boot_progress_system_run: (\d+)", ev)
            mib = (read_sectors(serial) - s0) * 512 / 2**20
            srs = f"system_run +{int(sr.group(1)) / 1000 - t0:5.1f} s  " if sr else ""
            return (f"ra={ra_kb:5d} KB  {srs}enable_screen +{t1 - t0:5.1f} s  "
                    f"mmcblk0 讀 {mib:6.1f} MiB  ({mib / max(t1 - t0, 0.1):4.1f} MiB/s)")
        time.sleep(2)
    return f"ra={ra_kb} KB  逾時 {limit_s} s 沒等到 enable_screen"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--modes", default="2048,128,2048,128")
    ap.add_argument("--limit", type=float, default=180)
    a = ap.parse_args()
    print("before:", sh(a.serial, "for b in mmcblk0 dm-0 dm-1 dm-2 dm-3 dm-7; do "
                                 "echo -n \"$b=$(cat /sys/block/$b/queue/read_ahead_kb) \"; done").strip())
    try:
        for ra in (int(x) for x in a.modes.split(",")):
            print(time.strftime("%H:%M:%S"), one_run(a.serial, ra, a.limit), flush=True)
            time.sleep(15)  # 讓開機後的背景工作稍微平靜
    finally:
        sets = "; ".join(f"echo 128 > /sys/block/{d}/queue/read_ahead_kb" for d in DM_BOOT)
        sh(a.serial, sets)
        print("after:", sh(a.serial, "for b in mmcblk0 dm-0 dm-1 dm-2 dm-3 dm-7; do "
                                    "echo -n \"$b=$(cat /sys/block/$b/queue/read_ahead_kb) \"; done").strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
