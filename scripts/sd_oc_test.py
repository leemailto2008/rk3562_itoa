#!/usr/bin/env python3
"""SD 超頻實測（執行中的 Android，只改 debugfs 時脈，不寫卡、不改檔案）。

每個時脈：讀卡上固定區域（super，預設 skip 1024 MiB、讀 1024 MiB）算 sha256 與速度，
確認時脈沒被 kernel 退回、kernel log 沒有 mmc 錯誤，再跑 framework 重啟（ra_ab_test 同法）。
最後一定把時脈設回 50 MHz。
用法：python sd_oc_test.py --serial <s> --clocks 50000000,84860000,50000000 --restarts 2
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ra_ab_test as ra  # noqa: E402  (sh、one_run 共用)

MMC = "/sys/kernel/debug/mmc0"


def ios_clock(serial: str) -> str:
    out = ra.sh(serial, f"grep -E '^clock' {MMC}/ios; grep -E ' cclk_sdmmc0 ' /sys/kernel/debug/clk/clk_summary")
    return " | ".join(" ".join(x.split()) for x in out.strip().splitlines())


def read_check(serial: str, skip_mib: int, mib: int) -> str:
    cmd = (f"sync; echo 3 > /proc/sys/vm/drop_caches; "
           f"t0=$(cut -d' ' -f1 /proc/uptime); "
           f"h=$(dd if=/dev/block/mmcblk0p16 bs=1048576 skip={skip_mib} count={mib} 2>/dev/null | sha256sum | cut -c1-16); "
           f"t1=$(cut -d' ' -f1 /proc/uptime); echo \"$h $t0 $t1\"")
    f = ra.sh(serial, cmd, timeout=600).split()
    if len(f) < 3:
        return f"<read failed: {' '.join(f)}>"
    dt = float(f[2]) - float(f[1])
    return f"sha={f[0]}  {mib} MiB in {dt:5.1f} s = {mib / dt:5.1f} MiB/s"


ERR_SKIP = re.compile(r"new high speed|Bus speed", re.I)
ERR_HIT = re.compile(r"mmc0|mmcblk0|dw_mmc|dwmmc|I/O error|f2fs|EXT4-fs error", re.I)


def mmc_errors(serial: str, marker: str) -> str:
    """marker 之後 kernel log 裡跟卡有關、而且不是時脈切換通知的行（在 PC 端過濾）。"""
    lines = ra.sh(serial, "dmesg").splitlines()
    idx = next((i for i, ln in enumerate(lines) if marker in ln), None)
    if idx is None:
        return "<marker not found>"
    hits = [ln.strip() for ln in lines[idx + 1:] if ERR_HIT.search(ln) and not ERR_SKIP.search(ln)]
    return " || ".join(hits[-5:]) or "none"


WFILE = "/data/local/tmp/oc_wtest.bin"   # 只在 SD 開機的 Android 上用（/data 在卡上）
WSRC = "/dev/oc_wsrc.bin"                # 隨機資料先放 RAM（/dev tmpfs）


def write_check(serial: str, mib: int) -> str:
    """寫 mib MiB 隨機檔到 /data（sync 時才真的寫卡），清 cache 後讀回比 sha，最後刪檔。"""
    cmd = (f"[ -f {WSRC} ] || dd if=/dev/urandom of={WSRC} bs=1048576 count={mib} 2>/dev/null; "
           f"h0=$(sha256sum {WSRC} | cut -c1-16); "
           f"t0=$(cut -d' ' -f1 /proc/uptime); cp {WSRC} {WFILE}; sync; t1=$(cut -d' ' -f1 /proc/uptime); "
           f"echo 3 > /proc/sys/vm/drop_caches; h1=$(sha256sum {WFILE} | cut -c1-16); "
           f"rm -f {WFILE}; sync; echo \"$h0 $h1 $t0 $t1\"")
    f = ra.sh(serial, cmd, timeout=600).split()
    if len(f) < 4:
        return f"<write failed: {' '.join(f)}>"
    dt = float(f[3]) - float(f[2])
    ok = "MATCH" if f[0] == f[1] else "MISMATCH"
    return f"{ok} src={f[0]} back={f[1]}  {mib} MiB write+sync {dt:5.1f} s = {mib / dt:5.1f} MiB/s"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--clocks", default="50000000,84860000,50000000")
    ap.add_argument("--restarts", type=int, default=2)
    ap.add_argument("--ra", type=int, default=32)
    ap.add_argument("--skip-mib", type=int, default=1024)
    ap.add_argument("--mib", type=int, default=1024)
    ap.add_argument("--wtest-mib", type=int, default=0, help="每個時脈在 /data 寫入後讀回比對（0 = 不做）")
    ap.add_argument("--expect-sha", default="", help="讀取區的已知 sha（前 16 碼），不同就中止")
    ap.add_argument("--restore-hz", type=int, default=50000000, help="結束時設回的時脈（SDR104 開機時用 150000000）")
    a = ap.parse_args()
    s = a.serial
    print("card:", ra.sh(s, "cat /sys/block/mmcblk0/device/name").strip(), " start:", ios_clock(s), flush=True)
    try:
        for i, hz in enumerate(int(x) for x in a.clocks.split(",")):
            marker = f"OC_TEST_{i}_{hz}_{int(time.time())}"
            ra.sh(s, f"echo {marker} > /dev/kmsg; echo {hz} > {MMC}/clock")
            print(f"\n== {time.strftime('%H:%M:%S')} set {hz} Hz -> {ios_clock(s)}", flush=True)
            rd = read_check(s, a.skip_mib, a.mib)
            print("   read  :", rd, flush=True)
            bad = bool(a.expect_sha) and f"sha={a.expect_sha}" not in rd
            if a.wtest_mib and not bad:
                wr = write_check(s, a.wtest_mib)
                print("   write :", wr, flush=True)
                bad = not wr.startswith("MATCH")
            clk = ios_clock(s)
            print("   clock :", clk, flush=True)
            err = mmc_errors(s, marker)
            if bad or f"clock: {hz} Hz" not in clk or err != "none":
                # 讀取期間時脈被 kernel 退回或有 mmc 錯誤：不再重啟 framework，直接收尾
                print("   ABORT this clock: sha/write mismatch, clock reverted or mmc errors:", err, flush=True)
                break
            for _ in range(a.restarts):
                print("   fw    :", ra.one_run(s, a.ra, 180), flush=True)
                print("   clock :", ios_clock(s), flush=True)
                time.sleep(15)
            print("   mmc log since marker:", mmc_errors(s, marker), flush=True)
    finally:
        ra.sh(s, f"echo {a.restore_hz} > {MMC}/clock; rm -f {WSRC} {WFILE}; " +
              "; ".join(f"echo 128 > /sys/block/{d}/queue/read_ahead_kb" for d in ra.DM_BOOT))
        print("\nrestored:", ios_clock(s), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
