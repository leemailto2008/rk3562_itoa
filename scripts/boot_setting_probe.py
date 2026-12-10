# wk_claude/scripts/boot_setting_probe.py
"""唯讀剖析 Rockchip 映像中與「開機裝置 (Boot Device)」有關的設定，供 boot_setting.md 引用。

對每個輸入檔：
  1. 掃描所有 FDT magic，解析出 DTB（含 FIT 內嵌的 fdt、SPL 內嵌的 DTB、resource 內的 rk-kernel.dtb）。
  2. 列出 /chosen（bootargs、stdout-path、u-boot,spl-boot-order）、/aliases 中的儲存別名，
     以及所有儲存控制器節點（mmc / sfc / nand / spi flash）的 compatible、status 與關鍵屬性。
  3. 掃描 U-Boot 環境變數字串（bootcmd、rkimg_bootdev、boot_targets ...）與 SPL 版本字串。
  4. 若為 Rockchip Loader（MiniLoaderAll.bin），列出表頭的 471 / 472 / loader 項目名稱。

不寫入任何來源檔。FDT 解析重用同目錄的 review_sd_image.parse_fdt。
"""
from __future__ import annotations

import argparse
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_sd_image as rv  # noqa: E402  (匯入時已把 stdout 設為 UTF-8)

sys.stderr.reconfigure(encoding="utf-8", errors="replace")

FDT_MAGIC_BYTES = b"\xd0\x0d\xfe\xed"
# Rockchip Loader 公開的固定 RC4 金鑰（rkdeveloptool / boot_merger 原始碼內同一組）
RK_RC4_KEY = bytes([124, 78, 3, 4, 85, 5, 9, 7, 45, 44, 123, 56, 23, 13, 23, 17])
STORAGE_NAME = re.compile(r"^(mmc|sdhci|dwmmc|sfc|spi|nand|nandc|flash|spi-nand|spi-nor)@", re.I)
STORAGE_COMPAT = re.compile(r"dw-mshc|dwcmshc|sdhci|sfc|nandc|nand|spi-nor|spinand|jedec", re.I)
STORAGE_PROPS = (
    "compatible", "status", "bus-width", "non-removable", "broken-cd", "cd-gpios", "cap-sd-highspeed",
    "cap-mmc-highspeed", "mmc-hs200-1_8v", "mmc-hs400-1_8v", "mmc-hs400-enhanced-strobe", "sd-uhs-sdr104",
    "no-sd", "no-sdio", "no-mmc", "supports-emmc", "supports-sd", "supports-sdio", "max-frequency",
    "spi-max-frequency", "u-boot,dm-spl", "u-boot,dm-pre-reloc", "u-boot,spl-fifo-mode", "fifo-mode",
    "vmmc-supply", "vqmmc-supply", "disable-wp", "card-detect-delay", "reg",
)
ENV_KEYS = (
    b"bootcmd=", b"rkimg_bootdev=", b"boot_targets=", b"bootdelay=", b"distro_bootcmd=", b"bootcmd_mmc0=",
    b"bootcmd_mmc1=", b"bootcmd_mtd0=", b"bootcmd_mtd1=", b"bootcmd_mtd2=", b"mmc_boot=", b"mtd_boot=",
    b"devtype=", b"devnum=", b"stdout=", b"baudrate=",
)
STR_KEYS = (
    rb"U-Boot SPL [^\x00\n]{4,120}", rb"U-Boot 20[0-9]{2}\.[0-9]{2}[^\x00\n]{0,80}", rb"Trying to boot from [^\x00\n]{0,40}",
    rb"Trying fit image at[^\x00\n]{0,40}", rb"storagemedia=[^\x00\n ]{0,20}", rb"Boot from [A-Za-z]{2,12}[^\x00\n]{0,20}",
    rb"Bootdev\([a-z]+\)[^\x00\n]{0,30}", rb"spl-boot-order", rb"DDR [^\x00\n]{0,60}fwver[^\x00\n]{0,20}",
    rb"UsbBoot[^\x00\n]{0,60}", rb"SdmmcInit[^\x00\n]{0,40}", rb"(?:SPI Nor|SPI Nand|SFC|sfc)[^\x00\n]{0,40}(?:ID|id)[^\x00\n]{0,30}",
)


def be32(b: bytes, off: int) -> int:
    return struct.unpack_from(">I", b, off)[0]


