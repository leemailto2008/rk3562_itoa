#!/usr/bin/env python3
# wk_claude/tools/kmsg_logger.py
"""板端：從開機起把 /dev/kmsg 全部記到 /dev/shm（RAM），卡掉了也留得住第一手 kernel 訊息。

為什麼：卡從 kernel 被移除後 rootfs 讀不到，dmesg/journalctl 都 exec 不了，
journald 寫不進去又會每毫秒往 kmsg 灌好幾行「Failed to write entry」，幾秒內就把環狀緩衝區洗掉。
這支在卡還好的時候就先跑起來（程式已在記憶體裡），濾掉 journald 那種洗版行，存到 /dev/shm。

用法（板端，從 /dev/shm 跑）：
  nohup setsid python3 /dev/shm/kmsg_logger.py /dev/shm/kmsg_all.txt 64 >/dev/null 2>&1 &
第二個參數是檔案上限（MiB），到了就停，免得把 RAM 吃光。
"""
from __future__ import annotations

import errno
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SKIP = ("systemd-journald", "Failed to write entry")


def fmt(rec: str) -> str:
    """'pri,seq,ts_us,flags;msg' -> '<pri>[  sec.usec] msg'。"""
    head, _, msg = rec.partition(";")
    parts = head.split(",")
    if len(parts) < 3:
        return rec
    try:
        pri = int(parts[0]) & 7
        us = int(parts[2])
    except ValueError:
        return rec
    return f"<{pri}>[{us // 1000000:6d}.{us % 1000000:06d}] {msg}"


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else "/dev/shm/kmsg_all.txt"
    cap = (int(sys.argv[2]) if len(sys.argv) > 2 else 64) << 20
    fd = os.open("/dev/kmsg", os.O_RDONLY)
    written = 0
    skipped = 0
    with open(out, "a", buffering=1, encoding="utf-8", errors="replace") as f:
        f.write(f"# kmsg_logger start wall={time.strftime('%Y-%m-%d_%H:%M:%S')} pid={os.getpid()}\n")
        while written < cap:
            try:
                rec = os.read(fd, 8192)
            except OSError as e:
                if e.errno == errno.EPIPE:          # 記錄被覆蓋掉了，讀位置已被 kernel 跳過
                    f.write("# [kmsg overrun: some records lost]\n")
                    continue
                f.write(f"# [kmsg read error {e}]\n")
                time.sleep(1)
                continue
            line = rec.decode("utf-8", "replace").split("\n", 1)[0]
            if any(k in line for k in SKIP):
                skipped += 1
                if skipped % 10000 == 1:
                    f.write(f"# [skipped journald flood lines so far: {skipped}]\n")
                continue
            text = fmt(line) + "\n"
            f.write(text)
            written += len(text)
        f.write(f"# kmsg_logger stop: cap {cap >> 20} MiB reached\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
