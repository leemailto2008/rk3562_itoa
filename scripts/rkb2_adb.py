# wk_claude/scripts/rkb2_adb.py
"""讓電腦用 adb 連 rkb2 上的 Android（rkb2 沒接 Type-C、只有 LAN 接到 rkb1 時）。

路徑：電腦 adb 127.0.0.1:15555 --ssh -L--> rkb1（adb forward tcp:2222 -> rkb1:22）--LAN--> rkb2:5555（adbd TCP）

  up      1. 串口（hub 7010）確認 rkb2 在 Android，打開 TCP adb（setprop service.adb.tcp.port 5555，只在這次開機有效）
          2. 讀 rkb2 eth0 的 IP（rkb1 的 rkb-eth 用 DHCP 配發，通常 192.168.62.10）
          3. rkb1：adb forward tcp:2222 tcp:22；背景開 ssh -N -L 127.0.0.1:15555:<rkb2 IP>:5555
          4. adb connect 127.0.0.1:15555，比對 CPU serial 是不是 rkb2
  down    adb disconnect、關掉 ssh、移除 forward
  status  顯示 ssh 是否還在、adb 是否連著

前提：rkb1 開機卡上有 rkb-eth（192.168.62.1，DHCP）與電腦的公鑰（~/.ssh/id_ed25519）；SanDisk 那張有。
rkb2 每次重開後要重跑 up。之後用：adb -s 127.0.0.1:15555 shell ...
"""
from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from boardreg import board_serial  # noqa: E402
from console_builtin import run as console_run  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"
PIDFILE = ROOT / "tmp" / "rkb2_adb_ssh.pid"
KNOWN_HOSTS = ROOT / "tmp" / "known_hosts_rkb"   # rkb1 換卡後 host key 會變，不寫進使用者的 known_hosts
LOCAL_PORT, FWD_PORT = 15555, 2222
TARGET = f"127.0.0.1:{LOCAL_PORT}"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def adb(*args: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(ADB), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, check=False)


def ssh_alive() -> int | None:
    if not PIDFILE.exists():
        return None
    pid = int(PIDFILE.read_text().strip() or 0)
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", check=False)
    return pid if str(pid) in r.stdout else None


def cmd_up(port: str) -> int:
    out = ANSI.sub("", console_run(port, "getprop ro.build.version.release; getprop init.svc.adbd", 20))
    lines = [ln.strip() for ln in out.splitlines()]
    if not any(re.fullmatch(r"\d+(\.\d+)*", ln) for ln in lines):
        print("[ERR] rkb2 看起來不在 Android（沒有 ro.build.version.release）。Debian 時用 rkb2_put.py／串口。")
        return 2
    out = ANSI.sub("", console_run(
        port, "setprop service.adb.tcp.port 5555; stop adbd; start adbd; sleep 2; ip -4 addr show eth0", 30))
    m = re.search(r"inet (192\.168\.62\.\d+)/", out)
    if not m:
        print("[ERR] rkb2 的 eth0 沒有 192.168.62.x 位址（LAN 線、rkb1 的 rkb-eth？）")
        return 3
    ip2 = m.group(1)
    rkb1 = board_serial("rkb1")
    r = adb("-s", rkb1, "forward", f"tcp:{FWD_PORT}", "tcp:22")
    if r.returncode != 0:
        print(f"[ERR] rkb1 adb forward 失敗：{r.stderr.strip()}")
        return 3
    if ssh_alive() is None:
        key = Path.home() / ".ssh" / "id_ed25519"
        args = ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=15", "-o", "StrictHostKeyChecking=accept-new",
                "-o", f"UserKnownHostsFile={KNOWN_HOSTS.as_posix()}", "-i", str(key),
                "-p", str(FWD_PORT), "-L", f"127.0.0.1:{LOCAL_PORT}:{ip2}:5555", "root@127.0.0.1"]
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags)
        PIDFILE.write_text(str(p.pid))
        time.sleep(3)
        if p.poll() is not None:
            print(f"[ERR] ssh 通道沒起來（rc={p.returncode}）；手動跑一次看訊息：{' '.join(args)}")
            return 4
    for _ in range(5):
        if "connected" in adb("connect", TARGET).stdout:
            break
        time.sleep(2)
    got = adb("-s", TARGET, "shell", "grep Serial /proc/cpuinfo").stdout
    if board_serial("rkb2") not in got:
        print(f"[ERR] {TARGET} 連上的不是 rkb2：{got.strip()}")
        return 5
    print(f"[OK] rkb2（{ip2}）已可用：adb -s {TARGET} shell ...")
    return 0


def cmd_down() -> int:
    adb("disconnect", TARGET)
    pid = ssh_alive()
    if pid is not None:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as exc:
            print(f"[WARN] 關 ssh（pid {pid}）失敗：{exc}")
    PIDFILE.unlink(missing_ok=True)
    adb("-s", board_serial("rkb1"), "forward", "--remove", f"tcp:{FWD_PORT}")
    print("[OK] 已斷開")
    return 0


def cmd_status() -> int:
    pid = ssh_alive()
    devs = adb("devices").stdout
    st = next((ln.split()[1] for ln in devs.splitlines() if ln.startswith(TARGET)), "沒連")
    print(f"ssh 通道：{'pid ' + str(pid) if pid else '沒在跑'}；adb {TARGET}：{st}")
    return 0 if pid and st == "device" else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("up", "down", "status"))
    ap.add_argument("--port", default="socket://127.0.0.1:7010", help="rkb2 的串口 hub（互動埠）")
    a = ap.parse_args()
    if a.cmd == "up":
        return cmd_up(a.port)
    if a.cmd == "down":
        return cmd_down()
    return cmd_status()


if __name__ == "__main__":
    raise SystemExit(main())
