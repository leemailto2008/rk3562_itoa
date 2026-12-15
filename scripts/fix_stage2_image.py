# wk_claude/scripts/fix_stage2_image.py
"""產生 Stage 2 修正版 SD 映像（修 review 016 的 boot 分區 FAIL），並可打包成 .gz。

來源映像只讀（Antigravity 的 wk_antigravity/out/stage2_debian11_sd_debug.img），
所有修改都在 wk_claude/out/stage2/ 的副本上進行。

子命令：
  boot     複製來源 → 目標（已存在則沿用），修補 boot 分區 FIT 內 resource 的 rk-kernel.dtb：
           bootargs 改成與 FIT fdt 相同（root=PARTUUID=614e0000-5344、loglevel=7），
           更新 RSCE entry 的 SHA1，再更新 FIT images/resource/hash 的 sha256。
  sdclk    複製來源 → 目標，把 kernel 裝置樹 TF 卡槽節點 (mmc@ff880000) 的 max-frequency 改成 --hz。
           FIT fdt 與 resource 的 rk-kernel.dtb 同步修改，並更新 RSCE 與 FIT 的各個 hash。
           用途：MYTEK 59.5G SDXC 卡在 50 MHz 高速模式會 I/O error（實測 45.7 MHz 以下正常）。
  sdphase  複製來源 → 目標，TF 卡槽節點設 max-frequency=--hz，並新增 rockchip,default-sample-phase=--phase。
           新屬性讓 dtb 變大 34 bytes：剛好用掉 FIT 與 RSCE 裡 dtb 後面的空隙，其他區塊都不搬動；
           為了騰出空間，會拿掉同一節點裡用不到的 cap-mmc-highspeed（該卡槽已設 no-mmc）。
           用途：MYTEK 卡在 50 MHz 要把取樣相位設到 90 度才讀得穩（GitLab issue #1 的相位掃描）。
  sduhs    從映像取出 boot 分區成 64 MiB 檔（給 sd_boot_swap.sh），改成 UHS 版：TF 卡槽加 sd-uhs-sdr104、
           max-frequency=--hz，LDO5（vccio_sd）最低電壓改 1.8 V。dtb 只多 12 bytes（字串已存在），FIT/RSCE 同步。
           依據：TRM Part1 17.6.2.13（p.1253）UHS-I 電壓切換；GPIO2_IOC_IO_VSEL0 bit0 預設由硬體偵測 VCCIO3 電壓（p.306–307）。
  package  單次讀取映像，同時計算原始 sha256 並輸出 gzip -1 的 .gz 與其 sha256，寫 manifest。
（rootfs 的修改由 wsl_patch_rootfs.sh 以 debugfs 進行。）
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import shutil
import struct
import sys
import time
from pathlib import Path
from typing import BinaryIO

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import review_sd_image as rv  # noqa: E402  (同目錄的唯讀審查工具，重用 GPT/FDT 解析)

SECTOR = 512
RES_DTB_NAME = "rk-kernel.dtb"
BOOTARGS_PATCHES: list[tuple[bytes, bytes]] = [
    (b"root=PARTUUID=614e0000-0000 ", b"root=PARTUUID=614e0000-5344 "),
    (b" loglevel=1\x00", b" loglevel=7\x00"),
]
HASH_ALGO = {20: "sha1", 32: "sha256"}
SD_NODE = "mmc@ff880000"  # TF 卡槽的 dw-mshc 控制器
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9
NUL = bytes(1)


def die(msg: str) -> None:
    print(f"[ERR] {msg}", file=sys.stderr)
    raise SystemExit(1)


def copy_image(src: Path, dst: Path) -> None:
    if dst.exists():
        if dst.stat().st_size != src.stat().st_size:
            die(f"{dst} 已存在但大小與來源不同，請先手動移除")
        print(f"[..] 目標已存在，沿用：{dst}")
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    print(f"[..] 複製 {src} → {dst}")
    t0 = time.monotonic()
    tmp = dst.with_suffix(dst.suffix + ".part")
    shutil.copyfile(src, tmp)
    tmp.rename(dst)
    print(f"[OK] 複製完成 {dst.stat().st_size} B，{time.monotonic() - t0:.0f} 秒")


def find_boot(f: BinaryIO) -> int:
    hdr, parts = rv.parse_gpt(f, 1, "主")
    if not hdr:
        die("讀不到 GPT")
    byname = {p["name"]: p for p in parts}
    if "boot" not in byname:
        die("沒有 boot 分區")
    return byname["boot"]["first"] * SECTOR


def patch_boot(f: BinaryIO) -> None:
    bo = find_boot(f)
    total = struct.unpack(">I", rv.read_at(f, bo, 8)[4:8])[0]
    fit_hdr = rv.read_at(f, bo, total)
    root = rv.parse_fdt(fit_hdr)
    images = root.children["images"]
    sig = root.children["configurations"].children["conf"].children.get("signature")
    if sig is not None and "value" in sig.props:
        die("FIT conf 帶有簽章 value，改動 hash 會使簽章失效，停止")
    res_node, fdt_node = images.children["resource"], images.children["fdt"]
    for n in (res_node, fdt_node):
        if "data-position" not in n.props:
            die(f"image {n.name} 不是 data-position 格式，未支援")
    res_off = bo + res_node.u32("data-position")
    res_size = res_node.u32("data-size")
    fdt = rv.read_at(f, bo + fdt_node.u32("data-position"), fdt_node.u32("data-size"))
    res = bytearray(rv.read_at(f, res_off, res_size))

    old_res_sha = res_node.children["hash"].props["value"]
    if hashlib.sha256(res).digest() != old_res_sha:
        die("resource 目前內容與 FIT hash 不符，來源映像異常")
    if res[:4] != b"RSCE":
        die("resource 不是 RSCE 格式")
    tbl_off, ent_blks = res[9], res[10]
    n_ent = struct.unpack("<I", res[12:16])[0]
    ent_base = None
    for i in range(n_ent):
        base = (tbl_off + i * ent_blks) * SECTOR
        if res[base:base + 4] == b"ENTR" and \
                res[base + 4:base + 224].split(b"\x00", 1)[0].decode() == RES_DTB_NAME:
            ent_base = base
    if ent_base is None:
        die(f"resource 內找不到 {RES_DTB_NAME}")
    hsz, c_blk, c_size = struct.unpack("<III", res[ent_base + 256:ent_base + 268])
    algo = HASH_ALGO.get(hsz)
    if algo is None:
        die(f"{RES_DTB_NAME} hash_size={hsz} 未支援")
    c_off = c_blk * SECTOR
    dtb = bytes(res[c_off:c_off + c_size])
    if hashlib.new(algo, dtb).digest() != bytes(res[ent_base + 224:ent_base + 224 + hsz]):
        die(f"{RES_DTB_NAME} 目前內容與 RSCE {algo} 不符")

    if dtb == fdt:
        print(f"[OK] resource {RES_DTB_NAME} 已與 FIT fdt 相同，不需修補")
        return
    print(f"[..] 修補前 resource bootargs: {rv.dtb_bootargs(dtb)}")
    new = dtb
    for old, rep in BOOTARGS_PATCHES:
        if len(old) != len(rep):
            die("修補必須同長度")
        if new.count(old) != 1:
            die(f"{old!r} 在 {RES_DTB_NAME} 出現 {new.count(old)} 次（應為 1）")
        new = new.replace(old, rep)
    if new != fdt:
        diff = [i for i in range(len(new)) if new[i] != fdt[i]] if len(new) == len(fdt) else ["len"]
        die(f"修補後仍與 FIT fdt 不同：{diff[:10]}")
    print(f"[OK] 修補後 resource {RES_DTB_NAME} 與 FIT fdt 逐位元相同")

    res[c_off:c_off + c_size] = new
    res[ent_base + 224:ent_base + 224 + hsz] = hashlib.new(algo, new).digest()
    new_res_sha = hashlib.sha256(res).digest()
    if fit_hdr.count(old_res_sha) != 1:
        die("FIT header 內 resource 舊 hash 不是剛好出現 1 次")
    hash_pos = fit_hdr.index(old_res_sha)

    f.seek(res_off)
    f.write(res)
    f.seek(bo + hash_pos)
    f.write(new_res_sha)
    f.flush()
    print(f"[OK] RSCE {RES_DTB_NAME} {algo} → {hashlib.new(algo, new).hexdigest()}")
    print(f"[OK] FIT resource sha256 {old_res_sha.hex()[:16]}… → {new_res_sha.hex()[:16]}…")


def fdt_prop_span(dtb: bytes, path: list[str], prop: str) -> tuple[int, int]:
    """回傳屬性值在 dtb 內的 (offset, 長度)。path 是根節點以下的節點名稱串列。"""
    magic, _total, off_struct, off_strings = struct.unpack(">IIII", dtb[:16])
    if magic != 0xD00DFEED:
        die("不是 FDT（magic 不符）")
    pos = off_struct
    stack: list[str] = []
    while True:
        tok = struct.unpack(">I", dtb[pos:pos + 4])[0]
        pos += 4
        if tok == FDT_BEGIN_NODE:
            end = dtb.index(NUL, pos)
            stack.append(dtb[pos:end].decode())
            pos = (end + 4) & ~3
        elif tok == FDT_END_NODE:
            stack.pop()
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack(">II", dtb[pos:pos + 8])
            pos += 8
            s = off_strings + nameoff
            if stack[1:] == path and dtb[s:dtb.index(NUL, s)].decode() == prop:
                return pos, ln
            pos = (pos + ln + 3) & ~3
        elif tok == FDT_NOP:
            continue
        elif tok == FDT_END:
            break
        else:
            die(f"FDT 結構區出現未知 token {tok:#x} @ {pos - 4:#x}")
    die(f"找不到 /{'/'.join(path)} 的屬性 {prop}")
    raise AssertionError  # die() 不會返回


def locate_res_dtb(res: bytes) -> tuple[int, int, str, int, int]:
    """在 RSCE resource 內找 rk-kernel.dtb，回傳 (entry 位移, hash 長度, hash 演算法, 內容位移, 內容長度)。"""
    if res[:4] != b"RSCE":
        die("resource 不是 RSCE 格式")
    tbl_off, ent_blks = res[9], res[10]
    n_ent = struct.unpack("<I", res[12:16])[0]
    ent_base = None
    for i in range(n_ent):
        base = (tbl_off + i * ent_blks) * SECTOR
        if res[base:base + 4] == b"ENTR" and res[base + 4:base + 224].split(NUL, 1)[0].decode() == RES_DTB_NAME:
            ent_base = base
    if ent_base is None:
        die(f"resource 內找不到 {RES_DTB_NAME}")
        raise AssertionError
    hsz, c_blk, c_size = struct.unpack("<III", res[ent_base + 256:ent_base + 268])
    algo = HASH_ALGO.get(hsz)
    if algo is None:
        die(f"{RES_DTB_NAME} hash_size={hsz} 未支援")
        raise AssertionError
    c_off = c_blk * SECTOR
    if hashlib.new(algo, res[c_off:c_off + c_size]).digest() != bytes(res[ent_base + 224:ent_base + 224 + hsz]):
        die(f"{RES_DTB_NAME} 目前內容與 RSCE {algo} 不符")
    return ent_base, hsz, algo, c_off, c_size


SAMPLE_PHASE_PROP = "rockchip,default-sample-phase"
DROP_PROP = "cap-mmc-highspeed"  # TF 卡槽節點已有 no-mmc，kernel 不會用到這個屬性；拿掉它換空間


def fdt_tree(dtb: bytes) -> dict:
    """把 dtb 展開成 {節點路徑: {屬性名: 值}}，用來比對修改前後的差異。"""
    _magic, _total, off_struct, off_strings = struct.unpack(">IIII", dtb[:16])
    pos = off_struct
    stack: list[str] = []
    out: dict[str, dict[str, bytes]] = {}
    while True:
        tok = struct.unpack(">I", dtb[pos:pos + 4])[0]
        pos += 4
        if tok == FDT_BEGIN_NODE:
            end = dtb.index(NUL, pos)
            stack.append(dtb[pos:end].decode())
            out["/".join(stack)] = {}
            pos = (end + 4) & ~3
        elif tok == FDT_END_NODE:
            stack.pop()
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack(">II", dtb[pos:pos + 8])
            pos += 8
            s = off_strings + nameoff
            out["/".join(stack)][dtb[s:dtb.index(NUL, s)].decode()] = dtb[pos:pos + ln]
            pos = (pos + ln + 3) & ~3
        elif tok == FDT_END:
            return out
        elif tok != FDT_NOP:
            die(f"FDT 結構區出現未知 token {tok:#x}")


def build_sdphase_dtb(dtb: bytes, hz: int, phase: int) -> bytes:
    """回傳新的 dtb：TF 卡槽節點 max-frequency=hz，加上 rockchip,default-sample-phase=phase，拿掉 cap-mmc-highspeed。

    新屬性要 16 bytes 結構區 + 30 bytes 字串區；拿掉一個長度 0 的屬性省 12 bytes，淨增 34 bytes。
    """
    (magic, total, off_struct, off_strings, off_rsv, ver, last_comp, boot_cpu,
     size_strings, size_struct) = struct.unpack(">10I", dtb[:40])
    if magic != 0xD00DFEED or off_struct + size_struct != off_strings or off_strings + size_strings != total:
        die("dtb 的區塊排列不是預期的「結構區緊接字串區、字串區在最後」")
    strings = dtb[off_strings:off_strings + size_strings]
    if (SAMPLE_PHASE_PROP.encode() + NUL) in strings:
        die(f"dtb 字串區已經有 {SAMPLE_PHASE_PROP}，請改用就地修改的做法")
    mf_off, mf_len = fdt_prop_span(dtb, [SD_NODE], "max-frequency")
    dp_off, dp_len = fdt_prop_span(dtb, [SD_NODE], DROP_PROP)
    if mf_len != 4 or dp_len != 0:
        die("max-frequency 或 cap-mmc-highspeed 的長度不是預期值")
    tok_off = dp_off - 12  # 屬性記錄 = token(4) + len(4) + nameoff(4) + 值
    if struct.unpack(">I", dtb[tok_off:tok_off + 4])[0] != FDT_PROP:
        die("cap-mmc-highspeed 的記錄位置不對")
    work = bytearray(dtb)
    work[mf_off:mf_off + 4] = struct.pack(">I", hz)
    new_prop = struct.pack(">IIII", FDT_PROP, 4, size_strings, phase)  # 名稱放在字串區最後面
    new_struct = bytes(work[off_struct:tok_off]) + new_prop + bytes(work[tok_off + 12:off_strings])
    new_strings = strings + SAMPLE_PHASE_PROP.encode() + NUL
    head = bytes(work[40:off_struct])  # memory reservation map 等，原樣保留
    new_off_strings = off_struct + len(new_struct)
    new_total = new_off_strings + len(new_strings)
    hdr = struct.pack(">10I", magic, new_total, off_struct, new_off_strings, off_rsv, ver, last_comp, boot_cpu,
                      len(new_strings), len(new_struct))
    new = hdr + head + new_struct + new_strings
    if len(new) != new_total or new_total % 4:
        die("新 dtb 長度計算有誤")

    # 驗證：除了預期的三處，其他節點與屬性都必須完全相同
    a, b = fdt_tree(dtb), fdt_tree(new)
    if list(a.keys()) != list(b.keys()):
        die("修改後節點清單不同")
    for path in a:
        if path.split("/")[-1] != SD_NODE:
            if a[path] != b[path]:
                die(f"非預期的變動：{path}")
            continue
        exp = dict(a[path])
        del exp[DROP_PROP]
        exp["max-frequency"] = struct.pack(">I", hz)
        exp[SAMPLE_PHASE_PROP] = struct.pack(">I", phase)
        if exp != b[path]:
            die(f"/{SD_NODE} 修改後的屬性不是預期內容")
    return new


def patch_sdphase(f: BinaryIO, hz: int, phase: int) -> None:
    bo = find_boot(f)
    total = struct.unpack(">I", rv.read_at(f, bo, 8)[4:8])[0]
    fit_hdr = rv.read_at(f, bo, total)
    root = rv.parse_fdt(fit_hdr)
    images = root.children["images"]
    sig = root.children["configurations"].children["conf"].children.get("signature")
    if sig is not None and "value" in sig.props:
        die("FIT conf 帶有簽章 value，改動 hash 會使簽章失效，停止")
    res_node, fdt_node = images.children["resource"], images.children["fdt"]
    fdt_pos, fdt_size = fdt_node.u32("data-position"), fdt_node.u32("data-size")
    res_off, res_size = bo + res_node.u32("data-position"), res_node.u32("data-size")
    fdt = rv.read_at(f, bo + fdt_pos, fdt_size)
    res = bytearray(rv.read_at(f, res_off, res_size))
    old_fdt_sha = fdt_node.children["hash"].props["value"]
    old_res_sha = res_node.children["hash"].props["value"]
    if hashlib.sha256(fdt).digest() != old_fdt_sha or hashlib.sha256(res).digest() != old_res_sha:
        die("fdt 或 resource 目前內容與 FIT hash 不符，來源映像異常")
    ent_base, hsz, algo, c_off, c_size = locate_res_dtb(bytes(res))
    if bytes(res[c_off:c_off + c_size]) != fdt:
        die(f"resource {RES_DTB_NAME} 與 FIT fdt 不同，請先跑 boot 子命令")

    new = build_sdphase_dtb(fdt, hz, phase)
    # 空間檢查：FIT 裡 fdt 之後的下一個 image、RSCE 裡下一個 entry，都不能被蓋到
    next_pos = min(n.u32("data-position") for n in images.children.values() if n.u32("data-position") > fdt_pos)
    if fdt_pos + len(new) > next_pos:
        die(f"新 fdt {len(new)} bytes 放不進 FIT 的空隙（上限 {next_pos - fdt_pos}）")
    tbl_off, ent_blks = res[9], res[10]
    n_ent = struct.unpack("<I", res[12:16])[0]
    others = [struct.unpack("<I", res[(tbl_off + i * ent_blks) * SECTOR + 260:(tbl_off + i * ent_blks) * SECTOR + 264])[0]
              for i in range(n_ent)]
    next_blk = min([b for b in others if b * SECTOR > c_off] or [len(res) // SECTOR])
    if c_off + len(new) > next_blk * SECTOR:
        die(f"新 dtb {len(new)} bytes 放不進 RSCE 的空隙（上限 {next_blk * SECTOR - c_off}）")

    res[c_off:c_off + len(new)] = new
    res[ent_base + 264:ent_base + 268] = struct.pack("<I", len(new))
    res[ent_base + 224:ent_base + 224 + hsz] = hashlib.new(algo, new).digest()
    new_fdt_sha, new_res_sha = hashlib.sha256(new).digest(), hashlib.sha256(res).digest()
    for old in (old_fdt_sha, old_res_sha):
        if fit_hdr.count(old) != 1:
            die("FIT header 內的舊 hash 不是剛好出現 1 次")
    size_off, size_len = fdt_prop_span(fit_hdr, ["images", "fdt"], "data-size")
    if size_len != 4:
        die("FIT fdt data-size 長度不是 4")

    f.seek(bo + fdt_pos)
    f.write(new)
    f.seek(res_off)
    f.write(res)
    f.seek(bo + size_off)
    f.write(struct.pack(">I", len(new)))
    f.seek(bo + fit_hdr.index(old_fdt_sha))
    f.write(new_fdt_sha)
    f.seek(bo + fit_hdr.index(old_res_sha))
    f.write(new_res_sha)
    f.flush()
    print(f"[OK] /{SD_NODE}：max-frequency → {hz} Hz，新增 {SAMPLE_PHASE_PROP} = <{phase}>，移除 {DROP_PROP}")
    print(f"[OK] dtb {len(fdt)} → {len(new)} bytes（FIT 空隙上限 {next_pos - fdt_pos}，RSCE 上限 {next_blk * SECTOR - c_off}）")
    print(f"[OK] FIT fdt sha256 {old_fdt_sha.hex()[:16]}… → {new_fdt_sha.hex()[:16]}…")
    print(f"[OK] RSCE {RES_DTB_NAME} {algo} → {hashlib.new(algo, new).hexdigest()}")
    print(f"[OK] FIT resource sha256 {old_res_sha.hex()[:16]}… → {new_res_sha.hex()[:16]}…")


def patch_sdclk(f: BinaryIO, hz: int) -> None:
    bo = find_boot(f)
    total = struct.unpack(">I", rv.read_at(f, bo, 8)[4:8])[0]
    fit_hdr = rv.read_at(f, bo, total)
    root = rv.parse_fdt(fit_hdr)
    images = root.children["images"]
    sig = root.children["configurations"].children["conf"].children.get("signature")
    if sig is not None and "value" in sig.props:
        die("FIT conf 帶有簽章 value，改動 hash 會使簽章失效，停止")
    res_node, fdt_node = images.children["resource"], images.children["fdt"]
    for n in (res_node, fdt_node):
        if "data-position" not in n.props:
            die(f"image {n.name} 不是 data-position 格式，未支援")
    fdt_off, fdt_size = bo + fdt_node.u32("data-position"), fdt_node.u32("data-size")
    res_off, res_size = bo + res_node.u32("data-position"), res_node.u32("data-size")
    fdt = rv.read_at(f, fdt_off, fdt_size)
    res = bytearray(rv.read_at(f, res_off, res_size))
    old_fdt_sha = fdt_node.children["hash"].props["value"]
    old_res_sha = res_node.children["hash"].props["value"]
    if hashlib.sha256(fdt).digest() != old_fdt_sha or hashlib.sha256(res).digest() != old_res_sha:
        die("fdt 或 resource 目前內容與 FIT hash 不符，來源映像異常")
    ent_base, hsz, algo, c_off, c_size = locate_res_dtb(bytes(res))
    if bytes(res[c_off:c_off + c_size]) != fdt:
        die(f"resource {RES_DTB_NAME} 與 FIT fdt 不同，請先跑 boot 子命令")

    off, ln = fdt_prop_span(fdt, [SD_NODE], "max-frequency")
    if ln != 4:
        die(f"/{SD_NODE} max-frequency 長度 {ln}（應為 4）")
    old_hz = struct.unpack(">I", fdt[off:off + 4])[0]
    if old_hz == hz:
        print(f"[OK] /{SD_NODE} max-frequency 已是 {hz} Hz，不需修改")
        return
    new = fdt[:off] + struct.pack(">I", hz) + fdt[off + 4:]
    res[c_off:c_off + c_size] = new
    res[ent_base + 224:ent_base + 224 + hsz] = hashlib.new(algo, new).digest()
    new_fdt_sha, new_res_sha = hashlib.sha256(new).digest(), hashlib.sha256(res).digest()
    for old in (old_fdt_sha, old_res_sha):
        if fit_hdr.count(old) != 1:
            die("FIT header 內的舊 hash 不是剛好出現 1 次")

    f.seek(fdt_off)
    f.write(new)
    f.seek(res_off)
    f.write(res)
    f.seek(bo + fit_hdr.index(old_fdt_sha))
    f.write(new_fdt_sha)
    f.seek(bo + fit_hdr.index(old_res_sha))
    f.write(new_res_sha)
    f.flush()
    print(f"[OK] /{SD_NODE} max-frequency {old_hz} → {hz} Hz（FIT fdt 與 resource {RES_DTB_NAME} 同步）")
    print(f"[OK] FIT fdt sha256 {old_fdt_sha.hex()[:16]}… → {new_fdt_sha.hex()[:16]}…")
    print(f"[OK] RSCE {RES_DTB_NAME} {algo} → {hashlib.new(algo, new).hexdigest()}")
    print(f"[OK] FIT resource sha256 {old_res_sha.hex()[:16]}… → {new_res_sha.hex()[:16]}…")


# ---- sduhs：開 UHS（1.8 V、SDR50/SDR104）的 boot 分區檔 ----
UHS_PROP = "sd-uhs-sdr104"   # Linux sd.c 會自動往下用 SDR50/SDR25；字串已在 dtb（mmc@ff890000 用過）
VQMMC_LDO = ["i2c@ff200000", "pmic@20", "regulators", "LDO_REG5"]   # vccio_sd = 卡槽的 vqmmc
UHS_MIN_UV = 1_800_000


def build_sduhs_dtb(dtb: bytes, hz: int, keep_3v3: bool = False) -> bytes:
    """回傳新的 dtb：TF 卡槽 max-frequency=hz、加 sd-uhs-sdr104；LDO5（vccio_sd）最低電壓改成 1.8 V。
    keep_3v3=True 時 LDO5 不動（維持鎖 3.3 V）：host 會送 S18R=1，卡若回 S18A=1，切 1.8 V 會失敗而不會真的降壓。

    只新增一個長度 0 的屬性（結構區 +12 bytes），名稱沿用字串區裡已有的 sd-uhs-sdr104，字串區不變。
    """
    (magic, total, off_struct, off_strings, off_rsv, ver, last_comp, boot_cpu,
     size_strings, size_struct) = struct.unpack(">10I", dtb[:40])
    if magic != 0xD00DFEED or off_struct + size_struct != off_strings or off_strings + size_strings != total:
        die("dtb 的區塊排列不是預期的「結構區緊接字串區、字串區在最後」")
    strings = dtb[off_strings:off_strings + size_strings]
    key = UHS_PROP.encode() + NUL
    name_off = strings.find(key)
    while name_off > 0 and strings[name_off - 1] != 0:   # 必須是完整字串，不是別的字串的尾巴
        name_off = strings.find(key, name_off + 1)
    if name_off < 0:
        die(f"dtb 字串區沒有 {UHS_PROP}，這個做法不適用")
    if UHS_PROP in fdt_tree(dtb)["/" + SD_NODE]:
        die(f"/{SD_NODE} 已經有 {UHS_PROP}")
    mf_off, mf_len = fdt_prop_span(dtb, [SD_NODE], "max-frequency")
    hs_off, hs_len = fdt_prop_span(dtb, [SD_NODE], "cap-sd-highspeed")
    mn_off, mn_len = fdt_prop_span(dtb, VQMMC_LDO, "regulator-min-microvolt")
    mx_off, mx_len = fdt_prop_span(dtb, VQMMC_LDO, "regulator-max-microvolt")
    if mf_len != 4 or hs_len != 0 or mn_len != 4 or mx_len != 4:
        die("max-frequency／cap-sd-highspeed／LDO5 電壓屬性的長度不是預期值")
    if struct.unpack(">I", dtb[mx_off:mx_off + 4])[0] < 3_300_000:
        die("LDO5 regulator-max-microvolt 不是 3.3 V 以上，和預期不同")
    work = bytearray(dtb)
    work[mf_off:mf_off + 4] = struct.pack(">I", hz)
    if not keep_3v3:
        work[mn_off:mn_off + 4] = struct.pack(">I", UHS_MIN_UV)
    ins = hs_off  # 長度 0 的 cap-sd-highspeed 記錄結束處 = 值的位置；新屬性接在它後面
    new_prop = struct.pack(">III", FDT_PROP, 0, name_off)
    new_struct = bytes(work[off_struct:ins]) + new_prop + bytes(work[ins:off_strings])
    head = bytes(work[40:off_struct])
    new_off_strings = off_struct + len(new_struct)
    new_total = new_off_strings + len(strings)
    hdr = struct.pack(">10I", magic, new_total, off_struct, new_off_strings, off_rsv, ver, last_comp, boot_cpu,
                      len(strings), len(new_struct))
    new = hdr + head + new_struct + strings
    if len(new) != new_total or new_total != total + 12:
        die("新 dtb 長度計算有誤")

    # 驗證：只有預期的三處不同
    a, b = fdt_tree(dtb), fdt_tree(new)
    if list(a.keys()) != list(b.keys()):
        die("修改後節點清單不同")
    ldo_path = "/".join([""] + VQMMC_LDO)
    for path in a:
        exp = dict(a[path])
        if path.split("/")[-1] == SD_NODE and path.count("/") == 1:
            exp["max-frequency"] = struct.pack(">I", hz)
            exp[UHS_PROP] = b""
        elif path == ldo_path and not keep_3v3:
            exp["regulator-min-microvolt"] = struct.pack(">I", UHS_MIN_UV)
        if exp != b[path]:
            die(f"非預期的變動：{path}")
    return new


NONRM_PROP = "non-removable"   # 字串已在 dtb（eMMC 節點 mmc@ff870000 用過）


def build_nonrm_dtb(dtb: bytes) -> bytes:
    """回傳新的 dtb：只在 TF 卡槽節點加一個長度 0 的 non-removable（kernel 就不看卡片偵測開關，開機時直接掃卡）。

    做法同 build_sduhs_dtb：結構區 +12 bytes，名稱沿用字串區已有的字串，字串區不變。
    """
    (magic, total, off_struct, off_strings, off_rsv, ver, last_comp, boot_cpu,
     size_strings, size_struct) = struct.unpack(">10I", dtb[:40])
    if magic != 0xD00DFEED or off_struct + size_struct != off_strings or off_strings + size_strings != total:
        die("dtb 的區塊排列不是預期的「結構區緊接字串區、字串區在最後」")
    strings = dtb[off_strings:off_strings + size_strings]
    key = NONRM_PROP.encode() + NUL
    name_off = strings.find(key)
    while name_off > 0 and strings[name_off - 1] != 0:
        name_off = strings.find(key, name_off + 1)
    if name_off < 0:
        die(f"dtb 字串區沒有 {NONRM_PROP}，這個做法不適用")
    if NONRM_PROP in fdt_tree(dtb)["/" + SD_NODE]:
        die(f"/{SD_NODE} 已經有 {NONRM_PROP}")
    hs_off, hs_len = fdt_prop_span(dtb, [SD_NODE], "cap-sd-highspeed")
    if hs_len != 0:
        die("cap-sd-highspeed 的長度不是 0，和預期不同")
    new_prop = struct.pack(">III", FDT_PROP, 0, name_off)
    new_struct = dtb[off_struct:hs_off] + new_prop + dtb[hs_off:off_strings]
    new_off_strings = off_struct + len(new_struct)
    new_total = new_off_strings + len(strings)
    hdr = struct.pack(">10I", magic, new_total, off_struct, new_off_strings, off_rsv, ver, last_comp, boot_cpu,
                      len(strings), len(new_struct))
    new = hdr + dtb[40:off_struct] + new_struct + strings
    if len(new) != new_total or new_total != total + 12:
        die("新 dtb 長度計算有誤")
    a, b = fdt_tree(dtb), fdt_tree(new)
    if list(a.keys()) != list(b.keys()):
        die("修改後節點清單不同")
    for path in a:
        exp = dict(a[path])
        if path.split("/")[-1] == SD_NODE and path.count("/") == 1:
            exp[NONRM_PROP] = b""
        if exp != b[path]:
            die(f"非預期的變動：{path}")
    return new


def make_sdnonrm(src: Path, out: Path) -> None:
    """從映像取出 boot 分區成獨立檔，TF 卡槽加 non-removable（其他不動）。"""
    with src.open("rb") as f:
        hdr, parts = rv.parse_gpt(f, 1, "主")
        boot = {p["name"]: p for p in parts}.get("boot") if hdr else None
        if boot is None:
            die("來源映像讀不到 boot 分區")
        size = (boot["last"] - boot["first"] + 1) * SECTOR
        data = rv.read_at(f, boot["first"] * SECTOR, size)
    if size != 64 * 1024 * 1024:
        die(f"boot 分區大小 {size}，不是預期的 64 MiB")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    with out.open("r+b") as f:
        patch_boot_dtb(f, 0, build_nonrm_dtb)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"[OK] /{SD_NODE}：新增 {NONRM_PROP}（kernel 不看卡片偵測開關）")
    print(f"[OK] 輸出 {out}（{size} B）sha256 {sha}")


def patch_boot_dtb(f: BinaryIO, bo: int, builder) -> tuple[bytes, bytes]:
    """在 boot 分區（從檔案位移 bo 開始）裡，用 builder(dtb) 產生新 dtb，同步寫入 FIT fdt 與 RSCE rk-kernel.dtb，
    並更新 FIT data-size、RSCE 大小與 hash、FIT 兩個 sha256。回傳 (舊 dtb, 新 dtb)。"""
    total = struct.unpack(">I", rv.read_at(f, bo, 8)[4:8])[0]
    fit_hdr = rv.read_at(f, bo, total)
    root = rv.parse_fdt(fit_hdr)
    images = root.children["images"]
    sig = root.children["configurations"].children["conf"].children.get("signature")
    if sig is not None and "value" in sig.props:
        die("FIT conf 帶有簽章 value，改動 hash 會使簽章失效，停止")
    res_node, fdt_node = images.children["resource"], images.children["fdt"]
    fdt_pos, fdt_size = fdt_node.u32("data-position"), fdt_node.u32("data-size")
    res_off, res_size = bo + res_node.u32("data-position"), res_node.u32("data-size")
    fdt = rv.read_at(f, bo + fdt_pos, fdt_size)
    res = bytearray(rv.read_at(f, res_off, res_size))
    old_fdt_sha = fdt_node.children["hash"].props["value"]
    old_res_sha = res_node.children["hash"].props["value"]
    if hashlib.sha256(fdt).digest() != old_fdt_sha or hashlib.sha256(res).digest() != old_res_sha:
        die("fdt 或 resource 目前內容與 FIT hash 不符，來源異常")
    ent_base, hsz, algo, c_off, c_size = locate_res_dtb(bytes(res))
    if bytes(res[c_off:c_off + c_size]) != fdt:
        die(f"resource {RES_DTB_NAME} 與 FIT fdt 不同，請先跑 boot 子命令")

    new = builder(fdt)
    next_pos = min(n.u32("data-position") for n in images.children.values() if n.u32("data-position") > fdt_pos)
    if fdt_pos + len(new) > next_pos:
        die(f"新 fdt {len(new)} bytes 放不進 FIT 的空隙（上限 {next_pos - fdt_pos}）")
    tbl_off, ent_blks = res[9], res[10]
    n_ent = struct.unpack("<I", res[12:16])[0]
    others = [struct.unpack("<I", res[(tbl_off + i * ent_blks) * SECTOR + 260:(tbl_off + i * ent_blks) * SECTOR + 264])[0]
              for i in range(n_ent)]
    next_blk = min([b for b in others if b * SECTOR > c_off] or [len(res) // SECTOR])
    if c_off + len(new) > next_blk * SECTOR:
        die(f"新 dtb {len(new)} bytes 放不進 RSCE 的空隙（上限 {next_blk * SECTOR - c_off}）")

    res[c_off:c_off + len(new)] = new
    res[ent_base + 264:ent_base + 268] = struct.pack("<I", len(new))
    res[ent_base + 224:ent_base + 224 + hsz] = hashlib.new(algo, new).digest()
    new_fdt_sha, new_res_sha = hashlib.sha256(new).digest(), hashlib.sha256(res).digest()
    for old in (old_fdt_sha, old_res_sha):
        if fit_hdr.count(old) != 1:
            die("FIT header 內的舊 hash 不是剛好出現 1 次")
    size_off, size_len = fdt_prop_span(fit_hdr, ["images", "fdt"], "data-size")
    if size_len != 4:
        die("FIT fdt data-size 長度不是 4")
    f.seek(bo + fdt_pos)
    f.write(new)
    f.seek(res_off)
    f.write(res)
    f.seek(bo + size_off)
    f.write(struct.pack(">I", len(new)))
    f.seek(bo + fit_hdr.index(old_fdt_sha))
    f.write(new_fdt_sha)
    f.seek(bo + fit_hdr.index(old_res_sha))
    f.write(new_res_sha)
    f.flush()
    print(f"[OK] dtb {len(fdt)} → {len(new)} bytes（FIT 空隙上限 {next_pos - fdt_pos}，RSCE 上限 {next_blk * SECTOR - c_off}）")
    print(f"[OK] FIT fdt sha256 → {new_fdt_sha.hex()[:16]}…，RSCE {RES_DTB_NAME} {algo} 與 FIT resource sha256 已更新")
    return fdt, new


def make_sduhs(src: Path, out: Path, hz: int, keep_3v3: bool = False) -> None:
    """從映像取出 boot 分區成獨立檔（給 sd_boot_swap.sh 用），再改成 UHS 版。"""
    with src.open("rb") as f:
        hdr, parts = rv.parse_gpt(f, 1, "主")
        boot = {p["name"]: p for p in parts}.get("boot") if hdr else None
        if boot is None:
            die("來源映像讀不到 boot 分區")
        size = (boot["last"] - boot["first"] + 1) * SECTOR
        data = rv.read_at(f, boot["first"] * SECTOR, size)
    if size != 64 * 1024 * 1024:
        die(f"boot 分區大小 {size}，不是 sd_boot_swap.sh 預期的 64 MiB")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    with out.open("r+b") as f:
        patch_boot_dtb(f, 0, lambda d: build_sduhs_dtb(d, hz, keep_3v3))
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    ldo = "LDO5（vccio_sd）不動，維持 3.3 V" if keep_3v3 else f"LDO5（vccio_sd）min → {UHS_MIN_UV} uV"
    print(f"[OK] /{SD_NODE}：max-frequency → {hz} Hz，新增 {UHS_PROP}；{ldo}")
    print(f"[OK] 輸出 {out}（{size} B）sha256 {sha}")


def package(img: Path) -> None:
    gz = img.with_suffix(img.suffix + ".gz")
    raw_h, gz_h = hashlib.sha256(), hashlib.sha256()
    size = img.stat().st_size
    t0 = time.monotonic()

    class HashingWriter:
        def __init__(self, fp: BinaryIO) -> None:
            self.fp = fp

        def write(self, b: bytes) -> int:
            gz_h.update(b)
            return self.fp.write(b)

        def flush(self) -> None:
            self.fp.flush()

    with img.open("rb") as src, gz.open("wb") as out:
        hw = HashingWriter(out)
        with gzip.GzipFile(filename=img.name, mode="wb", compresslevel=1, fileobj=hw, mtime=0) as z:  # type: ignore[arg-type]
            done = 0
            while chunk := src.read(16 << 20):
                raw_h.update(chunk)
                z.write(chunk)
                done += len(chunk)
                if done % (512 << 20) < (16 << 20):
                    print(f"  {done * 100 // size:3d}%  {done >> 20} MiB  {time.monotonic() - t0:.0f}s", flush=True)
    gz_size = gz.stat().st_size
    man = img.with_name(img.stem + "_manifest.txt")
    man.write_text(
        f"image={img.name}\nimage_bytes={size}\nimage_sha256={raw_h.hexdigest()}\n"
        f"gz={gz.name}\ngz_bytes={gz_size}\ngz_sha256={gz_h.hexdigest()}\n"
        f"ratio={gz_size / size:.3f}\n", encoding="utf-8", newline="\n")
    print(man.read_text(encoding="utf-8"))
    print(f"[OK] 打包完成，{time.monotonic() - t0:.0f} 秒")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("boot")
    b.add_argument("--src", type=Path, required=True)
    b.add_argument("--dst", type=Path, required=True)
    c = sub.add_parser("sdclk")
    c.add_argument("--src", type=Path, required=True)
    c.add_argument("--dst", type=Path, required=True)
    c.add_argument("--hz", type=int, required=True, help="TF 卡槽時脈上限，例如 40000000")
    s = sub.add_parser("sdphase")
    s.add_argument("--src", type=Path, required=True)
    s.add_argument("--dst", type=Path, required=True)
    s.add_argument("--hz", type=int, required=True, help="TF 卡槽時脈上限，例如 50000000")
    s.add_argument("--phase", type=int, required=True,
                   help="取樣相位（度，0–359）。90 的倍數最乾淨；其餘的餘數 kernel 會換算成延遲格"
                        "（假設每格 60 ps，RK3562 實測約 50 ps，所以實際會比設定早一些）")
    p = sub.add_parser("package")
    p.add_argument("--img", type=Path, required=True)
    u = sub.add_parser("sduhs")
    u.add_argument("--src", type=Path, required=True, help="來源映像（只讀）")
    u.add_argument("--out", type=Path, required=True, help="輸出的 boot 分區檔（64 MiB）")
    u.add_argument("--hz", type=int, required=True, help="TF 卡槽時脈上限，例如 100000000／150000000")
    u.add_argument("--keep-3v3", action="store_true", help="LDO5 維持鎖 3.3 V（只開 UHS 旗標，用來看卡回不回 S18A=1）")
    n = sub.add_parser("sdnonrm")
    n.add_argument("--src", type=Path, required=True, help="來源映像（只讀）")
    n.add_argument("--out", type=Path, required=True, help="輸出的 boot 分區檔（64 MiB）")
    args = ap.parse_args()

    if args.cmd == "sdnonrm":
        if args.src.resolve() == args.out.resolve() or "wk_antigravity" in str(args.out.resolve()):
            die("輸出不可覆蓋來源，也不可在 wk_antigravity/")
        make_sdnonrm(args.src, args.out)
        return 0
    if args.cmd == "sduhs":
        if not 50_000_000 <= args.hz <= 200_000_000:
            die("--hz 要在 50000000–200000000 之間")
        if args.src.resolve() == args.out.resolve() or "wk_antigravity" in str(args.out.resolve()):
            die("輸出不可覆蓋來源，也不可在 wk_antigravity/")
        make_sduhs(args.src, args.out, args.hz, args.keep_3v3)
        return 0
    if args.cmd in ("boot", "sdclk", "sdphase"):
        if args.src.resolve() == args.dst.resolve():
            die("來源與目標不可相同")
        if "wk_antigravity" in str(args.dst.resolve()):
            die("目標不可在 wk_antigravity/（唯讀）")
        if args.cmd in ("sdclk", "sdphase") and not 400_000 <= args.hz <= 150_000_000:
            die("--hz 要在 400000–150000000 之間")
        if args.cmd == "sdphase" and not 0 <= args.phase <= 359:
            die("--phase 要在 0–359 之間")
        copy_image(args.src, args.dst)
        with args.dst.open("r+b") as f:
            if args.cmd == "boot":
                patch_boot(f)
            elif args.cmd == "sdclk":
                patch_sdclk(f, args.hz)
            else:
                patch_sdphase(f, args.hz, args.phase)
    else:
        package(args.img)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
