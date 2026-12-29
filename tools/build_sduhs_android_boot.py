#!/usr/bin/env python3
"""把 Android SD 卡的 boot 分區（p7，boot.img header v2）改成 TF 卡槽開 UHS（SDR104、1.8 V）的版本。

只改 kernel 裝置樹，其他位元組不動：
  - dtb 區段與 second（RSCE resource）裡的 rk-kernel.dtb 兩處同步改（兩者原本內容相同）；
  - 裝置樹修改沿用 scripts/fix_stage2_image.py 的 build_sduhs_dtb：mmc@ff880000 加 sd-uhs-sdr104、
    max-frequency = --hz，LDO_REG5（vccio_sd）regulator-min-microvolt 3.3 V → 1.8 V（dtb +12 bytes）；
  - header 的 dtb_size 更新，id 依 mkbootimg 的算法重算（SHA1：各區段內容 + 長度）。
依據：Rockchip SDK rk3562-rk817-tablet-v10.dts（sdmmc0 sd-uhs-sdr104）與 rk3562-rk817.dtsi（vccio_sd 1.8–3.3 V）。

用法：
  python build_sduhs_android_boot.py --src card1_boot_p7_dsi800_40MiB.img --src-sha b7172ff1 \
      --hz 150000000 --out out/sduhs/boot_p7_dsi800_sdr104_150m.img
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fix_stage2_image as fx  # noqa: E402  (build_sduhs_dtb、locate_res_dtb、fdt_tree)

HDR_LEN = 1660  # boot_img_hdr_v2


class BootImg:
    """boot.img header v2 的欄位與各區段位置。"""

    def __init__(self, b: bytes) -> None:
        if b[:8] != b"ANDROID!":
            fx.die("不是 Android boot.img（magic 不符）")
        (self.ks, _ka, self.rs, _ra, self.ss, _sa, _ta, self.pg, self.hv, _osv) = struct.unpack_from("<10I", b, 8)
        if self.hv != 2:
            fx.die(f"header_version={self.hv}，這個工具只處理 v2")
        self.rd_sz = struct.unpack_from("<I", b, 1632)[0]
        self.hs, self.dsz = struct.unpack_from("<II", b, 1644)
        if self.hs != HDR_LEN:
            fx.die(f"header_size={self.hs}，不是 {HDR_LEN}")
        al = self.align
        self.o_k = self.pg
        self.o_r = self.o_k + al(self.ks)
        self.o_s = self.o_r + al(self.rs)
        self.o_rd = self.o_s + al(self.ss)
        self.o_d = self.o_rd + al(self.rd_sz)
        self.end = self.o_d + al(self.dsz)

    def align(self, n: int) -> int:
        return (n + self.pg - 1) // self.pg * self.pg

    def sections(self, b: bytes) -> list[bytes]:
        return [b[self.o_k:self.o_k + self.ks], b[self.o_r:self.o_r + self.rs], b[self.o_s:self.o_s + self.ss],
                b[self.o_rd:self.o_rd + self.rd_sz], b[self.o_d:self.o_d + self.dsz]]


def mkbootimg_id(secs: list[bytes]) -> bytes:
    """mkbootimg v2 的 id：SHA1(kernel, len, ramdisk, len, second, len, recovery_dtbo, len, dtb, len)。"""
    s = hashlib.sha1()
    for d in secs:
        if d:
            s.update(d)
        s.update(struct.pack("<I", len(d)))
    return s.digest().ljust(32, b"\0")


def patch_resource(res: bytes, old_dtb: bytes, new_dtb: bytes) -> bytes:
    """RSCE 裡的 rk-kernel.dtb 換成 new_dtb（原地，必須放得進原本佔用的區塊），更新 entry 長度與 hash。"""
    ent_base, hsz, algo, c_off, c_size = fx.locate_res_dtb(res)
    if res[c_off:c_off + c_size] != old_dtb:
        fx.die("resource 的 rk-kernel.dtb 和 dtb 區段不同，這個工具假設兩者相同")
    tbl_off, ent_blks = res[9], res[10]
    n_ent = struct.unpack("<I", res[12:16])[0]
    starts = []
    for i in range(n_ent):
        base = (tbl_off + i * ent_blks) * fx.SECTOR
        starts.append(struct.unpack("<I", res[base + 260:base + 264])[0] * fx.SECTOR)
    nxt = min([s for s in starts if s > c_off] or [len(res)])
    if c_off + len(new_dtb) > nxt:
        fx.die(f"新 dtb {len(new_dtb)} bytes 放不進 RSCE 的空隙（上限 {nxt - c_off}）")
    out = bytearray(res)
    out[c_off:c_off + len(new_dtb)] = new_dtb
    out[ent_base + 264:ent_base + 268] = struct.pack("<I", len(new_dtb))
    out[ent_base + 224:ent_base + 224 + hsz] = hashlib.new(algo, new_dtb).digest()
    chk = fx.locate_res_dtb(bytes(out))  # 重新解析：hash 必須對得上
    if out[chk[3]:chk[3] + chk[4]] != new_dtb:
        fx.die("RSCE 修改後讀回的 dtb 不符")
    return bytes(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, required=True, help="目前卡上的 p7 映像（整個分區大小）")
    ap.add_argument("--src-sha", default="", help="src 的 sha256 前綴，不符就停")
    ap.add_argument("--hz", type=int, default=150_000_000, help="TF 卡槽 max-frequency")
    ap.add_argument("--keep-3v3", action="store_true", help="LDO5 維持鎖 3.3 V（只開 UHS 旗標）")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    b = a.src.read_bytes()
    src_sha = hashlib.sha256(b).hexdigest()
    if a.src_sha and not src_sha.startswith(a.src_sha.lower()):
        fx.die(f"src sha256 {src_sha[:16]} 不是 {a.src_sha}")
    bi = BootImg(b)
    secs = bi.sections(b)
    if mkbootimg_id(secs) != b[576:608]:
        fx.die("原映像的 header id 和 mkbootimg 算法對不上，停止")
    if any(b[bi.end:]) or any(b[bi.o_d + bi.dsz:bi.end]):
        fx.die("boot.img 之後或 dtb 區段的補齊區不是全 0")

    old_dtb = secs[4]
    new_dtb = fx.build_sduhs_dtb(old_dtb, a.hz, a.keep_3v3)   # 內含「只有預期屬性改變」的檢查
    if bi.align(len(new_dtb)) != bi.align(len(old_dtb)):
        fx.die("新 dtb 跨過 page 邊界，dtb 區段之後的配置會變（這裡不處理）")
    new_res = patch_resource(secs[2], old_dtb, new_dtb)

    out = bytearray(b)
    out[bi.o_s:bi.o_s + bi.ss] = new_res
    out[bi.o_d:bi.o_d + len(new_dtb)] = new_dtb
    struct.pack_into("<I", out, 1648, len(new_dtb))
    new_secs = [secs[0], secs[1], new_res, secs[3], new_dtb]
    out[576:608] = mkbootimg_id(new_secs)

    # 驗證：重新解析輸出，並列出和原映像不同的範圍
    nb = BootImg(bytes(out))
    ns = nb.sections(bytes(out))
    if ns != new_secs or mkbootimg_id(ns) != bytes(out[576:608]) or len(out) != len(b):
        fx.die("輸出重新解析的結果不符")
    if ns[0] != secs[0] or ns[1] != secs[1]:
        fx.die("kernel 或 ramdisk 被改到了")
    diff_bytes: list[int] = []
    blk = 4096
    for o in range(0, len(b), blk):          # 先以 4 KiB 比，不同的區塊再逐 byte 找
        if out[o:o + blk] != b[o:o + blk]:
            diff_bytes += [o + k for k in range(min(blk, len(b) - o)) if out[o + k] != b[o + k]]
    diffs: list[tuple[int, int]] = []
    for x in diff_bytes:                      # 相鄰（間隔 < 16）的合成一段 [s, e)
        if diffs and x - diffs[-1][1] < 16:
            diffs[-1] = (diffs[-1][0], x + 1)
        else:
            diffs.append((x, x + 1))
    allowed = [(576, 608), (1648, 1652), (bi.o_s, bi.o_s + bi.ss), (bi.o_d, bi.end)]
    for s, e in diffs:
        if not any(lo <= s and e <= hi for lo, hi in allowed):
            fx.die(f"非預期的變動範圍 {s:#x}–{e:#x}")

    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_bytes(bytes(out))
    sha = hashlib.sha256(bytes(out)).hexdigest()
    ldo = "LDO5 維持 3.3 V" if a.keep_3v3 else "LDO5 min → 1.8 V"
    print(f"[OK] src {a.src.name} sha256 {src_sha[:16]}…")
    print(f"[OK] dtb {len(old_dtb)} → {len(new_dtb)} bytes：mmc@ff880000 +sd-uhs-sdr104、max-frequency {a.hz}；{ldo}")
    print(f"[OK] 變動範圍：{', '.join(f'{s:#x}-{e:#x}' for s, e in diffs)}")
    print(f"[OK] 輸出 {a.out}（{len(out)} B）sha256 {sha}")
    print(f"     boot.img 本體 {nb.end} B sha256 {hashlib.sha256(bytes(out[:nb.end])).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
