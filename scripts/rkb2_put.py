# wk_claude/scripts/rkb2_put.py
"""把電腦上的檔案經 rkb1 和 LAN 放到 rkb2（rkb2 跑卡上的 Debian、沒有 Type-C adb 時用）。

路徑：電腦 --adb push--> rkb1 /dev/shm/rkb2_put/ --HTTP 8000（只綁 192.168.62.1，最多 120 秒）--> rkb2 wget
     --> 比對 sha256 --> install 到目的路徑 --> sync。rkb2 的指令走串口 hub（預設 socket://127.0.0.1:7010）。
結束時關掉 rkb1 的 HTTP、刪掉暫存檔。

前提：rkb1 的 eth0 是 192.168.62.1（rkb-eth 設定檔，SanDisk 卡上有），兩塊板子 LAN 直連；rkb2 停在 root shell。

用法：python rkb2_put.py <本機檔案> <rkb2 上的目的路徑> [--mode 0755] [--port socket://127.0.0.1:7010]
例：  python rkb2_put.py ../tools/rk_bootinfo.sh /usr/local/sbin/rk_bootinfo --mode 0755
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from boardreg import board_serial  # noqa: E402
from console_builtin import run as console_run  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"
RKB1_IP = "192.168.62.1"
HTTP_PORT = 8000
STAGE = "/dev/shm/rkb2_put"


def adb(serial: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(ADB), "-s", serial, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, check=False)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path)
    ap.add_argument("dest", help="rkb2 上的絕對路徑")
    ap.add_argument("--mode", default="0644")
    ap.add_argument("--port", default="socket://127.0.0.1:7010", help="rkb2 的串口 hub（互動埠）")
    a = ap.parse_args()

    if not a.src.is_file():
        print(f"[ERR] 找不到 {a.src}")
        return 2
    if not a.dest.startswith("/"):
        print("[ERR] 目的路徑要是絕對路徑")
        return 2
    name = a.src.name
    if "fiq" in (name + a.dest).lower():
        print("[ERR] 檔名或路徑含有連續的 f-i-q，串口會切到 FIQ debugger，換個名字")
        return 2
    sha = hashlib.sha256(a.src.read_bytes()).hexdigest()
    rkb1 = board_serial("rkb1")

    # 1. 放到 rkb1 的 RAM
    adb(rkb1, "shell", f"mkdir -p {STAGE}")
    r = adb(rkb1, "push", str(a.src), f"{STAGE}/{name}")
    if r.returncode != 0:
        print(f"[ERR] adb push 到 rkb1 失敗：{r.stderr.strip()}")
        return 3
    # 2. rkb1 臨時 HTTP（120 秒自動結束）
    serve = (f"cd {STAGE} && (nohup setsid timeout 120 python3 -m http.server {HTTP_PORT} "
             f"--bind {RKB1_IP} >/dev/null 2>&1 </dev/null &); sleep 1; ss -ltn | grep -c ':{HTTP_PORT} '")
    if adb(rkb1, "shell", serve).stdout.strip() != "1":
        print("[ERR] rkb1 的 HTTP 沒起來（eth0 是 192.168.62.1 嗎？）")
        return 3
    try:
        # 3. rkb2 下載、比對、安裝
        tmp = f"/tmp/.rkb2_put_{name}"
        q = shlex.quote
        cmd = (f"wget -q -O {q(tmp)} http://{RKB1_IP}:{HTTP_PORT}/{q(name)} && "
               f"echo \"SHA\"\"=$(sha256sum {q(tmp)} | cut -d' ' -f1)\" && "
               f"mkdir -p {q(str(Path(a.dest).parent.as_posix()))} && "
               f"install -m {a.mode} {q(tmp)} {q(a.dest)} && rm -f {q(tmp)} && sync && echo \"PUT\"\"_OK\"")
        out = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", console_run(a.port, cmd, 60))  # 去掉 bash 的控制碼
        shas = [ln.split("=", 1)[1].strip() for ln in out.splitlines() if ln.startswith("SHA=")]
        got = shas[-1] if shas else ""
        if got != sha:
            print(f"[ERR] sha256 不符：本機 {sha[:16]}，rkb2 {got[:16] or '（沒收到）'}")
            return 4
        if not any(ln.strip() == "PUT_OK" for ln in out.splitlines()):
            print("[ERR] rkb2 安裝失敗：\n" + out[-800:])
            return 4
        print(f"[OK] {a.src} -> rkb2:{a.dest}（mode {a.mode}，sha256 {sha[:16]}…）")
        return 0
    finally:
        # 4. 收拾 rkb1（pattern 用 [h] 避免 pkill 打到自己的 shell）
        adb(rkb1, "shell", f"pkill -f '[h]ttp.server {HTTP_PORT}'; rm -rf {STAGE}")


if __name__ == "__main__":
    raise SystemExit(main())
