# wk_claude/scripts/uboot_mmc_probe.py
"""板子停在 U-Boot => 時，對 SD 卡槽（mmc dev 1）跑唯讀的認卡指令，印出結果並存 log。

用法：python uboot_mmc_probe.py --port socket://127.0.0.1:7010 --tag card1
只送 mmc rescan／mmc dev 1／mmc info／mmc part，不讀寫卡上的資料區。
"""
from __future__ import annotations

import argparse
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
CMDS = ["mmc rescan", "mmc dev 1", "mmc info", "mmc part"]


def run(sock: socket.socket, cmd: str, timeout: float) -> str:
    buf = b""
    sock.sendall(cmd.encode() + b"\r")
    end = time.time() + timeout
    while time.time() < end:
        try:
            data = sock.recv(4096)
        except socket.timeout:
            continue
        if data:
            buf += data
            if buf.rstrip().endswith(b"=>") and len(buf) > len(cmd) + 3:
                break
    return buf.decode("utf-8", "replace").replace("\r", "")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="socket://127.0.0.1:7010")
    ap.add_argument("--tag", default="probe")
    ap.add_argument("--timeout", type=float, default=15.0)
    args = ap.parse_args()
    host, port = args.port.replace("socket://", "").split(":")
    out = []
    try:
        with socket.create_connection((host, int(port)), timeout=3) as s:
            s.settimeout(0.3)
            first = run(s, "", 3)
            if "=>" not in first:
                print(f"[ERR] 沒看到 U-Boot 提示字元 =>，板子可能不在 U-Boot：{first[-200:]!r}")
                return 3
            for c in CMDS:
                r = run(s, c, args.timeout)
                out.append(r)
                print(r)
    except OSError as e:
        print(f"[ERR] {e}")
        return 2
    log = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_uboot_mmc_{args.tag}.txt"
    log.write_text("\n".join(out).replace("\r\n", "\n"), encoding="utf-8", newline="\n")
    print(f"[INFO] log -> {log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
