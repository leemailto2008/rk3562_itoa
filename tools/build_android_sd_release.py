#!/usr/bin/env python3
"""做給同事用的「寫完就能開機」Android SD 卡映像（balenaEtcher / Rufus 直接寫）。

以現有卡映像為底（android13_sd_nodiscard_notrim.img），在電腦上完成原本要在板子上補做的事：
  1. p7 boot 換成面板版 boot.img（整個分區大小的檔案）
  2. vendor 裡 init.tune_io.rc 那個 4 KiB 區塊換掉（readahead 32 + 開機期間超頻），寫前比對原內容
  3. userdata 擴成固定大小（預設 8 GiB），備份 GPT 放在映像結尾，保護 MBR 跟著改
  4. 填入預先格式化好的 userdata（Android sparse 映像，由板子上的 make_f2fs -S 產生）
最後算 sha256、寫 manifest。全部只寫輸出檔，不碰任何磁碟。

  python build_android_sd_release.py --base out/android_sd/android13_sd_nodiscard_notrim.img \
      --boot tmp/panel/sdboot/card1_boot_p7_dsi800_40MiB.img \
      --vendor-block tmp/sdboost/tune_io_block21526_ra32_oc85.bin --vendor-block-index 638614 \
      --vendor-block-orig-sha 67ae5ff18d85019a --userdata-mib 8192 \
      --userdata-simg out/android_sd_release/userdata_8g.simg --out out/android_sd_release/xxx.img
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import struct
import sys
import zlib
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SECTOR = 512
GPT_HDR = struct.Struct("<8sIIIIQQQQ16sQIII")  # 92 bytes


def sha256_file(p: Path, start: int = 0, length: int | None = None) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        f.seek(start)
        left = length
        while left is None or left > 0:
            n = 1 << 22 if left is None else min(1 << 22, left)
            b = f.read(n)
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def read_gpt(f) -> tuple[list, bytearray]:
    f.seek(SECTOR)
    hdr = list(GPT_HDR.unpack(f.read(GPT_HDR.size)))
    if hdr[0] != b"EFI PART":
        raise SystemExit("沒有 GPT")
    f.seek(hdr[10] * SECTOR)
    ents = bytearray(f.read(hdr[11] * hdr[12]))
    if zlib.crc32(ents) & 0xFFFFFFFF != hdr[13]:
        raise SystemExit("GPT 分區表 CRC 不對")
    return hdr, ents


def parts(hdr: list, ents: bytearray) -> list[tuple[int, str, int, int]]:
    out = []
    for i in range(hdr[11]):
        e = ents[i * hdr[12]:(i + 1) * hdr[12]]
        if e[:16] == b"\0" * 16:
            continue
        s, l = struct.unpack("<QQ", e[32:48])
        out.append((i, e[56:128].decode("utf-16le").rstrip("\0"), s, l))
    return out


def gpt_header_bytes(hdr: list, size: int) -> bytes:
    h = hdr.copy()
    h[3] = 0
    raw = GPT_HDR.pack(*h) + b"\0" * (size - GPT_HDR.size)
    h[3] = zlib.crc32(raw[:size]) & 0xFFFFFFFF
    return GPT_HDR.pack(*h) + b"\0" * (SECTOR - GPT_HDR.size)


def unsparse(simg: Path, out, offset: int, limit: int) -> int:
    """把 Android sparse 映像寫到 out 的 offset；回傳展開後大小。"""
    with simg.open("rb") as f:
        magic, major, _minor, fhs, chs, blk, total_blks, total_chunks, _crc = struct.unpack("<IHHHHIIII", f.read(28))
        if magic != 0xED26FF3A or major != 1:
            raise SystemExit(f"{simg} 不是 Android sparse 映像")
        f.seek(fhs)
        if total_blks * blk > limit:
            raise SystemExit(f"userdata 映像 {total_blks * blk} bytes 大於分區 {limit}")
        pos = 0
        for _ in range(total_chunks):
            ctype, _r, csz, tsz = struct.unpack("<HHII", f.read(12))
            if chs > 12:
                f.read(chs - 12)
            data_len = tsz - chs
            if ctype == 0xCAC1:  # raw
                out.seek(offset + pos)
                left = data_len
                while left:
                    b = f.read(min(left, 1 << 22))
                    out.write(b)
                    left -= len(b)
            elif ctype == 0xCAC2:  # fill
                fill = f.read(4)
                if fill != b"\0\0\0\0":
                    out.seek(offset + pos)
                    out.write(fill * (csz * blk // 4))
            elif ctype == 0xCAC3:  # don't care：輸出檔原本就是 0
                pass
            elif ctype == 0xCAC4:  # crc
                f.read(data_len)
                continue
            else:
                raise SystemExit(f"未知 chunk 類型 {ctype:#x}")
            pos += csz * blk
        return pos


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", type=Path, required=True)
    ap.add_argument("--base-sha", help="底圖 sha256 開頭（有給就檢查）")
    ap.add_argument("--boot", type=Path, required=True, help="p7 boot 分區整個大小的檔案")
    ap.add_argument("--vendor-block", type=Path, required=True)
    ap.add_argument("--vendor-block-index", type=int, required=True, help="卡上 4 KiB 區塊編號")
    ap.add_argument("--vendor-block-orig-sha", required=True)
    ap.add_argument("--userdata-mib", type=int, default=8192)
    ap.add_argument("--userdata-simg", type=Path, help="make_f2fs -S 產生的 sparse 映像；不給就留 0（不能開機）")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    if a.base_sha and not sha256_file(a.base).startswith(a.base_sha):
        raise SystemExit("底圖 sha256 不符")
    with a.base.open("rb") as f:
        hdr, ents = read_gpt(f)
        f.seek(0)
        mbr = bytearray(f.read(SECTOR))
    pl = parts(hdr, ents)
    names = {n: (i, s, l) for i, n, s, l in pl}
    last = max(pl, key=lambda x: x[2])
    if last[1] != "userdata":
        raise SystemExit(f"最後一個分區不是 userdata（是 {last[1]}）")
    bi, bs, bl = names["boot"]
    if a.boot.stat().st_size != (bl - bs + 1) * SECTOR:
        raise SystemExit("boot 檔案大小和 p7 分區不同")
    ui, us, _ul = names["userdata"]
    ud_sectors = a.userdata_mib * 2048
    total = us + ud_sectors + 33
    print(f"userdata {us}–{us + ud_sectors - 1}（{a.userdata_mib} MiB），映像 {total} 扇區 = {total * SECTOR} bytes")

    a.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = a.out.with_suffix(".partial")
    with a.base.open("rb") as src, tmp.open("wb") as out:
        left = us * SECTOR  # 底圖 userdata 之前全部照抄
        while left:
            b = src.read(min(left, 1 << 22))
            out.write(b)
            left -= len(b)
        out.truncate(total * SECTOR)

        out.seek(bs * SECTOR)
        out.write(a.boot.read_bytes())

        voff = a.vendor_block_index * 4096
        src.seek(voff)
        if not hashlib.sha256(src.read(4096)).hexdigest().startswith(a.vendor_block_orig_sha):
            raise SystemExit("底圖 vendor 區塊不是預期的原內容")
        vb = a.vendor_block.read_bytes()
        if len(vb) != 4096:
            raise SystemExit("vendor 區塊檔不是 4096 bytes")
        out.seek(voff)
        out.write(vb)

        esz = hdr[12]
        struct.pack_into("<Q", ents, ui * esz + 40, us + ud_sectors - 1)
        ecrc = zlib.crc32(ents) & 0xFFFFFFFF
        ent_sectors = len(ents) // SECTOR
        hsz = hdr[2]
        prim = hdr.copy()
        prim[6], prim[8], prim[13] = total - 1, total - 34, ecrc  # alt_lba, last_usable, entries crc
        back = prim.copy()
        back[5], back[6], back[10] = total - 1, 1, total - 1 - ent_sectors
        out.seek(SECTOR)
        out.write(gpt_header_bytes(prim, hsz))
        out.seek(prim[10] * SECTOR)
        out.write(ents)
        out.seek(back[10] * SECTOR)
        out.write(ents)
        out.seek((total - 1) * SECTOR)
        out.write(gpt_header_bytes(back, hsz))
        struct.pack_into("<I", mbr, 458, min(total - 1, 0xFFFFFFFF))  # 保護 MBR 的大小
        out.seek(0)
        out.write(mbr)

        if a.userdata_simg:
            n = unsparse(a.userdata_simg, out, us * SECTOR, ud_sectors * SECTOR)
            print(f"userdata 填入 {n} bytes（sparse 展開）")
    tmp.replace(a.out)

    # 檢查：重新讀 GPT、各區塊 sha
    with a.out.open("rb") as f:
        h2, e2 = read_gpt(f)
        f.seek((total - 1) * SECTOR)
        bh = GPT_HDR.unpack(f.read(GPT_HDR.size))
    p2 = {n: (s, l) for _, n, s, l in parts(h2, e2)}
    assert p2["userdata"] == (us, us + ud_sectors - 1) and bh[0] == b"EFI PART" and bh[5] == total - 1
    man = [
        f"image={a.out.name}",
        f"image_bytes={total * SECTOR}",
        f"base={a.base.name} sha256={sha256_file(a.base)}",
        f"p7 boot={a.boot.name} sha256={sha256_file(a.out, bs * SECTOR, (bl - bs + 1) * SECTOR)}",
        f"vendor block {a.vendor_block_index} ({a.vendor_block.name}) sha256="
        f"{sha256_file(a.out, a.vendor_block_index * 4096, 4096)}",
        f"userdata start={us} sectors={ud_sectors} ({a.userdata_mib} MiB)"
        f" simg={a.userdata_simg.name + ' sha256=' + sha256_file(a.userdata_simg) if a.userdata_simg else '無（全 0，不能開機）'}",
        f"gpt backup header at LBA {total - 1}; protective MBR size {min(total - 1, 0xFFFFFFFF)}",
    ]
    for n, (s, l) in sorted(p2.items(), key=lambda x: x[1][0]):
        man.append(f"  {n:<14} {s:>9}–{l:<9} {(l - s + 1) // 2048} MiB")
    man.append(f"image_sha256={sha256_file(a.out)}")
    a.out.with_name(a.out.stem + "_manifest.txt").write_text("\n".join(man) + "\n", encoding="utf-8")
    print("\n".join(man))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