def find_fdts(blob: bytes) -> list[tuple[int, rv.Node]]:
    """回傳 (offset, root)；只保留能完整解析的 FDT。"""
    out: list[tuple[int, rv.Node]] = []
    pos = 0
    while True:
        i = blob.find(FDT_MAGIC_BYTES, pos)
        if i < 0:
            break
        pos = i + 4
        if i + 40 > len(blob):
            continue
        total, off_struct, off_strings = be32(blob, i + 4), be32(blob, i + 8), be32(blob, i + 12)
        version = be32(blob, i + 20)
        if not (64 <= total <= len(blob) - i and off_struct < total and off_strings < total and version in (16, 17)):
            continue
        try:
            root = rv.parse_fdt(blob[i:i + total])
        except (ValueError, IndexError, struct.error, AssertionError, UnicodeDecodeError):
            continue
        out.append((i, root))
    return out


def strlist(v: bytes) -> list[str]:
    return [s.decode("utf-8", errors="replace") for s in v.rstrip(b"\x00").split(b"\x00")]


def fmt_prop(key: str, v: bytes) -> str:
    if len(v) == 0:
        return f"{key};"
    printable = all(32 <= c < 127 or c == 0 for c in v) and v.endswith(b"\x00") and any(c != 0 for c in v)
    if printable:
        return f'{key} = {", ".join(repr(s) for s in strlist(v))}'
    if len(v) % 4 == 0 and len(v) <= 32:
        return f"{key} = <" + " ".join(f"0x{be32(v, o):x}" for o in range(0, len(v), 4)) + ">"
    return f"{key} = [{len(v)} bytes]"


def walk(node: rv.Node, path: str = ""):
    here = path or "/"
    yield here, node
    for child in node.children.values():
        yield from walk(child, f"{path}/{child.name}")


def describe_dtb(off: int, root: rv.Node) -> None:
    model = root.str_prop("model")
    compat = strlist(root.props["compatible"]) if "compatible" in root.props else []
    print(f"  --- DTB @0x{off:x}  model={model!r}  compatible={compat}")
    chosen = root.children.get("chosen")
    if chosen is not None:
        for key, val in chosen.props.items():
            print(f"      /chosen: {fmt_prop(key, val)}")
    aliases = root.children.get("aliases")
    if aliases is not None:
        for key, val in aliases.props.items():
            if re.match(r"^(mmc|spi|sfc|nand|mtd|serial0|serial2)", key):
                print(f"      /aliases: {fmt_prop(key, val)}")
    for path, node in walk(root):
        compat_s = " ".join(strlist(node.props["compatible"])) if "compatible" in node.props else ""
        if path == "/" or not (STORAGE_NAME.match(node.name) or STORAGE_COMPAT.search(compat_s)):
            continue
        if node.name.startswith("spi@") and "sfc" not in compat_s and not any(
                STORAGE_COMPAT.search(" ".join(strlist(c.props.get("compatible", b"\x00")))) for c in node.children.values()):
            continue  # 一般 SPI 主控（非 SFC、底下沒有 flash）不列
        props = [fmt_prop(k, node.props[k]) for k in STORAGE_PROPS if k in node.props]
        print(f"      {path}: " + "; ".join(props))
    # ADC 按鍵（Recovery / Download 鍵走 SARADC）
    for path, node in walk(root):
        if node.name.startswith("adc-keys") or path.count("/adc-keys") == 1 and path != "/adc-keys":
            keys = ("compatible", "status", "io-channels", "io-channel-names", "keyup-threshold-microvolt",
                    "label", "linux,code", "press-threshold-microvolt", "u-boot,dm-pre-reloc", "u-boot,dm-spl")
            props = [fmt_prop(k, node.props[k]) for k in keys if k in node.props]
            print(f"      {path}: " + "; ".join(props))


def describe_fit(off: int, root: rv.Node) -> None:
    images = root.children["images"]
    desc = root.str_prop("description")
    print(f"  --- FIT @0x{off:x}  description={desc!r}")
    for name, img in images.children.items():
        bits = [f"type={img.str_prop('type')}", f"comp={img.str_prop('compression')}"]
        for key in ("load", "entry", "data-size", "data-position", "data-offset"):
            if key in img.props:
                bits.append(f"{key}=0x{img.u32(key):x}")
        print(f"      image {name}: " + " ".join(bits))
    confs = root.children.get("configurations")
    if confs is not None:
        for name, conf in confs.children.items():
            keys = [fmt_prop(k, v) for k, v in conf.props.items() if k != "description"]
            print(f"      config {name}: " + "; ".join(keys))


