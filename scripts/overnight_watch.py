# wk_claude/scripts/overnight_watch.py
"""過夜測試的監看與收檔：每隔一段時間向兩塊板子問一次 sd_overnight.sh 的進度，測試結束後把紀錄收回電腦。

  rkb1：經 Type-C adb。
  rkb2：經串口 hub（socket://127.0.0.1:7010），因為它沒有 adb 連線。
全程只讀板子上的紀錄檔，不改任何設定。板子沒回應時只記一行，繼續等下一次。

用法：python overnight_watch.py --until 06:25 [--every 900] [--boards rkb1,rkb2] [--tag 20261208_soak]
紀錄收到 logs/overnight_<tag>/<板子>/，監看紀錄寫到 logs/<tag>_overnight_watch.log。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import serial

from rkb_wifi_link import Console, serial_of

from boardreg import board_serial  # noqa: E402  (boards.json，不進 git)

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"
RKB1_ADB = board_serial("rkb1")
RKB2_PORT = "socket://127.0.0.1:7010"
STATUS = ('P=$(cat /root/sd_overnight/latest); echo "@@S $(grep temp= ${P}_minute.log | tail -n 1)"; '
          'echo "@@C $(tail -n 1 ${P}_cycles.log)"; [ -f ${P}_summary.txt ] && echo "@@D done"')
FILES = ("summary.txt", "cycles.log", "minute.log", "kmsg.log")
TAG = "untagged"  # main() 會依 --tag 設定


def adb_shell(cmd: str, timeout: float = 60) -> str:
    try:
        r = subprocess.run([str(ADB), "-s", RKB1_ADB, "shell", cmd], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, check=False)
        return r.stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"@@E adb: {e}"


def rkb2_shell(cmd: str, timeout: float = 60) -> str:
    """經串口跑一條指令。輸出混有 kernel 訊息，呼叫端只取 @@ 開頭的行。"""
    try:
        with (LOGS / f"{TAG}_overnight_watch_rkb2_serial.log").open("a", encoding="utf-8") as log:
            c = Console("rkb2", RKB2_PORT, log, secret="\x00none\x00")
            try:
                c.identify(serial_of("rkb2"))
                return c.run(cmd, timeout)
            finally:
                c.s.close()
    except (TimeoutError, RuntimeError, ValueError, OSError, serial.SerialException) as e:
        return f"@@E serial: {e}"


ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
RTW = re.compile(r"\r*\n?\[\s*\d+\.\d{6}\] RTW:[^\r\n]*\r*\n")


def marked(text: str) -> list[str]:
    # 串口輸出的第一行前面會帶終端機控制碼（例如關閉 bracketed paste），要先濾掉才比對得到行首的 @@
    # WiFi 驅動的 kernel 訊息（RTW: 開頭）會插進指令輸出的行中間，一併濾掉
    clean = RTW.sub("", ANSI.sub("", text)).replace("\r", "")
    return [m.group(1).strip() for m in re.finditer(r"^@@(\w .*)$", clean, re.M)]


def collect(out: Path, boards: list[str]) -> None:
    for board in boards:
        d = out / board
        d.mkdir(parents=True, exist_ok=True)
        for name in FILES:
            cmd = f"P=$(cat /root/sd_overnight/latest); sed 's/^/@@F /' ${{P}}_{name}"
            text = adb_shell(cmd, 120) if board == "rkb1" else rkb2_shell(cmd, 240)
            lines = [ln[2:] for ln in marked(text) if ln.startswith("F ")]
            (d / name).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
            print(f"[collect] {board}/{name}: {len(lines)} 行")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--until", required=True, help="最晚等到幾點幾分（HH:MM，跨日自動算明天）")
    ap.add_argument("--every", type=int, default=900, help="每隔幾秒問一次")
    ap.add_argument("--boards", default="rkb1,rkb2", help="要監看的板子，逗號分隔")
    ap.add_argument("--tag", default=None, help="這次測試的名稱，用在輸出資料夾與紀錄檔名；預設是今天日期")
    args = ap.parse_args()
    global TAG
    TAG = args.tag or f"{datetime.now():%Y%m%d}"
    boards = [b for b in args.boards.split(",") if b in ("rkb1", "rkb2")]
    if not boards:
        raise SystemExit("--boards 只接受 rkb1、rkb2")
    out = LOGS / f"overnight_{TAG}"
    if out.exists() and any(out.rglob("*.txt")):
        raise SystemExit(f"{out} 已經有收過的紀錄，請換一個 --tag，避免蓋掉")
    now = datetime.now()
    hh, mm = (int(x) for x in args.until.split(":"))
    deadline = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if deadline <= now:
        deadline += timedelta(days=1)
    watch_log = LOGS / f"{TAG}_overnight_watch.log"
    print(f"[watch] 開始，最晚等到 {deadline:%F %T}；紀錄 -> {watch_log}")

    while True:
        done = {}
        for board, fn in ((b, adb_shell if b == "rkb1" else rkb2_shell) for b in boards):
            lines = marked(fn(STATUS))
            done[board] = any(ln.startswith("D ") for ln in lines)
            stat = next((ln[2:] for ln in lines if ln.startswith("S ")), "")
            cyc = next((ln[2:] for ln in lines if ln.startswith("C ")), "")
            err = next((ln for ln in lines if ln.startswith("E ")), "")
            m = re.search(r"temp=(\d+).*data_err=(\d+) resets=(\d+) io_err=(\d+) ext4=(\d+) cycles=(\d+)", stat)
            brief = (f"temp={int(m.group(1)) / 1000:.1f}C data_err={m.group(2)} resets={m.group(3)} io_err={m.group(4)} "
                     f"ext4={m.group(5)} cycles={m.group(6)}") if m else (err or "沒有回應")
            line = f"[{datetime.now():%H:%M:%S}] {board} {'DONE ' if done[board] else ''}{brief} | {cyc[:90]}"
            print(line)
            with watch_log.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if all(done.values()) or datetime.now() >= deadline:
            break
        time.sleep(args.every)

    collect(out, boards)
    for board in boards:
        print(f"===== {board} summary")
        print((out / board / "summary.txt").read_text(encoding="utf-8"))
    print("[watch] 完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
