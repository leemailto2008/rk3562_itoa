#!/usr/bin/env python3
"""改 Android boot.img（header v2）裝置樹裡一個 4-byte 屬性的值（長度不變），其他位元組不動。

dtb 區段和 second（RSCE）裡的 rk-kernel.dtb 兩處同步改；RSCE entry hash 和 header id 重算。
驗證：重新解析後，兩份裝置樹只有指定的那個屬性不同；變動範圍只在 header id、second、dtb 區段。
用法（實驗：TF 卡槽 dw_mmc FIFO 深度 256 → 64）：
  python patch_boot_dt_u32.py --src out/sduhs/boot_p7_dsi800_sdr104_200m.img --src-sha 37136158 \
      --node mmc@ff880000 --prop fifo-depth --old 256 --new 64 --out out/sduhs/boot_p7_dsi800_sdr104_200m_fifo64.img
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))
import build_sduhs_android_boot as bb  # noqa: E402  (BootImg、mkbootimg_id、patch_resource)
import fix_stage2_image as fx  # noqa: E402  (fdt_prop_span、fdt_tree、die)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--src-sha", required=True, help="src 的 sha256 前綴，不符就停")
    ap.add_argument("--node", required=True, help="根節點下的節點名，例如 mmc@ff880000")
    ap.add_argument("--prop", required=True)
    ap.add_argument("--old", type=int, required=True, help="目前的值，不符就停")
    ap.add_argument("--new", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    b = a.src.read_bytes()
    src_sha = hashlib.sha256(b).hexdigest()
    if not src_sha.startswith(a.src_sha.lower()):
        fx.die(f"src sha256 {src_sha[:16]} 不是 {a.src_sha}")
    bi = bb.BootImg(b)
    secs = bi.sections(b)
    if bb.mkbootimg_id(secs) != b[576:608]:
        fx.die("原映像的 header id 和 mkbootimg 算法對不上，停止")

    old_dtb = secs[4]
    off, ln = fx.fdt_prop_span(old_dtb, [a.node], a.prop)
    if ln != 4:
        fx.die(f"{a.prop} 長度 {ln}，不是 4")
    cur = struct.unpack(">I", old_dtb[off:off + 4])[0]
    if cur != a.old:
        fx.die(f"{a.prop} 目前是 {cur}，不是 --old {a.old}")
    work = bytearray(old_dtb)
    work[off:off + 4] = struct.pack(">I", a.new)
    new_dtb = bytes(work)

    t0, t1 = fx.fdt_tree(old_dtb), fx.fdt_tree(new_dtb)
    changed = [(n, p) for n in t0 for p in t0[n] if t1.get(n, {}).get(p) != t0[n][p]]
    if list(t0) != list(t1) or changed != [("/" + a.node, a.prop)]:
        fx.die(f"裝置樹差異不是只有 /{a.node} {a.prop}：{changed}")

    new_res = bb.patch_resource(secs[2], old_dtb, new_dtb)
    out = bytearray(b)
    out[bi.o_s:bi.o_s + bi.ss] = new_res
    out[bi.o_d:bi.o_d + len(new_dtb)] = new_dtb
    new_secs = [secs[0], secs[1], new_res, secs[3], new_dtb]
    out[576:608] = bb.mkbootimg_id(new_secs)

    nb = bb.BootImg(bytes(out))
    ns = nb.sections(bytes(out))
    if ns != new_secs or bb.mkbootimg_id(ns) != bytes(out[576:608]) or len(out) != len(b):
        fx.die("輸出重新解析的結果不符")
    if ns[0] != secs[0] or ns[1] != secs[1] or ns[3] != secs[3]:
        fx.die("kernel、ramdisk 或 recovery_dtbo 被改到了")
    res_dtb = fx.locate_res_dtb(new_res)
    if new_res[res_dtb[3]:res_dtb[3] + res_dtb[4]] != new_dtb:
        fx.die("RSCE 裡的 dtb 和 dtb 區段不同")
    diffs = [o for o in range(0, len(b), 4096) if out[o:o + 4096] != b[o:o + 4096]]
    allowed = [(0, 4096), (bi.o_s, bi.o_s + bi.ss), (bi.o_d, bi.end)]
    for o in diffs:
        if not any(lo <= o < hi for lo, hi in allowed):
            fx.die(f"非預期的變動區塊 {o:#x}")

    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_bytes(bytes(out))
    print(f"[OK] src {a.src.name} sha256 {src_sha[:16]}…")
    print(f"[OK] /{a.node} {a.prop}: {a.old} → {a.new}（dtb 區段與 RSCE rk-kernel.dtb 兩處，長度不變）")
    print(f"[OK] 變動的 4 KiB 區塊：{', '.join(hex(o) for o in diffs)}")
    print(f"[OK] 輸出 {a.out}（{len(out)} B）sha256 {hashlib.sha256(bytes(out)).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
