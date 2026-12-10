# wk_claude/scripts/build_stage1_payload.py
"""由 Antigravity 的 stepA_sd_boot_test.img（唯讀）產生 Stage 1 最小 SD 寫入片段，GPT 依實際卡容量重算。

輸出（預設 wk_claude/out/stage1/）：
  head.bin : LBA 0 .. IDB 結尾（Protective MBR + 主 GPT + idbloader@0x40）
  fit.bin  : uboot 分區第一份 FIT（裁掉尾端零）
  tail.bin : 備份 GPT（entries + header），寫到卡尾
  manifest.txt : 各片段 seek LBA / sector 數 / sha256
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import struct
import sys
import zlib
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

SECTOR = 512
IDB_LBA = 0x40
UBOOT_LBA = 0x4000
FIT_COPY_SECTORS = 0x1000  # uboot.img 內兩份 FIT 各佔 2 MiB


def gpt_header(base: bytes, my_lba: int, alt_lba: int, last_usable: int, entries_lba: int) -> bytes:
    hsize = struct.unpack("<I", base[12:16])[0]
    h = bytearray(base[:hsize])
    struct.pack_into("<QQ", h, 24, my_lba, alt_lba)
    struct.pack_into("<Q", h, 48, last_usable)
    struct.pack_into("<Q", h, 72, entries_lba)
    struct.pack_into("<I", h, 16, 0)
    struct.pack_into("<I", h, 16, zlib.crc32(bytes(h)) & 0xFFFFFFFF)
    return bytes(h) + b"\x00" * (SECTOR - hsize)


def protective_mbr(base: bytes, card_sectors: int) -> bytes:
    m = bytearray(base[:SECTOR])
    struct.pack_into("<I", m, 446 + 12, min(card_sectors - 1, 0xFFFFFFFF))
    return bytes(m)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--card-sectors", type=int, required=True, help="實卡 sector 數（/sys/block/mmcblk0/size）")
    parser.add_argument("--idb", type=Path, required=True, help="idbloader.img，用來確認映像 0x40 內容一致")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "out" / "stage1")
    args = parser.parse_args()

    img = args.image.read_bytes()
    idb = args.idb.read_bytes()
    if len(idb) % SECTOR:
        idb += b"\x00" * (SECTOR - len(idb) % SECTOR)
    idb_secs = len(idb) // SECTOR
    if img[IDB_LBA * SECTOR:(IDB_LBA + idb_secs) * SECTOR] != idb:
        print("[ERR] 映像 LBA 0x40 內容與 idbloader.img 不一致", file=sys.stderr)
        return 1

    hdr = img[SECTOR:2 * SECTOR]
    if hdr[:8] != b"EFI PART":
        print("[ERR] 映像無 GPT", file=sys.stderr)
        return 1
    n_ent, ent_size = struct.unpack("<II", hdr[80:88])
    ent_secs = (n_ent * ent_size + SECTOR - 1) // SECTOR
    entries = img[2 * SECTOR:(2 + ent_secs) * SECTOR]
    # 確認所有分區都落在卡容量內
    card = args.card_sectors
    alt_lba = card - 1
    last_usable = card - 1 - ent_secs - 1
    for i in range(n_ent):
        e = entries[i * ent_size:(i + 1) * ent_size]
        if e[:16] != b"\x00" * 16:
            last = struct.unpack("<Q", e[40:48])[0]
            if last > last_usable:
                print(f"[ERR] 分區 {i} 超出卡容量", file=sys.stderr)
                return 1

    head = bytearray(img[:(IDB_LBA + idb_secs) * SECTOR])
    head[0:SECTOR] = protective_mbr(img, card)
    head[SECTOR:2 * SECTOR] = gpt_header(hdr, 1, alt_lba, last_usable, 2)

    fit_full = img[UBOOT_LBA * SECTOR:(UBOOT_LBA + FIT_COPY_SECTORS) * SECTOR]
    if fit_full[:4] != b"\xd0\x0d\xfe\xed":
        print("[ERR] LBA 0x4000 不是 FIT", file=sys.stderr)
        return 1
    fit = fit_full.rstrip(b"\x00")
    fit += b"\x00" * ((SECTOR - len(fit) % SECTOR) % SECTOR)

    tail = entries + gpt_header(hdr, alt_lba, 1, last_usable, card - 1 - ent_secs)
    tail_lba = card - 1 - ent_secs

    args.out.mkdir(parents=True, exist_ok=True)
    pieces = [("head", 0, bytes(head)), ("fit", UBOOT_LBA, fit), ("tail", tail_lba, tail)]
    lines = [f"# card_sectors={card} source={args.image.name}"]
    for name, lba, data in pieces:
        (args.out / f"{name}.bin").write_bytes(data)
        gz = gzip.compress(data, compresslevel=9, mtime=0)
        (args.out / f"{name}.bin.gz").write_bytes(gz)
        line = (f"{name} seek_lba={lba} (0x{lba:x}) sectors={len(data) // SECTOR} bytes={len(data)} "
                f"sha256={hashlib.sha256(data).hexdigest()} gz_bytes={len(gz)} "
                f"gz_sha256={hashlib.sha256(gz).hexdigest()}")
        lines.append(line)
        print(line)
    (args.out / "manifest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
