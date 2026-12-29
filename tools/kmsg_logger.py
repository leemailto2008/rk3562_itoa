#!/usr/bin/env python3
# wk_claude/tools/kmsg_logger.py
"""板端：從開機起把 /dev/kmsg 全部記到 /dev/shm（RAM），卡掉了也留得住第一手 kernel 訊息。

為什麼：卡從 kernel 被移除後 rootfs 讀不到，dmesg/journalctl 都 exec 不了，
journald 寫不進去又會每毫秒往 kmsg 灌好幾行「Failed to write entry」，幾秒內就把環狀緩衝區洗掉。
這支在卡還好的時候就先跑起來（程式已在記憶體裡），濾掉 journald 那種洗版行，存到 /dev/shm。

用法（板端，從 /dev/shm 跑）：
  nohup setsid python3 /dev/shm/kmsg_logger.py /dev/shm/kmsg_all.txt 64 >/dev/null 2>&1 &
第二個參數是檔案上限（MiB），到了就停，免得把 RAM 吃光。要停就用一般的 kill，它會先把手上的寫完。

2026-12-27 改版（mmc 除錯訊息全開時漏記錄）：
  原因：WiFi 掃描時 mmc2 每秒印 7～9 萬行，持續約 0.2 秒；kernel 緩衝區 256 KiB 只放得下約 4,100 行（約 50 ms）。
  舊版讀一行就整理、寫一行，每秒只處理得了約 2 萬行；漏了以後每次讀到 EPIPE 又寫一行標記，更慢。
  現在先把緩衝區讀空、放在記憶體，空檔再分小批整理寫檔；用 kernel 的流水號算出漏了幾行、漏在哪裡。
  輸出格式不變；漏記錄的標記改成一行「# [kmsg overrun: lost N records, seq A-B]」。
  測試：python tools/test_kmsg_logger.py（用 12-09 的紀錄檔重放）。
"""
from __future__ import annotations

import collections
import os
import select
import signal
import sys
import time
from typing import Callable

SKIP = (b"systemd-journald", b"Failed to write entry")
REC_MAX = 8192              # 核心一筆記錄的上限（CONSOLE_EXT_LOG_MAX），緩衝區比它小會 EINVAL
DRAIN_MAX = 4096            # 一口氣最多讀幾筆，讀完就去整理一小批
SLICE = 256                 # 一次整理幾筆：要遠短於緩衝區的 50 ms
PENDING_MAX = 300_000       # 記憶體裡最多留幾筆（約 50 MB），超過就先整理完再讀


class KmsgLogger:
    """drain() 只管讀，process() 才整理和寫檔。read／write 可換掉，測試時接模擬的緩衝區。"""

    def __init__(self, fd: int, read: Callable[[int, int], bytes], write: Callable[[bytes], object], cap: int) -> None:
        self.fd = fd
        self.read = read
        self.write = write
        self.cap = cap
        self.pending: collections.deque[bytes] = collections.deque()
        self.written = 0
        self.skipped = 0
        self.lost = 0
        self.gaps = 0
        self.next_seq = -1          # 下一筆應該是幾號；-1 = 還沒讀到第一筆
        self.stop = False

    def drain(self, limit: int = DRAIN_MAX) -> bool:
        """讀到緩衝區空了回 True；讀滿 limit 次回 False。這個迴圈決定會不會漏，不要在裡面加東西。"""
        fd = self.fd
        read = self.read
        append = self.pending.append
        for _ in range(limit):
            try:
                append(read(fd, REC_MAX))
            except BlockingIOError:
                return True
            except BrokenPipeError:     # 被覆蓋了，kernel 已跳到最舊的一筆；漏幾筆由流水號算
                continue
        return False

    def process(self, count: int = SLICE) -> None:
        out: list[bytes] = []
        flood1, flood2 = SKIP
        for _ in range(min(count, len(self.pending))):
            line = self.pending.popleft().split(b"\n", 1)[0]
            head, _, msg = line.partition(b";")
            try:
                field = head.split(b",", 3)
                pri = int(field[0])
                seq = int(field[1])
                usec = int(field[2])
            except (ValueError, IndexError):
                out.append(line + b"\n")
                continue
            if seq != self.next_seq:
                self.note_gap(seq, out)
            self.next_seq = seq + 1
            if flood1 in line or flood2 in line:
                self.skipped += 1
                if self.skipped % 10000 == 1:
                    out.append(b"# [skipped journald flood lines so far: %d]\n" % self.skipped)
                continue
            text = b"<%d>[%6d.%06d] %s\n" % (pri & 7, usec // 1000000, usec % 1000000, msg)
            out.append(text)
            self.written += len(text)
            if self.written >= self.cap:
                self.stop = True
                break
        if out:
            self.write(b"".join(out))

    def note_gap(self, seq: int, out: list[bytes]) -> None:
        if self.next_seq < 0:
            if seq > 0:
                out.append(b"# [kmsg: first record is seq %d, earlier ones were already gone]\n" % seq)
            return
        if seq < self.next_seq:         # 不該發生；照實寫，不當成漏記錄
            out.append(b"# [kmsg: seq went back from %d to %d]\n" % (self.next_seq - 1, seq))
            return
        lost = seq - self.next_seq
        self.lost += lost
        self.gaps += 1
        out.append(b"# [kmsg overrun: lost %d records, seq %d-%d]\n" % (lost, self.next_seq, seq - 1))

    def step(self) -> bool:
        """做一輪。回 True 表示讀空了、也整理完了，可以去睡。"""
        empty = self.drain()
        self.process(len(self.pending) if len(self.pending) > PENDING_MAX else SLICE)
        return empty and not self.pending

    def summary(self) -> bytes:
        return (b"# kmsg_logger stop: lost %d records in %d gaps, skipped %d journald lines, wrote %d bytes%s\n"
                % (self.lost, self.gaps, self.skipped, self.written,
                   b" (cap reached)" if self.written >= self.cap else b""))


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else "/dev/shm/kmsg_all.txt"
    cap = (int(sys.argv[2]) if len(sys.argv) > 2 else 64) << 20
    fd = os.open("/dev/kmsg", os.O_RDONLY | os.O_NONBLOCK)
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    with open(out, "ab") as f:
        def write(data: bytes) -> None:
            f.write(data)
            f.flush()

        log = KmsgLogger(fd, os.read, write, cap)
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: setattr(log, "stop", True))
        write(f"# kmsg_logger start wall={time.strftime('%Y-%m-%d_%H:%M:%S')} pid={os.getpid()}\n".encode())
        while not log.stop:
            try:
                if log.step():
                    poller.poll(1000)
            except OSError as e:
                write(f"# [kmsg read error {e}]\n".encode())
                time.sleep(1)
        while log.pending and log.written < cap:
            log.process()
        write(log.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
