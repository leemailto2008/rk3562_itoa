# wk_claude/scripts/start_card_level.py
"""在 rkb1（或 --board rkb2）上對卡槽裡的卡啟動 sd_card_level.sh（一張卡、一級輸出延遲的整套量測）。

經 Type-C adb 做四件事：
  1. 確認連到的是 rkb1，而且是從卡槽的卡（mmcblk1）開機、卡名符合預期（預設是 boards.json 的 card_name）。
  2. 把 tools/ 下的四支量測腳本推到板子的 /root/sdtest/，比對 sha256。
  3. 在卡上的 /etc/rk_bootcard_info 補一行 card_label=… delay_level=…（已經有就不重複寫）。
  4. 在背景啟動量測。結果在板子的 /dev/shm/card_level.txt，用 wait_card_level.py 等它跑完並收回來。

寫入的只有卡上 rootfs 的 /root/sdtest/ 與 /etc/rk_bootcard_info，以及量測腳本自己寫的卡上未分配區域；不碰 eMMC。

用法：python start_card_level.py --card 3 --level 4 [--made-at 2026-12-08T18:3] [--gib 4] [--high "0x4006:71.4 0x0007:74.25"] [--steps period,fine,read,freq]
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

from boardreg import board_serial, card_name  # noqa: E402  (boards.json，不進 git)

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"
RKB1 = board_serial("rkb1")
TOOLS = ("sd_card_level.sh", "sd_phase_sweep.sh", "sd_hs_check.sh", "sd_fail_probe.sh")
DEST = "/root/sdtest"
BOARD = {"name": "rkb1", "serial": RKB1}   # --board 會換掉


def run(args: list[str], timeout: float = 60) -> str:
    try:
        r = subprocess.run([str(ADB), "-s", BOARD["serial"], *args], capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"[adb] {e}"
    return (r.stdout + r.stderr).decode("utf-8", "replace").replace("\r", "").strip()


def sh(cmd: str, timeout: float = 60) -> str:
    return run(["shell", cmd], timeout)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", default="rkb1", help="boards.json 的暱稱：rkb1 或 rkb2")
    ap.add_argument("--card", required=True, help="卡上的標記，例如 3")
    ap.add_argument("--level", required=True, help="輸出延遲第幾級，例如 4")
    ap.add_argument("--gib", type=int, default=4)
    ap.add_argument("--steps", default="period,fine,read,period2,freq")
    ap.add_argument("--high", default="", help="66 MHz 以上要加掃的頻率，格式 clksel:MHz，空白隔開")
    ap.add_argument("--expect-name", default="", help="卡槽裡的卡應該回報的名稱，沒給就用 boards.json 的 card_name")
    ap.add_argument("--made-at", default="", help="這張卡 made_at 應該有的開頭，逗號隔開可列多個，例如 2026-12-08T18:3,2026-12-08T18:4；對不上就不啟動")
    args = ap.parse_args()
    args.expect_name = args.expect_name or card_name()
    BOARD.update(name=args.board, serial=board_serial(args.board))

    serial = sh("cat /proc/cpuinfo | grep -i '^Serial' | tr -d ' \\t' | cut -d: -f2")
    if serial != BOARD["serial"]:
        print(f"[ERR] adb 連到的不是 {args.board}（讀到 {serial!r}）")
        return 1
    name = sh("cat /sys/block/mmcblk1/device/name")
    rootdev = sh("findmnt -no SOURCE /")
    running = sh("pgrep -f '[s]d_card_level.sh' | head -n 1")   # 方括號讓這條命令自己不會被比對到
    print(f"{args.board} 卡槽的卡：{name}，rootfs 在 {rootdev}")
    if name != args.expect_name or not rootdev.startswith("/dev/mmcblk1"):
        print(f"[ERR] 卡槽裡不是預期的卡（要 {args.expect_name}，而且要從卡槽開機）。沒有啟動量測。")
        return 1
    made = sh("sed -n 's/^made_at=//p' /etc/rk_bootcard_info | head -n 1")
    # 讀卡機沒插卡時 /dev/sda 仍然存在，只是容量為 0，所以看容量
    usb = sh("s=$(cat /sys/block/sda/size 2>/dev/null); [ \"${s:-0}\" -gt 0 ] && echo \"sda ${s} sectors\"")
    print(f"卡的 made_at：{made or '（沒有紀錄）'}；USB 讀卡機：{'有卡 ' + usb if usb else '沒有卡'}")
    if args.made_at and not any(made.startswith(x) for x in args.made_at.split(",") if x):
        print(f"[ERR] made_at 對不上（要以 {args.made_at} 開頭）。卡槽裡可能不是 {args.card} 號卡。沒有啟動量測。")
        return 1
    if running:
        print(f"[ERR] 板子上已經有 sd_card_level.sh 在跑（pid {running}）。沒有重複啟動。")
        return 1

    sh(f"mkdir -p {DEST}")
    for t in TOOLS:
        src = ROOT / "tools" / t
        want = hashlib.sha256(src.read_bytes()).hexdigest()
        out = run(["push", str(src), f"{DEST}/{t}"])
        got = sh(f"sha256sum {DEST}/{t} | cut -d' ' -f1")
        if got != want:
            print(f"[ERR] {t} 推上去之後 sha256 不符：{out}")
            return 1
        print(f"  {t} {want[:16]} OK")

    label = f"card_label=newfw_card{args.card} delay_level={args.level}"
    sh(f"grep -q -F '{label}' /etc/rk_bootcard_info || echo '{label} labelled_at='$(date +%F_%T) >> /etc/rk_bootcard_info; sync")
    print("卡上的紀錄：")
    print("  " + sh("cat /etc/rk_bootcard_info").replace("\n", "\n  "))

    tag = f"card{args.card}_L{args.level}_{args.board}"
    env = f"HIGH='{args.high}' " if args.high else ""
    sh(f"cd {DEST} && {env}nohup setsid bash sd_card_level.sh {tag} {args.gib} {args.steps} > /dev/null 2>&1 < /dev/null &", 20)
    print(f"已啟動：{tag}，連續讀 {args.gib} GiB，步驟 {args.steps}，66 MHz 以上加掃：{args.high or '無'}")
    print("  " + sh("sleep 3; head -c 300 /dev/shm/card_level.txt"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
