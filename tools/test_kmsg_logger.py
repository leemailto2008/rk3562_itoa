#!/usr/bin/env python3
# wk_claude/tools/test_kmsg_logger.py
"""kmsg_logger.py 的 PC 測試：把 12-09 的紀錄檔重放到模擬的 kernel 緩衝區，比較舊寫法和新寫法。

用法：python tools/test_kmsg_logger.py [-v]      （不用板子、不用卡、不用 WSL）
     python tools/test_kmsg_logger.py --report  （印出每份紀錄的重放數字和餘裕）

模擬的內容（虛擬時間，和 PC 快慢無關）：
  * 緩衝區 256 KiB：映像的 kernel 設定 CONFIG_LOG_BUF_SHIFT=18。一筆占 8 byte 編號＋文字，湊滿 8 的倍數。
    紀錄檔也對得上：每次漏完之後，緩衝區裡剩下約 4,130 筆、251 KB。
  * 被覆蓋時讀到 EPIPE，位置跳到最舊的一筆（kernel 5.10 devkmsg_read 的行為）。
  * 漏掉的那幾段用前後的速率補成假的 mmc2 訊息，所以「漏幾筆」是估計值，漏在哪一段是紀錄檔的事實。
  * 舊寫法每筆的時間從第一份紀錄反推（OLD_OK_US／OLD_EPIPE_US），再拿第二份來驗。
  * 新寫法的 NEW_READ_US 是推估，還沒在板子上量；--report 會印出最慢可以到多少還不漏。
"""
from __future__ import annotations

import collections
import errno
import pathlib
import re
import sys
import unittest

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import kmsg_logger  # noqa: E402

LOGS = pathlib.Path(__file__).resolve().parent.parent / "logs"
RUN2 = LOGS / "20261209_rkb1_card3_L0_run2_kmsg_all.txt"
RUN3 = LOGS / "20261209_rkb1_card3_L0_run3_kmsg_all.txt"

RING_BYTES = 1 << 18
OLD_OK_US = 43.0            # 舊寫法：讀一筆＋整理＋寫一筆
OLD_EPIPE_US = 14.0         # 舊寫法：讀到 EPIPE＋寫一行標記
NEW_READ_US = 10.0          # 新寫法：只讀一筆（推估）
NEW_EPIPE_US = 10.0
NEW_PROCESS_US = 40.0       # 新寫法：整理一筆＋分攤的寫檔（推估，和舊寫法差不多）
FILL_US = 12.2              # 漏掉的段落補幾 µs 一筆：漏完之後那一段量到的是 68,000～88,000 筆／秒

Record = tuple[int, int, bytes]     # (時間 µs, 等級, 文字)
LINE = re.compile(r"<(\d)>\[\s*(\d+)\.(\d{6})\] (.*)")


