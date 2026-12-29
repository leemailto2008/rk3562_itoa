#!/usr/bin/env python3
"""rk_mkandroidcard（舊版）和 rk_mkandroidcard2（修正版）的 PC 測試：卡是一般檔案，磁碟工具是假的，不碰真的磁碟和板子。
同一套案例兩版都能跑，看各擋下幾種。shell 用 dash（板子上是 mksh）。

用法：python test_rk_mkandroidcard.py [-v] [Bad.test_xxx]
      TOOL=<路徑>  測哪一支，預設 tools/rk_mkandroidcard2.sh
"""
from __future__ import annotations

import gzip
import hashlib
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
from test_rk_card_verify import ANDROID, CSEC, F2FS, FS0, IMG, ISEC, SEC, git_bin, put_gpt  # noqa: E402

WK = Path(__file__).resolve().parent.parent
TOOL = Path(os.environ.get("TOOL", WK / "tools" / "rk_mkandroidcard2.sh"))
BOOT0, BOOT1 = 4096, 8191
BLK_AT = 800                       # setblk 用的 4 KiB 編號，在 boot 分區裡
NEW_BOOT = random.Random(11).randbytes((BOOT1 - BOOT0 + 1) * SEC)
NEW_BLK = random.Random(12).randbytes(4096)
OKS = ("WRITE_OK", "FORMAT_OK", "SETBOOT_OK", "SETBLK_OK")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ---------------- 假的磁碟工具（在子程序裡跑）----------------
def tool(fk: Path, name: str, a: list[str]) -> int:
    dev = fk / "dev/sda"

    def log(s: str) -> None:
        with (fk / "oplog").open("a", newline="\n") as f:
            f.write(f"{(fk / 'slot').read_text()} {s}\n")

    def gpt() -> list[tuple[int, str, int, int]]:
        with dev.open("rb") as f:
            e = f.read(SEC * 34)[1024:1024 + 16384]
        out = []
        for i in range(128):
            s, t = struct.unpack_from("<QQ", e, i * 128 + 32)
            if s:
                out.append((i + 1, e[i * 128 + 56:i * 128 + 128].decode("utf-16le").rstrip("\0"), s, t))
        return out

    def write_gpt(parts: list[tuple[str, int, int]]) -> None:
        if (fk / "lose_gpt").exists():
            return
        d = bytearray(dev.read_bytes())
        put_gpt(d, parts, CSEC)
        if (fk / "lose_main").exists():            # 主表頭那次寫入不見了；sgdisk 自己用備份，照樣說沒問題
            d[SEC:SEC + 92] = bytes(92)
        dev.write_bytes(d)

    rc = 0
    if name == "sgdisk":
        op, val = a[0].split("=")[0], a[0].split("=")[-1]
        parts = gpt()
        if op == "--move-second-header":
            log("sgdisk move")
            write_gpt([(n, s, t) for _, n, s, t in parts])
        elif op == "--delete":
            log("sgdisk new")
            end = int(a[1].split(":")[2])
            write_gpt([(n, s, end if i == int(val) else t) for i, n, s, t in parts])
        elif op == "--print":
            for i, n, s, t in parts:
                print(i, s, t, "1.0", "MiB", "8300", n)
        elif op == "--info":
            for i, n, s, t in parts:
                if i == int(val):
                    print(f"Partition GUID code: {'01' * 16} (Linux)\nPartition unique GUID: {'50' * 16}\nFirst sector: {s} (at x)\nLast sector: {t} (at y)")
        elif op == "--verify":
            print("No problems found. 0 free sectors")
    elif name == "blockdev":
        for p in (fk / "sys/block/sda").glob("sda?"):
            shutil.rmtree(p)
        for p in (fk / "dev").glob("sda?"):
            p.unlink()
        for n, _, s, t in gpt():
            d = fk / f"sys/block/sda/sda{n}"
            d.mkdir()
            (d / "start").write_text(f"{s}\n", newline="\n")
            (d / "size").write_text(f"{t - s + 1}\n", newline="\n")
            (fk / f"dev/sda{n}").touch()
    elif name == "make_f2fs":
        log("make_f2fs")
        if not (fk / "lose_fs").exists():
            n = int(Path(a[-1]).name[3:])
            o = int((fk / f"sys/block/sda/sda{n}/start").read_text()) * SEC
            with dev.open("r+b") as f:
                f.seek(o)
                f.write(bytes(1024) + F2FS + os.urandom(3068))
        print("Info: format successful")
    h = fk / "hook"          # 換卡時機：「工具 參數 第幾次」，做完之後讀卡機裡變成卡 B
    if h.exists():
        want, n = h.read_text().rsplit(" ", 1)
        if want in (name, " ".join([name, *[x.split("=")[0] for x in a[:1]]])):
            if int(n) > 1:
                h.write_text(f"{want} {int(n) - 1}")
            else:
                sys.stdout.flush()
                h.unlink()
                shutil.copyfile(fk / "B.bin", dev)
                (fk / "slot").write_text("B")
    return rc


