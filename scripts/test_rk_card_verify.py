#!/usr/bin/env python3
"""rk_card_verify.sh 的 PC 測試：卡是一般檔案，/dev、/sys 是假的，不開 WSL、不碰真的磁碟。
只問一件事：有沒有一種壞卡會印出「可以用」。

e2fsck、debugfs、fsck.f2fs 在這裡是假的（只照設定回答），真的工具另外在 WSL 裡測。
用法：python test_rk_card_verify.py [-v] [Bad.test_xxx]      SHELL_UNDER_TEST=bash 換 shell（預設 dash）
      VERIFY=<路徑>  測別的版本
      RIG=adb  腳本改在 rkb1 的 Android 上跑（真的 mksh、toybox、awk）。檔案全部放在記憶體 /dev/rkcv_rig，跑完刪掉；不碰 eMMC 和卡
"""
from __future__ import annotations

import hashlib
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from typing import Callable

WK = Path(__file__).resolve().parent.parent
VERIFY = Path(os.environ.get("VERIFY", WK / "tools" / "rk_card_verify.sh"))
SHELL = os.environ.get("SHELL_UNDER_TEST", "dash")
ON_BOARD = os.environ.get("RIG") == "adb"
ADB, RFK = WK / "tmp/adb_tools/adb/adb.exe", "/dev/rkcv_rig"
SEC, ISEC, CSEC, FS0, FS1 = 512, 16384, 20480, 8192, 16349   # 映像 8 MiB，卡 10 MiB，最後一個分區 FS0～FS1
ANDROID = [("uboot", 2048, 4095), ("boot", 4096, 8191), ("userdata", FS0, FS1)]
DEBIAN = [("uboot", 2048, 4095), ("boot", 4096, 8191), ("rootfs", FS0, FS1)]
F2FS = bytes.fromhex("1020f5f2")
OK_WORD = "可以用。"


def git_bin() -> Path:
    for x in (shutil.which("bash"), r"C:\Program Files\Git\usr\bin\bash.exe"):
        if x and Path(x).exists() and not any(k in x.lower() for k in ("system32", "windowsapps")):
            p = Path(x).parent
            return p if (p / "dash.exe").exists() else p.parent / "usr" / "bin"
    raise unittest.SkipTest("沒有 Git Bash")


def entries(parts: list[tuple[str, int, int]]) -> bytes:
    e = bytearray(128 * 128)
    for i, (n, a, b) in enumerate(parts):
        o, nm = i * 128, n.encode("utf-16le")
        e[o:o + 32] = bytes([i + 1] * 16) + bytes([0x50 + i] * 16)
        e[o + 32:o + 48] = struct.pack("<QQ", a, b)
        e[o + 56:o + 56 + len(nm)] = nm
    return bytes(e)


def header(my: int, alt: int, el: int, total: int, ent: bytes) -> bytes:
    h = bytearray(92)
    h[0:16] = b"EFI PART" + struct.pack("<II", 0x10000, 92)
    h[24:56] = struct.pack("<QQQQ", my, alt, 34, total - 34)
    h[72:92] = struct.pack("<QIII", el, 128, 128, zlib.crc32(ent))
    h[16:20] = struct.pack("<I", zlib.crc32(bytes(h)))
    return bytes(h)


def put_gpt(d: bytearray, parts: list[tuple[str, int, int]], total: int) -> None:
    ent = entries(parts)
    d[446:462] = bytes.fromhex("00000200eeffffff") + struct.pack("<II", 1, total - 1)
    d[510:512] = b"\x55\xaa"
    d[512:604] = header(1, total - 1, 2, total, ent)
    d[1024:1024 + 16384] = ent
    d[(total - 33) * SEC:(total - 1) * SEC] = ent
    d[(total - 1) * SEC:(total - 1) * SEC + 92] = header(total - 1, 1, total - 33, total, ent)


