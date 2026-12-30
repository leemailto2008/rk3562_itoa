# wk_claude/scripts/start_reinit.py
"""在 rkb1（或 --board rkb2）上對卡槽裡的卡啟動 sd_reinit.py（不斷電重新初始化測試，cosim note 3287 第 3 節、3307）。

經 Type-C adb：
  1. 確認是 rkb1、從卡槽的卡開機、卡名符合、made_at 符合、沒有其他量測在跑、卡在 50 MHz High-Speed。
  2. 把 tools/sd_reinit.py 推到 /root/sdtest/、比對 sha256，再複製到 /dev/shm/ 從記憶體執行。
  3. 背景啟動。結果在板子的 /dev/shm/reinit.txt（最後一行 REINIT_DONE），用 wait_card_level.py
     --remote /dev/shm/reinit.txt --done-line REINIT_DONE 收回。卡如果停住，adb 可能進不去，看串口 hub 的 REINIT 行。

--only-cmd13：只送 CMD13（查狀態，不改卡的狀態）驗證 ioctl 結構，不做測試。

用法：python start_reinit.py --made-at 2026-12-09T12:4 [--cycles 3] [--only-cmd13]
"""
from __future__ import annotations

import argparse
import hashlib
import sys

from boardreg import card_name
from start_card_level import BOARD, ROOT, board_serial, run, sh

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEST = "/root/sdtest"
TOOL = "sd_reinit.py"

CMD13_ONLY = (
    "import fcntl,os,struct;"
    "d=os.path.basename(os.path.realpath('/sys/block/mmcblk1/device'));rca=int(d.split(':')[1],16);"
    "fd=os.open('/dev/mmcblk1',os.O_RDWR);F='<iiII4I8IQ';"
    "b=bytearray(struct.pack(F,0,0,13,rca<<16,0,0,0,0,0x15,0,0,0,0,0,0,0,0));"
    "fcntl.ioctl(fd,0xC048B300,b,True);r=struct.unpack(F,bytes(b));"
    "print('CMD13 rca=0x%04x resp=0x%08x state=%d' % (rca, r[4], (r[4]>>9)&15))"
)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", default="rkb1", help="boards.json 的暱稱：rkb1 或 rkb2")
    ap.add_argument("--expect-name", default="", help="沒給就用 boards.json 的 card_name")
    ap.add_argument("--made-at", default="", help="made_at 應該有的開頭，逗號隔開；對不上就不啟動")
    ap.add_argument("--cycles", type=int, default=3)
    ap.add_argument("--only-cmd13", action="store_true")
    args = ap.parse_args()
    args.expect_name = args.expect_name or card_name()
    BOARD.update(name=args.board, serial=board_serial(args.board))

    serial = sh("cat /proc/cpuinfo | grep -i '^Serial' | tr -d ' \\t' | cut -d: -f2")
    if serial != BOARD["serial"]:
        print(f"[ERR] adb 連到的不是 {args.board}（讀到 {serial!r}）")
        return 1
    name = sh("cat /sys/block/mmcblk1/device/name")
    rootdev = sh("findmnt -no SOURCE /")
    made = sh("sed -n 's/^made_at=//p' /etc/rk_bootcard_info | head -n 1")
    label = sh("grep -o 'card_label=[^ ]* delay_level=[^ ]*' /etc/rk_bootcard_info | tail -n 1")
    busy = sh("pgrep -af '[s]d_card_level.sh|[s]d_phase_sweep|[s]d_hs_check|[s]d_fail_probe|[s]d_reinit|[r]k_mkbootcard' | head -n 3")
    ios = sh("grep -E '^(clock|timing spec)' /sys/kernel/debug/mmc1/ios | tr -s '\\t ' ' ' | tr '\\n' ';'")
    usb = sh("s=$(cat /sys/block/sda/size 2>/dev/null); [ \"${s:-0}\" -gt 0 ] && echo \"sda ${s} sectors\"")
    print(f"{args.board} 卡槽：{name}，rootfs {rootdev}，made_at {made or '-'}，{label or '沒有 card_label'}；ios {ios}；USB 讀卡機：{usb or '沒有卡'}")
    if name != args.expect_name or not rootdev.startswith("/dev/mmcblk1"):
        print(f"[ERR] 卡槽裡不是預期的卡（要 {args.expect_name}，而且要從卡槽開機）")
        return 1
    if args.made_at and not any(made.startswith(x) for x in args.made_at.split(",") if x):
        print(f"[ERR] made_at 對不上（要以 {args.made_at} 開頭）")
        return 1
    if busy:
        print(f"[ERR] 板子上還有量測或製卡在跑：{busy}")
        return 1
    if "50000000 Hz" not in ios or "sd high-speed" not in ios:
        print("[ERR] 卡不在 50 MHz High-Speed")
        return 1

    if args.only_cmd13:
        print(sh(f"python3 -c \"{CMD13_ONLY}\""))
        return 0

    src = ROOT / "tools" / TOOL
    want = hashlib.sha256(src.read_bytes()).hexdigest()
    sh(f"mkdir -p {DEST}")
    out = run(["push", str(src), f"{DEST}/{TOOL}"])
    got = sh(f"cp {DEST}/{TOOL} /dev/shm/{TOOL} && sha256sum /dev/shm/{TOOL} | cut -d' ' -f1")
    if got != want:
        print(f"[ERR] {TOOL} 推上去之後 sha256 不符：{out}")
        return 1
    print(f"  {TOOL} {want[:16]} OK（從 /dev/shm 執行）")
    sh(f"rm -f /dev/shm/reinit.txt; nohup setsid python3 /dev/shm/{TOOL} {args.cycles} > /dev/null 2>&1 < /dev/null &", 20)
    print(f"已啟動：{args.cycles} 輪")
    print("  " + sh("sleep 3; head -c 400 /dev/shm/reinit.txt"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
