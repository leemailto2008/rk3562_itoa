#!/usr/bin/env python3
# wk_claude/tools/patch_android_vendor_fstab.py
"""把 build_android_sd_image.py 做出的 Android SD 映像改成「不 discard」版，只在電腦上做。

為什麼（docs/reports/028 第 9 節）：MYTEK 9T24 FW 處理 CMD38 很慢（co-sim L1：一筆約 3 s），Android 的 f2fs
預設會一直送小抹除。mount_all 讀的是 vendor 分區的 /vendor/etc/fstab.rk30board，所以改這一份：
  /data  ：discard → nodiscard（f2fs 預設就開 discard，必須明確寫 nodiscard）
  /cache ：拿掉 ,discard（ext4 預設不 discard）
做法：從映像 super 裡切出 vendor（ext4，dm-linear 單一 extent，位移由板上 dmctl table 量得），
用 WSL 的 debugfs 找出 fstab 的資料區塊，原地覆寫內容、用 sif 改檔案大小（inode、SELinux 標籤都不動），
寫回映像，輸出新的 .img、.img.gz、manifest。ramdisk 那份 fstab 只給 first stage 用，不改。

用法：
  python patch_android_vendor_fstab.py            # android13_sd.img → android13_sd_nodiscard.img
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

OUT = Path(__file__).resolve().parents[1] / "out" / "android_sd"
SECTOR = 512
SUPER_START = 2454528      # GPT super 分區起點（parameter.txt 0x257400）
VENDOR_OFF = 2482176       # super 內 vendor 的位移（板上 dmctl table vendor: linear 179:16 2482176）
VENDOR_LEN = 614440        # sectors
FSTAB = "/etc/fstab.rk30board"


def wsl_path(p: Path) -> str:
    s = str(p.resolve()).replace("\\", "/")
    return "/mnt/" + s[0].lower() + s[2:]


def debugfs(img: Path, cmd: str, write: bool = False) -> str:
    args = ["wsl", "-e", "/usr/sbin/debugfs"] + (["-w"] if write else []) + ["-R", cmd, wsl_path(img)]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env={"MSYS_NO_PATHCONV": "1", **__import__("os").environ})
    return r.stdout + r.stderr


NOTRIM_DEVS = ("userdata", "cache", "gzpeite", "logo_rk")  # vold idle maintenance 會 FITRIM 的分區（12-17 SanDisk 實測）


def add_flag(ln: str, fields: list[str], flag: str) -> str:
    """在 fs_mgr flags（第 5 欄）加上 flag；用欄位位置換掉，不影響其他欄。"""
    flags = fields[4].split(",")
    if flag in flags:
        return ln
    head, sep, tail = ln.rpartition(fields[4])
    return head + sep.replace(fields[4], ",".join(flags + [flag])) + tail


def patch_text(t: str, notrim: bool = False) -> str:
    out, n_data, n_cache, n_trim = [], 0, 0, 0
    for ln in t.split("\n"):
        f = ln.split()
        live = not ln.lstrip().startswith("#") and len(f) >= 5
        if live and f[0] == "/dev/block/by-name/userdata":
            opts = f[3].split(",")
            assert "discard" in opts and "nodiscard" not in opts, f[3]
            ln = ln.replace(f[3], ",".join("nodiscard" if o == "discard" else o for o in opts), 1)
            n_data += 1
        elif live and f[0] == "/dev/block/by-name/cache":
            ln = ln.replace(f[3], ",".join(o for o in f[3].split(",") if o != "discard"), 1)
            n_cache += 1
        if notrim and live and f[0] in tuple(f"/dev/block/by-name/{d}" for d in NOTRIM_DEVS):
            ln = add_flag(ln, ln.split(), "notrim")
            n_trim += 1
        out.append(ln)
    if n_data != 1 or n_cache != 1 or (notrim and n_trim != len(NOTRIM_DEVS)):
        raise SystemExit(f"fstab 改的行數不對：userdata {n_data}、cache {n_cache}、notrim {n_trim}")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=OUT / "android13_sd.img")
    ap.add_argument("--dst", type=Path, default=OUT / "android13_sd_nodiscard.img")
    ap.add_argument("--notrim", action="store_true",
                    help="userdata／cache／gzpeite／logo_rk 的 fs_mgr flags 加 notrim（擋 vold idle maintenance 的 FITRIM）")
    a = ap.parse_args()

    work = a.dst.with_name("vendor_work.img")
    base = (SUPER_START + VENDOR_OFF) * SECTOR
    with a.src.open("rb") as f:
        f.seek(base)
        vend = f.read(VENDOR_LEN * SECTOR)
    if vend[1080:1082] != b"\x53\xef" or vend[1144:1150] != b"vendor":
        raise SystemExit("vendor 位移處不是名為 vendor 的 ext4（位移要重新量）")
    work.write_bytes(vend)
    st = debugfs(work, f"stat {FSTAB}")
    if "vendor_configs_file" not in st or "Size: " not in st:
        raise SystemExit(f"讀不到 {FSTAB}：\n{st}")
    blk_out = debugfs(work, f"bmap {FSTAB} 0").split()
    blk = int(next(x for x in blk_out if x.isdigit()))
    size = int(st.split("Size: ")[1].split()[0])
    if size > 4096:
        raise SystemExit(f"{FSTAB} 大於一個區塊（{size} B），這個工具不處理")
    old = vend[blk * 4096: blk * 4096 + size].decode("utf-8")
    new = patch_text(old, a.notrim).encode("utf-8")
    if len(new) > 4096:
        raise SystemExit("改完超過一個區塊")
    print(f"[INFO] {FSTAB}：inode 區塊 {blk}，{size} B → {len(new)} B")
    vb = bytearray(vend)
    vb[blk * 4096:(blk + 1) * 4096] = new.ljust(4096, b"\0")
    work.write_bytes(bytes(vb))
    print(debugfs(work, f"sif {FSTAB} size {len(new)}", write=True).strip().splitlines()[-1])
    chk = debugfs(work, f"cat {FSTAB}")
    if new.decode("utf-8") not in chk:  # debugfs 前面會多印版本行；內容要和改好的一字不差
        raise SystemExit("改完讀回檢查不符")
    fsck = subprocess.run(["wsl", "-e", "/usr/sbin/e2fsck", "-fn", wsl_path(work)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    print("[INFO] e2fsck -fn rc =", fsck.returncode, fsck.stdout.strip().splitlines()[-1] if fsck.stdout else "")
    if fsck.returncode not in (0,):
        raise SystemExit("e2fsck 不乾淨：\n" + fsck.stdout + fsck.stderr)

    shutil.copyfile(a.src, a.dst)
    with a.dst.open("r+b") as f:
        f.seek(base)
        f.write(work.read_bytes())
    work.unlink()
    h = hashlib.sha256()
    with a.dst.open("rb") as f:
        while b := f.read(1 << 22):
            h.update(b)
    sha = h.hexdigest()
    man_src = a.src.with_name(a.src.stem + "_manifest.txt").read_text(encoding="utf-8")
    man = [ln for ln in man_src.splitlines() if not ln.startswith("image_sha256=")]
    man += [f"image_sha256={sha}",
            f"nodiscard: vendor {FSTAB} userdata discard→nodiscard、cache 拿掉 discard（base {a.src.name}）"]
    a.dst.with_name(a.dst.stem + "_manifest.txt").write_bytes(("\n".join(man) + "\n").encode("utf-8"))
    gz = a.dst.with_suffix(".img.gz")
    with a.dst.open("rb") as s, gzip.open(gz, "wb", compresslevel=1) as d:
        shutil.copyfileobj(s, d, 1 << 22)
    print(f"[OK] {a.dst}（sha256 {sha}）\n[OK] {gz}（{gz.stat().st_size} B）")
    print("--- 改後 userdata／cache 行 ---")
    for ln in new.decode().splitlines():
        if ln.startswith(("/dev/block/by-name/userdata", "/dev/block/by-name/cache")):
            print(ln)
    return 0


if __name__ == "__main__":
    sys.exit(main())