def image(parts: list[tuple[str, int, int]]) -> bytes:
    r, d = random.Random(1), bytearray(ISEC * SEC)
    for n, a, b in [("idb", 64, 2047), *parts]:
        if n != "userdata":
            d[a * SEC:(b + 1) * SEC] = r.randbytes((b - a + 1) * SEC)
    put_gpt(d, parts, ISEC)
    return bytes(d)


IMG = {"a": image(ANDROID), "d": image(DEBIAN)}
FSTAB = b"/dev/disk/by-path/platform-ff880000.mmc-part8 / ext4 defaults 0 1\n"


def raw_card(kind: str) -> bytearray:
    return bytearray(IMG[kind]) + bytearray((CSEC - ISEC) * SEC)


def good_card(kind: str) -> bytearray:
    """製卡工具做完、後處理也完整的卡。"""
    c, r = raw_card(kind), random.Random(2)
    c[(ISEC - 33) * SEC:ISEC * SEC] = IMG[kind][(ISEC - 33) * SEC:]
    parts = [(n, a, CSEC - 100 if n in ("userdata", "rootfs") else b) for n, a, b in (ANDROID if kind == "a" else DEBIAN)]
    put_gpt(c, parts, CSEC)
    o = FS0 * SEC
    if kind == "a":
        c[o + 1024:o + 1028] = F2FS
        c[o + 8192:o + 40960] = r.randbytes(32768)
    else:
        for b in (0, 1, 50, 51):               # 0、1 檔案系統資料，50 /etc/fstab，51 日誌
            c[o + b * 4096:o + (b + 1) * 4096] = r.randbytes(4096)
    return c


def flip(c: bytearray, *offs: int) -> None:
    for o in offs:
        c[o] ^= 0x5A


FAKES = {
    "blockdev": "exit 0", "sync": "exit 0", "id": "echo 0", "sgdisk": "echo 'No problems found. 0 free sectors'",
    "dmesg": 'cat "$FK/dmesg" 2>/dev/null; exit 0',
    "cmp": '/usr/bin/cmp "$@"; rc=$?\n[ "$1" = -l ] && [ "$2" = - ] && { echo "0 0 ${FAKE_RD:-16384} 0" > "$FK/sys/block/${3##*/}/stat"; '
           '[ -n "$CMP_RC" ] && exit $CMP_RC; }\nexit $rc',
    # 寫卡：REFUSE_AFTER=n 第 n 次以後的寫入被拒絕；SILENT=1 說寫好了但沒寫。讀卡：FAIL_DD=<檔名> 讀到那個檔時失敗
    "dd": 'o=; i=; for a in "$@"; do case "$a" in of=*) o=${a#of=};; if=*) i=${a#if=};; esac; done\n'
          'if [ -n "$FAIL_DD" ] && [ "${o##*/}" = "$FAIL_DD" ]; then : > "$o"; exit 1; fi\n'
          'case "$o" in "$FK"/dev/*) echo w >> "$FK/writes"\n'
          '  [ -n "$REFUSE_AFTER" ] && [ $(wc -l < "$FK/writes") -gt "$REFUSE_AFTER" ] && exit 1\n'
          '  [ "$SILENT" = 1 ] && exit 0;; esac\nexec /usr/bin/dd "$@"',
    "readlink": 'case "$2" in */sys/block/sda) echo /x/usb1/1-1/host0/target0:0:0/0:0:0:0/block/sda;; '
                '*/sys/block/sdb) echo /x/usb1/1-1/host0/target0:0:0/0:0:0:1/block/sdb;; *) /usr/bin/readlink "$@";; esac',
    "dumpe2fs": 'cat "$FK/ext/sb"', "e2fsck": 'exit $(cat "$FK/ext/fsck_rc")',
    "fsck.f2fs": 'cat "$FK/ext/f2fs"; exit $(cat "$FK/ext/fsck_rc")',
    # map：「起 迄 inode」，沒列到的是空區塊；inode 0 = 檔案系統資料
    "debugfs": 'if [ "$1" = -f ]; then awk -v m="$FK/ext/map" \'BEGIN { while ((getline x < m) > 0) { split(x, a, " "); k++; s[k] = a[1]; e[k] = a[2]; n[k] = a[3] } }\n'
               '  function f(b,  i) { for (i = 1; i <= k; i++) if (b >= s[i] && b <= e[i]) return n[i]; return -1 }\n'
               '  $1 == "icheck" { print "Block\\tInode number"; for (i = 2; i <= NF; i++) print $i "\\t" (f($i) > 0 ? f($i) : "<block not found>") }\n'
               '  $1 == "testb" && $2 > 0 { print "Block " $2 (f($2) == 0 ? " marked in use" : " not in use") }\' "$2"; exit 0; fi\n'
               'case "$2" in "cat "*) /usr/bin/cat "$FK/ext/files/$(echo "${2#cat }" | tr / _)";; "stat "*) echo \'Fast link dest: "/dev/null"\';;\n'
               '  "ncheck "*) echo "Inode Pathname"; for i in ${2#ncheck }; do grep "^$i " "$FK/ext/paths"; done;; esac',
}


