# wk_claude/scripts/review_sd_image.py
"""唯讀審查 Rockchip SD 映像（大檔以 seek 讀取，不整檔載入）。

檢查：Protective MBR、主/備 GPT（header/entries CRC、一致性、重疊）、IDB @0x40 與參考 idbloader 比對、
uboot 分區雙份 FIT（每個 image 的 sha256 hash 節點）、boot 分區 FIT（hash + fdt /chosen/bootargs +
resource 內 DTB 的 bootargs）、misc 是否全零、各分區檔案系統 magic 與 ext4 大小是否超出分區。
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
import uuid
import zlib
from pathlib import Path
from typing import BinaryIO

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SECTOR = 512
FDT_MAGIC = 0xD00DFEED
FAILS: list[str] = []


def check(ok: bool, msg: str) -> bool:
    print(f"  [{'OK' if ok else 'FAIL'}] {msg}")
    if not ok:
        FAILS.append(msg)
    return ok


def read_at(f: BinaryIO, off: int, n: int) -> bytes:
    f.seek(off)
    return f.read(n)


# ---------------- 最小 FDT 解析器 ----------------
class Node:
    def __init__(self, name: str) -> None:
        self.name = name
        self.props: dict[str, bytes] = {}
        self.children: dict[str, Node] = {}

    def str_prop(self, key: str) -> str | None:
        v = self.props.get(key)
        return v.rstrip(b"\x00").decode("utf-8", errors="replace") if v is not None else None

    def u32(self, key: str) -> int | None:
        v = self.props.get(key)
        return struct.unpack(">I", v[:4])[0] if v is not None and len(v) >= 4 else None


def parse_fdt(blob: bytes) -> Node:
    magic, total, off_struct, off_strings = struct.unpack(">IIII", blob[:16])
    if magic != FDT_MAGIC:
        raise ValueError("not FDT")
    strings = blob[off_strings:]
    pos = off_struct
    root: Node | None = None
    stack: list[Node] = []
    while True:
        tok = struct.unpack(">I", blob[pos:pos + 4])[0]
        pos += 4
        if tok == 1:  # BEGIN_NODE
            end = blob.index(b"\x00", pos)
            node = Node(blob[pos:end].decode("utf-8", errors="replace"))
            pos = (end + 4) & ~3
            if stack:
                stack[-1].children[node.name] = node
            else:
                root = node
            stack.append(node)
        elif tok == 2:  # END_NODE
            stack.pop()
        elif tok == 3:  # PROP
            ln, nameoff = struct.unpack(">II", blob[pos:pos + 8])
            pos += 8
            name = strings[nameoff:strings.index(b"\x00", nameoff)].decode()
            stack[-1].props[name] = blob[pos:pos + ln]
            pos = (pos + ln + 3) & ~3
        elif tok == 4:  # NOP
            continue
        elif tok == 9:  # END
            break
        else:
            raise ValueError(f"bad FDT token {tok}")
    assert root is not None
    return root


def fit_image_data(f: BinaryIO, fit_off: int, fit_total: int, node: Node) -> bytes | None:
    if "data" in node.props:
        return node.props["data"]
    size = node.u32("data-size")
    if size is None:
        return None
    if "data-position" in node.props:
        return read_at(f, fit_off + node.u32("data-position"), size)
    if "data-offset" in node.props:
        return read_at(f, fit_off + ((fit_total + 3) & ~3) + node.u32("data-offset"), size)
    return None


def review_fit(f: BinaryIO, fit_off: int, label: str) -> tuple[Node | None, dict[str, bytes]]:
    head = read_at(f, fit_off, 64)
    if struct.unpack(">I", head[:4])[0] != FDT_MAGIC:
        check(False, f"{label}: 位置 0x{fit_off:x} 不是 FIT/FDT magic")
        return None, {}
    total = struct.unpack(">I", head[4:8])[0]
    root = parse_fdt(read_at(f, fit_off, total))
    images = root.children.get("images")
    if images is None:
        check(False, f"{label}: 沒有 /images 節點")
        return root, {}
    datas: dict[str, bytes] = {}
    for name, img in images.children.items():
        data = fit_image_data(f, fit_off, total, img)
        if data is None:
            check(False, f"{label}: image '{name}' 找不到資料")
            continue
        datas[name] = data
        hashes = [c for c in img.children.values() if c.name.startswith("hash")]
        if not hashes:
            check(False, f"{label}: image '{name}' 沒有 hash 節點（SPL/U-Boot 無法校驗）")
        for h in hashes:
            algo = h.str_prop("algo")
            want = h.props.get("value", b"").hex()
            if algo in ("sha256", "sha1", "md5"):
                got = hashlib.new(algo, data).hexdigest()
                check(got == want, f"{label}: {name:9s} {len(data):>9} B {algo} {'== ' if got == want else '!= '}{want[:16]}…")
            elif algo == "crc32":
                got = f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"
                check(got == want, f"{label}: {name:9s} crc32 {got} vs {want}")
            else:
                print(f"  [--] {label}: {name} hash algo={algo} 未檢查")
    confs = root.children.get("configurations")
    if confs is not None:
        print(f"  [..] {label}: default conf = {confs.str_prop('default')}, "
              f"configs = {[c for c in confs.children]}")
    return root, datas


def dtb_bootargs(blob: bytes) -> str | None:
    try:
        root = parse_fdt(blob)
    except (ValueError, IndexError, struct.error):
        return None
    chosen = root.children.get("chosen")
    return chosen.str_prop("bootargs") if chosen else None


def resource_dtbs(res: bytes) -> list[tuple[str, bytes]]:
    """解析 Rockchip RSCE resource，回傳 (檔名, 內容)；格式不符時退而掃 FDT magic。"""
    out: list[tuple[str, bytes]] = []
    if res[:4] == b"RSCE":
        hdr_blks, tbl_off, ent_blks = res[8], res[9], res[10]
        # struct resource_ptn_header 未 packed：tbl_entry_num (u32) 對齊到 offset 12，不是 11
        n = struct.unpack("<I", res[12:16])[0]
        for i in range(n):
            e = res[(tbl_off + i * ent_blks) * SECTOR:(tbl_off + (i + 1) * ent_blks) * SECTOR]
            if e[:4] != b"ENTR":
                continue
            path = e[4:260].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            off_blk, size = struct.unpack("<II", e[260:268])
            out.append((path, res[off_blk * SECTOR:off_blk * SECTOR + size]))
        _ = hdr_blks
        return out
    idx = 0
    while (idx := res.find(b"\xd0\x0d\xfe\xed", idx)) >= 0:
        total = struct.unpack(">I", res[idx + 4:idx + 8])[0]
        out.append((f"@0x{idx:x}", res[idx:idx + total]))
        idx += 4
    return out


def fs_magic(f: BinaryIO, off: int) -> str:
    sb = read_at(f, off + 1024, 1024)
    if sb[56:58] == b"\x53\xef":
        blocks = struct.unpack("<I", sb[4:8])[0] | (struct.unpack("<I", sb[0x150:0x154])[0] << 32)
        bsize = 1024 << struct.unpack("<I", sb[24:28])[0]
        label = sb[120:136].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        return f"ext4 size={blocks * bsize} label='{label}'"
    boot = read_at(f, off, 512)
    if boot[510:512] == b"\x55\xaa" and (b"FAT" in boot[0x36:0x3e] or b"FAT32" in boot[0x52:0x5a]):
        return "vfat"
    if not boot.strip(b"\x00") and not sb.strip(b"\x00"):
        return "empty(zero)"
    return f"unknown({boot[:8].hex()})"


def parse_gpt(f: BinaryIO, hdr_lba: int, label: str) -> tuple[dict, list[dict]]:
    hdr = read_at(f, hdr_lba * SECTOR, SECTOR)
    if hdr[:8] != b"EFI PART":
        check(False, f"{label} GPT header @LBA {hdr_lba} 不存在")
        return {}, []
    hsize, hcrc = struct.unpack("<II", hdr[12:20])
    calc = zlib.crc32(hdr[:16] + b"\x00" * 4 + hdr[20:hsize]) & 0xFFFFFFFF
    my_lba, alt_lba, first_use, last_use = struct.unpack("<QQQQ", hdr[24:56])
    ent_lba, n_ent, ent_size, ent_crc = struct.unpack("<QIII", hdr[72:92])
    ents_raw = read_at(f, ent_lba * SECTOR, n_ent * ent_size)
    check(calc == hcrc, f"{label} GPT header CRC (my={my_lba} alt={alt_lba} usable={first_use}..{last_use})")
    check((zlib.crc32(ents_raw) & 0xFFFFFFFF) == ent_crc, f"{label} GPT entries CRC (@LBA {ent_lba})")
    parts = []
    for i in range(n_ent):
        e = ents_raw[i * ent_size:(i + 1) * ent_size]
        if e[:16] == b"\x00" * 16:
            continue
        first, last, attrs = struct.unpack("<QQQ", e[32:56])
        parts.append({"idx": i + 1, "name": e[56:128].decode("utf-16-le").rstrip("\x00"),
                      "first": first, "last": last, "attrs": attrs,
                      "type": str(uuid.UUID(bytes_le=e[0:16])), "guid": str(uuid.UUID(bytes_le=e[16:32]))})
    return {"my": my_lba, "alt": alt_lba, "first_use": first_use, "last_use": last_use,
            "ents": ents_raw, "disk": str(uuid.UUID(bytes_le=hdr[56:72]))}, parts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("image", type=Path)
    ap.add_argument("--idb", type=Path, help="參考 idbloader.img")
    ap.add_argument("--ref-uboot", type=Path, help="原廠 uboot.img（比對差異位元組）")
    ap.add_argument("--ref-boot", type=Path, help="原廠 boot.img（比對 kernel/resource 是否未變）")
    ap.add_argument("--card-sectors", type=int, default=0)
    ap.add_argument("--forbid-uuid-prefix", action="append", default=[],
                    help="不得出現在 SD 分區 GUID 的前綴（例如 eMMC 原有 PARTUUID）")
    args = ap.parse_args()

    size = args.image.stat().st_size
    total = size // SECTOR
    print(f"# {args.image}\n  size={size} B ({total} sectors, {size / 2**30:.2f} GiB)")
    with args.image.open("rb") as f:
        print("\n## 1. MBR / GPT")
        mbr = read_at(f, 0, SECTOR)
        check(mbr[510:512] == b"\x55\xaa" and mbr[450] == 0xEE, "Protective MBR (0x55AA, type 0xEE)")
        pri, parts = parse_gpt(f, 1, "主")
        if not pri:
            return 1
        check(pri["alt"] == total - 1, f"主 GPT alt_lba={pri['alt']} 指向映像最後一個 sector ({total - 1})")
        bak, bparts = parse_gpt(f, pri["alt"], "備")
        if bak:
            check(bak["ents"] == pri["ents"], "主/備 GPT entries 內容一致")
        if args.card_sectors:
            print(f"  [..] 寫到 {args.card_sectors} sectors 的卡後，備份 GPT 會在 LBA {pri['alt']}（非卡尾 "
                  f"{args.card_sectors - 1}）→ 需 `sgdisk -e` 或忽略 'Invalid Backup GPT' 警告")
        print(f"  disk GUID={pri['disk']}")
        print("  #  name          first      last        sectors     MiB    attrs  PARTUUID")
        prev_last = pri["first_use"] - 1
        for p in sorted(parts, key=lambda x: x["first"]):
            n = p["last"] - p["first"] + 1
            print(f"  {p['idx']:<2} {p['name']:12s} 0x{p['first']:07x} 0x{p['last']:07x} {n:>10} "
                  f"{n * SECTOR / 2**20:>8.1f}  {p['attrs']:#x}  {p['guid']}")
            if p["first"] <= prev_last:
                check(False, f"分區 {p['name']} 與前一分區重疊")
            prev_last = p["last"]
        check(prev_last <= pri["last_use"], "最後一個分區未超出 last_usable_lba")
        guids = [p["guid"] for p in parts]
        check(len(set(guids)) == len(guids), "分區 PARTUUID 互不重複")
        for pre in args.forbid_uuid_prefix:
            hit = [p["name"] for p in parts if p["guid"].lower().startswith(pre.lower())]
            check(not hit, f"沒有 SD 分區 PARTUUID 以 '{pre}' 開頭 {hit if hit else ''}")
        byname = {p["name"]: p for p in parts}

        print("\n## 2. IDB @ LBA 0x40")
        idb_head = read_at(f, 0x40 * SECTOR, 4)
        check(idb_head == b"RKNS", f"LBA 0x40 magic = {idb_head!r}")
        if args.idb:
            ref = args.idb.read_bytes()
            got = read_at(f, 0x40 * SECTOR, len(ref))
            check(got == ref, f"IDB 與 {args.idb.name} 逐位元一致 ({len(ref)} B, sha256 {hashlib.sha256(ref).hexdigest()[:16]}…)")
        if "uboot" in byname:
            check(byname["uboot"]["first"] > 0x40 + 2048, "IDB 區不與 uboot 分區重疊")

        print("\n## 3. uboot 分區 FIT")
        if "uboot" in byname:
            ub = byname["uboot"]["first"] * SECTOR
            for copy, off in (("copy0", ub), ("copy1", ub + 0x200000)):
                _, datas = review_fit(f, off, f"uboot {copy}")
                if "uboot" in datas:
                    d = datas["uboot"]
                    for key in (b"bootdelay=0", b"bootdelay=3"):
                        print(f"  [..] uboot {copy}: '{key.decode()}' 出現 {d.count(key)} 次")
            if args.ref_uboot:
                ref = args.ref_uboot.read_bytes()
                mine = read_at(f, ub, len(ref))
                diff = [i for i in range(len(ref)) if ref[i] != mine[i]]
                print(f"  [..] 與 {args.ref_uboot.name} 相比，差異位元組 {len(diff)} 個")
                if diff:
                    runs: list[list[int]] = []
                    for i in diff:
                        if runs and i - runs[-1][1] <= 1:
                            runs[-1][1] = i
                        else:
                            runs.append([i, i])
                    for a, b in runs[:20]:
                        print(f"       0x{a:06x}-0x{b:06x} ({b - a + 1} B): {ref[a:b + 1][:24]!r} -> {mine[a:b + 1][:24]!r}")
                    if len(runs) > 20:
                        print(f"       ... 共 {len(runs)} 段")
        else:
            check(False, "沒有 uboot 分區")

        print("\n## 4. misc 分區")
        if "misc" in byname:
            p = byname["misc"]
            data = read_at(f, p["first"] * SECTOR, (p["last"] - p["first"] + 1) * SECTOR)
            check(not data.strip(b"\x00"), f"misc 全零 ({len(data)} B)")
        else:
            check(False, "沒有 misc 分區")

        print("\n## 5. boot 分區 FIT")
        if "boot" in byname:
            bo = byname["boot"]["first"] * SECTOR
            root, datas = review_fit(f, bo, "boot")
            ba_fit = dtb_bootargs(datas["fdt"]) if "fdt" in datas else None
            print(f"  [..] FIT fdt /chosen/bootargs:\n       {ba_fit}")
            if "resource" in datas:
                for path, blob in resource_dtbs(datas["resource"]):
                    if path.endswith(".dtb") or path.startswith("@"):
                        ba = dtb_bootargs(blob)
                        same = ba == ba_fit
                        check(same, f"resource '{path}' bootargs 與 FIT fdt 一致" +
                              ("" if same else f"\n       resource: {ba}"))
            if args.ref_boot:
                rf = args.ref_boot.open("rb")
                with rf:
                    rh = rf.read(64)
                    rtotal = struct.unpack(">I", rh[4:8])[0]
                    rroot = parse_fdt(read_at(rf, 0, rtotal))
                    for name, img in rroot.children["images"].children.items():
                        rd = fit_image_data(rf, 0, rtotal, img)
                        if name in datas and rd is not None:
                            same = rd == datas[name]
                            print(f"  [..] boot {name}: {'與原廠相同' if same else '已修改'}")
                            if name == "fdt" and not same:
                                print(f"       原廠 bootargs: {dtb_bootargs(rd)}")
        else:
            check(False, "沒有 boot 分區")

        print("\n## 6. 其他分區檔案系統")
        for p in sorted(parts, key=lambda x: x["first"]):
            if p["name"] in ("uboot", "misc", "boot"):
                continue
            psize = (p["last"] - p["first"] + 1) * SECTOR
            fs = fs_magic(f, p["first"] * SECTOR)
            print(f"  [..] {p['name']:12s} {fs}")
            if fs.startswith("ext4"):
                fsz = int(fs.split("size=")[1].split()[0])
                check(fsz <= psize, f"{p['name']} ext4 大小 {fsz} ≤ 分區 {psize}")

    print("\n## 結論")
    print("  全部通過" if not FAILS else f"  {len(FAILS)} 項 FAIL：\n   - " + "\n   - ".join(FAILS))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
