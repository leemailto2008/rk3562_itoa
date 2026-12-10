# wk_claude/scripts/adb_pipe_test2.py
"""第二輪傳輸測試（只寫板上 tmpfs 的 .sha，不碰區塊裝置）：
A) adb exec-in "sh -c '...'"；B) adb forward tcp:5000 + 板上 toybox nc -l。"""
from __future__ import annotations

import hashlib
import socket
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ADB, SER, GZ = sys.argv[1], sys.argv[2], sys.argv[3]
N = int(sys.argv[4]) << 20
data = open(GZ, "rb").read(N)
want = hashlib.sha256(data).hexdigest()
print(f"want {want[:16]}… ({len(data)} B)")


def adb(*a: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([ADB, "-s", SER, *a], capture_output=True, text=True, **kw)


def remote_sha(tag: str, wait: float = 15.0) -> str:
    t0 = time.monotonic()
    while time.monotonic() - t0 < wait:
        out = adb("shell", f"cat /dev/rk/{tag}.sha 2>/dev/null").stdout.split()
        if out:
            adb("shell", f"rm -f /dev/rk/{tag}.sha")
            return out[0]
        time.sleep(1)
    return "(none)"


# A) exec-in with explicit sh -c
t0 = time.monotonic()
p = subprocess.Popen([ADB, "-s", SER, "exec-in", "sh -c 'sha256sum > /dev/rk/execin.sha'"],
                     stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
assert p.stdin is not None
try:
    for i in range(0, len(data), 1 << 20):
        p.stdin.write(data[i:i + (1 << 20)])
    p.stdin.close()
except (BrokenPipeError, OSError) as e:
    print(f"exec-in send error {e}")
p.wait()
dt = time.monotonic() - t0
got = remote_sha("execin")
print(f"A exec-in  {'OK ' if got == want else 'BAD'} {got[:16]}…  {len(data) / dt / 2**20:.1f} MiB/s")

# B) adb forward + nc
adb("forward", "tcp:5000", "tcp:5000")
adb("shell", "-T", "nohup sh -c 'nc -l -p 5000 </dev/null | sha256sum > /dev/rk/nc.sha' >/dev/null 2>&1 &")
time.sleep(2)
t0 = time.monotonic()
with socket.create_connection(("127.0.0.1", 5000), timeout=30) as s:
    s.sendall(data)
    s.shutdown(socket.SHUT_WR)
    try:
        while s.recv(65536):
            pass
    except (TimeoutError, OSError) as e:
        print(f"nc recv: {e}")
dt = time.monotonic() - t0
got = remote_sha("nc")
print(f"B fwd+nc   {'OK ' if got == want else 'BAD'} {got[:16]}…  {len(data) / dt / 2**20:.1f} MiB/s")
adb("forward", "--remove", "tcp:5000")
