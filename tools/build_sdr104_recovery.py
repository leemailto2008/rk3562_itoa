#!/usr/bin/env python3
"""把 SD 版 recovery 映像的裝置樹換成 SDR104 版（從 boot_p7_dsi800_sdr104_200m.img 取），其他內容不動。

用途：Config8 從 SanDisk 進 recovery。recovery 的系統全在 ramdisk（RAM）裡，進去之後 SanDisk 可以拔掉，
卡槽換插任何一張卡，用 SDR104 唯讀量測。只在 PC 上產生檔案，不寫卡。

  - second（RSCE resource）裡的 rk-kernel.dtb 和 dtb 區段都換成新的 dtb（新的比舊的短，原地放得下）；
  - header 的 dtb_size 更新，id 依 mkbootimg 重算；kernel、ramdisk 逐 byte 相同。

用法：python build_sdr104_recovery.py --recovery <整個分區或映像> --dtb-from out/sduhs/boot_p7_dsi800_sdr104_200m.img --out out/sduhs/recovery_dsi800_sdr104_200m.img
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_sduhs_android_boot as bb  # noqa: E402

fx = bb.fx


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--recovery", type=Path, required=True)
    ap.add_argument("--dtb-from", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    whole = a.recovery.read_bytes()
    bi = bb.BootImg(whole)
    b = whole[:bi.end]
    if any(whole[bi.end:]):
        fx.die("recovery 映像之後不是全 0")
    secs = bi.sections(b)
    if bb.mkbootimg_id(secs) != b[576:608]:
        fx.die("原映像的 header id 對不上")
    src = a.dtb_from.read_bytes()
    new = bb.BootImg(src).sections(src)[4]
    t = fx.fdt_tree(new)
    node = next(v for k, v in t.items() if k.endswith("mmc@ff880000"))
    if "sd-uhs-sdr104" not in node:
        fx.die("來源 dtb 沒有 sd-uhs-sdr104")
    old = secs[4]
    res = bb.patch_resource(secs[2], old, new)
    out = bytearray(b)
    out[bi.o_s:bi.o_s + bi.ss] = res
    out[bi.o_d:bi.end] = bytes(bi.end - bi.o_d)
    out[bi.o_d:bi.o_d + len(new)] = new
    struct.pack_into("<I", out, 1648, len(new))
    out[576:608] = bb.mkbootimg_id([secs[0], secs[1], res, secs[3], new])
    nb = bb.BootImg(bytes(out))
    ns = nb.sections(bytes(out))
    if ns[0] != secs[0] or ns[1] != secs[1] or ns[3] != secs[3] or ns[4] != new or bb.mkbootimg_id(ns) != bytes(out[576:608]):
        fx.die("輸出重新解析的結果不符")
    if out[:576] != b[:576] or out[608:1648] != b[608:1648]:
        fx.die("header 有非預期的變動")
    c = fx.locate_res_dtb(ns[2])
    if ns[2][c[3]:c[3] + c[4]] != new:
        fx.die("resource 裡的 dtb 不符")
    a.out.write_bytes(bytes(out))
    print(f"[OK] dtb {len(old)} → {len(new)} bytes，kernel／ramdisk 不變")
    print(f"[OK] {a.out}：{len(out)} bytes（{len(out) / 1048576:.1f} MiB），sha256 {hashlib.sha256(bytes(out)).hexdigest()[:16]}")
    print(f"     原映像前 {bi.end} bytes sha256 {hashlib.sha256(b).hexdigest()[:16]}（還原用）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
