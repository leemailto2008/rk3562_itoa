#!/usr/bin/env python3
"""在 rkb1 的 Android 上，用真的 sgdisk、make_f2fs、fsck.f2fs、mksh 測 rk_mkandroidcard2.sh 和 rk_card_verify.sh。
卡是記憶體裡的檔案（/dev/rkcv_real，tmpfs）接成 loop 裝置。不裝工具，不碰 eMMC、卡槽裡的卡、USB 碟；跑完全部刪掉。

工具的測試版只改三個地方：目標可以是 loopN、分區節點叫 loopNpM、list 不去重新連線讀卡機。
用法：python board_card_tools_test.py [--keep]
"""
from __future__ import annotations

import gzip
import hashlib
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_rk_card_verify as tv  # noqa: E402

WK, R = HERE.parent, "/dev/rkcv_real"
ADB = WK / "tmp/adb_tools/adb/adb.exe"
MIB = 25
PARTS = [("uboot", 8192, 12287), ("boot", 12288, 20479), ("super", 20480, 40959), ("userdata", 40960, 51166)]
CARD_MIB = 300

SCRIPT = r'''
R=/dev/rkcv_real; cd $R || exit 1
P=0 F=0 L= D=
ok() { P=$((P + 1)); echo "PASS $1"; }
no() { F=$((F + 1)); echo "FAIL $1"; sed 's/^/     /' o.txt | tail -n 25; }
# 接上一張卡（檔案）
att() { L=$(losetup -f) && losetup $L $1 || { echo "losetup 失敗"; exit 1; }; D=${L##*/}; S=$(cat /sys/block/$D/size); blockdev --rereadpt $L 2>/dev/null; sleep 1; }
det() { [ -n "$L" ] && losetup -d $L; L=; sleep 1; }
new() { det; rm -f $1; truncate -s ${CARD}M $1; att $1; }
tok() { sh mk.sh list 2>/dev/null | sed -n "s/.*=> 確認碼：\($D-.*\)/\1/p"; }
t() {   # 名稱 期待碼 期待字 指令…
  n=$1 e=$2 w=$3; shift 3
  "$@" > o.txt 2>&1; rc=$?
  if [ $rc = $e ] && grep -q -- "$w" o.txt; then ok "$n | $(tail -n 1 o.txt | cut -c1-150)"; else echo "     rc=$rc，要 $e／$w"; no "$n"; fi
}
v() { n=$1 e=$2 w=$3; shift 3; t "$n" $e "結果：$w" env RK_VERIFY_TEST=1 sh verify.sh $D $D-$S a.img.gz "$@"; }
w8() { dd if=/dev/zero of=$L bs=512 seek=$1 count=$2 conv=notrunc,fsync 2>/dev/null; blockdev --flushbufs $L; }
flip() { printf '\132\245\021\042' | dd of=$L bs=1 seek=$1 conv=notrunc,fsync 2>/dev/null; blockdev --flushbufs $L; }
asked() { i=0; until grep -q 請把卡 o.txt 2>/dev/null; do i=$((i + 1)); [ $i -gt 120 ] && return 1; sleep 0.5; done; sleep 1; }
full() { new $1; sh mk.sh write $D $(tok) a.img.gz a.txt > o.txt 2>&1 && sh mk.sh format $D $(tok) >> o.txt 2>&1 || no "做一張好的卡"; }
trap 'det; dmesg | grep -c "I/O error, dev loop" > /dev/null' EXIT

echo "== 做卡"
new A.img; K=$(tok); [ -n "$K" ] && [ "$K" = "$(tok)" ] && ok "同一張卡看兩次，確認碼相同 $K" || no 確認碼
t 寫映像 0 WRITE_OK sh mk.sh write $D $K a.img.gz a.txt
t 重按上一行 1 確認碼不符 sh mk.sh write $D $K a.img.gz a.txt
v 還沒格式化 2 還不知道 --no-replug
v 留給開機格式化 0 可以用 --no-replug --no-format
t 格式化 0 FORMAT_OK sh mk.sh format $D $(tok)
sed -n '/f2fs/p' o.txt | tail -n 2
v 好的卡 0 可以用 --no-replug; grep -E "分區表|userdata" o.txt
rm -f o.txt; ( asked; losetup -d $L; sleep 3; losetup $L A.img; blockdev --rereadpt $L 2>/dev/null ) & v 拔插 0 "可以用。拔插過"; wait
KA=$(tok)
t 換boot 0 SETBOOT_OK sh mk.sh setboot $D $KA boot.bin $BOOTSHA
t 換一塊 0 SETBLK_OK sh mk.sh setblk $D $(tok) blk.bin $BLKSHA 3000 $OLD8
t 換過的不再寫 0 "沒有寫" sh mk.sh setblk $D $(tok) blk.bin $BLKSHA 3000 $OLD8
t 內容不是預期的 1 不在預期 sh mk.sh setblk $D $(tok) blk.bin $BLKSHA 3001 00000000
v 換過boot就查得出來 1 不要用 --no-replug

echo "== 換成同容量的另一張"
full A.img; KA=$(tok); full B.img; KB=$(tok); m=$(md5sum < B.img)
[ -n "$KB" ] && [ "$KA" != "$KB" ] && ok "兩張卡的確認碼不同 $KA $KB" || no 兩張卡確認碼相同
for c in "write $D $KA a.img.gz a.txt" "format $D $KA" "setboot $D $KA boot.bin $BOOTSHA" "setblk $D $KA blk.bin $BLKSHA 3000 $OLD8"; do t "拿 A 的確認碼：${c%% *}" 1 確認碼不符 sh mk.sh $c; done
sync; [ "$(md5sum < B.img)" = "$m" ] && ok "卡 B 一個 byte 都沒變" || no 卡B被寫了
rm -f o.txt; ( asked; losetup -d $L; sleep 3; losetup $L A.img; blockdev --rereadpt $L 2>/dev/null ) & v 檢查時換成別張好卡 2 還不知道; wait

echo "== 壞掉的卡"
full A.img; det; att A.img; w8 0 8192; v 開頭4MiB是0 1 不要用 --no-replug
full A.img; w8 1 1; v 主分區表頭是0 1 不要用 --no-replug; t 分區表壞了不格式化 1 分區表不對 sh mk.sh format $D $(tok); t 分區表壞了不換boot 1 分區表不對 sh mk.sh setboot $D $(tok) boot.bin $BOOTSHA
full A.img; w8 $((S - 1)) 1; v 卡尾最後一個磁區是0 1 不要用 --no-replug
full A.img; flip $((30000 * 512)); v super壞4byte 1 不要用 --no-replug
full A.img; flip $((40960 * 512 + 512 * 4096 + 100)); v userdata檢查點壞 1 不要用 --no-replug
full A.img; losetup -d $L; losetup -r $L A.img; v 唯讀 1 不要用 --no-replug; t 唯讀不能寫 1 ERR sh mk.sh format $D $(tok)
det; rm -f A.img B.img
echo "== PASS=$P FAIL=$F"
'''


