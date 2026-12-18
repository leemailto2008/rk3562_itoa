#!/usr/bin/env python3
# wk_claude/tools/build_android_sd_image.py
"""把原廠 Android 13 組成一張 TF 卡映像（Config8 從卡開 Android），只在電腦上做，不碰板子和卡。

做法（依據 docs/reports/028）：
  - sector 64 起到 0x4000 前：IDB（DDR + SPL），取自已驗證的 SD 映像 stage2_debian11_sd_fixed.img。
  - GPT：照原廠 parameter.txt 的 mtdparts（名稱、起點、大小）；userdata 先只放 --userdata-mib（全 0），
    上卡後再由 rk_mkbootcard --android 擴到卡尾。
  - 分區內容：原廠 Image/*.img；super.img 是 sparse，先展開。
  - boot.img、recovery.img：header cmdline 的 androidboot.boot_devices=ff870000.mmc（eMMC）改成 ff880000.mmc（SD），
    同長度原地改；AOSP header id 不含 cmdline，不用重算。
  - misc 一律寫 0（原廠 misc.img 會在第一次開機進 recovery --wipe_all）。
輸出：<out>/android13_sd.img、.img.gz、manifest.txt（各分區範圍與 sha256）。

用法：
  python build_android_sd_image.py                      # 用預設路徑
  python build_android_sd_image.py --no-gzip            # 只做 raw
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import re
import shutil
import struct
import sys
import uuid
import zlib
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "wk_antigravity" / "tmp" / "android_unpacked" / "stage2"
SD_IMG = ROOT / "wk_claude" / "out" / "stage2" / "stage2_debian11_sd_fixed.img"
OUT = ROOT / "wk_claude" / "out" / "android_sd"
SECTOR = 512
IDB_FIRST, IDB_END = 64, 0x4000          # IDB 範圍（sector），0x4000 是 uboot 分區起點
EMMC_DEV = b"androidboot.boot_devices=ff870000.mmc"
SD_DEV = b"androidboot.boot_devices=ff880000.mmc"
TYPE_LINUX = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4")
NS = uuid.UUID("6d79746b-726b-3335-3632-616e64736400")  # 固定命名空間：分區 GUID 每次產生都一樣
FILES = {  # 分區名 → 原廠檔名（沒列的分區寫 0）
    "uboot": "uboot.img", "dtbo": "dtbo.img", "vbmeta": "vbmeta.img", "boot": "boot.img",
    "recovery": "recovery.img", "baseparameter": "baseparameter.img", "gzpeite": "gzpeite.img",
    "logo_rk": "logo_rk.img", "super": "super.img",
}


def parse_mtdparts(param: Path) -> list[tuple[str, int, int | None]]:
    line = next(ln for ln in param.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.startswith("CMDLINE:"))
    parts = []
    for size, off, name in re.findall(r"(0x[0-9a-fA-F]+|-)@(0x[0-9a-fA-F]+)\(([^)]+)\)", line):
        parts.append((name.split(":")[0], int(off, 16), None if size == "-" else int(size, 16)))
    return parts


def patch_boot_header(data: bytes, name: str) -> bytes:
    if data[:8] != b"ANDROID!":
        raise SystemExit(f"{name} 不是 Android boot image")
    hdr, rest = bytearray(data[:2048]), data[2048:]
    n = hdr.count(EMMC_DEV)
    if n == 0:
        raise SystemExit(f"{name} header 裡找不到 {EMMC_DEV.decode()}")
    if EMMC_DEV in rest[:1 << 20] and name == "boot":
        print(f"[WARN] {name} header 之後也有 eMMC boot_devices 字串（不改）")
    hdr = bytearray(bytes(hdr).replace(EMMC_DEV, SD_DEV))
    print(f"[OK] {name}: header cmdline 改了 {n} 處 ff870000.mmc → ff880000.mmc")
    return bytes(hdr) + rest


def unsparse(path: Path, dst, base: int, limit: int) -> int:
    """展開 Android sparse image 寫到 dst 的 base 位元組起；回傳展開後大小。"""
    with path.open("rb") as f:
        magic, major, minor, fhs, chs, blk, total_blks, total_chunks, _ = struct.unpack("<IHHHHIIII", f.read(28))
        if magic != 0xED26FF3A:
            raise SystemExit(f"{path.name} 不是 sparse image")
        f.seek(fhs)
        if total_blks * blk > limit:
            raise SystemExit(f"{path.name} 展開 {total_blks * blk} B 大於分區 {limit} B")
        pos = 0
        for _ in range(total_chunks):
            ctype, _, csz, tsz = struct.unpack("<HHII", f.read(12))
            f.seek(chs - 12, 1)
            n = csz * blk
            if ctype == 0xCAC1:  # raw
                dst.seek(base + pos)
                left = n
                while left:
                    b = f.read(min(left, 1 << 22))
                    dst.write(b)
                    left -= len(b)
            elif ctype == 0xCAC2:  # fill
                fill = f.read(4)
                if fill != b"\0\0\0\0":
                    dst.seek(base + pos)
                    chunk = fill * (1 << 20)
                    left = n
                    while left:
                        w = chunk[:min(left, len(chunk))]
                        dst.write(w)
                        left -= len(w)
            elif ctype == 0xCAC3:  # don't care（已經是 0）
                pass
            elif ctype == 0xCAC4:  # crc
                f.read(4)
                continue
            else:
                raise SystemExit(f"{path.name} 未知 chunk type {ctype:#x}")
            pos += n
        return total_blks * blk


def gpt_bytes(parts: list[tuple[str, int, int]], total_sectors: int) -> tuple[bytes, bytes, bytes]:
    """回傳 (protective MBR + 主 GPT header, entries, 備份 GPT header)。"""
    entries = bytearray(128 * 128)
    for i, (name, first, size) in enumerate(parts):
        e = struct.pack("<16s16sQQQ72s", TYPE_LINUX.bytes_le, uuid.uuid5(NS, name).bytes_le,
                        first, first + size - 1, 0, name.encode("utf-16-le").ljust(72, b"\0"))
        entries[i * 128:(i + 1) * 128] = e
    ecrc = zlib.crc32(entries) & 0xFFFFFFFF
    disk_guid = uuid.uuid5(NS, "android13_sd_disk")
    last_usable = total_sectors - 34

    def header(my_lba: int, alt_lba: int, entries_lba: int) -> bytes:
        h = struct.pack("<8sIIIIQQQQ16sQIII", b"EFI PART", 0x00010000, 92, 0, 0, my_lba, alt_lba,
                        34, last_usable, disk_guid.bytes_le, entries_lba, 128, 128, ecrc)
        crc = zlib.crc32(h) & 0xFFFFFFFF
        h = h[:16] + struct.pack("<I", crc) + h[20:]
        return h.ljust(SECTOR, b"\0")

    mbr = bytearray(SECTOR)
    mbr[446:462] = struct.pack("<BBBBBBBBII", 0, 0, 2, 0, 0xEE, 0xFF, 0xFF, 0xFF, 1,
                               min(total_sectors - 1, 0xFFFFFFFF))
    mbr[510:512] = b"\x55\xaa"
    primary = bytes(mbr) + header(1, total_sectors - 1, 2)
    backup = header(total_sectors - 1, 1, total_sectors - 33)
    return primary, bytes(entries), backup


def sha256_range(f, off: int, n: int) -> str:
    h = hashlib.sha256()
    f.seek(off)
    left = n
    while left:
        b = f.read(min(left, 1 << 22))
        h.update(b)
        left -= len(b)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=SRC)
    ap.add_argument("--sd-img", type=Path, default=SD_IMG, help="取 IDB 用的 SD 映像")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--userdata-mib", type=int, default=64, help="映像裡 userdata 先放多大（全 0）")
    ap.add_argument("--no-gzip", action="store_true")
    a = ap.parse_args()

    parts = parse_mtdparts(a.src / "parameter.txt")
    ud_first = parts[-1][1]
    if parts[-1][0] != "userdata" or parts[-1][2] is not None:
        raise SystemExit("最後一個分區不是 userdata:grow")
    ud_size = a.userdata_mib * 2048
    fixed = [(n, o, s if s is not None else ud_size) for n, o, s in parts]
    for (n1, o1, s1), (n2, o2, _) in zip(fixed, fixed[1:]):
        if o1 + s1 > o2:
            raise SystemExit(f"分區重疊：{n1} 結束 {o1 + s1:#x} > {n2} 起點 {o2:#x}")
    if fixed[0][1] < IDB_END and fixed[0][0] != "security":
        raise SystemExit("第一個分區起點和 IDB 重疊")
    total = ud_first + ud_size + 33  # 加上備份 GPT
    total = (total + 2047) // 2048 * 2048
    print(f"[INFO] 分區 {len(fixed)} 個，映像 {total} sectors（{total * SECTOR / 2**30:.2f} GiB）")

    a.out.mkdir(parents=True, exist_ok=True)
    raw = a.out / "android13_sd.img"
    with a.sd_img.open("rb") as sd:
        sd.seek(IDB_FIRST * SECTOR)
        idb = sd.read((IDB_END - IDB_FIRST) * SECTOR)
    if not idb.strip(b"\0"):
        raise SystemExit("SD 映像的 IDB 範圍是空的")
    sec_off = {n: o for n, o, _ in fixed}
    # 原廠 parameter 的 security 從 0x2000 開始，和 IDB（64–0x3fff）重疊；security 沒有檔案，只寫 0，所以要確認它是空的
    sec = next(p for p in fixed if p[0] == "security")
    print(f"[INFO] security 分區 {sec[1]:#x}+{sec[2]:#x}（沒有檔案，不寫，保留 IDB 的內容）")

    manifest = [f"source={a.src}", f"idb_from={a.sd_img.name} sectors {IDB_FIRST}-{IDB_END - 1}",
                f"total_sectors={total}"]
    with raw.open("w+b") as f:
        f.truncate(total * SECTOR)
        f.seek(IDB_FIRST * SECTOR)
        f.write(idb)
        for name, off, size in fixed:
            fn = FILES.get(name)
            if not fn:
                continue
            p = a.src / "Image" / fn
            limit = size * SECTOR
            if name == "super":
                n = unsparse(p, f, off * SECTOR, limit)
            else:
                data = p.read_bytes()
                if name in ("boot", "recovery"):
                    data = patch_boot_header(data, name)
                if len(data) > limit:
                    raise SystemExit(f"{fn} {len(data)} B 大於分區 {limit} B")
                f.seek(off * SECTOR)
                f.write(data)
                n = len(data)
            manifest.append(f"{name:14s} start={off:#010x} size={size:#010x} file={fn} bytes={n} "
                            f"sha256={sha256_range(f, off * SECTOR, n)}")
            print(f"[OK] {name:14s} {off:#010x} ← {fn}（{n} B）")
        primary, entries, backup = gpt_bytes(fixed, total)
        # 主 GPT 的 entries 在 LBA 2–33，和 IDB（從 64 起）不重疊
        f.seek(0)
        f.write(primary)
        f.write(entries)
        f.seek((total - 33) * SECTOR)
        f.write(entries)
        f.write(backup)
        img_sha = sha256_range(f, 0, total * SECTOR)
    manifest.append(f"image_bytes={total * SECTOR}")
    manifest.append(f"image_sha256={img_sha}")
    manifest.append("misc=全 0（不用原廠 misc.img 的 --wipe_all）")
    manifest.append(f"boot/recovery: header cmdline {EMMC_DEV.decode()} → {SD_DEV.decode()}")
    (a.out / "android13_sd_manifest.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8", newline="\n")
    print(f"[OK] {raw}（sha256 {img_sha}）")
    if not a.no_gzip:
        gz = raw.with_suffix(".img.gz")
        with raw.open("rb") as src, gzip.open(gz, "wb", compresslevel=1) as dst:
            shutil.copyfileobj(src, dst, 1 << 22)
        print(f"[OK] {gz}（{gz.stat().st_size} B）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