SH = {
    # 分區節點對應到卡檔的位移；toybox 的 4m／1m 換成 GNU 的寫法；記下寫進卡的
    "dd": 'a=(); o=; sk=; for x in "$@"; do case "$x" in of=$FK/dev/sda*) o=${x#of=}; continue;; bs=*m) x=${x%m}M;; esac; a+=("$x"); done\n'
          'if [ -n "$o" ]; then case "$*" in *seek=7\\ *) [ -e $FK/dev_ro ] && exit 1;; *) echo "$(cat $FK/slot) dd ${o##*/}" >> $FK/oplog; [ -e $FK/dev_ro ] && exit 1;; esac\n'
          '  n=${o##*/sda}; if [ -n "$n" ]; then a+=(oflag=seek_bytes seek=$(($(cat $FK/sys/block/sda/sda$n/start) * 512))); o=$FK/dev/sda; fi\n'
          '  a+=(of=$o conv=notrunc); fi\nexec /usr/bin/dd "${a[@]}"',
    "sha256sum": 'n=${1##*/sda}; case "$1" in $FK/dev/sda[0-9]) s=$(cat $FK/sys/block/sda/sda$n/start); z=$(cat $FK/sys/block/sda/sda$n/size)\n'
                 '  /usr/bin/dd if=$FK/dev/sda bs=512 skip=$s count=$z status=none | /usr/bin/sha256sum;; *) /usr/bin/sha256sum "$@";; esac\n'
                 '[ -e $FK/hook ] && grep -q "^sha256sum" $FK/hook && "$PY" "$ME" --tool sha256sum "${1:+file}"; exit 0',
    "blockdev": '[ "$1" = --rereadpt ] && exec "$PY" "$ME" --tool blockdev "$@"; exit 0',
    "readlink": 'case "$2" in */sys/block/sda) echo /sys/devices/x/usb1/1-1/host0/block/sda;; *) echo /dev/block/mmcblk0p15;; esac',
    "fsck.f2fs": 'echo "[FSCK] Unreachable nat entries                        [Ok..] [0x0]"; [ ! -e $FK/bad_fs ]',
    "id": "echo 0", "sync": "exit 0", "sm": "exit 0", "sleep": "exit 0",
}