def load(path: pathlib.Path) -> tuple[list[Record], int, set[int]]:
    """讀舊版的紀錄檔，把漏掉的段落補起來。回傳（訊息流、原檔的 overrun 行數、漏記錄發生在哪幾秒）。"""
    stream: list[Record] = []
    overruns = 0
    seconds: set[int] = set()
    broken = False
    with path.open(encoding="utf-8", errors="replace") as f:
        for raw in f:
            if "kmsg overrun" in raw:
                overruns += 1
                broken = True
                continue
            m = LINE.match(raw.rstrip("\n"))
            if not m:
                continue
            t = int(m[2]) * 1_000_000 + int(m[3])
            if broken and stream:
                last = stream[-1][0]
                seconds.add(last // 1_000_000)
                for k in range(1, int((t - last) / FILL_US)):
                    text = (b"mmc2:     4 bytes transferred: 0" if k % 2
                            else b"mmc2: req done (CMD53): 0: 00001000 00000000 00000000 00000000")
                    stream.append((last + int(k * FILL_US), 7, text))
            broken = False
            stream.append((t, int(m[1]), m[4].encode("utf-8", "replace")))
    return stream, overruns, seconds


class Ring:
    """模擬的 /dev/kmsg。now 是虛擬時間（µs），每次讀都會往前走。"""

    def __init__(self, stream: list[Record], read_us: float, epipe_us: float, size: int = RING_BYTES) -> None:
        self.stream = stream
        self.read_us = read_us
        self.epipe_us = epipe_us
        self.size = size
        self.now = float(stream[0][0])
        self.head = 0               # 已經寫進緩衝區的筆數
        self.tail = 0               # 緩衝區裡最舊的一筆
        self.used = 0
        self.pos = 0                # 讀的位置
        self.epipes: list[float] = []
        self.missed: list[int] = []

    @staticmethod
    def cost(text: bytes) -> int:
        return 8 + (len(text) + 7) // 8 * 8

    def fill(self) -> None:
        while self.head < len(self.stream) and self.stream[self.head][0] <= self.now:
            self.used += self.cost(self.stream[self.head][2])
            self.head += 1
            while self.used > self.size:
                self.used -= self.cost(self.stream[self.tail][2])
                self.tail += 1

    def read(self, _fd: int, _size: int) -> bytes:
        self.fill()
        if self.pos < self.tail:
            self.now += self.epipe_us
            self.epipes.append(self.now)
            self.missed.extend(range(self.pos, self.tail))
            self.pos = self.tail
            raise BrokenPipeError(errno.EPIPE, "overwritten")
        if self.pos >= self.head:
            raise BlockingIOError(errno.EAGAIN, "empty")
        t, pri, text = self.stream[self.pos]
        seq = self.pos
        self.pos += 1
        self.now += self.read_us
        return b"%d,%d,%d,-;%s\n" % (pri, seq, t, text)

    def sleep(self) -> bool:
        """睡到下一筆出現；沒有下一筆就回 False。"""
        if self.head >= len(self.stream):
            return False
        self.now = max(self.now, float(self.stream[self.head][0]))
        return True


def replay_old(stream: list[Record]) -> Ring:
    """舊寫法：讀一筆、整理、寫一筆；EPIPE 時寫一行標記再讀。只看它漏在哪裡。"""
    ring = Ring(stream, OLD_OK_US, OLD_EPIPE_US)
    while True:
        try:
            ring.read(0, 8192)
        except BrokenPipeError:
            continue
        except BlockingIOError:
            if not ring.sleep():
                return ring


def replay_new(stream: list[Record], read_us: float = NEW_READ_US, epipe_us: float = NEW_EPIPE_US,
               cap: int = 1 << 40) -> tuple[Ring, kmsg_logger.KmsgLogger, bytes]:
    """跑真的 KmsgLogger，只有讀、寫和時間是模擬的。"""
    ring = Ring(stream, read_us, epipe_us)
    out: list[bytes] = []

    def write(data: bytes) -> None:
        ring.now += NEW_PROCESS_US * data.count(b"\n")
        out.append(data)

    log = kmsg_logger.KmsgLogger(0, ring.read, write, cap)
    while not log.stop:
        if log.step() and not ring.sleep():
            break
    return ring, log, b"".join(out)


def expected(stream: list[Record]) -> list[bytes]:
    return [b"<%d>[%6d.%06d] %s" % (p, t // 1_000_000, t % 1_000_000, s) for t, p, s in stream]


def seconds_of(ring: Ring) -> set[int]:
    return {ring.stream[i][0] // 1_000_000 for i in ring.missed}


def burst(rate: int, ms: int, start: int = 5_000_000) -> list[Record]:
    """一段固定速率的假訊息，前後各有幾筆安靜的。"""
    quiet = [(start - 1000 * k, 6, b"quiet") for k in range(5, 0, -1)]
    n = rate * ms // 1000
    body = [(start + k * 1_000_000 // rate, 7, b"mmc2: req done (CMD53): 0: 00001000 00000000 %08d" % k) for k in range(n)]
    end = body[-1][0]
    return quiet + body + [(end + 1000 * k, 6, b"quiet") for k in range(1, 6)]


class ReplaySavedLogs(unittest.TestCase):
    """12-09 的兩份真實紀錄。檔案不在就跳過（公開 repo 不放這兩份大檔）。"""

    def check(self, path: pathlib.Path) -> None:
        if not path.exists():
            self.skipTest(f"沒有 {path.name}")
        stream, overruns, where = load(path)
        old = replay_old(stream)
        self.assertEqual(seconds_of(old), where, "舊寫法要漏在和當時一樣的那幾秒")
        self.assertGreater(len(old.epipes), overruns * 0.5)
        self.assertLess(len(old.epipes), overruns * 2.0)
        ring, log, out = replay_new(stream)
        self.assertEqual((log.lost, len(ring.missed)), (0, 0))
        self.assertEqual(out.splitlines(), expected(stream), "一行不少、順序不變、格式不變")

    def test_run2(self) -> None:
        self.check(RUN2)

    def test_run3(self) -> None:
        self.check(RUN3)


class Synthetic(unittest.TestCase):
    def test_burst_like_wifi_scan(self) -> None:
        stream = burst(87_000, 250)
        self.assertGreater(len(replay_old(stream).missed), 5000)
        ring, log, out = replay_new(stream)
        self.assertEqual(log.lost, 0)
        self.assertEqual(out.splitlines(), expected(stream))
        self.assertFalse(ring.missed)

    def test_lost_count_is_exact(self) -> None:
        """讀得太慢、真的漏了：流水號算出來的筆數和模擬器知道的一樣，其餘一行不少。"""
        stream = burst(87_000, 250)
        ring, log, out = replay_new(stream, read_us=40.0)
        self.assertGreater(log.lost, 0)
        self.assertEqual(log.lost, len(ring.missed))
        lines = out.splitlines()
        marks = [ln for ln in lines if ln.startswith(b"# [kmsg overrun")]
        self.assertEqual(len(marks), log.gaps)
        self.assertEqual(sum(int(re.search(rb"lost (\d+)", ln)[1]) for ln in marks), log.lost)
        gone = set(ring.missed)
        want = [ln for i, ln in enumerate(expected(stream)) if i not in gone]
        self.assertEqual([ln for ln in lines if not ln.startswith(b"#")], want)
        self.assertIn(b"lost %d records in %d gaps" % (log.lost, log.gaps), log.summary())

    def feed(self, records: list[bytes], cap: int = 1 << 40) -> tuple[kmsg_logger.KmsgLogger, list[bytes]]:
        queue = collections.deque(records)
        out: list[bytes] = []

        def read(_fd: int, _size: int) -> bytes:
            if not queue:
                raise BlockingIOError(errno.EAGAIN, "empty")
            return queue.popleft()

        log = kmsg_logger.KmsgLogger(0, read, out.append, cap)
        while not log.stop and not log.step():
            pass
        return log, b"".join(out).splitlines()

    def test_journald_flood_is_counted_not_saved(self) -> None:
        flood = [b"4,%d,%d,-;systemd-journald[200]: Failed to write entry\n" % (k, k) for k in range(25_000)]
        log, out = self.feed(flood + [b"3,25000,25000,-;mmc1: card removed\n"])
        self.assertEqual((log.skipped, log.lost), (25_000, 0))
        self.assertEqual(out[-1], b"<3>[     0.025000] mmc1: card removed")
        self.assertEqual(len(out), 4)

    def test_extra_fields_and_bad_records(self) -> None:
        log, out = self.feed([
            b"6,7,1000000,-,caller=T1;usb 1-1: new device\n SUBSYSTEM=usb\n DEVICE=c189:1\n",
            b"30,8,1000001,-;daemon line; with semicolon\n",
            b"garbage\n",
            b"6,9,1000002,-;after\n",
        ])
        self.assertEqual(out, [
            b"# [kmsg: first record is seq 7, earlier ones were already gone]",
            b"<6>[     1.000000] usb 1-1: new device",
            b"<6>[     1.000001] daemon line; with semicolon",
            b"garbage",
            b"<6>[     1.000002] after",
        ])
        self.assertEqual(log.lost, 0)

    def test_cap_stops(self) -> None:
        log, out = self.feed([b"6,%d,%d,-;line\n" % (k, k) for k in range(1000)], cap=1000)
        self.assertTrue(log.stop)
        self.assertTrue(1000 <= log.written < 1100)
        self.assertEqual(sum(len(x) + 1 for x in out), log.written)
        self.assertIn(b"cap reached", log.summary())

    def test_memory_limit_forces_processing(self) -> None:
        saved = kmsg_logger.PENDING_MAX
        kmsg_logger.PENDING_MAX = 5000
        try:
            stream = burst(60_000, 1000)
            _, log, out = replay_new(stream)
            self.assertEqual(len([x for x in out.splitlines() if not x.startswith(b"#")]) + log.lost, len(stream))
        finally:
            kmsg_logger.PENDING_MAX = saved


def report() -> int:
    for path in (RUN2, RUN3):
        if not path.exists():
            print(f"沒有 {path.name}")
            continue
        stream, overruns, where = load(path)
        old = replay_old(stream)
        print(f"{path.name}\n  當時：EPIPE {overruns} 次，在第 {sorted(where)} 秒")
        print(f"  重放舊寫法：EPIPE {len(old.epipes)} 次、漏 {len(old.missed)} 筆，在第 {sorted(seconds_of(old))} 秒")
        ring, log, _ = replay_new(stream)
        print(f"  重放新寫法：EPIPE {len(ring.epipes)} 次、漏 {log.lost} 筆（共 {len(stream)} 筆）")
        limit = 0.0
        for us in range(6, 40):
            if replay_new(stream, read_us=float(us))[1].lost:
                break
            limit = us
        print(f"  餘裕：每筆讀取 {limit:.0f} µs 以內都不漏（推估是 {NEW_READ_US:.0f} µs）")
    return 0


if __name__ == "__main__":
    if "--report" in sys.argv:
        raise SystemExit(report())
    unittest.main()
