#!/usr/bin/env python3
# wk_claude/scripts/bin_patch.py
"""兩個同樣大小的二進位檔之間的差異檔：只傳差異（例如串口很慢、板上已經有基準檔時）。

  make  <基準檔> <新檔> <差異檔>    在電腦上產生差異檔（記錄基準與結果的 sha256）
  apply <基準檔> <差異檔> <輸出檔>  在板子上套用；基準 sha256 不符就不做，結果 sha256 不符就刪掉輸出

格式：b"RKPT1\\n"、基準 sha256（32 B）、結果 sha256（32 B）、總長（u64）、段數（u32），
      每段：位移（u64）、長度（u32）、內容。全部 little-endian。只用標準函式庫（板上 Python 3.9 也能跑）。
"""
from __future__ import annotations

import hashlib
import struct
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

MAGIC = b"RKPT1\n"
MERGE_GAP = 64


def die(msg: str) -> None:
    print(f"[ERR] {msg}", file=sys.stderr)
    raise SystemExit(1)


def make(base: Path, new: Path, out: Path) -> None:
    a, b = base.read_bytes(), new.read_bytes()
    if len(a) != len(b):
        die("兩個檔案大小不同")
    regions: list[tuple[int, int]] = []
    i, n = 0, len(a)
    while i < n:
        if a[i] == b[i]:
            i += 1
            continue
        j = i + 1
        while j < n:
            if a[j] != b[j]:
                j += 1
            elif a[j:j + MERGE_GAP] != b[j:j + MERGE_GAP]:
                j += 1
            else:
                break
        regions.append((i, j))
        i = j
    with out.open("wb") as f:
        f.write(MAGIC + hashlib.sha256(a).digest() + hashlib.sha256(b).digest())
        f.write(struct.pack("<QI", n, len(regions)))
        for s, e in regions:
            f.write(struct.pack("<QI", s, e - s) + b[s:e])
    total = sum(e - s for s, e in regions)
    print(f"[OK] {len(regions)} 段、共 {total} B 不同；差異檔 {out}（{out.stat().st_size} B）")
    print(f"     基準 sha256 {hashlib.sha256(a).hexdigest()}")
    print(f"     結果 sha256 {hashlib.sha256(b).hexdigest()}")


def apply(base: Path, patch: Path, out: Path) -> None:
    p = patch.read_bytes()
    if not p.startswith(MAGIC):
        die("不是 RKPT1 差異檔")
    pos = len(MAGIC)
    want_base, want_new = p[pos:pos + 32], p[pos + 32:pos + 64]
    pos += 64
    n, cnt = struct.unpack("<QI", p[pos:pos + 12])
    pos += 12
    buf = bytearray(base.read_bytes())
    if len(buf) != n:
        die(f"基準檔大小 {len(buf)}，差異檔要的是 {n}")
    if hashlib.sha256(buf).digest() != want_base:
        die("基準檔 sha256 不符，不套用")
    for _ in range(cnt):
        off, ln = struct.unpack("<QI", p[pos:pos + 12])
        pos += 12
        buf[off:off + ln] = p[pos:pos + ln]
        pos += ln
    if pos != len(p):
        die("差異檔長度不對")
    got = hashlib.sha256(buf).digest()
    if got != want_new:
        die("套用後 sha256 不符，不輸出")
    out.write_bytes(buf)
    print(f"[OK] 套用 {cnt} 段 → {out}，sha256 {got.hex()}")


def main() -> int:
    if len(sys.argv) != 5 or sys.argv[1] not in ("make", "apply"):
        print(__doc__)
        return 2
    cmd, x, y, z = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
    (make if cmd == "make" else apply)(x, y, z)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
