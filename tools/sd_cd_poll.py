#!/usr/bin/env python3
# wk_claude/tools/sd_cd_poll.py  (runs on the board, Debian 11 / Python 3.9)
"""Poll the SD card-detect register while Andrew presses the card (read-only).

Registers (all read through /dev/mem mapped PROT_READ; nothing is written):
  CDETECT  SDMMC0 base 0xFF880000 (kernel DT `mmc@ff880000` reg) + 0x50 (TRM Part1 p.1236).
           bit0 = card_detect_n after the controller's debounce, 0 = card present (Part1 p.1261).
           The card's kernel DT has no cd-gpios, so dw_mmc get_cd() uses this bit: 1 -> -123.
  DEBNCE   SDMMC0 + 0x64 [23:0], read once for the log (Part1 p.1246).
  RAW pin  GPIO0 base 0xFF260000 (kernel DT /pinctrl/gpio@ff260000, bank 0) + GPIO_EXT_PORT 0x70
           (TRM Part2 p.1468, p.1475), bit4 = GPIO0_A4 (Part2 p.1476), the SDMMC0_DETN pin
           (Part1 p.364 gpio0a4_sel 1 = SDMMC0_DETN; DT sdmmc0-det = <0 4 1>). EXT_PORT "shows the
           value of this signal regardless of the direction" (Part2 p.1466); that it also follows the
           pad while the pin is muxed to SDMMC0_DETN is NOT stated there, so the start line prints
           whether RAW agrees with CDETECT. RAW is not debounced: it can show bounces CDETECT hides.

It samples every --sample-ms (default 1 ms) and reports per --period window (default 0.2 s).
The run is cut into fixed segments (default 0-30 s hands off, 30-60 s press centre 5x,
60-90 s push edge 5x, 90-120 s hands off) so changes can be matched to what was done; a SEG line
is printed when each segment starts and per-segment totals at the end.
Everything is imported before the loop and the log goes to stdout plus /dev/shm, so it keeps
running if the card (rootfs) drops.

Usage: python3 /dev/shm/sd_cd_poll.py --duration 120
Output lines (board clock; [uptime] matches dmesg):
  CDPOLL_START ...         settings, first values, RAW/CDETECT agreement
  SEG  2/4 @30s PRESS CENTER x5
  CHG  present->ABSENT     CDETECT change, with how long the previous state lasted
  RAW  low->high           raw pin change
  WIN  abs=12/190 tr=2 ... a 0.2 s window with anything unusual
  OK   present             heartbeat every --heartbeat seconds when steady
  KMSG ...                 kernel lines about mmc1 / mmcblk1 / I/O errors
  CDPOLL_SEG ...           per-segment totals
  CDPOLL_SUMMARY ... / CDPOLL_END
"""
from __future__ import annotations

import argparse
import mmap
import os
import signal
import sys
import time

SDMMC0_BASE = 0xFF880000
CDETECT_OFF = 0x50
DEBNCE_OFF = 0x64
GPIO0_BASE = 0xFF260000
EXT_PORT_OFF = 0x70
DET_BIT = 4
PAGE = 4096
KMSG_KEYS = ("mmc1", "mmcblk1", "I/O error", "EXT4-fs", "-123")
DEFAULT_SEGMENTS = "0:HANDS OFF,30:PRESS CENTER x5,60:PUSH EDGE x5,90:HANDS OFF"
MAX_LINES_PER_WIN = 8


class Stop(Exception):
    pass


def on_term(_sig: int, _frame: object) -> None:
    raise Stop()


def stamp() -> str:
    up = time.clock_gettime(time.CLOCK_MONOTONIC)
    wall = time.time()
    ms = int((wall - int(wall)) * 1000)
    return f"{time.strftime('%H:%M:%S', time.localtime(wall))}.{ms:03d} [{up:10.3f}]"


class Out:
    def __init__(self, path: str) -> None:
        self.f = None
        try:
            self.f = open(path, "w", encoding="utf-8")
        except OSError as e:
            print(f"WARN cannot open {path}: {e}", flush=True)

    def line(self, text: str) -> None:
        s = f"{stamp()} {text}"
        print(s, flush=True)
        if self.f is not None:
            try:
                self.f.write(s + "\n")
                self.f.flush()
            except OSError:
                self.f = None