def rc4_rk_sectors(data: bytes) -> bytes:
    """Rockchip Loader 項目的 RC4：每 512 bytes 以固定金鑰重新初始化（與 rkdeveloptool / boot_merger 相同）。"""
    out = bytearray()
    for base in range(0, len(data), 512):
        sbox = list(range(256))
        j = 0
        for i in range(256):
            j = (j + sbox[i] + RK_RC4_KEY[i % 16]) & 0xFF
            sbox[i], sbox[j] = sbox[j], sbox[i]
        i = j = 0
        for byte in data[base:base + 512]:
            i = (i + 1) & 0xFF
            j = (j + sbox[i]) & 0xFF
            sbox[i], sbox[j] = sbox[j], sbox[i]
            out.append(byte ^ sbox[(sbox[i] + sbox[j]) & 0xFF])
    return bytes(out)


def describe_rk_loader(blob: bytes) -> None:
    """Rockchip boot_merger 格式：'LDR ' 或 'BOOT' 表頭 + 471/472/loader 項目表。"""
    if blob[:4] not in (b"LDR ", b"BOOT"):
        return
    try:
        _tag, _size, version, _merge, year, mon, day, hour, minute, sec, chip = struct.unpack_from("<4sHIIHBBBBB4s", blob, 0)
        pos = struct.calcsize("<4sHIIHBBBBB4s")
        groups = []
        for label in ("471", "472", "loader"):
            count, offset, esize = struct.unpack_from("<BIB", blob, pos)
            pos += 6
            groups.append((label, count, offset, esize))
        sign_flag, rc4_flag = struct.unpack_from("<BB", blob, pos)
    except struct.error as exc:
        print(f"  [WARN] Loader 表頭解析失敗: {exc}")
        return
    print(f"  --- RK Loader header tag={blob[:4]!r} version=0x{version:x} chip={chip!r} "
          f"release={year}-{mon:02d}-{day:02d} {hour:02d}:{minute:02d}:{sec:02d} sign={sign_flag!r} rc4_flag={rc4_flag}")
    for label, count, offset, esize in groups:
        for idx in range(count):
            base = offset + idx * esize
            try:
                _sz, etype = struct.unpack_from("<BI", blob, base)
                name = blob[base + 5:base + 45].decode("utf-16-le", errors="replace").split("\x00")[0]
                d_off, d_size, d_delay = struct.unpack_from("<III", blob, base + 45)
            except struct.error as exc:
                print(f"      [WARN] entry 解析失敗: {exc}")
                continue
            print(f"      {label}[{idx}] type={etype} name={name!r} offset=0x{d_off:x} size=0x{d_size:x} delay={d_delay}ms")
            if label != "loader":
                continue
            # loader 項目（FlashHead / FlashData / FlashBoot）以 RC4 逐扇區加密，解開後再掃 DTB 與字串
            plain = rc4_rk_sectors(blob[d_off:d_off + d_size])
            print(f"        (RC4 解開後開頭: {plain[:4]!r})")
            for off, root in find_fdts(plain):
                if "compatible" in root.props or "chosen" in root.children:
                    print(f"        [{name} 內嵌 DTB，相對偏移 0x{off:x}]")
                    describe_dtb(off, root)
            describe_strings(plain)


def describe_strings(blob: bytes) -> None:
    seen: set[bytes] = set()
    for key in ENV_KEYS:
        for m in re.finditer(re.escape(key), blob):
            start = m.start()
            if start > 0 and blob[start - 1] not in (0, 10):
                continue
            end = blob.find(b"\x00", start)
            val = blob[start:end if end >= 0 else start + 400]
            if val in seen or len(val) > 900:
                continue
            seen.add(val)
            print(f"      env @0x{start:x}: {val.decode('utf-8', errors='replace')}")
    for pat in STR_KEYS:
        for m in re.finditer(pat, blob):
            val = m.group(0)
            if val in seen:
                continue
            seen.add(val)
            print(f"      str @0x{m.start():x}: {val.decode('utf-8', errors='replace')}")


def probe(path: Path) -> None:
    print(f"\n## {path}  ({path.stat().st_size} bytes)")
    try:
        blob = path.read_bytes()
    except OSError as exc:
        print(f"  [ERR] 讀取失敗: {exc}", file=sys.stderr)
        return
    describe_rk_loader(blob)
    for off, root in find_fdts(blob):
        if "images" in root.children:
            describe_fit(off, root)
        elif "compatible" in root.props or "chosen" in root.children:
            describe_dtb(off, root)
    describe_strings(blob)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    for path in args.files:
        if not path.is_file():
            print(f"[ERR] 找不到檔案: {path}", file=sys.stderr)
            continue
        probe(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
