# wk_claude/scripts/adb_pipe_test.py
"""測試 adb 各傳輸方式是否二進位安全：送 gz 前 N MiB 給板端 sha256sum（結果寫 tmpfs），比對 sha256。不碰任何區塊裝置。"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ADB, SER, GZ = sys.argv[1], sys.argv[2], sys.argv[3]
N = int(sys.argv[4]) << 20
data = open(GZ, "rb").read(N)
want = hashlib.sha256(data).hexdigest()
print(f"want {want}  ({len(data)} B, 0x1A 出現 {data.count(0x1a)} 次, 首次 @ {data.find(0x1a)})")


def remote_sha(tag: str) -> str:
    out = subprocess.run([ADB, "-s", SER, "shell", f"cat /dev/rk/{tag}.sha; rm -f /dev/rk/{tag}.sha"],
                         capture_output=True, text=True).stdout
    return out.split()[0] if out.split() else "(none)"


for mode in ("exec-in", "shell-T"):
    tag = mode.replace("-", "")
    cmd = f"sha256sum > /dev/rk/{tag}.sha 2>&1"
    args = [ADB, "-s", SER, "exec-in", cmd] if mode == "exec-in" else [ADB, "-s", SER, "shell", "-T", cmd]
    t0 = time.monotonic()
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        assert p.stdin is not None
        for i in range(0, len(data), 1 << 20):
            p.stdin.write(data[i:i + (1 << 20)])
        p.stdin.close()
    except (BrokenPipeError, OSError) as e:
        print(f"{mode}: send error {e}")
    p.wait()
    dt = time.monotonic() - t0
    time.sleep(1)
    got = remote_sha(tag)
    print(f"{mode:8s} {'OK ' if got == want else 'BAD'} got {got[:16]}…  {len(data) / dt / 2**20:.1f} MiB/s")
