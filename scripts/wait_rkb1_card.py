# wk_claude/scripts/wait_rkb1_card.py
"""等 rkb1 重新開機，而且是從卡槽裡指定的那一種卡開起來。

換卡之後用：Andrew 把卡換好、12 V 重新插上，這支經 Type-C adb 每隔幾秒看一次，
等到「卡槽的卡名符合、rootfs 在卡槽的卡上、開機超過 25 秒」就結束（exit 0）。只讀，不改板子。
開起來的不是預期的狀態（例如掉到 eMMC 的 Android、卡名不對）會持續回報，到時限 exit 2。

用法：python wait_rkb1_card.py [--expect <卡名>] [--every 5] [--limit 1800] [--wait-reader]
--wait-reader：開好之後再等 USB 讀卡機插進卡才結束（檢查／修復讀卡機裡的卡時用）。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from boardreg import board_serial, card_name  # noqa: E402  (boards.json，不進 git)

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"
RKB1 = board_serial("rkb1")
BOARD = {"name": "rkb1", "serial": RKB1}   # --board 會換掉


def board_serial(nick: str) -> str:
    """boards.json 的暱稱 -> cpu serial（也是 adb serial）。"""
    import json
    reg = json.loads((ROOT / "boards.json").read_text(encoding="utf-8"))
    for b in reg["boards"]:
        if b["nickname"] == nick:
            return b["cpu_serial"]
    raise SystemExit(f"[ERR] boards.json 沒有 {nick}")
PROBE = ("echo name=$(cat /sys/block/mmcblk1/device/name 2>/dev/null) root=$(findmnt -no SOURCE / 2>/dev/null) "
         "up=$(cut -d. -f1 /proc/uptime) usb_sectors=$(cat /sys/block/sda/size 2>/dev/null) android=$(getprop ro.build.version.release 2>/dev/null)")
# 讀卡機沒插卡時 /dev/sda 仍然存在，只是容量為 0，所以回報的是容量（sectors）。


def adb(cmd: str, timeout: float = 15) -> str:
    try:
        r = subprocess.run([str(ADB), "-s", BOARD["serial"], "shell", cmd], capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"[adb] {e}"
    return r.stdout.decode("utf-8", "replace").replace("\r", "").strip()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", default="rkb1", help="boards.json 的暱稱：rkb1 或 rkb2")
    ap.add_argument("--expect", default="", help="沒給就用 boards.json 的 card_name")
    ap.add_argument("--every", type=int, default=5)
    ap.add_argument("--limit", type=int, default=1800)
    ap.add_argument("--wait-reader", action="store_true", help="開好之後再等 USB 讀卡機插進卡（容量 > 0）才結束")
    args = ap.parse_args()
    args.expect = args.expect or card_name()
    BOARD.update(name=args.board, serial=board_serial(args.board))
    t0 = time.time()
    last = ""
    while time.time() - t0 < args.limit:
        out = adb(PROBE)
        f = dict(kv.split("=", 1) for kv in out.split() if "=" in kv) if out.startswith("name=") else {}
        state = out[:120] if f else "板子沒有回應"
        key = (f.get("name", "") + "|" + f.get("root", "") + "|" + f.get("android", "")) if f else "down"
        if key != last:
            print(f"[{datetime.now():%H:%M:%S}] {state}")
            last = key
        if f and f.get("name") == args.expect and f.get("root", "").startswith("/dev/mmcblk1") and int(f.get("up") or 0) >= 25:
            if args.wait_reader and int(f.get("usb_sectors") or 0) == 0:
                if last != "booted":
                    print(f"[{datetime.now():%H:%M:%S}] {args.board} 已從 {args.expect} 開機，等讀卡機插卡…")
                    last = "booted"
                time.sleep(args.every)
                continue
            print(f"[{datetime.now():%H:%M:%S}] {args.board} 已從卡槽的 {args.expect} 卡開機，等了 {int(time.time() - t0)} 秒；USB 讀卡機：{'有卡' if int(f.get('usb_sectors') or 0) > 0 else '沒有卡'}")
            return 0
        time.sleep(args.every)
    print(f"[{datetime.now():%H:%M:%S}] 等到時限（{args.limit} 秒），沒有等到。最後狀態：{last}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
