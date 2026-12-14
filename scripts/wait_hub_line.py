# wk_claude/scripts/wait_hub_line.py
"""盯串口 hub 的 log 檔，等某個字串（regex）在「現在之後」出現就結束。不送任何字到板子。

例：等 rkb1 讀卡機插進新卡（kernel 會印 sda: sda1 …）
  python wait_hub_line.py --log ../logs/20261210_175842_hub_COM4_115200.log --pattern "sda: sda1" --limit 1800
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--pattern", required=True)
    ap.add_argument("--limit", type=int, default=1800)
    args = ap.parse_args()
    rx = re.compile(args.pattern)
    pos = args.log.stat().st_size
    t0 = time.time()
    print(f"[{datetime.now():%H:%M:%S}] 等 {args.log.name} 出現 /{args.pattern}/（最多 {args.limit} 秒）")
    while time.time() - t0 < args.limit:
        size = args.log.stat().st_size
        if size > pos:
            with args.log.open("rb") as f:
                f.seek(pos)
                chunk = f.read(size - pos)
            pos = size
            for line in chunk.decode("utf-8", "replace").splitlines():
                if rx.search(line):
                    print(f"[{datetime.now():%H:%M:%S}] 出現：{line.strip()}")
                    return 0
        time.sleep(2)
    print(f"[{datetime.now():%H:%M:%S}] 等到時限，沒有出現")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