def adb(*a: str, timeout: float = 120) -> str:
    return subprocess.run([str(ADB), *a], capture_output=True, timeout=timeout).stdout.decode("utf-8", "replace")


def patched_tool() -> str:
    t = (WK / "tools/rk_mkandroidcard2.sh").read_text(encoding="utf-8")
    for a, b, n in (('case "$dev" in sd[a-z]) ;;', 'case "$dev" in loop[0-9]) ;;', 1),
                    ('in */usb*) ;;', 'in */loop*) ;;', 1), ('in */usb*) usb=usb', 'in */loop*) usb=usb', 1),
                    ("/sys/block/sd*; do", "/sys/block/loop[0-9]; do", 2), ("    found=0\n    reset_reader\n", "    found=0\n", 1),
                    ("$dev$n_/", "${dev}p$n_/", 2), ('part="/dev/block/$dev$un"', 'part="/dev/block/${dev}p$un"', 1), ("$dev/$dev$un/", "$dev/${dev}p$un/", 1),
                    ('part="/dev/block/$dev$bn"', 'part="/dev/block/${dev}p$bn"', 1), ("$dev/$dev$bn/", "$dev/${dev}p$bn/", 1)):
        assert t.count(a) == n, (t.count(a), a)
        t = t.replace(a, b)
    return t


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    old = tv.ISEC
    tv.ISEC = MIB * 2048
    img = bytearray(tv.image(PARTS))
    tv.ISEC = old
    boot = random.Random(21).randbytes((20479 - 12288 + 1) * 512)
    blk = random.Random(22).randbytes(4096)
    s = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    o = 3000 * 4096
    with tempfile.TemporaryDirectory(prefix="rkreal_") as d:
        w = Path(d) / "rkcv_real"
        w.mkdir()
        (w / "a.img.gz").write_bytes(gzip.compress(bytes(img), 1))
        man = f"image_bytes={len(img)}\nimage_sha256={s(img)}\n"
        for n in ("a.txt", "a_manifest.txt"):
            (w / n).write_text(man, newline="\n")
        (w / "boot.bin").write_bytes(boot)
        (w / "blk.bin").write_bytes(blk)
        (w / "mk.sh").write_text(patched_tool(), encoding="utf-8", newline="\n")
        (w / "verify.sh").write_text((WK / "tools/rk_card_verify.sh").read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        olds = s(boot[o - 12288 * 512:o - 12288 * 512 + 4096])[:8] + "," + s(img[o:o + 4096])[:8]
        head = f"CARD={CARD_MIB} BOOTSHA={s(boot)} BLKSHA={s(blk)} OLD8={olds}\n"
        (w / "run.sh").write_text(head + SCRIPT, encoding="utf-8", newline="\n")
        adb("shell", f"rm -rf {R}")
        adb("push", str(w), R)
    try:
        t0 = time.time()
        p = subprocess.Popen([str(ADB), "shell", f"sh {R}/run.sh 2>&1"], stdout=subprocess.PIPE)
        last = ""
        for ln in p.stdout:
            last = ln.decode("utf-8", "replace").rstrip()
            print(last, flush=True)
        p.wait()
        print(f"{time.time() - t0:.0f} 秒")
        return 0 if last.endswith("FAIL=0") else 1
    finally:
        if "--keep" not in sys.argv:
            print(adb("shell", f"for l in /dev/block/loop[0-9]; do case \"$(losetup $l 2>/dev/null)\" in *rkcv_real*) losetup -d $l;; esac; done; rm -rf {R}; ls -d /dev/rk* 2>&1; losetup -a"))


if __name__ == "__main__":
    raise SystemExit(main())
