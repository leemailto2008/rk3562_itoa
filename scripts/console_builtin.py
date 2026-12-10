# wk_claude/scripts/console_builtin.py
"""卡壞掉、外部指令都 exec 不了時，從串口 hub 用 bash 內建指令查板子。

只送一行指令，等結束標記，印出（並可存檔）中間的輸出。不做身分比對（identify 要外部指令）。
指令裡不能有連續的 f-i-q 三個字母（會切進 FIQ debugger）。

用法：
  python console_builtin.py --port socket://127.0.0.1:7000 --timeout 60 --out ../logs/x.txt 'echo /sys/bus/mmc/devices/*'
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

MARK = "CB_END_MARK"


def run(port: str, cmd: str, timeout: float) -> str:
    if "fiq" in cmd.lower():
        raise ValueError("指令裡有 f-i-q 連續三個字母，不送")
    s = serial.serial_for_url(port, timeout=0.5)
    try:
        s.reset_input_buffer()
        s.write(b"\x03")          # 清掉輸入列上的殘字
        time.sleep(0.3)
        s.read(65536)
        body = cmd.rstrip().rstrip(";")
        # 以 & 結尾時不能再接 ";"（bash 會報「; 附近有語法錯誤」，整行都不執行）
        sep = " " if body.endswith("&") else "; "
        line = f'{body}{sep}echo "CB_END""_MARK rc=$?"\n'
        s.write(line.encode("utf-8"))
        buf = b""
        t0 = time.time()
        while time.time() - t0 < timeout:
            buf += s.read(65536)
            text = buf.decode("utf-8", "replace")
            if MARK + " rc=" in text:
                time.sleep(0.3)
                buf += s.read(65536)
                break
        return buf.decode("utf-8", "replace").replace("\r", "")
    finally:
        s.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="socket://127.0.0.1:7000")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("cmd")
    args = ap.parse_args()
    try:
        text = run(args.port, args.cmd, args.timeout)
    except (ValueError, serial.SerialException) as e:
        print(f"[ERR] {e}")
        return 2
    if args.out:
        args.out.write_text(text, encoding="utf-8", newline="\n")
        print(f"[saved] {args.out} {len(text.splitlines())} 行")
    else:
        print(text)
    return 0 if MARK + " rc=" in text else 3


if __name__ == "__main__":
    raise SystemExit(main())