class Kmsg:
    """Non-blocking reader of /dev/kmsg starting at the end (only new records)."""

    def __init__(self, path: str) -> None:
        self.fd = -1
        if not path:
            return
        try:
            self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            os.lseek(self.fd, 0, os.SEEK_END)
        except OSError:
            self.fd = -1

    def poll(self, out: Out, limit: int) -> int:
        """Print up to `limit` matching records; return how many matching records were skipped."""
        if self.fd < 0:
            return 0
        shown = skipped = 0
        while True:
            try:
                rec = os.read(self.fd, 8192)
            except BlockingIOError:
                break
            except BrokenPipeError:  # ring buffer overran us; continue from the next record
                continue
            except OSError:
                break
            if not rec:
                break
            text = rec.decode("utf-8", "replace")
            head, _, msg = text.partition(";")
            msg = msg.split("\n", 1)[0]
            if not any(k in msg for k in KMSG_KEYS):
                continue
            if shown >= limit:
                skipped += 1
                continue
            parts = head.split(",")
            ts = f"{int(parts[2]) / 1e6:.3f}" if len(parts) > 2 and parts[2].isdigit() else "?"
            out.line(f"KMSG [{ts}] {msg}")
            shown += 1
        return skipped


class Stats:
    def __init__(self) -> None:
        self.samples = self.absent = self.changes = 0
        self.raw_high = self.raw_changes = 0
        self.longest_abs = 0.0
        self.secs = 0.0

    def text(self, raw: bool) -> str:
        s = (f"secs={self.secs:.1f} samples={self.samples} absent={self.absent} "
             f"changes={self.changes} longest_absent_ms={self.longest_abs * 1000:.0f}")
        if raw:
            s += f" raw_high={self.raw_high} raw_changes={self.raw_changes}"
        return s


def state_name(v: int) -> str:
    return "ABSENT" if v else "present"


def level_name(v: int) -> str:
    return "high" if v else "low"


def parse_segments(spec: str) -> list[tuple[float, str]]:
    segs: list[tuple[float, str]] = []
    for part in spec.split(","):
        if not part.strip():
            continue
        at, _, label = part.partition(":")
        segs.append((float(at), label.strip() or "-"))
    segs.sort()
    if not segs or segs[0][0] > 0:
        segs.insert(0, (0.0, "-"))
    return segs


