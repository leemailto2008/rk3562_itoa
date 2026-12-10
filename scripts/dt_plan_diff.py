# wk_claude/scripts/dt_plan_diff.py
"""比較兩個 Stage 2 映像的裝置樹 (Device Tree)：列出 TF 卡槽節點的 DTS 差異，並統計整個映像有多少 bytes 不同。

只讀映像檔，不改任何東西。裝置樹取自映像 boot 分區 FIT 裡的 fdt。

用法：python dt_plan_diff.py <基準映像> <比較映像> [--node mmc@ff880000] [--no-bytes]
"""
from __future__ import annotations

import argparse
import difflib
import struct
import sys
from pathlib import Path
from typing import BinaryIO

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import fix_stage2_image as fx  # noqa: E402  (重用 boot 分區定位與 FDT 解析)
import review_sd_image as rv  # noqa: E402

CHUNK = 4 * 1024 * 1024


def load_fdt(f: BinaryIO) -> tuple[bytes, int, int]:
    """回傳 (FIT 裡的 fdt 內容, boot 分區在映像內的位移, fdt 在映像內的位移)。"""
    bo = fx.find_boot(f)
    total = struct.unpack(">I", rv.read_at(f, bo, 8)[4:8])[0]
    root = rv.parse_fdt(rv.read_at(f, bo, total))
    node = root.children["images"].children["fdt"]
    pos, size = node.u32("data-position"), node.u32("data-size")
    return rv.read_at(f, bo + pos, size), bo, bo + pos


def render(name: str, val: bytes) -> str:
    """把一個屬性寫成 dtc 反組譯的樣子。"""
    if not val:
        return f"{name};"
    parts = val[:-1].split(b"\x00") if val.endswith(b"\x00") else []
    if parts and all(p and all(32 <= c < 127 for c in p) for p in parts):
        return f"{name} = " + ", ".join('"' + p.decode() + '"' for p in parts) + ";"
    if len(val) % 4 == 0:
        cells = struct.unpack(f">{len(val) // 4}I", val)
        text = f"{name} = <" + " ".join(f"0x{c:x}" for c in cells) + ">;"
        if len(cells) == 1 and cells[0] > 9:
            text += f"  /* {cells[0]} */"
        return text
    return f"{name} = [" + " ".join(f"{b:02x}" for b in val) + "];"


def node_dts(dtb: bytes, node: str) -> list[str]:
    tree = fx.fdt_tree(dtb)
    path = next((p for p in tree if p.split("/")[-1] == node), None)
    if path is None:
        raise SystemExit(f"[FAIL] 裝置樹裡找不到節點 {node}")
    return [f"{node} {{"] + ["\t" + render(k, v) for k, v in tree[path].items()] + ["};"]


def other_changes(a: bytes, b: bytes, node: str) -> list[str]:
    """節點 node 以外有沒有任何差異（應該沒有）。"""
    ta, tb = fx.fdt_tree(a), fx.fdt_tree(b)
    out = [f"節點只在其中一邊：{p}" for p in sorted(set(ta) ^ set(tb))]
    out += [f"內容不同：{p}" for p in ta if p in tb and p.split("/")[-1] != node and ta[p] != tb[p]]
    return out


def byte_diff(pa: Path, pb: Path) -> tuple[int, list[tuple[int, int]]]:
    """回傳 (不同的 byte 數, 合併後的差異區段 [(起點, 長度)])。相距 64 bytes 內的差異併成一段。"""
    count = 0
    spans: list[list[int]] = []
    with pa.open("rb") as fa, pb.open("rb") as fb:
        off = 0
        while True:
            ca, cb = fa.read(CHUNK), fb.read(CHUNK)
            if not ca and not cb:
                break
            if ca != cb:
                for i in range(max(len(ca), len(cb))):
                    if ca[i:i + 1] != cb[i:i + 1]:
                        count += 1
                        if spans and off + i - (spans[-1][0] + spans[-1][1]) < 64:
                            spans[-1][1] = off + i + 1 - spans[-1][0]
                        else:
                            spans.append([off + i, 1])
            off += max(len(ca), len(cb))
    return count, [(s, n) for s, n in spans]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("base", type=Path)
    ap.add_argument("other", type=Path)
    ap.add_argument("--node", default=fx.SD_NODE)
    ap.add_argument("--no-bytes", action="store_true", help="不做整個映像的逐 byte 比對（比較快）")
    args = ap.parse_args()

    with args.base.open("rb") as fa, args.other.open("rb") as fb:
        da, _, pos_a = load_fdt(fa)
        db, bo, pos_b = load_fdt(fb)
    print(f"基準：{args.base.name}  dtb {len(da)} bytes")
    print(f"比較：{args.other.name}  dtb {len(db)} bytes（差 {len(db) - len(da):+d}）")
    print()
    diff = list(difflib.unified_diff(node_dts(da, args.node), node_dts(db, args.node),
                                     f"a/{args.node}", f"b/{args.node}", lineterm="", n=2))
    print("\n".join(diff) if diff else "（這個節點沒有差異）")
    print()
    extra = other_changes(da, db, args.node)
    print("其他節點：" + ("完全相同" if not extra else "；".join(extra)))
    added = sum(1 for ln in diff[2:] if ln.startswith("+"))
    removed = sum(1 for ln in diff[2:] if ln.startswith("-"))
    print(f"DTS 行數：+{added} / -{removed}")

    if not args.no_bytes:
        n, spans = byte_diff(args.base, args.other)
        print()
        print(f"整個映像不同的 bytes：{n}（映像大小 {args.other.stat().st_size} bytes），分布在 {len(spans)} 段：")
        for s, ln in spans:
            where = "boot 分區 FIT" if bo <= s < bo + 64 * 1024 * 1024 else "其他位置"
            print(f"  映像位移 {s:#x}，長度 {ln}  （{where}，相對 boot 分區 {s - bo:#x}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