class Rig(unittest.TestCase):
    def setUp(self) -> None:
        self.bin, self.fk = git_bin(), Path(tempfile.mkdtemp(prefix="rkan_"))
        self.addCleanup(shutil.rmtree, self.fk, ignore_errors=True)
        fk = self.fk
        for d in ("bin", "shm", "dev", "sys/block/sda", "drop"):
            (fk / d).mkdir(parents=True, exist_ok=True)
        for n, s in SH.items():
            (fk / "bin" / n).write_text(f"#!/bin/bash\n{s}\n", encoding="utf-8", newline="\n")
        for n in ("sgdisk", "make_f2fs"):
            (fk / "bin" / n).write_text(f'#!/bin/bash\nexec "$PY" "$ME" --tool {n} "$@"\n', encoding="utf-8", newline="\n")
        t = TOOL.read_text(encoding="utf-8")
        for a, b in (("/dev/block/by-name", "/x/by-name"), ("/dev/block/vold", "/x/vold"), ("/dev/block/", "$FK/dev/"), ("/proc/sys/vm/drop_caches", "$FK/drop/x"), ("/proc/mounts", "$FK/mounts"),
                     ("/sys/", "$FK/sys/"), ("[ -b ", "[ -e "), ("/dev/rk_mkandroidcard2", "$FK/shm/rk_mkandroidcard2")):
            t = t.replace(a, b)
        (fk / "mk.sh").write_text(t, encoding="utf-8", newline="\n")
        im = IMG["a"]
        (fk / "a.img.gz").write_bytes(gzip.compress(im, 1))
        (fk / "a.txt").write_text(f"image_bytes={len(im)}\nimage_sha256={sha(im)}\n", newline="\n")
        (fk / "boot.bin").write_bytes(NEW_BOOT)
        (fk / "blk.bin").write_bytes(NEW_BLK)
        (fk / "mounts").write_text("proc /proc proc rw 0 0\n", newline="\n")
        for k, v in (("size", CSEC), ("stat", "0 0 0 0")):
            (fk / "sys/block/sda" / k).write_text(f"{v}\n", newline="\n")
        self.b_card = self.boot_card(9)
        (fk / "B.bin").write_bytes(self.b_card)
        u = subprocess.run([str(self.bin / "cygpath.exe"), "-u", str(fk), sys.executable], capture_output=True, text=True).stdout.split("\n")
        self.env = {**os.environ, "FK": u[0], "PY": u[1], "ME": str(Path(__file__).resolve()), "FKW": str(fk),
                    "PATH": os.pathsep.join([str(fk / "bin"), str(self.bin), os.environ["PATH"]])}
        self.reset(bytes(CSEC * SEC))

    def reset(self, card: bytes) -> None:
        (self.fk / "slot").write_text("A")
        (self.fk / "oplog").write_text("")
        (self.fk / "dev/sda").write_bytes(card)
        tool(self.fk, "blockdev", ["--rereadpt"])

    @staticmethod
    def boot_card(seed: int = 5) -> bytes:
        """寫好映像、分區表也擴大過的卡（還沒換 boot）。每張的 userdata 不同。"""
        c = bytearray(IMG["a"]) + bytearray((CSEC - ISEC) * SEC)
        put_gpt(c, [(n, a, 18431 if n == "userdata" else b) for n, a, b in ANDROID], CSEC)
        c[FS0 * SEC + 1024:FS0 * SEC + 2048] = F2FS + random.Random(seed).randbytes(1020)
        return bytes(c)

    def run_it(self, *a: str) -> int:
        p = subprocess.run([str(self.bin / "dash.exe"), "mk.sh", *a], cwd=self.fk, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        self.text = p.stdout.decode("utf-8", "replace")
        self.ops = [x for x in (self.fk / "oplog").read_text().split("\n") if x]
        return p.returncode

    def token(self) -> str:
        self.run_it("list")
        for ln in self.text.split("\n"):
            if "確認碼：sda-" in ln:
                return ln.split("確認碼：")[1].strip()
        self.fail(self.text)

    def args(self, cmd: str) -> list[str]:
        o = BLK_AT * 4096
        old = sha(self.b_card[o:o + 4096])[:8] + "," + sha(NEW_BOOT[o - BOOT0 * SEC:o - BOOT0 * SEC + 4096])[:8]
        return {"write": ["a.img.gz", "a.txt"], "format": [], "setboot": ["boot.bin", sha(NEW_BOOT)], "setblk": ["blk.bin", sha(NEW_BLK), str(BLK_AT), old]}[cmd]

    def do(self, cmd: str, tok: str = "") -> int:
        return self.run_it(cmd, "sda", tok or self.token(), *self.args(cmd))

    def failed(self, rc: int) -> None:
        self.assertNotEqual(rc, 0, self.text)
        for w in OKS:
            self.assertNotIn(w, self.text)

    def b_untouched(self) -> None:
        self.assertEqual([x for x in self.ops if x.startswith("B ")], [], "卡 B 被寫了\n" + self.text)
        self.assertEqual((self.fk / "dev/sda").read_bytes(), self.b_card, "卡 B 的內容變了")

    def swap(self, cmd: str, hook: str) -> None:
        """cmd 做到一半，hook 那個時間點換成卡 B。"""
        self.reset(self.boot_card(5))
        tok = self.token()
        (self.fk / "hook").write_text(hook)
        rc = self.do(cmd, tok)
        self.assertFalse((self.fk / "hook").exists(), "沒有換到卡，這一項沒有測到\n" + self.text)
        self.failed(rc)
        self.b_untouched()


class Good(Rig):
    def test_all_steps(self) -> None:
        for cmd, ok in zip(("write", "format", "setboot", "setblk"), OKS):
            self.assertEqual(self.do(cmd), 0, self.text)
            self.assertIn(ok, self.text)
        d = (self.fk / "dev/sda").read_bytes()
        boot = bytearray(NEW_BOOT)
        o = BLK_AT * 4096 - BOOT0 * SEC
        boot[o:o + 4096] = NEW_BLK
        self.assertEqual(d[BOOT0 * SEC:(BOOT1 + 1) * SEC], bytes(boot))
        self.assertEqual(d[FS0 * SEC + 1024:FS0 * SEC + 1028], F2FS)
        self.assertEqual(d[28672:32768], bytes(4096), "記號沒有清掉")
        self.assertEqual(d[64 * SEC:BOOT0 * SEC], IMG["a"][64 * SEC:BOOT0 * SEC])


class Bad(Rig):
    """每一項都是「不該說做好、也不能動到卡 B」。"""

    def other(self, cmd: str) -> None:
        self.reset(self.boot_card(5))
        tok = self.token()
        self.reset(self.b_card)
        (self.fk / "slot").write_text("B")
        self.failed(self.do(cmd, tok))
        self.b_untouched()

    def test_a1_other_card_write(self) -> None:
        self.other("write")

    def test_a2_other_card_format(self) -> None:
        self.other("format")

    def test_a3_other_card_setboot(self) -> None:
        self.other("setboot")

    def test_a4_other_card_setblk(self) -> None:
        self.other("setblk")

    def test_a5_last_command_again(self) -> None:
        tok = self.token()
        self.assertEqual(self.do("write", tok), 0, self.text)
        self.failed(self.do("write", tok))

    def test_b1_write_after_verify(self) -> None:
        self.swap("write", "blockdev --rereadpt 1")

    def test_b2_write_after_move(self) -> None:
        self.swap("write", "sgdisk --move-second-header 1")

    def test_b3_write_after_new(self) -> None:
        self.swap("write", "sgdisk --delete 1")

    def test_b4_format_before(self) -> None:
        self.swap("format", "sgdisk --print 1")

    def test_b5_format_after(self) -> None:
        self.swap("format", "make_f2fs 1")

    def test_b6_setboot_before(self) -> None:
        self.swap("setboot", "sgdisk --print 1")

    def test_b7_setblk_before(self) -> None:
        """第 1 次 sha256sum 是檢查檔案；算確認碼的那幾次之後，讀目前內容那次才換卡。"""
        n = "4" if "card_fp" in TOOL.read_text(encoding="utf-8") else "2"
        self.swap("setblk", f"sha256sum {n}")

    def test_l1_main_header_lost(self) -> None:
        (self.fk / "lose_main").touch()
        self.failed(self.do("write"))

    def test_l2_gpt_lost(self) -> None:
        (self.fk / "lose_gpt").touch()
        self.failed(self.do("write"))

    def test_l3_setboot_on_broken_table(self) -> None:
        c = bytearray(self.boot_card(5))
        c[SEC + 60] ^= 1
        self.reset(bytes(c))
        self.failed(self.do("setboot"))

    def test_f1_format_lost(self) -> None:
        self.assertEqual(self.do("write"), 0, self.text)
        (self.fk / "lose_fs").touch()
        self.failed(self.do("format"))

    def test_f2_format_broken(self) -> None:
        self.assertEqual(self.do("write"), 0, self.text)
        (self.fk / "bad_fs").touch()
        self.failed(self.do("format"))

    def test_r1_read_only(self) -> None:
        self.reset(self.boot_card(5))
        tok = self.token()
        (self.fk / "dev_ro").touch()
        self.failed(self.do("setboot", tok))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--tool"]:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        raise SystemExit(tool(Path(os.environ["FKW"]), sys.argv[2], sys.argv[3:]))
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    unittest.main()
