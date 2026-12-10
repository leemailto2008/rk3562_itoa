# wk_claude/scripts/board_id.py
"""辨識目前接上的是哪一塊 RK3562 板子（暱稱 rkb1、rkb2…），全程唯讀。

比對主鍵：cpu_serial（SoC OTP 序號）。它燒在晶片裡，換 TF 卡、重刷系統都不會變；
Debian 與 Android 的 /proc/cpuinfo `Serial` 都讀得到，也等於 adb 的 serial。
輔助欄位：eMMC CID（ff870000 控制器，焊在板上）、eth0 / wlan0 MAC。

用法：
  python board_id.py                         # 經串口 hub（socket://127.0.0.1:7000）問板子
  python board_id.py --port COM7             # 直接開另一個 COM 埠
  python board_id.py --adb                   # 板子在 Android、Type-C 接著時改用 adb
  python board_id.py --register rkb2         # 把目前這塊板子登記成 rkb2

限制：板子要停在 Linux shell（Debian 或 Android）。停在 U-Boot `=>` 時讀不到。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "boards.json"
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"

# 一行唯讀指令；eMMC 以控制器位址 ff870000 定位（Debian 是 mmcblk0、Android 是 mmcblk2，編號不可靠）
QUERY = (
    "echo \"BID cpu=$(grep -i '^serial' /proc/cpuinfo | tr -d ' \\t' | cut -d: -f2)"
    " emmc=$(cat /sys/devices/platform/ff870000.mmc/mmc_host/mmc*/mmc*/cid 2>/dev/null)"
    " eth0=$(cat /sys/class/net/eth0/address 2>/dev/null)"
    " wlan0=$(cat /sys/class/net/wlan0/address 2>/dev/null) END\""
)
ANSWER = re.compile(r"BID cpu=([0-9a-f]{8,32}) emmc=([0-9a-f]*) eth0=([0-9a-f:]*) wlan0=([0-9a-f:]*) END")
FIELDS = ("cpu_serial", "emmc_cid", "eth0_mac", "wlan0_mac")


def parse(text: str) -> dict[str, str] | None:
    m = ANSWER.search(text)
    return dict(zip(FIELDS, m.groups())) if m else None


def query_serial(port: str, timeout: float) -> dict[str, str] | None:
    # Rockchip FIQ debugger：串口 RX 出現連續的 f-i-q 會把 console 切到 debug>，送出前先擋
    if "fiq" in QUERY.lower():
        raise ValueError("指令含有 FIQ debugger 觸發字串")
    with serial.serial_for_url(port, baudrate=115200, timeout=0.2) as s:
        s.write(b"\r")
        time.sleep(0.3)
        s.reset_input_buffer()
        s.write(QUERY.encode() + b"\r")
        buf, t0 = "", time.monotonic()
        while time.monotonic() - t0 < timeout:
            buf += s.read(4096).decode("utf-8", errors="replace")
            got = parse(buf)
            if got:
                return got
        if "=>" in buf or "Unknown command" in buf:
            print("[ERR] 板子停在 U-Boot，請先開進 Debian 或 Android 再辨識")
        return None


def query_adb() -> dict[str, str] | None:
    try:
        out = subprocess.run([str(ADB), "shell", QUERY], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"[ERR] adb 執行失敗：{e}")
        return None
    return parse(out.stdout)


def load() -> dict:
    return json.loads(REGISTRY.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="socket://127.0.0.1:7000", help="串口或 hub（預設走 hub 互動埠）")
    ap.add_argument("--adb", action="store_true", help="改用 adb（板子在 Android 且 Type-C 接著）")
    ap.add_argument("--timeout", type=float, default=6.0)
    ap.add_argument("--register", metavar="NICKNAME", help="把目前這塊板子登記成這個暱稱")
    args = ap.parse_args()

    got = query_adb() if args.adb else query_serial(args.port, args.timeout)
    if not got:
        print("[ERR] 讀不到板子身分（沒回應，或不在 Linux shell）")
        return 2
    reg = load()
    boards: list[dict] = reg["boards"]
    hit = next((b for b in boards if b["cpu_serial"] == got["cpu_serial"]), None)

    for k in FIELDS:
        print(f"  {k:<11}= {got[k] or '(讀不到)'}")

    if args.register:
        if hit:
            print(f"[ERR] 這塊板子已登記為 {hit['nickname']}，不重複登記")
            return 1
        if any(b["nickname"] == args.register for b in boards):
            print(f"[ERR] 暱稱 {args.register} 已被另一塊板子使用")
            return 1
        boards.append({"nickname": args.register, "desc": "", **got,
                       "registered": date.today().isoformat(), "note": ""})
        REGISTRY.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[OK] 已登記為 {args.register} -> {REGISTRY}")
        return 0

    if not hit:
        print("[未登記] 這塊板子不在 boards.json；確認後用 --register <暱稱> 登記")
        return 1
    diff = [k for k in FIELDS[1:] if got[k] and hit.get(k) and got[k] != hit[k]]
    print(f"[板子] {hit['nickname']}  {hit.get('desc', '')}")
    if diff:
        print(f"[WARN] cpu_serial 相符，但這些欄位和登記值不同：{diff}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
