# wk_claude/scripts/adb_pipe_test3.py
"""第三輪：查 adb exec-in 的 stdin 型別，並驗證「exec-in → gunzip → sha256sum」是否正確（只寫板上 tmpfs）。"""
from __future__ import annotations

import gzip
import hashlib
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ADB, SER, IMG = sys.argv[1], sys.argv[2], sys.argv[3]
raw = open(IMG, "rb").read(64 << 20)
gz = gzip.compress(raw, compresslevel=1, mtime=0)
want = hashlib.sha256(raw).hexdigest()
print(f"raw 64 MiB sha256 {want[:16]}…, gz {len(gz)} B")


def run_in(cmd: str, data: bytes) -> None:
    p = subprocess.Popen([ADB, "-s", SER, "exec-in", cmd], stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    assert p.stdin is not None
    for i in range(0, len(data), 1 << 20):
        p.stdin.write(data[i:i + (1 << 20)])
    p.stdin.close()
    p.wait()


def rcat(path: str) -> str:
    time.sleep(3)
    return subprocess.run([ADB, "-s", SER, "shell", f"cat {path}; rm -f {path}"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout.strip()


run_in("sh -c 'ls -l /proc/self/fd/0 > /dev/rk/t_fd.txt 2>&1; [ -t 0 ] && echo IS_TTY >> /dev/rk/t_fd.txt; cat > /dev/null'", b"x" * 4096)
print("fd0:", rcat("/dev/rk/t_fd.txt"))
for variant in ("gunzip -c", "gunzip -c -f", "zcat"):
    run_in(f"sh -c '{variant} 2>/dev/rk/t_err.txt | sha256sum > /dev/rk/t_sha.txt'", gz)
    got = rcat("/dev/rk/t_sha.txt").split()
    err = rcat("/dev/rk/t_err.txt")
    print(f"{variant:14s} {'OK ' if got and got[0] == want else 'BAD'} {got[0][:16] if got else '(none)'}…  err={err!r}")
