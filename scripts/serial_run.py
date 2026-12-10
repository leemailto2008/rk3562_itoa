# wk_claude/scripts/serial_run.py
"""在板子的串口 shell 跑一條（可能很久的）指令，等它結束並回報 exit code。

和 uart_capture.py 的差別：這支會等指令真的跑完（用結束標記判斷），適合製卡這種要好幾分鐘的動作。
動手前先比對板子身分（boards.json 的暱稱）。輸出同時寫到 logs/。

用法：
  python serial_run.py --board rkb1 --timeout 1500 "rk_mkbootcard write --dev sda --confirm sda-123"
  python serial_run.py --board rkb2 --port socket://127.0.0.1:7010 "uptime"
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

import serial

from rkb_wifi_link import Console, serial_of

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
DEFAULT_PORT = {"rkb1": "socket://127.0.0.1:7000", "rkb2": "socket://127.0.0.1:7010"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", required=True, help="boards.json 裡的暱稱，例如 rkb1")
    ap.add_argument("--port", default=None, help="預設依暱稱走對應的 hub 互動埠")
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--tag", default="serial_run")
    ap.add_argument("cmd")
    args = ap.parse_args()

    port = args.port or DEFAULT_PORT.get(args.board)
    if not port:
        print(f"[ERR] 不知道 {args.board} 的串口，請用 --port 指定")
        return 2
    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_{args.tag}_{args.board}.log"
    with log_path.open("w", encoding="utf-8") as log:
        print(f"[INFO] {args.board} via {port}; log -> {log_path}")
        try:
            c = Console(args.board, port, log, secret="\x00no-secret\x00")
            c.identify(serial_of(args.board))
            out = c.run(f'{args.cmd}; echo "RC""=$?"', args.timeout)
        except (TimeoutError, RuntimeError, ValueError, serial.SerialException) as e:
            print(f"\n[ERR] {e}")
            return 3
    m = re.search(r"^RC=(\d+)\r?$", out, re.M)
    rc = int(m.group(1)) if m else 4
    print(f"\n[INFO] 板端 exit code = {rc}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