class Rig(unittest.TestCase):
    def setUp(self) -> None:
        self.bin = git_bin()
        self.fk = Path(tempfile.mkdtemp(prefix="rkcv_"))
        self.addCleanup(shutil.rmtree, self.fk, ignore_errors=True)
        for d in ("bin", "shm", "dev", "ext/files", "sys/block"):
            (self.fk / d).mkdir(parents=True, exist_ok=True)
        for n, s in FAKES.items():
            (self.fk / "bin" / n).write_text(f"#!/bin/sh\n{s}\n", encoding="utf-8", newline="\n")
        t = VERIFY.read_text(encoding="utf-8")
        for a, b in (("/sys/block", "$FK/sys/block"), ("[ -b ", "[ -e "), ("/proc/sys/vm/drop_caches", "$FK/drop"), ("/dev/shm /run /dev", "$FK/shm"),
                     ("DEVDIR=/dev; [ -d /dev/block ] && [ -e \"/dev/block/$D\" ] && DEVDIR=/dev/block", "DEVDIR=$FK/dev"), ("/proc/mounts", "$FK/mounts")):
            self.assertIn(a, t)
            t = t.replace(a, b)
        t = t.replace("'$FK/", "'\"$FK\"/")
        (self.fk / "v.sh").write_text(t, encoding="utf-8", newline="\n")
        (self.fk / "mounts").write_text("proc /proc proc rw 0 0\n", newline="\n")
        for k, d in IMG.items():
            (self.fk / f"{k}.img").write_bytes(d)
            (self.fk / f"{k}_manifest.txt").write_text(f"image_bytes={len(d)}\nimage_sha256={hashlib.sha256(d).hexdigest()}\n", newline="\n")
        x = self.fk / "ext"
        (x / "sb").write_text("Last mounted on:          <not available>\nFilesystem features:      has_journal metadata_csum\nBlock count:              1400\n", newline="\n")
        (x / "fsck_rc").write_text("0")
        (x / "f2fs").write_text("[FSCK] Unreachable nat entries                        [Ok..] [0x0]\n[FSCK] free segment_count matched with CP             [Ok..] [0x56]\n", newline="\n")      # 照真的 fsck.f2fs 1.14 印的
        (x / "map").write_text("0 9 0\n50 50 100\n51 60 8\n600 700 200\n", newline="\n")
        (x / "paths").write_text("100 //etc/fstab\n200 //usr/lib/big.so\n", newline="\n")
        self.files({"/etc/fstab": FSTAB})

    def files(self, fs: dict[str, bytes], sums: dict[str, bytes] | None = None, tail: str = "") -> None:
        x, fs2 = self.fk / "ext" / "files", sums or fs
        lines = [f"image_sha256={hashlib.sha256(IMG['d']).hexdigest()}", "fstrim_timer=masked",
                 *(f"sum={hashlib.sha256(v).hexdigest()} {k}" for k, v in fs2.items()), f"sums={len(fs2)}"]
        for k, v in {**fs, "/etc/rk_bootcard_info": ("\n".join(lines) + "\n" + tail).encode()}.items():
            (x / k.replace("/", "_")).write_bytes(v)

    def slot(self, name: str, card: bytes | None) -> None:
        d = self.fk / "sys" / "block" / name
        d.mkdir(exist_ok=True)
        if card is not None:
            (self.fk / "dev" / name).write_bytes(card)
        (d / "size").write_text(f"{len(card) // SEC if card is not None else 0}\n", newline="\n")
        (d / "stat").write_text("0 0 0 0\n", newline="\n")
        if not (d / "ro").exists():
            (d / "ro").write_text("0\n", newline="\n")
        for i in (1, 2, 3):
            (self.fk / "dev" / f"{name}{i}").touch()

    def adb(self, *a: str, data: bytes | None = None) -> bytes:
        return subprocess.run([str(ADB), *a], input=data, capture_output=True, check=True).stdout

    def put(self, rel: str, data: bytes) -> None:
        self.adb("push", str(self.tmp_file(data)), f"{RFK}/{rel}")

    def tmp_file(self, data: bytes) -> Path:
        f = self.fk / "push.tmp"
        f.write_bytes(data)
        return f

    def go_board(self, kind: str, card: bytes, opts: tuple[str, ...], back, pull: bool, env: dict[str, str]) -> tuple[int, str]:
        for f in (self.fk / "bin").iterdir():
            f.write_text(f.read_text(encoding="utf-8").replace("#!/bin/sh", "#!/system/bin/sh").replace("/usr/bin/", "/system/bin/"), encoding="utf-8", newline="\n")
        self.adb("shell", f"rm -rf {RFK}")
        self.addCleanup(self.adb, "shell", f"rm -rf {RFK}")
        self.adb("push", str(self.fk), RFK)
        self.adb("shell", f"chmod 755 {RFK}/bin/*; mkdir -p {RFK}/shm {RFK}/ext/files")
        v = " ".join(f"{k}={x}" for k, x in {**env, "FK": RFK, "PATH": f"{RFK}/bin:/system/bin"}.items())
        cmd = f"cd {RFK}; {v} sh v.sh sda sda-{len(card) // SEC} {kind}.img {' '.join(opts)} {'' if pull or back else '--no-replug'} 2>&1; echo RC=$?; ls {RFK}/shm"
        p = subprocess.Popen([str(ADB), "shell", cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out, now = [], b""
        for ln in p.stdout:
            s = ln.decode("utf-8", "replace").rstrip()
            out.append(s)
            if "請把卡從讀卡機拔出來" in s:
                now = bytearray(self.adb("exec-out", f"cat {RFK}/dev/sda"))
                self.adb("shell", f"echo 0 > {RFK}/sys/block/sda/size")
            elif "拔掉了" in s:
                self.put("dev/sda", (back or bytes)(now))
                self.adb("shell", f"echo {len(card) // SEC} > {RFK}/sys/block/sda/size")
        p.wait()
        p.stdout.close()
        i = next(k for k, x in enumerate(out) if x.startswith("RC="))
        self.assertEqual(out[i + 1:], [], "暫存目錄沒有清掉")
        self.text = "\n".join(out[:i])
        for n in ("sda", "sdb"):
            if (self.fk / "dev" / n).exists():
                (self.fk / "dev" / n).write_bytes(self.adb("exec-out", f"cat {RFK}/dev/{n}"))
        if self.adb("shell", f"ls {RFK}/writes 2>/dev/null; true").strip():
            (self.fk / "writes").touch()
        return int(out[i][3:]), out[i - 1]

    def go(self, kind: str, card: bytes, *opts: str, back: Callable[[bytearray], bytes] | None = None, pull: bool = False,
           sdb: bytes | None = None, **env: str) -> tuple[int, str]:
        """跑一次。pull＝真的走拔插；back＝插回來的卡長什麼樣（給的是拔出來那一刻的內容）。"""
        self.slot("sda", card)
        if sdb is not None:
            self.slot("sdb", sdb)
        if ON_BOARD:
            return self.go_board(kind, card, opts, back, pull, env)
        e = {**os.environ, **env, "FK": subprocess.run([str(self.bin / "cygpath.exe"), "-u", str(self.fk)], capture_output=True, text=True).stdout.strip()}
        e["PATH"] = os.pathsep.join([str(self.fk / "bin"), str(self.bin), e["PATH"]])
        cmd = [str(self.bin / f"{SHELL}.exe"), "v.sh", "sda", f"sda-{len(card) // SEC}", f"{kind}.img", *opts] + ([] if pull or back else ["--no-replug"])
        p = subprocess.Popen(cmd, cwd=self.fk, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = []
        for ln in p.stdout:
            s = ln.decode("utf-8", "replace").rstrip()
            out.append(s)
            if "請把卡從讀卡機拔出來" in s:
                time.sleep(0.3)
                now = bytearray((self.fk / "dev" / "sda").read_bytes())
                (self.fk / "sys" / "block" / "sda" / "size").write_text("0\n", newline="\n")
            elif "拔掉了" in s:
                self.slot("sda", (back or bytes)(now))
        rc = p.wait()
        p.stdout.close()
        self.text = "\n".join(out)
        self.assertEqual(list((self.fk / "shm").iterdir()), [], "暫存目錄沒有清掉")
        return rc, out[-1]

    def bad(self, want: str, *a, rc: int = 1, **k) -> None:
        got, last = self.go(*a, **k)
        self.assertNotIn(OK_WORD, last, self.text)
        self.assertEqual(got, rc, self.text)
        self.assertIn(want, last, self.text)

    def good(self, want: str, *a, **k) -> None:
        got, last = self.go(*a, **k)
        self.assertEqual(got, 0, self.text)
        self.assertIn(OK_WORD, last)
        self.assertIn(want, last)
        self.assertEqual((self.fk / "dev" / "sda").read_bytes()[28672:32768], bytes(4096), "記號沒有清掉")


class Good(Rig):
    def test_android(self) -> None:
        self.good("拔插過，整份映像 8 MiB 讀回比對過，後來改的地方也正常，還寫得進去。映像後面的 2 MiB 沒有查。", "a", good_card("a"), pull=True)

    def test_debian(self) -> None:
        self.good("還寫得進去", "d", good_card("d"))

    def test_android_not_formatted(self) -> None:
        c = good_card("a")
        c[FS0 * SEC:(FS1 + 1) * SEC] = IMG["a"][FS0 * SEC:(FS1 + 1) * SEC]
        self.good("還寫得進去", "a", c, "--no-format")
        self.bad("還沒格式化", "a", c, rc=2)

    def test_raw(self) -> None:
        self.good("整份映像 8 MiB 相符", "a", raw_card("a"), "--raw")
        self.good("整份映像 8 MiB 相符", "d", raw_card("d"), "--raw")

    def test_left_over_mark(self) -> None:
        c = good_card("a")
        c[28672:32768] = (b"RK_CARD_VERIFY temporary mark\n" + os.urandom(4096))[:4096]
        self.good("還寫得進去", "a", c)
        self.assertIn("上次檢查中斷留下的記號", self.text)


class Bad(Rig):
    def test_start_is_zero(self) -> None:
        for n, end in (("前 1 MiB", 1 << 20), ("前 4 MiB", 4 << 20)):
            for k in "ad":
                with self.subTest(n, kind=k):
                    c = good_card(k)
                    c[:end] = bytes(end)
                    self.bad("沒有分區表", k, c)
                    c = raw_card(k)
                    c[:end] = bytes(end)
                    self.bad("沒有分區表", k, c, "--raw")

    def test_gpt(self) -> None:
        def w(a: int, b: bytes) -> Callable[[bytearray], None]:
            return lambda c: c.__setitem__(slice(a, a + len(b)), b)
        n = CSEC * SEC
        for name, f, want in (
                ("分區項目是 0", w(1024, bytes(16384)), "沒有分區表"), ("主表頭是 0", w(512, bytes(512)), "主表"),
                ("MBR 是 0", w(0, bytes(512)), "分區表"), ("MBR 簽章", w(510, bytes(2)), "分區表"), ("MBR 類型", w(450, b"\x83"), "保護性 MBR"),
                ("主表頭 1 byte", lambda c: flip(c, 512 + 60), "檢查碼"), ("分區名稱 1 byte", lambda c: flip(c, 1024 + 56), "分區表和映像不同"),
                ("最後分區終點 1 byte", lambda c: flip(c, 1024 + 2 * 128 + 41), "檢查碼"),
                ("卡尾最後一個磁區是 0", w(n - 512, bytes(512)), "卡尾的備份對不上"), ("卡尾的項目是 0", w(n - 33 * 512, bytes(16384)), "卡尾的備份對不上"),
                ("卡尾表頭 1 byte", lambda c: flip(c, n - 512 + 40), "卡尾的備份對不上")):
            with self.subTest(name):
                c = good_card("a")
                f(c)
                self.bad(want, "a", c)

    def test_post_processing_lost(self) -> None:
        self.bad("加 --raw", "a", raw_card("a"), rc=2)          # 後處理全部不見
        c = good_card("d")                                       # 分區表改了，rootfs 全部不見
        c[FS0 * SEC:(FS1 + 1) * SEC] = IMG["d"][FS0 * SEC:(FS1 + 1) * SEC]
        self.files({"/etc/fstab": FSTAB})
        (self.fk / "ext/files/_etc_rk_bootcard_info").write_bytes(b"")
        self.bad("後處理沒有寫進去", "d", c)
        self.bad("加 --raw", "d", raw_card("d"), rc=2)
        c = good_card("a")                                       # userdata 有了，分區表不見
        c[:20480] = IMG["a"][:20480]
        c[(ISEC - 33) * SEC:] = raw_card("a")[(ISEC - 33) * SEC:]
        self.bad("加 --raw", "a", c, rc=2)

    def test_partition_content(self) -> None:
        for name, k, o, want in (("IDB", "a", 64 * SEC, "開機程式 1 塊"), ("uboot", "a", 2048 * SEC, "uboot 1 塊"), ("boot 最後 1 byte", "a", 8192 * SEC - 1, "boot 1 塊"),
                                 ("分區以外", "a", 57 * SEC, "分區以外 1 塊"), ("Debian boot", "d", 5000 * SEC, "boot 1 塊"),
                                 ("rootfs 的檔", "d", FS0 * SEC + 650 * 4096, "/usr/lib/big.so")):
            with self.subTest(name):
                c = good_card(k)
                flip(c, o)
                self.bad(want, k, c)
        c = raw_card("a")
        flip(c, FS0 * SEC + 5000)
        self.bad("加了 --raw", "a", c, "--raw")
        c = good_card("a")
        self.bad("userdata", "a", c, "--no-format")              # 說沒格式化，裡面卻有東西

    def test_free_blocks_and_journal(self) -> None:
        c = good_card("d")
        c[FS0 * SEC + 100 * 4096:FS0 * SEC + 400 * 4096] = os.urandom(300 * 4096)
        self.bad("空的區塊", "d", c)
        (self.fk / "ext/map").write_text("0 9 0\n50 50 100\n51 450 8\n", newline="\n")
        self.bad("日誌", "d", c)

    def test_added_files(self) -> None:
        c = good_card("d")
        self.files({"/etc/fstab": FSTAB.replace(b"ext4", b"exx4")}, {"/etc/fstab": FSTAB})
        self.bad("/etc/fstab 和製卡時寫的不同", "d", c)
        self.files({"/etc/fstab": FSTAB}, {"/etc/fstab": FSTAB, "/usr/local/sbin/rk_emmc": b"x"})
        self.bad("rk_emmc 和製卡時寫的不同", "d", c)
        self.files({"/etc/fstab": FSTAB}, tail="sums=3\n")
        self.bad("", "d", c)
        p = self.fk / "ext/files/_etc_rk_bootcard_info"
        p.write_text("\n".join(x for x in p.read_text().split("\n") if not x.startswith("sum")), newline="\n")
        self.bad("太舊", "d", c, rc=2)

    def test_file_system(self) -> None:
        (self.fk / "ext/fsck_rc").write_text("4")
        self.bad("e2fsck", "d", good_card("d"))
        self.bad("f2fs 有錯", "a", good_card("a"))
        (self.fk / "ext/fsck_rc").write_text("0")
        (self.fk / "ext/f2fs").write_text("[FSCK] Unreachable nat entries                        [Fail] [0x3]\n", newline="\n")
        self.bad("f2fs 有錯", "a", good_card("a"))
        (self.fk / "ext/f2fs").write_text("")
        self.bad("沒有印出檢查結果", "a", good_card("a"), rc=2)
        c = good_card("a")
        c[FS0 * SEC + 1024:FS0 * SEC + 1028] = bytes(4)
        self.bad("不是格式化好的", "a", c)

    def test_write(self) -> None:
        for n in "012":                            # 第幾次寫入之後變唯讀；2 = 比對完才變
            (self.fk / "writes").unlink(missing_ok=True)
            self.bad("寫入被拒絕", "a", good_card("a"), REFUSE_AFTER=n)
        self.bad("寫入沒有生效", "a", good_card("a"), SILENT="1")
        self.slot("sda", b"")
        (self.fk / "sys/block/sda/ro").write_text("1\n", newline="\n")
        self.bad("卡是唯讀", "a", good_card("a"))

    def test_read_fails(self) -> None:
        for f in ("pre", "c7", "x7", "chead", "ei", "ec", "h1", "h2", "e2", "w0", "rb7"):
            with self.subTest(f):
                got, last = self.go("a", good_card("a"), FAIL_DD=f)
                self.assertNotIn(OK_WORD, last, self.text)
                self.assertNotEqual(got, 0)
        self.bad("快取", "a", good_card("a"), rc=2, FAKE_RD="9000")
        self.bad("沒有正常做完", "a", good_card("a"), rc=2, CMP_RC="137")

    def test_other_card(self) -> None:
        """插回來的是別張：同容量、內容完全正常的卡。不能放行，也不能寫它。"""
        other = good_card("a")
        self.bad("不是同一張", "a", good_card("a"), rc=2, back=lambda now: bytes(other))
        self.assertEqual((self.fk / "dev/sda").read_bytes(), bytes(other), "寫到別張卡了")

    def test_other_slot(self) -> None:
        """多插槽讀卡機：旁邊的槽有一張同容量的好卡，不能把它當成插回來的那張。"""
        bad = good_card("a")
        flip(bad, 5000 * SEC)
        self.bad("boot 1 塊", "a", bad, pull=True, sdb=good_card("a"))
        self.assertEqual((self.fk / "dev/sdb").read_bytes(), bytes(good_card("a")), "寫到旁邊的卡了")

    def test_write_lost_after_power_off(self) -> None:
        """拔卡前讀得到、斷電後就不見。"""
        c = good_card("a")
        self.bad("斷電後丟掉剛寫的資料", "a", c, rc=2, back=lambda now: bytes(c))

    def test_wrong_image(self) -> None:
        c = good_card("d")
        c[64 * SEC:(FS1 + 1) * SEC] = os.urandom((FS1 - 63) * SEC)
        self.bad("開機程式 248 塊", "a", c)
        self.assertFalse((self.fk / "writes").exists(), "不是這份映像的卡，不該寫它")

    def test_random_damage(self) -> None:
        """隨機壞 1 byte 或一片 0，位置在映像範圍內任何地方（空區塊、日誌、userdata 內容除外）。"""
        r = random.Random(7)
        for i in range(12):
            c = good_card("a")
            o = r.randrange(0, FS0 * SEC)
            n = r.choice((1, 4096, 100000))
            for x in range(o, min(o + n, FS0 * SEC)):
                c[x] = (c[x] ^ 0x5A) if n == 1 else 0
            if c == good_card("a"):
                continue
            with self.subTest(off=o, n=n):
                got, last = self.go("a", c)
                self.assertNotIn(OK_WORD, last, self.text)
                self.assertNotEqual(got, 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
