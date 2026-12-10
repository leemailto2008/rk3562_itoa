# wk_claude/scripts/hub_capture.py
"""從 serial hub 的唯讀埠把串口輸出存成檔案（含 hub 連線時重播的最近內容）。

只讀，不對板子送任何字元。用來事後看開機訊息（SPL / U-Boot 有沒有認到卡）。
用法：python hub_capture.py <輸出檔> [--port 7001] [--seconds 5]
"""
from __future__ import annotations

import argparse
import socket
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--port", type=int, default=7001)
    ap.add_argument("--seconds", type=float, default=5.0)
    args = ap.parse_args()
    data = bytearray()
    try:
        with socket.create_connection(("127.0.0.1", args.port), timeout=5) as s:
            s.settimeout(0.5)
            t0 = time.time()
            while time.time() - t0 < args.seconds:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                data += chunk
    except OSError as e:
        print(f"[ERR] 連不上 hub 的 {args.port} 埠：{e}", file=sys.stderr)
        return 1
    args.out.write_bytes(bytes(data))
    print(f"[capture] {args.out} {len(data)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