def map_page(path: str, base: int) -> tuple[int, mmap.mmap]:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_SYNC", 0))
    try:
        return fd, mmap.mmap(fd, PAGE, mmap.MAP_SHARED, mmap.PROT_READ, offset=base)
    except OSError:
        os.close(fd)
        raise


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description="SD card-detect poller (read-only)")
    ap.add_argument("--duration", type=float, default=120.0, help="seconds, 0 = until Ctrl-C")
    ap.add_argument("--period", type=float, default=0.2, help="report window in seconds")
    ap.add_argument("--sample-ms", type=float, default=1.0, help="sampling interval inside a window")
    ap.add_argument("--heartbeat", type=float, default=2.0, help="seconds between OK lines")
    ap.add_argument("--segments", default=DEFAULT_SEGMENTS, help="'start_s:label,...' (ASCII labels)")
    ap.add_argument("--mem", default="/dev/mem", help="for dry runs: a 4 KiB file instead of /dev/mem")
    ap.add_argument("--base", type=lambda s: int(s, 0), default=SDMMC0_BASE)
    ap.add_argument("--raw-base", type=lambda s: int(s, 0), default=GPIO0_BASE,
                    help="GPIO bank base for the raw pin; -1 = do not read it")
    ap.add_argument("--raw-off", type=lambda s: int(s, 0), default=EXT_PORT_OFF)
    ap.add_argument("--raw-bit", type=int, default=DET_BIT)
    ap.add_argument("--kmsg", default="/dev/kmsg", help="empty string = do not read kernel messages")
    ap.add_argument("--log", default="/dev/shm/sd_cd_poll.log")
    a = ap.parse_args()

    out = Out(a.log)
    try:
        fd, mm = map_page(a.mem, a.base)
    except OSError as e:
        out.line(f"CDPOLL_ERROR cannot map {a.mem} at 0x{a.base:x}: {e}")
        out.line("CDPOLL_END")
        return 2
    regs = memoryview(mm).cast("I")  # 32-bit loads
    raw_fd, raw_mm, raw_regs = -1, None, None
    if a.raw_base >= 0:
        try:
            raw_fd, raw_mm = map_page(a.mem, a.raw_base)
            raw_regs = memoryview(raw_mm).cast("I")
        except OSError as e:
            out.line(f"WARN raw pin not read (cannot map 0x{a.raw_base:x}: {e})")
    kmsg = Kmsg(a.kmsg)
    signal.signal(signal.SIGTERM, on_term)
    segs = parse_segments(a.segments)

    cd_i, deb_i, raw_i = CDETECT_OFF // 4, DEBNCE_OFF // 4, a.raw_off // 4
    has_raw = raw_regs is not None

    def read_raw() -> int:
        return (raw_regs[raw_i] >> a.raw_bit) & 1 if raw_regs is not None else 0

    first = regs[cd_i]
    debnce = regs[deb_i] & 0xFFFFFF
    raw0 = read_raw()
    raw_note = ""
    if has_raw:
        agree = "agrees" if raw0 == (first & 1) else "DISAGREES"
        raw_note = (f" RAW=0x{a.raw_base + a.raw_off:08x}.bit{a.raw_bit}={level_name(raw0)} "
                    f"({agree} with CDETECT)")
    out.line(f"CDPOLL_START base=0x{a.base:08x} CDETECT=0x{first:08x} ({state_name(first & 1)}) "
             f"DEBNCE=0x{debnce:06x}{raw_note} period={a.period}s sample={a.sample_ms}ms "
             f"duration={a.duration}s segments={len(segs)}")

    sample = a.sample_ms / 1000.0
    t0 = time.monotonic()
    t_end = t0 + a.duration if a.duration > 0 else float("inf")
    total = Stats()
    seg_stats = [Stats() for _ in segs]
    seg_i = -1
    seg_start = t0
    last, since = first & 1, t0
    raw_last, raw_since = raw0, t0
    win_abs = win_n = win_tr = win_rh = win_rtr = win_lines = win_supp = 0
    win_end = t0 + a.period
    abs_windows = windows = 0
    next_ok = t0 + a.heartbeat
    skipped_kmsg = 0
    reason = "duration"

    def emit(text: str) -> None:
        nonlocal win_lines, win_supp
        if win_lines < MAX_LINES_PER_WIN:
            out.line(text)
            win_lines += 1
        else:
            win_supp += 1

    try:
        while True:
            now = time.monotonic()
            if now >= t_end:
                break
            el = now - t0
            while seg_i + 1 < len(segs) and el >= segs[seg_i + 1][0]:
                if seg_i >= 0:
                    seg_stats[seg_i].secs = now - seg_start
                seg_i += 1
                seg_start = now
                out.line(f"SEG  {seg_i + 1}/{len(segs)} @{segs[seg_i][0]:g}s {segs[seg_i][1]}")
            st = seg_stats[seg_i]
            v = regs[cd_i] & 1
            r = read_raw()
            for s in (total, st):
                s.samples += 1
                s.absent += v
                s.raw_high += r
            win_n += 1
            win_abs += v
            win_rh += r
            if v != last:
                held = now - since
                if last:
                    for s in (total, st):
                        s.longest_abs = max(s.longest_abs, held)
                emit(f"CHG  {state_name(last)}->{state_name(v)} after {held * 1000:.0f} ms")
                total.changes += 1
                st.changes += 1
                win_tr += 1
                last, since = v, now
            if has_raw and r != raw_last:
                emit(f"RAW  {level_name(raw_last)}->{level_name(r)} after {(now - raw_since) * 1000:.1f} ms")
                total.raw_changes += 1
                st.raw_changes += 1
                win_rtr += 1
                raw_last, raw_since = r, now
            if now >= win_end:
                windows += 1
                if win_abs or win_tr or win_rtr or (has_raw and win_rh != win_abs):
                    abs_windows += 1 if win_abs else 0
                    extra = f" raw_high={win_rh}/{win_n} raw_tr={win_rtr}" if has_raw else ""
                    supp = f" lines_suppressed={win_supp}" if win_supp else ""
                    out.line(f"WIN  now={state_name(v)} abs={win_abs}/{win_n} tr={win_tr}{extra}{supp}")
                elif now >= next_ok:
                    rn = f" raw={level_name(r)}" if has_raw else ""
                    out.line(f"OK   {state_name(v)}{rn} ({win_n} samples/window)")
                    next_ok = now + a.heartbeat
                skipped_kmsg += kmsg.poll(out, 20)
                win_abs = win_n = win_tr = win_rh = win_rtr = win_lines = win_supp = 0
                win_end = now + a.period
            time.sleep(sample)
    except KeyboardInterrupt:
        reason = "ctrl-c"
    except Stop:
        reason = "sigterm"
    now = time.monotonic()
    if last:
        total.longest_abs = max(total.longest_abs, now - since)
        if seg_i >= 0:
            seg_stats[seg_i].longest_abs = max(seg_stats[seg_i].longest_abs, now - since)
    if seg_i >= 0:
        seg_stats[seg_i].secs = now - seg_start
    total.secs = now - t0
    skipped_kmsg += kmsg.poll(out, 50)
    for i, (at, label) in enumerate(segs):
        if i <= seg_i:
            out.line(f"CDPOLL_SEG {i + 1}/{len(segs)} @{at:g}s {label}: {seg_stats[i].text(has_raw)}")
    out.line(f"CDPOLL_SUMMARY end={reason} {total.text(has_raw)} absent_windows={abs_windows}/{windows} "
             f"final={state_name(last)} kmsg_skipped={skipped_kmsg}")
    out.line("CDPOLL_END")
    regs.release()
    mm.close()
    os.close(fd)
    if raw_regs is not None and raw_mm is not None:
        raw_regs.release()
        raw_mm.close()
        os.close(raw_fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
