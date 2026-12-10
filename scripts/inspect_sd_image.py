# wk_claude/scripts/inspect_sd_image.py
"""檢視 SD 映像：Protective MBR、GPT 分區、各分區非零資料範圍、IDB / FIT magic（唯讀）。"""
from __future__ import annotations

import argparse
import io
import struct
import sys
import uuid
import zlib
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

SECTOR = 512


def last_nonzero_sector(data: bytes) -> int:
    """回傳最後一個非零 sector 的索引（相對），全零回傳 -1。"""
    stripped = data.rstrip(b"\x00")
    if not stripped:
        return -1
    return (len(stripped) - 1) // SECTOR


def describe_magic(blk: bytes) -> str:
    if blk[:4] == b"\xd0\x0d\xfe\xed":
        size = struct.unpack(">I", blk[4:8])[0]
        return f"FDT/FIT magic, totalsize={size} (0x{size:x})"
    if blk[:4] == b"RKNS":
        return "RKNS (IDB v2 header)"
    if struct.unpack("<I", blk[:4])[0] == 0xFCDC8C3B:
        return "IDB RC4 magic 0xFCDC8C3B"
    if blk[:8] == b"ANDROID!":
        return "Android boot image"
    return f"first bytes {blk[:8].hex()}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    img = args.image.read_bytes()
    total = len(img) // SECTOR
    print(f"image: {args.image} size={len(img)} ({total} sectors)")

    mbr = img[:SECTOR]
    print(f"MBR sig: {mbr[510:512].hex()}  part0 type=0x{mbr[450]:02x}")
    hdr = img[SECTOR:2 * SECTOR]
    sig, rev, hsize, hcrc = struct.unpack("<8sIII", hdr[:20])
    my_lba, alt_lba, first_use, last_use = struct.unpack("<QQQQ", hdr[24:56])
    disk_guid = uuid.UUID(bytes_le=hdr[56:72])
    ent_lba, n_ent, ent_size, ent_crc = struct.unpack("<QIII", hdr[72:92])
    calc = zlib.crc32(hdr[:16] + b"\x00" * 4 + hdr[20:hsize]) & 0xFFFFFFFF
    print(f"GPT sig={sig!r} rev=0x{rev:x} hdr_crc={'OK' if calc == hcrc else 'BAD'} my={my_lba} alt={alt_lba} "
          f"usable={first_use}..{last_use} entries@{ent_lba} n={n_ent} size={ent_size} disk={disk_guid}")
    ents = img[ent_lba * SECTOR: ent_lba * SECTOR + n_ent * ent_size]
    print(f"entries crc={'OK' if (zlib.crc32(ents) & 0xFFFFFFFF) == ent_crc else 'BAD'}")
    for i in range(n_ent):
        e = ents[i * ent_size:(i + 1) * ent_size]
        if e[:16] == b"\x00" * 16:
            continue
        first, last = struct.unpack("<QQ", e[32:48])
        name = e[56:128].decode("utf-16-le").rstrip("\x00")
        puid = uuid.UUID(bytes_le=e[16:32])
        part = img[first * SECTOR:(last + 1) * SECTOR]
        lnz = last_nonzero_sector(part)
        used = "all-zero" if lnz < 0 else f"data in first {lnz + 1} sectors ({(lnz + 1) * SECTOR} B)"
        print(f"  [{i}] {name:10s} LBA 0x{first:x}-0x{last:x} ({last - first + 1} sec) uuid={puid} {used}")
        if lnz >= 0:
            print(f"       magic: {describe_magic(part[:SECTOR])}")
    # 非分區區域
    for label, lba in (("LBA 0x40 (IDB)", 0x40), ("LBA 0x4000", 0x4000), ("LBA 0x5000", 0x5000)):
        if lba < total:
            print(f"{label}: {describe_magic(img[lba * SECTOR:(lba + 1) * SECTOR])}")
    lnz_all = last_nonzero_sector(img)
    print(f"last non-zero sector in image: 0x{lnz_all:x}")
    alt = img[alt_lba * SECTOR:(alt_lba + 1) * SECTOR] if alt_lba < total else b""
    print(f"backup GPT header at alt LBA present: {alt[:8] == b'EFI PART'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
