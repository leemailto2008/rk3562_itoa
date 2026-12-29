#!/usr/bin/env python3
# wk_claude/scripts/android_sd_loop.py
"""rkb1 從 TF 卡開 Android 13（docs/reports/028）的重開測試，全程唯讀、不寫卡。

每一輪：
  1. 觸發開機：熱重開用 `adb reboot`；--cold 輪先 `reboot -p`，看到 hub log 的 `reboot: Power down`
     後請 Andrew 拔插 12V，等 hub log 出現 DDR 行。
  2. 從 hub log（COM4，同一個檔案含好幾天，用位元組位移切出這一輪）判斷開機鏈：
     SPL 是卡上的（`U-Boot SPL 2017.09 (Nov 03 2026 - 20:22:37)`）還是 eMMC 原廠的（`#lxh`）、
     有沒有 `MMC: no card present`、U-Boot 版本、`ANDROID: Hash OK`。
  3. 等 adb 和 sys.boot_completed=1，用 adb 查：cmdline 的 boot_devices／storagemedia、mmc 裝置
     （ff870000 eMMC 不能有卡；SD 的 mmc0:xxxx 要在）、dmesg 的 mmc／I/O 錯誤（Android 沒有 /dev/mem，讀不到 CDETECT）、
     /proc/diskstats 的 mmcblk0（開機到現在的讀、寫、discard、flush 次數）。
  4. --trace 秒數 > 0 時，開機完成後用 ftrace 錄 mmc_request_start／done，統計 CMD 編號、
     有沒有 CMD23（sbc）、每筆區塊數、錯誤；原始 trace 存 logs/。
分類：
  DA   卡上 SPL → 開進卡上的 Android（boot_devices=ff880000、eMMC 不可見），沒有 mmc 錯誤
  DA-resp  同上，但 dmesg 有 mmc 錯誤行（沒掉卡）
  E    開進卡上 Android，但卡掉了／不回（mmc0 卡不見、removed、I/O error）
  M    開了 eMMC 的 Android（SPL 是 eMMC 原廠的，或 no card present）
  X    逾時、沒開機輸出
  EMMC!  卡上 Android 竟然看得到 eMMC：立刻 reboot -p 並停止
用法：
  python android_sd_loop.py --rounds 15 --trace 60
  python android_sd_loop.py --rounds 3 --cold          # 每輪都請 Andrew 拔插 12V
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
HUB_LOG = LOG_DIR / "20261210_175842_hub_COM4_115200.log"
ADB = str(ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe")
SERIAL = ""  # main() 依 --board 從 boards.json 填
ENV = {**os.environ, "MSYS_NO_PATHCONV": "1"}
CARD_SPL = "U-Boot SPL 2017.09 (Nov 03 2026 - 20:22:37)"
ERR_RE = r"mmc0: .*(error|timeout|removed)|I/O error|blk_update_request|Buffer I/O|EXT4-fs error|F2FS-fs.*(error|Fail)"


def board_serial(nick: str) -> str:
    """板子序號（adb serial）從本機 boards.json 讀，不寫進程式（repo 是公開的）。"""
    reg = json.loads((ROOT / "boards.json").read_text(encoding="utf-8"))
    return next(b["cpu_serial"] for b in reg["boards"] if b["nickname"] == nick)


def adb(*args: str, timeout: float = 60) -> str:
    try:
        r = subprocess.run([ADB, "-s", SERIAL, *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=ENV, timeout=timeout)
        return (r.stdout + r.stderr).replace("\r", "")
    except subprocess.TimeoutExpired:
        return "ADB_TIMEOUT"


def hub_size() -> int:
    return HUB_LOG.stat().st_size


def hub_since(off: int) -> str:
    with HUB_LOG.open("rb") as f:
        f.seek(off)
        return f.read().replace(b"\0", b"").decode("utf-8", "replace")


def wait_hub(off: int, pattern: str, secs: float) -> bool:
    rx = re.compile(pattern)
    end = time.time() + secs
    while time.time() < end:
        if rx.search(hub_since(off)):
            return True
        time.sleep(1)
    return False


def adb_online() -> bool:
    out = subprocess.run([ADB, "devices"], capture_output=True, text=True, env=ENV).stdout
    return f"{SERIAL}\tdevice" in out


def wait_boot(secs: float) -> float | None:
    t0 = time.time()
    while time.time() - t0 < secs:
        if adb_online() and adb("shell", "getprop sys.boot_completed", timeout=15).strip() == "1":
            return time.time() - t0
        time.sleep(3)
    return None


def chain(text: str) -> dict[str, str]:
    d = {"spl": "card" if CARD_SPL in text else ("emmc" if "#lxh" in text else "?"),
         "nocard": "yes" if "no card present" in text else "no",
         "uboot": (re.search(r"U-Boot 2017\.09 \(([^)]*)\)", text) or [None, "?"])[1],
         "hash": "ok" if "ANDROID: Hash OK" in text else "-",
         "kernel": (re.search(r"Linux version (\S+)", text) or [None, "?"])[1]}
    return d


CHECK = ("echo CMD=$(grep -o 'androidboot.boot_devices=[^ ]*' /proc/cmdline) $(grep -o 'storagemedia=[^ ]*' /proc/cmdline | head -n 1); "
         "echo MMC=$(ls /sys/bus/mmc/devices | tr '\\n' ' '); "
         "echo EMMC_CARDS=$(ls /sys/devices/platform/ff870000.mmc/mmc_host/*/ 2>/dev/null | grep -c '^mmc'); "
                  f"echo ERRN=$(dmesg | grep -ciE '{ERR_RE}'); dmesg | grep -iE '{ERR_RE}' | head -n 3; "
         "echo DISK=$(grep ' mmcblk0 ' /proc/diskstats); "
         "echo DATA=$(mount | grep ' /data ' | cut -d' ' -f1,5); echo UP=$(cut -d' ' -f1 /proc/uptime)")


def trace(secs: int, tag: str) -> str:
    t = "/sys/kernel/tracing"
    adb("shell", f"echo 0 > {t}/tracing_on; echo > {t}/trace; echo 8192 > {t}/buffer_size_kb; "
                 f"echo 1 > {t}/events/mmc/mmc_request_start/enable; echo 1 > {t}/events/mmc/mmc_request_done/enable; "
                 f"echo 1 > {t}/tracing_on")
    time.sleep(secs)
    raw = adb("shell", f"echo 0 > {t}/tracing_on; cat {t}/trace; echo 0 > {t}/events/mmc/enable", timeout=120)
    path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_android_sd_mmctrace_{tag}.txt"
    path.write_text(raw, encoding="utf-8", newline="\n")
    ops: Counter[str] = Counter()
    blocks: Counter[str] = Counter()
    sbc = errs = 0
    for ln in raw.splitlines():
        if "mmc_request_start" in ln and "mmc0" in ln:
            op = re.search(r"cmd_opcode=(\d+)", ln)
            if op:
                ops[op.group(1)] += 1
                if re.search(r"sbc_opcode=23", ln):
                    sbc += 1
                b = re.search(r"blocks=(\d+)", ln)
                if b and op.group(1) in ("17", "18", "24", "25"):
                    n = int(b.group(1))
                    blocks["1" if n == 1 else "2-8" if n <= 8 else "9-64" if n <= 64 else ">64"] += 1
        elif "mmc_request_done" in ln and "mmc0" in ln:
            if re.search(r"cmd_err=-?[1-9]|data_err=-?[1-9]|sbc_err=-?[1-9]|stop_err=-?[1-9]", ln):
                errs += 1
    top = " ".join(f"CMD{k}={v}" for k, v in sorted(ops.items(), key=lambda kv: -kv[1]))
    return (f"trace {secs}s: {top or '（沒有 mmc0 事件）'}；CMD23(sbc)={sbc}；讀寫筆數依區塊 "
            f"{dict(blocks)}；錯誤={errs}；{path.name}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rounds", type=int, default=15)
    ap.add_argument("--cold", action="store_true", help="每輪都關機、請 Andrew 拔插 12V")
    ap.add_argument("--trace", type=int, default=0, help="開機完成後錄 mmc 命令幾秒（0 = 不錄）")
    ap.add_argument("--trace-every", type=int, default=5, help="每幾輪錄一次（第 1 輪一定錄）")
    ap.add_argument("--boot-timeout", type=float, default=240)
    ap.add_argument("--power-wait", type=float, default=1800)
    ap.add_argument("--start-off", action="store_true",
                    help="板子已經是 reboot -p 之後的關機狀態（上一次迴圈等不到上電而停）：第 1 輪不送 reboot -p，直接等插電")
    ap.add_argument("--card", default="SanDisk_android13")
    ap.add_argument("--board", default="rkb1", choices=["rkb1", "rkb2"],
                    help="rkb1＝COM4、rkb2＝COM99；adb 序號從 boards.json 讀（12-17 起 rkb2 的 Type-C 也接 PC）")
    a = ap.parse_args()
    global SERIAL, HUB_LOG
    SERIAL = board_serial(a.board)
    if a.board == "rkb2":
        HUB_LOG = LOG_DIR / "20261215_154411_hub_COM99_115200.log"

    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_android_sd_loop_{a.board}_{a.card}.txt"
    counts: Counter[str] = Counter()
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        def say(m: str) -> None:
            line = f"[{datetime.now():%H:%M:%S}] {a.board} {m}"
            print(line)
            log.write(line + "\n")
            log.flush()

        say(f"Android-from-SD 測試：{a.card}，{a.rounds} 輪，{'冷開機' if a.cold else '熱重開'}，trace={a.trace}s")
        if not a.start_off and not adb_online():
            say("adb 沒有連上（要先開在卡上的 Android），停止")
            return 1
        for i in range(1, a.rounds + 1):
            off = hub_size()
            if a.cold:
                if a.start_off and i == 1:
                    say(f"第 {i} 輪：板子已經關機（--start-off），請 Andrew 拔 {a.board} 的 12V、等 5 秒、插回（卡不要動）")
                else:
                    adb("shell", "reboot -p", timeout=20)
                    if not wait_hub(off, r"reboot: Power down", 60):
                        say("60 秒內沒看到 reboot: Power down，停止（先不要拔電）")
                        break
                    say(f"第 {i} 輪：看到 reboot: Power down，請 Andrew 拔 {a.board} 的 12V、等 5 秒、插回（卡不要動）")
                off = hub_size()
                if not wait_hub(off, r"DDR [0-9a-f]+ typ", a.power_wait):
                    say("等不到上電，停止")
                    break
            else:
                restarted = False
                for k in range(3):  # 12-18 rkb1：開機完成後不久 adb 會短暫沒反應，reboot 沒送到；30 s 沒重開就再送
                    adb("reboot", timeout=20)
                    if wait_hub(off, r"DDR [0-9a-f]+ typ", 30 if k < 2 else 90):
                        restarted = True
                        break
                    say(f"第 {i} 輪：送 adb reboot 後沒看到重開（第 {k + 1} 次），再送一次")
                if not restarted:
                    say(f"第 {i} 輪：adb reboot 送了 3 次都沒重開，停止")
                    break
            t = wait_boot(a.boot_timeout)
            text = hub_since(off)
            c = chain(text)
            if t is None:
                cls, note = ("M" if c["spl"] == "emmc" or c["nocard"] == "yes" else "X"), "等不到 boot_completed"
                chk = ""
            else:
                chk = adb("shell", CHECK)
                for _ in range(3):  # 12-18 第 2 輪：boot_completed 剛成立時 adb shell 回空白，被誤判成 M
                    if "CMD=" in chk:
                        break
                    time.sleep(5)
                    chk = adb("shell", CHECK)
                emmc = re.search(r"EMMC_CARDS=(\d+)", chk)
                errn = re.search(r"ERRN=(\d+)", chk)
                on_sd = "boot_devices=ff880000.mmc" in chk and c["spl"] == "card"
                if "CMD=" not in chk:
                    cls, note = "CHK?", "adb 檢查重試 3 次都沒有回應（開機鏈見後面）"
                elif emmc and emmc.group(1) != "0":
                    cls, note = "EMMC!", "卡上 Android 看得到 eMMC"
                    adb("shell", "reboot -p", timeout=20)
                elif not on_sd:
                    cls, note = "M", "開的不是卡上的 Android"
                elif "mmc0:" not in chk or re.search(r"removed|I/O error", chk):
                    cls, note = "E", "卡掉了／不回"
                elif errn and errn.group(1) != "0":
                    cls, note = "DA-resp", f"dmesg 有 {errn.group(1)} 行 mmc 錯誤"
                else:
                    cls, note = "DA", f"開機完成 {t:.0f} s"
            counts[cls] += 1
            body = "\n".join("  " + ln for ln in chk.splitlines() if ln.strip())
            say(f"第 {i:2d} 輪：{cls} {note}；SPL={c['spl']} nocard={c['nocard']} U-Boot={c['uboot']} "
                f"hash={c['hash']} kernel={c['kernel']}\n{body}")
            if cls == "EMMC!":
                say("看得到 eMMC，已送 reboot -p，停止")
                break
            if a.trace and cls.startswith("DA") and (i == 1 or i % a.trace_every == 0 or i == a.rounds):
                say("  " + trace(a.trace, f"r{i}"))
        say("統計：" + "、".join(f"{k}={v}" for k, v in counts.items()))
    print(f"[INFO] log -> {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
