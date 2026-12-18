#!/usr/bin/env python3
# wk_claude/scripts/android_sd_loop_serial.py
"""沒有 adb 的板子（rkb2，Type-C 沒接 PC）：從串口 hub 測「從 TF 卡開 Android」，全程不寫卡（只有 Android 正常使用和
--stress 的 /data 小檔讀寫）。判讀和 android_sd_loop.py 相同，指令改走 console（console_builtin.run）。

子功能：
  --rounds N      熱重開 N 輪（console 送 reboot），每輪查開機鏈、cmdline、mmc 裝置、/data 掛載、dmesg 錯誤；
                  第 1 輪和每 --trace-every 輪錄 --trace 秒 mmc 命令，在板子上數 CMD 次數（原始 trace 留在
                  /data/local/tmp/mmctrace_rN.txt）。
  --stress 分鐘   在 /data/local/tmp 做 4 KiB 隨機小寫入加 fsync（dd conv=fsync），同時錄 mmc 命令，
                  結束後回報每筆耗時分布和 mmc 錯誤。
用法：
  python android_sd_loop_serial.py --board rkb2 --rounds 15 --trace 60
  python android_sd_loop_serial.py --board rkb2 --stress 10
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import console_builtin
from android_sd_loop import CARD_SPL, ERR_RE, board_serial, chain

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
BOARDS = {"rkb2": ("socket://127.0.0.1:7010", LOG_DIR / "20261215_154411_hub_COM99_115200.log", "rkb2"),
          "rkb1": ("socket://127.0.0.1:7000", LOG_DIR / "20261210_175842_hub_COM4_115200.log", "rkb1")}
T = "/sys/kernel/tracing"
OPS = ("17", "18", "24", "25", "13", "32", "33", "38", "23", "12")


class Board:
    def __init__(self, name: str) -> None:
        self.port, self.hub, nick = BOARDS[name]
        self.serial = board_serial(nick)  # 從 boards.json 讀，不寫進程式
        self.name = name

    def sh(self, cmd: str, timeout: float = 60) -> str:
        try:
            return console_builtin.run(self.port, "echo 1 > /proc/sys/kernel/printk; " + cmd, timeout)
        except Exception as e:  # noqa: BLE001 — 串口逾時或 hub 斷線都要繼續判讀
            return f"CONSOLE_ERROR {e}"

    def hub_size(self) -> int:
        return self.hub.stat().st_size

    def since(self, off: int) -> str:
        with self.hub.open("rb") as f:
            f.seek(off)
            return f.read().replace(b"\0", b"").decode("utf-8", "replace")

    def wait_hub(self, off: int, pattern: str, secs: float) -> bool:
        end = time.time() + secs
        while time.time() < end:
            if re.search(pattern, self.since(off)):
                return True
            time.sleep(1)
        return False

    def wait_boot(self, secs: float) -> float | None:
        t0 = time.time()
        while time.time() - t0 < secs:
            out = self.sh("echo BOOTDONE=$(getprop sys.boot_completed)X", 15)
            if "BOOTDONE=1X" in out:
                return time.time() - t0
            time.sleep(5)
        return None


CHECK = ("echo SER=$(getprop ro.boot.serialno); "
         "echo CMD=$(grep -o 'androidboot.boot_devices=[^ ]*' /proc/cmdline); "
         "echo MMC=$(ls /sys/bus/mmc/devices | tr '\\n' ' '); "
         "echo EMMC_CARDS=$(ls /sys/devices/platform/ff870000.mmc/mmc_host/*/ 2>/dev/null | grep -c '^mmc'); "
         f"echo ERRN=$(dmesg | grep -ciE '{ERR_RE}'); dmesg | grep -iE '{ERR_RE}' | head -n 3; "
         "echo DISK=$(grep ' mmcblk0 ' /proc/diskstats); "
         "echo DISC=$(mount | grep ' /data ' | tr ',' '\\n' | grep -c '^nodiscard'); echo UP=$(cut -d' ' -f1 /proc/uptime)")


def out_only(text: str) -> str:
    """console 會回顯指令本身（指令裡就有 removed、I/O error 這些字），判讀前去掉回顯行。"""
    return "\n".join(ln for ln in text.splitlines() if "grep" not in ln and "echo" not in ln and "CB_END" not in ln)


def trace_on_board(b: Board, secs: int, tag: str, work: str = "") -> str:
    b.sh(f"echo 0 > {T}/tracing_on; echo > {T}/trace; echo 16384 > {T}/buffer_size_kb; "
         f"echo 1 > {T}/events/mmc/mmc_request_start/enable; echo 1 > {T}/events/mmc/mmc_request_done/enable; "
         f"echo 1 > {T}/tracing_on")
    if work:
        b.sh(work, secs + 120)
    else:
        time.sleep(secs)
    f = f"/data/local/tmp/mmctrace_{tag}.txt"
    counts = " ".join(f"c{o}=$(grep -c 'mmc_request_start: mmc0.*cmd_opcode={o} ' {f})" for o in OPS)
    out = b.sh(f"echo 0 > {T}/tracing_on; cat {T}/trace > {f}; echo 0 > {T}/events/mmc/enable; "
               f"echo TR {counts} ERR=$(grep -cE 'mmc_request_done: mmc0.*(cmd_err=-[1-9]|data_err=-[1-9]|sbc_err=-[1-9]|stop_err=-[1-9])' {f}) "
               f"SBC=$(grep -c 'mmc_request_start: mmc0.*sbc_opcode=23' {f}) LOST=$(grep -c LOST {f})", 120)
    m = re.search(r"TR (c17=\d+.*?LOST=\d+)", out)
    return (m.group(1) if m else "（讀不到 trace 統計）") + f"；原始 trace 在板子 {f}"


def stress(b: Board, minutes: int, say) -> None:
    # 4 KiB 隨機位置覆寫（128 MiB 檔案內，$RANDOM 0–32767 個 4 KiB 區塊），每筆 conv=fsync。
    # 計時用 /proc/uptime（1/100 秒）：Android mksh 只有 32 位元算術，date +%s%N 相減會溢位。
    r = "/data/local/tmp/stress_result.txt"
    work = (f"f=/data/local/tmp/stress.bin; r={r}; : > $r; "
            "dd if=/dev/zero of=$f bs=1m count=128 conv=fsync 2>/dev/null; "
            "i=0; slow=0; slow1s=0; max=0; tot=0; read u _ < /proc/uptime; "
            f"end=$((${{u%.*}} + {minutes * 60})); "
            "while :; do read u _ < /proc/uptime; [ ${u%.*} -ge $end ] && break; "
            "s=${u%.*}${u#*.}; o=$RANDOM; "
            "dd if=/dev/urandom of=$f bs=4k count=1 seek=$o conv=notrunc,fsync 2>/dev/null; "
            "read u _ < /proc/uptime; e=${u%.*}${u#*.}; d=$(((e - s) * 10)); i=$((i + 1)); tot=$((tot + d)); "
            "[ $d -gt $max ] && max=$d; [ $d -gt 100 ] && slow=$((slow + 1)); "
            "[ $d -gt 1000 ] && { slow1s=$((slow1s + 1)); echo SLOW_MS=$d at=$i >> $r; }; done; "
            "echo STRESS_DONE n=$i avg_ms=$((tot / i)) max_ms=$max over100ms=$slow over1s=$slow1s >> $r; rm -f $f")
    say(f"stress {minutes} 分鐘開始（4 KiB 隨機覆寫＋fsync，計時解析度 10 ms）")
    s = trace_on_board(b, minutes * 60, f"stress{minutes}m", work)
    res = b.sh(f"grep -E 'STRESS_DONE|SLOW_MS' {r} | tail -n 12")
    chk = b.sh(CHECK)
    say(f"stress 結束：{s}\n"
        + "\n".join("  " + ln for ln in res.splitlines() if ln.startswith(("STRESS_DONE", "SLOW_MS")))
        + "\n" + "\n".join("  " + ln for ln in chk.splitlines() if re.match(r"(ERRN|DISK|DISC|MMC)=", ln)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", default="rkb2", choices=list(BOARDS))
    ap.add_argument("--rounds", type=int, default=0)
    ap.add_argument("--trace", type=int, default=60)
    ap.add_argument("--trace-every", type=int, default=5)
    ap.add_argument("--stress", type=int, default=0, help="小寫入＋fsync 壓力測試幾分鐘")
    ap.add_argument("--card", default="卡1fx7_android13_nodiscard")
    a = ap.parse_args()
    b = Board(a.board)
    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_android_sd_serial_{a.board}_{a.card}.txt"
    counts: Counter[str] = Counter()
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        def say(m: str) -> None:
            line = f"[{datetime.now():%H:%M:%S}] {a.board} {m}"
            print(line)
            log.write(line + "\n")
            log.flush()

        first = b.sh(CHECK)
        if b.serial not in first:
            say(f"串口上的板子序號對不上（要 {b.serial}），停止：\n{first[-400:]}")
            return 1
        say(f"開始：{a.card}，熱重開 {a.rounds} 輪，stress {a.stress} 分鐘")
        for i in range(1, a.rounds + 1):
            off = b.hub_size()
            b.sh("reboot", 10)
            if not b.wait_hub(off, r"DDR [0-9a-f]+ typ", 90):
                say(f"第 {i} 輪：送 reboot 後 90 秒沒看到重開，停止")
                break
            t = b.wait_boot(300)
            c = chain(b.since(off))
            if t is None:
                cls, note, chk = ("M" if c["spl"] != "card" or c["nocard"] == "yes" else "X"), "等不到 boot_completed", ""
            else:
                chk = b.sh(CHECK)
                emmc = re.search(r"EMMC_CARDS=(\d+)", chk)
                errn = re.search(r"ERRN=(\d+)", chk)
                if emmc and emmc.group(1) != "0":
                    cls, note = "EMMC!", "看得到 eMMC"
                    b.sh("reboot -p", 10)
                elif "boot_devices=ff880000.mmc" not in chk or c["spl"] != "card":
                    cls, note = "M", "不是卡上的 Android"
                elif "MMC=mmc0:" not in chk or re.search(r"removed|I/O error", out_only(chk)):
                    cls, note = "E", "卡掉了／不回"
                elif errn and errn.group(1) != "0":
                    cls, note = "DA-resp", f"dmesg 有 {errn.group(1)} 行 mmc 錯誤"
                else:
                    cls, note = "DA", f"開機完成約 {t:.0f} s（含輪詢間隔）"
            counts[cls] += 1
            body = "\n".join("  " + ln for ln in chk.splitlines() if re.match(r"(ERRN|DISK|DISC|MMC|EMMC_CARDS)=", ln))
            say(f"第 {i:2d} 輪：{cls} {note}；SPL={c['spl']} nocard={c['nocard']} U-Boot={c['uboot']} hash={c['hash']}\n{body}")
            if cls == "EMMC!":
                break
            if a.trace and cls.startswith("DA") and (i == 1 or i % a.trace_every == 0 or i == a.rounds):
                say("  trace: " + trace_on_board(b, a.trace, f"r{i}"))
        if a.rounds:
            say("統計：" + "、".join(f"{k}={v}" for k, v in counts.items()))
        if a.stress:
            stress(b, a.stress, say)
    print(f"[INFO] log -> {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
