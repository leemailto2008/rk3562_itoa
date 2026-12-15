#!/usr/bin/env python3
"""產生「卡上 U-Boot 不看卡片偵測腳」的 uboot.img（只產生檔案，不寫卡）。

背景（2026-12-15 查到的）：
  - 卡上 U-Boot 判斷有沒有卡：drivers/mmc/dw_mmc.c dwmci_get_cd()
      有 cd-gpios → 有卡 = !dm_gpio_get_value(cd-gpios)
      沒有       → 有卡 = (SDMMC_CDETECT bit0 == 0)
    rockchip-linux/u-boot next-dev；non-removable 在這裡不算數。
  - 12-15 18:10 卡 3（Config8）：卡上 SPL 已經從卡讀完 FIT、sha256 全 OK，
    0.8 秒後卡上 U-Boot 印 "MMC: no card present"，就不讀卡了。
修法：在 FIT 內的 U-Boot dtb（/images/fdt）
  1. /pinctrl/gpio@ff260000（GPIO0）加 phandle
  2. /mmc@ff880000 加 cd-gpios = <GPIO0 30 0>   （GPIO0_D6，flags 0 = active-high）
GPIO0_D6 沒有實體腳位：TRM Part1 p.366 GPIO0D_IOMUX_SEL_L 只有 D0、D1，bit15:7 reserved；
U-Boot pinctrl-rk3562.c 的 gpio0 bank 宣告 32 腳，所以 offset 30 可以 request。
它的 GPIO_EXT_PORT（0xFF260070，TRM Part2 p.1468）bit30 在 rkb1、rkb2 上實測都是 0，
dm_gpio_get_value()=0 → dwmci_get_cd()=1（有卡）。U-Boot 的 gpio request 只清 DDR 位元、
不動 iomux（drivers/gpio/rk_gpio.c），沒有實體腳就不會影響任何線路。

FIT 的處理：fdt 是最後一個 image（data-position 最大），變大不會壓到別的 image；
更新 fdt 的 data-size 和 hash（sha256），兩份備份（0x0、0x200000）寫成一樣。
SPL 開機時會驗每個 image 的 sha256（log：'## Checking fdt ... sha256(...) + OK'）；
conf 的 signature 節點沒有 value，log 顯示 'Verified-boot: 0'，不需要簽章。

用法：
  python make_uboot_cdfix.py --src <原 uboot.img> --out <輸出 uboot.img>
  python make_uboot_cdfix.py --check <uboot.img>     # 只檢查／列出 sdmmc 節點
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fdt_lite import Fdt, Node, node_text, parse  # noqa: E402

COPY_SIZE = 0x200000          # Rockchip uboot.img：同一份 FIT 放兩次，各 2 MiB
SD_NODE = "/mmc@ff880000"
GPIO0_NODE = "/pinctrl/gpio@ff260000"
CD_PIN = 30                   # GPIO0_D6（沒有實體腳位）
CD_FLAGS = 0                  # GPIO_ACTIVE_HIGH
NEW_PHANDLE = 0x100000F0      # 要確認沒被用過


class FitError(RuntimeError):
    pass


def u32(v: bytes | None) -> int:
    if v is None or len(v) != 4:
        raise FitError("屬性不是單一 u32")
    return struct.unpack(">I", v)[0]


def fit_header(copy: bytes) -> tuple[int, Fdt]:
    if copy[:4] != b"\xd0\x0d\xfe\xed":
        raise FitError("開頭不是 FIT（FDT magic 不符）")
    total = struct.unpack(">I", copy[4:8])[0]
    return total, parse(copy[:total])


def images(fit: Fdt) -> list[Node]:
    imgs = fit.root.find("/images")
    if imgs is None:
        raise FitError("FIT 沒有 /images")
    return imgs.children


def verify_copy(copy: bytes, label: str) -> dict[str, tuple[int, int, str]]:
    """檢查每個 image 的 sha256，回傳 {名稱: (位置, 長度, sha256)}。"""
    _total, fit = fit_header(copy)
    out: dict[str, tuple[int, int, str]] = {}
    for n in images(fit):
        pos = u32(n.prop("data-position"))
        size = u32(n.prop("data-size"))
        h = n.find("hash")
        if h is None or (h.prop("algo") or b"").rstrip(b"\0") != b"sha256":
            raise FitError(f"{label} {n.name} 沒有 sha256 hash 節點")
        want = h.prop("value") or b""
        got = hashlib.sha256(copy[pos:pos + size]).digest()
        if got != want:
            raise FitError(f"{label} {n.name} sha256 不符：{got.hex()[:16]} ≠ {want.hex()[:16]}")
        if pos + size > COPY_SIZE:
            raise FitError(f"{label} {n.name} 超過 2 MiB 邊界")
        out[n.name] = (pos, size, got.hex())
    return out


def fdt_of(copy: bytes) -> tuple[Node, bytes]:
    _total, fit = fit_header(copy)
    for n in images(fit):
        if n.name == "fdt":
            pos = u32(n.prop("data-position"))
            size = u32(n.prop("data-size"))
            return n, copy[pos:pos + size]
    raise FitError("FIT 沒有 fdt image")


def all_phandles(root: Node) -> set[int]:
    return {u32(n.prop("phandle")) for _p, n in root.walk() if n.prop("phandle") is not None}


def tree_props(root: Node) -> dict[tuple[str, str], bytes]:
    return {(p, k): v for p, n in root.walk() for k, v in n.props}


FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9


def fdt_insert_prop(blob: bytes, node_path: str, name: str, value: bytes,
                    after: str | None = None) -> bytes:
    """最小改動：在節點內插入一個屬性，其餘位元組照舊。

    屬性名稱已在 strings 區就沿用，沒有就加在 strings 區最後；更新表頭的
    totalsize、off_dt_strings、size_dt_struct、size_dt_strings。
    插入點：after 屬性之後；沒給或找不到就放在該節點最後一個屬性之後。
    """
    (magic, total, off_struct, off_strings, off_rsv, version, last_comp,
     cpuid, size_strings, size_struct) = struct.unpack(">10I", blob[:40])
    if magic != 0xD00DFEED or version < 17:
        raise FitError("dtb 表頭不是 v17")
    if off_strings != off_struct + size_struct or total != off_strings + size_strings:
        raise FitError("dtb 區段排列不是 struct→strings→結尾，這個編輯器不處理")
    strings = blob[off_strings:off_strings + size_strings]
    want = [p for p in node_path.split("/") if p]
    pos = off_struct
    stack: list[str] = []
    insert_at = None
    last_prop_end = None
    in_target = False
    while True:
        tok = struct.unpack(">I", blob[pos:pos + 4])[0]
        tok_pos = pos
        pos += 4
        if tok == FDT_BEGIN_NODE:
            if in_target and insert_at is None:
                insert_at = last_prop_end if last_prop_end is not None else tok_pos
                break
            e = blob.index(b"\0", pos)
            stack.append(blob[pos:e].decode())
            pos = (e + 4) & ~3
            in_target = stack[1:] == want
            if in_target:
                last_prop_end = pos
        elif tok == FDT_END_NODE:
            if in_target:
                insert_at = last_prop_end
                break
            stack.pop()
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack(">II", blob[pos:pos + 8])
            pname = strings[nameoff:strings.index(b"\0", nameoff)].decode()
            pos = (pos + 8 + ln + 3) & ~3
            if in_target:
                if pname == name:
                    raise FitError(f"{node_path} 已經有 {name}")
                last_prop_end = pos
                if after is not None and pname == after:
                    insert_at = pos
                    break
        elif tok == FDT_NOP:
            continue
        elif tok == FDT_END:
            break
        else:
            raise FitError(f"未知 token {tok:#x}")
    if insert_at is None:
        raise FitError(f"找不到節點 {node_path}")
    # 名稱在 strings 區：要完整的一個字串（前一個位元組是 NUL 或在開頭）
    nameoff = -1
    needle = name.encode() + b"\0"
    i = strings.find(needle)
    while i >= 0:
        if i == 0 or strings[i - 1] == 0:
            nameoff = i
            break
        i = strings.find(needle, i + 1)
    new_strings = strings
    if nameoff < 0:
        nameoff = len(strings)
        new_strings = strings + needle
    prop = struct.pack(">III", FDT_PROP, len(value), nameoff) + value + bytes(-len(value) % 4)
    new_struct = blob[off_struct:insert_at] + prop + blob[insert_at:off_struct + size_struct]
    head = blob[:off_struct]
    new_off_strings = off_struct + len(new_struct)
    new_total = new_off_strings + len(new_strings)
    hdr = struct.pack(">10I", magic, new_total, off_struct, new_off_strings, off_rsv, version,
                      last_comp, cpuid, len(new_strings), len(new_struct))
    return hdr + head[40:] + new_struct + new_strings


def build_cdfix_dtb(dtb: bytes) -> bytes:
    fdt = parse(dtb)
    sd = fdt.root.find(SD_NODE)
    gpio0 = fdt.root.find(GPIO0_NODE)
    if sd is None or gpio0 is None:
        raise FitError("U-Boot dtb 找不到 SD 或 GPIO0 節點")
    if sd.prop("cd-gpios") is not None:
        raise FitError("SD 節點已經有 cd-gpios，原檔不是預期的版本")
    if (gpio0.prop("#gpio-cells") or b"") != struct.pack(">I", 2):
        raise FitError("GPIO0 的 #gpio-cells 不是 2")
    ph = gpio0.prop("phandle")
    new = dtb
    if ph is None:
        if NEW_PHANDLE in all_phandles(fdt.root):
            raise FitError(f"phandle {NEW_PHANDLE:#x} 已被使用")
        new = fdt_insert_prop(new, GPIO0_NODE, "phandle", struct.pack(">I", NEW_PHANDLE))
        ph_val = NEW_PHANDLE
    else:
        ph_val = u32(ph)
    new = fdt_insert_prop(new, SD_NODE, "cd-gpios",
                          struct.pack(">III", ph_val, CD_PIN, CD_FLAGS), after="fifo-depth")

    # 驗證：重新解析後，和原檔相比只多這兩個屬性
    before = tree_props(parse(dtb).root)
    after = tree_props(parse(new).root)
    added = {k for k in after if k not in before}
    removed = {k for k in before if k not in after}
    changed = {k for k in before if k in after and before[k] != after[k]}
    expect_added = {(SD_NODE, "cd-gpios")}
    if ph is None:
        expect_added.add((GPIO0_NODE, "phandle"))
    if added != expect_added or removed or changed:
        raise FitError(f"dtb 差異不如預期：多 {added}、少 {removed}、改 {changed}")
    return new


def make(src: Path, out: Path) -> None:
    data = src.read_bytes()
    if len(data) != 2 * COPY_SIZE:
        raise FitError(f"{src} 大小 {len(data)} 不是 4 MiB")
    c0, c1 = data[:COPY_SIZE], data[COPY_SIZE:]
    if c0 != c1:
        raise FitError("兩份備份不一樣，先查原檔")
    orig = verify_copy(c0, "原檔")
    fdt_node_pos = max(v[0] for v in orig.values())
    if orig["fdt"][0] != fdt_node_pos:
        raise FitError("fdt 不是最後一個 image，這支程式不處理")
    _n, dtb = fdt_of(c0)
    new_dtb = build_cdfix_dtb(dtb)

    total, fit = fit_header(c0)
    fnode = fit.root.find("/images/fdt")
    assert fnode is not None
    pos = u32(fnode.prop("data-position"))
    end = pos + len(new_dtb)
    if end > COPY_SIZE:
        raise FitError("新的 dtb 放不下")
    tot_prop = fit.root.prop("totalsize")
    if tot_prop is not None and u32(tot_prop) < end:
        raise FitError("FIT /totalsize 不夠涵蓋新的 dtb（這裡不改表頭長度）")
    # FIT 表頭原地改：data-size（4 bytes）和 hash value（32 bytes）長度不變
    copy = bytearray(c0)
    hdr = bytes(copy[:total])
    old_size = struct.pack(">I", len(dtb))
    old_hash = bytes.fromhex(orig["fdt"][2])

    def patch_once(buf: bytearray, old: bytes, new: bytes, label: str, region_end: int) -> None:
        idx = bytes(buf[:region_end]).find(old)
        if idx < 0 or bytes(buf[:region_end]).find(old, idx + 1) >= 0:
            raise FitError(f"FIT 表頭裡的 {label} 不是唯一，不敢原地改")
        buf[idx:idx + len(old)] = new

    patch_once(copy, old_hash, hashlib.sha256(new_dtb).digest(), "fdt sha256", total)
    # data-size 0x1d17 這 4 個 byte 可能撞到別的值，只在 fdt 節點的屬性範圍內找
    span = hdr.find(b"U-Boot dtb")
    if span < 0:
        raise FitError("FIT 表頭找不到 fdt 的 description")
    lo = hdr.rfind(b"fdt\0", 0, span)
    if lo < 0:
        raise FitError("FIT 表頭找不到 fdt 節點名稱")
    rel = hdr[lo:span].find(old_size)
    if rel < 0 or hdr[lo:span].find(old_size, rel + 1) >= 0:
        raise FitError("fdt 節點的 data-size 找不到或不唯一")
    copy[lo + rel:lo + rel + 4] = struct.pack(">I", len(new_dtb))
    new_hdr = bytes(copy[:total])
    first_pos = min(v[0] for v in orig.values())
    copy[pos:pos + max(len(dtb), len(new_dtb))] = new_dtb + bytes(max(0, len(dtb) - len(new_dtb)))
    copy = bytes(copy)
    # 表頭只能差這兩處
    diff = [i for i in range(total) if hdr[i] != new_hdr[i]]
    if len(diff) > 36:
        raise FitError(f"FIT 表頭改了 {len(diff)} bytes，超過預期")
    newinfo = verify_copy(copy, "新檔")
    for name, (p, s, h) in orig.items():
        if name != "fdt" and newinfo[name] != (p, s, h):
            raise FitError(f"{name} 被動到了")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(copy + copy)
    print(f"[OK] 原檔 {src.name} sha256 {hashlib.sha256(data).hexdigest()}")
    print(f"[OK] 新檔 {out} sha256 {hashlib.sha256(copy + copy).hexdigest()}")
    print(f"[OK] fdt {len(dtb):#x} → {len(new_dtb):#x} bytes，"
          f"sha256 {orig['fdt'][2][:16]}… → {newinfo['fdt'][2][:16]}…")
    print(f"[OK] 其他 image（{', '.join(k for k in orig if k != 'fdt')}）位置、長度、sha256 都沒變")
    print(f"[OK] FIT 表頭長度 {total:#x} 不變，只原地改了 {len(diff)} bytes（fdt 的 data-size、sha256）；第一個 image 在 {first_pos:#x}")
    check(out)


def check(img: Path) -> None:
    data = img.read_bytes()
    c0, c1 = data[:COPY_SIZE], data[COPY_SIZE:2 * COPY_SIZE]
    print(f"== {img.name}：兩份備份{'一樣' if c0 == c1 else '不一樣！'}")
    for name, (p, s, h) in verify_copy(c0, "copy0").items():
        print(f"   {name:7s} pos={p:#08x} size={s:#08x} sha256={h[:16]}… OK")
    _n, dtb = fdt_of(c0)
    root = parse(dtb).root
    print(node_text(root.find(SD_NODE)))
    g = root.find(GPIO0_NODE)
    print(f"   GPIO0 phandle = {g.prop('phandle').hex() if g is not None and g.prop('phandle') else '（無）'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--check", type=Path)
    a = ap.parse_args()
    try:
        if a.check:
            check(a.check)
        elif a.src and a.out:
            make(a.src, a.out)
        else:
            ap.error("要給 --src/--out 或 --check")
    except FitError as e:
        print(f"[錯誤] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
