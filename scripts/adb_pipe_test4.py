# wk_claude/scripts/adb_pipe_test4.py
"""第四輪：adb forward + 板上 `sleep | nc -l -p PORT | gunzip -c | sha256sum`（stdin 是 pipe 不是 TTY）。只寫 tmpfs。"""
from __future__ import annotations

import gzip
import hashlib
import socket
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ADB, SER, IMG = sys.argv[1], sys.argv[2], sys.argv[3]
raw = open(IMG, "rb").read(64 << 20)
gz = gzip.compress(raw, compresslevel=1, mtime=0)
want = hashlib.sha256(raw).hexdigest()
print(f"raw 64 MiB sha256 {want[:16]}…, gz {len(gz)} B")


def adb(*a: str) -> str:
    return subprocess.run([ADB, "-s", SER, *a], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          encoding="utf-8", errors="replace").stdout


adb("forward", "tcp:5000", "tcp:5000")
adb("shell", "-T", "rm -f /dev/rk/t4_*; nohup sh -c 'sleep 600 | nc -l -p 5000 2>/dev/rk/t4_nc.err | gunzip -c 2>/dev/rk/t4_gz.err "
               "| sha256sum > /dev/rk/t4_sha.txt; ls -l /proc/$$/fd/0 > /dev/rk/t4_fd.txt' >/dev/null 2>&1 </dev/null &")
time.sleep(2)
print("listening:", adb("shell", "netstat -ltn 2>/dev/null | grep ':5000' || ss -ltn | grep ':5000'").strip())
t0 = time.monotonic()
with socket.create_connection(("127.0.0.1", 5000), timeout=60) as s:
    s.sendall(gz)
    s.shutdown(socket.SHUT_WR)
    try:
        while s.recv(65536):
            pass
    except (TimeoutError, OSError) as e:
        print(f"recv: {e}")
dt = time.monotonic() - t0
time.sleep(3)
got = adb("shell", "cat /dev/rk/t4_sha.txt").split()
print(f"fwd+sleep|nc {'OK ' if got and got[0] == want else 'BAD'} {got[0][:16] if got else '(none)'}…  "
      f"{len(gz) / dt / 2**20:.1f} MiB/s(gz)  {dt:.1f}s")
print("nc.err:", adb("shell", "cat /dev/rk/t4_nc.err").strip(), "| gz.err:", adb("shell", "cat /dev/rk/t4_gz.err").strip())
adb("shell", "pkill -f 'sleep 600' ; rm -f /dev/rk/t4_*")
adb("forward", "--remove", "tcp:5000")
