#!/bin/sh
# rk_card_verify.sh - RK3562 開機卡寫完之後、第一次開機之前的檢查。在製卡機（rkb1）上跑，卡放在 USB 讀卡機裡。
#
#   sh rk_card_verify.sh <sdX> <確認碼> <映像 .img/.img.gz/.img.xz> [清單 manifest.txt] [--raw|--no-format] [--no-replug]
#
#   --raw        只寫了映像、沒有後處理的卡（Etcher、rk_mkbootcard write --no-post）：卡要和映像完全相同
#   --no-format  Android 卡，userdata 留給第一次開機自己格式化（rk_mkbootcard write --android）
#   --no-replug  不拔插，只丟掉系統快取。查不到「斷電後資料不見」，只給測試用
#   都沒加 = 後處理要完整：Debian 的 rootfs 改過，或 Android 的 userdata 已經 format
#
# 做五件事，最後一行印「結果：可以用／不要用／還不知道，原因是…」（結束碼 0／1／2）：
#   1. 在空白區寫一個暫時的記號，請你把卡拔出再插回，確認記號還在（同一張卡、寫得進去、斷電後不會不見），再清掉。
#   2. 整份映像從卡上讀回，和映像檔逐位元組比對，並列出不同的 4 KiB 區塊在哪個分區。
#   3. 製卡工具寫完映像後又改過的地方（分區表、rootfs、userdata），確認該改的都改了、而且是完整的，其他都沒變。
#   4. 看卡是不是變成唯讀：讀卡機回報的唯讀旗標，再加一次實際寫入。
#   5. 印結果。
# 原則：每一步都要有查到「對」的證據才算過。查不到、讀不到、略過，都不能印「可以用」。
#
# 只寫一個地方：第 7 個 4 KiB 區塊（LBA 56-63，分區表和開機程式之間的空白）。寫之前先確認卡的前 1 MiB 是這份映像。
# 中途中斷可能留下記號，不影響開機，下次檢查會認得並清掉。
# 其他地方都不寫。只收 USB 讀卡機裡的 sdX，eMMC、板上卡槽（mmcblk）一律拒絕。
# 開過機的卡不能用這支（內容本來就會變），要用 rk_mkbootcard check。
#
# Debian（bash／dash）和 Android（mksh＋toybox）都能跑。mksh 的算術只有 32 位元，超過的數字一律用 awk 算。
# 測試用：RK_VERIFY_TEST=1 時才接受 loopN／dm-N（檔案做的假卡）。

unset IFS
VERSION="1.2 (2026-12-27)"
MAXDIFF=50000
MAXFREE=256     # rootfs 空的區塊、日誌：製卡工具只會動到少數幾塊，超過這個數就不是它改的。暫定，完整映像量過再改
MARK="RK_CARD_VERIFY temporary mark"
T='' PROG='' MASKED=0 MARKED=0 NG='' UNSURE='' NOTE=''

say() { echo "[$(date +%H:%M:%S)] $*"; }
ng() { [ -z "$NG" ] || NG="$NG；"; NG="$NG$1"; say "      不對：$1"; }
unsure() { [ -z "$UNSURE" ] || UNSURE="$UNSURE；"; UNSURE="$UNSURE$1"; say "      沒查完：$1"; }

cleanup() {
    [ -n "$PROG" ] && kill "$PROG" 2>/dev/null
    PROG=
    if [ "$MARKED" = 1 ] && blk7 "$T/x7" && cmp -s "$T/x7" "$T/w1"; then wr "$T/w0"; fi    # 中斷時，卡還在就把記號清掉
    MARKED=0
    if [ $MASKED = 1 ]; then
        systemctl unmask --runtime usbmount@.service >/dev/null 2>&1
        systemctl reset-failed "usbmount@*" >/dev/null 2>&1
        MASKED=0
    fi
    [ -n "$T" ] && rm -rf "$T"
    T=
}
finish() {
    trap '' INT TERM HUP
    trap - EXIT
    cleanup
    if [ -n "$NG" ]; then echo "結果：不要用，原因是$NG。"; exit 1; fi
    if [ -n "$UNSURE" ]; then echo "結果：還不知道，原因是$UNSURE。查清楚之前先不要用。"; exit 2; fi
    echo "結果：可以用。$NOTE"; exit 0
}
stop() { UNSURE=$1; NG=; finish; }

usage() { echo "用法：sh rk_card_verify.sh <sdX> <確認碼> <映像 .img/.img.gz/.img.xz> [清單] [--raw|--no-format] [--no-replug]"; exit 2; }

# ---- 參數和目標 ----
REPLUG=1 RAW=0 FMT=1 D='' TOK='' IMG='' MAN=''
for a in "$@"; do
    case "$a" in
        --no-replug) REPLUG=0 ;;
        --raw) RAW=1 ;;
        --no-format) FMT=0 ;;
        -*) usage ;;
        *) if [ -z "$D" ]; then D=${a##*/}; elif [ -z "$TOK" ]; then TOK=$a
           elif [ -z "$IMG" ]; then IMG=$a; elif [ -z "$MAN" ]; then MAN=$a; else usage; fi ;;
    esac
done
[ -n "$IMG" ] || usage
echo "rk_card_verify $VERSION"
trap 'stop "檢查中斷了，沒有做完"' INT TERM HUP
trap 'stop "腳本提早結束，沒有做完"' EXIT

[ "$(id -u)" = 0 ] || stop "要用 root 跑"
# 少一個指令，後面就會讀到空的內容、說錯原因（12-26 測試環境的 toybox 沒有 dd，結果說成「映像裡沒有分區表」）
for c_ in awk blockdev cat cmp cut date dd dmesg grep gzip head id mkdir mkfifo od readlink rm sed sha256sum sleep sort sync tail tee tr wc; do
    command -v "$c_" >/dev/null 2>&1 || stop "這台沒有 $c_ 指令，不能檢查"
done
case "$D" in
    sd[a-z]) ;;
    loop[0-9]*|dm-[0-9]*) [ "${RK_VERIFY_TEST:-}" = 1 ] || stop "目標只能是讀卡機的 sdX，收到 $D" ;;
    *) stop "目標只能是讀卡機的 sdX，收到 $D" ;;
esac
DEVDIR=/dev; [ -d /dev/block ] && [ -b "/dev/block/$D" ] && DEVDIR=/dev/block
N=$DEVDIR/$D
[ -b "$N" ] || stop "沒有 $N（讀卡機沒接好？）"
size_of() { cat "/sys/block/$1/size" 2>/dev/null || echo 0; }
# 讀卡機在哪個 USB 孔、第幾個插槽（LUN）：同一個孔、同一個插槽回來的才算
port_of() { p_=$(readlink -f "/sys/block/$1"); l_=${p_%/block/*}; echo "${p_%%/host[0-9]*} ${l_##*:}"; }
PORT=$(port_of "$D")
case "$D" in sd*) case "$PORT" in */usb*) ;; *) stop "$D 不是 USB 讀卡機" ;; esac ;; esac
SIZE=$(size_of "$D")
[ "$SIZE" -gt 0 ] || stop "讀卡機裡沒有卡（讀不到容量）"
[ "$D-$SIZE" = "$TOK" ] || stop "確認碼不符，目前這張是 $D-$SIZE"
check_mounts() {
    for m_ in $(cut -d' ' -f1 /proc/mounts); do
        case "$m_" in
            "$N"|"$N"[0-9]*|"$N"p[0-9]*) stop "卡上的 ${m_##*/} 被系統掛載了，內容可能已經變了" ;;
            /dev/block/vold/public:*)
                x_=${m_#*public:}; b_=$(readlink -f "/sys/dev/block/${x_%,*}:${x_#*,}")
                case "${b_##*/}" in "$D"|"$D"[0-9]*) stop "Android 把這張卡掛成外部儲存了，內容可能已經變了" ;; esac ;;
        esac
    done
}
check_mounts

# ---- 映像 ----
[ -r "$IMG" ] || stop "找不到映像 $IMG"
case "$IMG" in
    *.gz) DEC="gzip -dc"; B=${IMG%.img.gz} ;;
    *.xz) DEC="xz -dc"; B=${IMG%.img.xz}; command -v xz >/dev/null 2>&1 || stop "這台沒有 xz，請用 .img.gz 或 .img" ;;
    *) DEC=cat; B=${IMG%.img} ;;
esac
[ -n "$MAN" ] || MAN=${B}_manifest.txt
[ -r "$MAN" ] || stop "找不到清單 $MAN"
BYTES=$(sed -n 's/^image_bytes=\([0-9]*\).*/\1/p' "$MAN" | head -n 1)
SHA=$(sed -n 's/^image_sha256=\([0-9a-f]*\).*/\1/p' "$MAN" | head -n 1)
[ -n "$BYTES" ] && [ ${#SHA} = 64 ] || stop "清單裡沒有 image_bytes 或 image_sha256：$MAN"
ISEC=$(awk -v b="$BYTES" 'BEGIN { printf "%d", b / 512 }')
MIB=$((ISEC / 2048))
[ "$SIZE" -ge "$ISEC" ] || stop "卡比映像小"

for t_ in /dev/shm /run /dev; do [ -d $t_ ] && [ -w $t_ ] && break; done
T=$t_/rk_card_verify.$$
mkdir "$T" || { T=; stop "建不了暫存目錄 $t_/rk_card_verify.$$"; }
say "目標 $N（$TOK，$((SIZE / 2048)) MiB），映像 ${IMG##*/}（$MIB MiB）"

# Debian 映像帶的 usbmount 會自動掛載插回來的卡（可寫），會改到卡上的內容，檢查期間先擋掉
if command -v systemctl >/dev/null 2>&1 && [ ! -e /run/systemd/system/usbmount@.service ] \
    && [ "$(readlink /etc/systemd/system/usbmount@.service 2>/dev/null)" != /dev/null ]; then
    systemctl mask --runtime usbmount@.service >/dev/null 2>&1 && MASKED=1
fi

drop() { sync; blockdev --flushbufs "$N" 2>/dev/null; echo 3 > /proc/sys/vm/drop_caches; }
rd_sec() { awk '{ print $3 }' "/sys/block/$D/stat"; }
io_err() { dmesg 2>/dev/null | grep -c "I/O error, dev $D[, ]"; }
is_ro() { [ "$(cat "/sys/block/$D/ro" 2>/dev/null)" != 0 ]; }
full_size() { [ "$(wc -c < "$1" 2>/dev/null || echo 0)" -eq "$2" ]; }
blk7() { dd if="$N" bs=4096 skip=7 count=1 of="$1" 2>/dev/null; full_size "$1" 4096; }
wr() {   # 把 $1 寫到第 7 個 4 KiB 區塊，丟快取，讀回比對。0 = 相符，1 = 寫入被拒絕，2 = 讀回不同
    dd if="$1" of="$N" bs=4096 seek=7 count=1 conv=notrunc,fsync >/dev/null 2>&1 || return 1
    drop
    blk7 "$T/rb7" && cmp -s "$1" "$T/rb7" || return 2
}
wr_ng() {   # $1 = wr 的結束碼
    case "$1" in
        1) ng "卡變成唯讀，寫入被拒絕"; dmesg 2>/dev/null | grep -E "\[$D\].*(Sense|Write Protect)|error, dev $D[, ]" | tail -n 3 | sed 's/^/      /' ;;
        *) ng "寫入沒有生效（系統說寫好了，讀回還是舊的或不一樣）" ;;
    esac
}
hold() { trap '' INT TERM HUP; }
unhold() { trap 'stop "檢查中斷了，沒有做完"' INT TERM HUP; }

# ---- 1. 記號、拔插 ----
$DEC "$IMG" 2>/dev/null | head -c 1048576 > "$T/head"
full_size "$T/head" 1048576 || stop "映像檔解不開，映像壞了：$IMG"
if is_ro; then
    ng "卡是唯讀（讀卡機回報寫保護；先看轉接卡的鎖定開關，沒鎖就是卡自己變唯讀）"
    finish
fi
drop
NOWR=
dd if="$T/head" bs=4096 skip=7 count=1 of="$T/w0" 2>/dev/null
dd if="$N" bs=1024 count=1024 of="$T/pre" 2>/dev/null
if ! full_size "$T/w0" 4096 || ! full_size "$T/pre" 1048576; then
    NOWR="卡的開頭讀不到"
elif [ "$(LC_ALL=C cmp -l "$T/head" "$T/pre" 2>/dev/null | awk '$1 > 32768 { n++ } END { print n + 0 }')" != 0 ]; then
    NOWR="卡的開頭和映像不同"
elif ! { blk7 "$T/c7" && cmp -s "$T/c7" "$T/w0"; }; then
    if [ "$(head -c ${#MARK} "$T/c7")" = "$MARK" ]; then say "      上次檢查中斷留下的記號，這次會清掉"; else NOWR="測試用的空白區塊和映像不同"; fi
fi
if [ -z "$NOWR" ]; then
    { echo "$MARK"; dd if=/dev/urandom bs=4096 count=1 2>/dev/null; } | head -c 4096 > "$T/w1"
    full_size "$T/w1" 4096 || stop "做不出測試用的亂數"
    hold; wr "$T/w1"; r_=$?; unhold
    if [ $r_ != 0 ]; then wr_ng $r_; finish; fi
    MARKED=1
else
    say "      不寫記號（$NOWR），先比對"
fi
sync
poke() { dd if="$1" of=/dev/null bs=512 count=1 >/dev/null 2>&1; }   # 開一次裝置，核心才會去看卡還在不在
if [ $REPLUG = 1 ]; then
    say "[1/5] 請把卡從讀卡機拔出來（讀卡機不用拔）…"
    i=0
    while [ -e "/sys/block/$D" ] && [ "$(size_of "$D")" -gt 0 ]; do
        i=$((i + 1)); [ $i -le 600 ] || stop "等了 10 分鐘，卡沒有拔出來"
        sleep 1; poke "$N"
    done
    say "      拔掉了。等 3 秒，再插回同一張卡…"
    i=0 FOUND=
    while [ -z "$FOUND" ]; do
        i=$((i + 1)); [ $i -le 600 ] || stop "等了 10 分鐘，讀不到插回來的卡（讀卡機拔掉重接一次，再重跑）"
        sleep 1
        for s_ in /sys/block/*; do
            n_=${s_##*/}
            case "$n_" in sd[a-z]) ;; "$D") ;; *) continue ;; esac
            [ "$(port_of "$n_")" = "$PORT" ] || continue
            poke "$DEVDIR/$n_"
            z_=$(size_of "$n_"); [ "$z_" -gt 0 ] || continue
            [ "$z_" = "$SIZE" ] || stop "插回來的卡容量不同，不是同一張"
            FOUND=$n_
        done
    done
    D=$FOUND N=$DEVDIR/$FOUND
    sleep 3
    say "      卡回來了（$D）"
    NOTE="拔插過，"
else
    say "[1/5] 不拔插（--no-replug），只丟掉系統快取"
    NOTE="沒有拔插，"
fi
check_mounts
drop
E0=$(io_err)
if [ $MARKED = 1 ]; then
    if blk7 "$T/x7" && cmp -s "$T/x7" "$T/w1"; then
        hold; wr "$T/w0"; r_=$?; MARKED=0; unhold
        if [ $r_ != 0 ]; then wr_ng $r_; finish; fi
        if [ $REPLUG = 1 ]; then say "      記號還在：同一張卡，斷電後資料沒有不見。已清掉"; else say "      記號寫得進去、讀回相符，已清掉（沒有斷電試過）"; fi
    else
        MARKED=0      # 可能是別張卡，不能寫
        stop "卡上沒有剛才寫的記號：插回來的不是同一張，或這張卡斷電後丟掉剛寫的資料。確定是同一張再跑一次，還是這樣就不要用，交給 co-sim"
    fi
fi

# ---- 2. 整份比對 ----
say "[2/5] 從卡讀回 $MIB MiB，和映像逐位元組比對…"
R0=$(rd_sec)
t0=$(date +%s)
( while sleep 15 >/dev/null 2>&1; do say "      已讀 $((($(rd_sec) - R0) / 2048)) / $MIB MiB"; done ) &
PROG=$!
mkfifo "$T/f" || stop "建不了 fifo"
sha256sum < "$T/f" > "$T/sha" &
SP=$!
{ $DEC "$IMG" 2>/dev/null; echo $? > "$T/dec"; } | tee "$T/f" 2>/dev/null \
    | { LC_ALL=C cmp -l - "$N" 2>"$T/err"; echo "rc $?"; } \
    | awk -v m=$MAXDIFF 'BEGIN { l = -1; r = "cut" } $1 == "rc" { r = $2; next }
        { b = int(($1 - 1) / 4096); if (b != l) { l = b; print b; if (++n >= m) exit } } END { print "end", n + 0, r }' > "$T/out"
wait $SP
kill "$PROG" 2>/dev/null; wait "$PROG" 2>/dev/null; PROG=
R1=$(rd_sec)
E1=$(io_err)
grep -v '^end' "$T/out" > "$T/diff"
ND=$(wc -l < "$T/diff"); ND=$((ND + 0))
END=$(tail -n 1 "$T/out")
READ_BAD=0
if [ "$E1" -gt "$E0" ] || grep -vE "EOF on ['\"]?-['\"]?( |\$)" "$T/err" | grep -q . ; then READ_BAD=1; fi
if [ $READ_BAD = 1 ]; then
    grep -vE "EOF on ['\"]?-" "$T/err" | head -n 3 | sed 's/^/      /'
    ng "讀到一半失敗（讀了約 $(((R1 - R0) / 2048)) MiB，核心 I/O 錯誤 $((E1 - E0)) 筆）"
elif [ "$ND" -ge $MAXDIFF ]; then
    ng "差太多（超過 $((MAXDIFF / 256)) MiB 不同），不是用這份映像做的，或沒寫完"
else
    [ "$(cat "$T/dec")" = 0 ] || stop "映像檔解不開，映像壞了：$IMG"
    G=$(cut -c1-64 < "$T/sha")
    [ "$G" = "$SHA" ] || stop "映像檔和清單的 sha256 不同，先換一份好的映像"
    # 映像比卡短，cmp 讀完映像就停：相同也可能是 1（EOF on -），所以只收 0 和 1
    case "$END" in "end $ND 0"|"end $ND 1") ;; *) stop "比對的指令沒有正常做完（$END，記到 $ND 塊）" ;; esac
    awk -v a=$((R1 - R0)) -v b="$ISEC" 'BEGIN { exit !(a < b * 0.99) }' \
        && unsure "有一部分是從系統快取讀的，不是從卡（只讀了 $((R1 - R0)) / $ISEC 磁區）"
    say "      讀完，$(($(date +%s) - t0)) 秒，不同的 4 KiB 區塊 $ND 個"
fi
[ "$READ_BAD" = 0 ] && [ "$ND" -lt $MAXDIFF ] && FULL=1 || FULL=0

# ---- 3. 後來改過的地方 ----
# GPT 的分區：「編號 名稱 起點 終點」
parts() {
    dd if="$1" bs=1024 skip=1 count=16 2>/dev/null | od -An -v -tu1 | awk '
        { for (i = 1; i <= NF; i++) b[n++] = $i }
        function v(o,  k, r) { r = 0; for (k = 5; k >= 0; k--) r = r * 256 + b[o + k]; return r }
        END { for (e = 0; e < 128; e++) { o = e * 128; f = v(o + 32); if (f == 0) continue
              s = ""; for (k = 0; k < 36; k++) { c = b[o + 56 + 2 * k]; if (c == 0) break; s = s sprintf("%c", c) }
              printf "%d %s %.0f %.0f\n", e + 1, s, f, v(o + 40) } }'
}
node_of() { case "$D" in *[0-9]) echo "${N}p$1" ;; *) echo "$N$1" ;; esac; }
hx() { od -An -v -tx1 -j "$2" -N "$3" "$1" | tr -d ' \n'; }                      # 檔 位移 長度 → 十六進位
# GPT 表頭的欄位：簽章 長度 項目數 項目大小 自己的位置 另一份的位置 可用的最後磁區 項目在哪 表頭檢查碼 項目檢查碼
hdr() { od -An -v -tu1 -N 92 "$1" | awk '{ for (i = 1; i <= NF; i++) b[n++] = $i }
        function v(o, l,  r) { r = 0; while (--l >= 0) r = r * 256 + b[o + l]; return r }
        function x(o, l,  s, i) { s = ""; for (i = 0; i < l; i++) s = s sprintf("%02x", b[o + i]); return s }
        END { printf "%s %.0f %.0f %.0f %.0f %.0f %.0f %.0f %s %s", x(0, 8), v(12, 4), v(80, 4), v(84, 4), v(24, 8), v(32, 8), v(48, 8), v(72, 8), x(16, 4), x(88, 4) }'; }
crc_of() { gzip -c < "$1" | tail -c 8 | head -c 4 | od -An -v -tx1 | tr -d ' \n'; }   # GPT 用的 CRC32 和 gzip 檔尾的一樣，順序也一樣

# GPT 表頭完不完整。$1 磁區內容（512 byte 的檔） $2 分區項目（16 KiB 的檔） $3 應該在第幾磁區。有問題才印
hdr_bad() {
    full_size "$1" 512 && full_size "$2" 16384 || { echo "讀不到"; return; }
    f1_=$1 f2_=$2 at_=$3
    set -- $(hdr "$1")
    [ "${1:-}" = 4546492050415254 ] || { echo "沒有簽章"; return; }
    [ "$2 $3 $4" = "92 128 128" ] || { echo "格式不對"; return; }
    set -- "$f1_" "$f2_" "$at_" "$5" "$9" "${10}"
    { head -c 16 "$1"; dd if=/dev/zero bs=4 count=1 2>/dev/null; head -c 92 "$1" | tail -c 72; } > "$T/h0"
    [ "$(crc_of "$T/h0")" = "$5" ] || { echo "表頭的檢查碼不對"; return; }
    [ "$(crc_of "$2")" = "$6" ] || { echo "分區項目的檢查碼不對"; return; }
    [ "$4" = "$3" ] || echo "表頭記的位置不對"
}

# 分區表：製卡工具只會改保護性 MBR 的大小、GPT 表頭、最後一個分區的終點。自己驗檢查碼，不靠 sgdisk
# （sgdisk --verify 會先用好的那一份在記憶體裡修好，再說 No problems found）
check_gpt() {
    dd if="$T/head" bs=1024 skip=1 count=16 of="$T/ei" 2>/dev/null
    dd if="$T/chead" bs=1024 skip=1 count=16 of="$T/ec" 2>/dev/null
    dd if="$T/chead" bs=512 skip=1 count=1 of="$T/h1" 2>/dev/null
    full_size "$T/ei" 16384 && full_size "$T/ec" 16384 && full_size "$T/h1" 512 || { unsure "分區表沒有查到（暫存檔寫不出來）"; return; }
    k_=$(awk '$3 > m { m = $3; n = $1 } END { print n }' "$T/pi")
    x_=$(LC_ALL=C cmp -l "$T/ei" "$T/ec" 2>/dev/null | awk -v e="$k_" \
        '{ o = $1 - 1; i = int(o / 128) + 1; r = o % 128; if (!(i == e && r >= 40 && r < 56)) n++ } END { print n + 0 }')
    y_=$(LC_ALL=C cmp -l "$T/head" "$T/chead" 2>/dev/null | awk '{ o = $1 - 1
        if (o < 446 || (o >= 462 && o < 512) || (o >= 604 && o < 1024) || (o >= 17408 && o < 20480)) n++ } END { print n + 0 }')
    if [ "$x_" != 0 ] || [ "$y_" != 0 ]; then ng "分區表和映像不同（不該改的地方有 $((x_ + y_)) byte 不同）"; return; fi
    case "$(hx "$T/chead" 446 66)" in ????????ee??????01000000*55aa) ;; *) ! : ;; esac \
        || { ng "分區表壞了（第一個磁區的保護性 MBR 不對）"; return; }
    b_=$(hdr_bad "$T/h1" "$T/ec" 1)
    [ -z "$b_" ] || { ng "分區表壞了（主表：$b_）"; return; }
    set -- $(hdr "$T/h1"); alt_=$6 last_=$7
    awk -v a="$alt_" -v l="$last_" -v s="$SIZE" 'BEGIN { exit !(a < s && l < a) }' || { ng "分區表壞了（記的大小超過這張卡）"; return; }
    # 最後一個分區的終點：不能比映像的小，也不能超過可用範圍
    awk -v l="$last_" -v k="$k_" 'NR == FNR { if ($1 == k) o = $4; next } $1 == k { ok = ($4 >= o && $4 <= l) } END { exit !ok }' "$T/pi" "$T/pc" \
        || { ng "分區表壞了（最後一個分區的終點不對）"; return; }
    dd if="$N" bs=512 skip="$alt_" count=1 of="$T/h2" 2>/dev/null
    full_size "$T/h2" 512 || { ng "分區表不完整：卡尾的備份對不上（讀不到）"; return; }
    set -- $(hdr "$T/h2"); el_=$8
    awk -v e="$el_" -v s="$SIZE" 'BEGIN { exit !(e >= 34 && e < s) }' || el_=0
    dd if="$N" bs=512 skip="$el_" count=32 of="$T/e2" 2>/dev/null
    b_=$(hdr_bad "$T/h2" "$T/e2" "$alt_")
    [ -z "$b_" ] && ! cmp -s "$T/ec" "$T/e2" && b_="和主表不同"
    [ -z "$b_" ] || { ng "分區表不完整：卡尾的備份對不上（$b_）"; return; }
    if [ $RAW = 0 ] && [ "$alt_" != $((SIZE - 1)) ]; then
        RAWLIKE=1
        unsure "分區表還是映像原本的樣子，製卡工具後來改的都不在卡上。做卡時有做後處理的話，就是卡把它丟掉了，不要用；本來就只寫映像（Etcher、--no-post），加 --raw 再跑一次"
        return
    fi
    GPT_OK=1
    say "      分區表：主表、備份的檢查碼都對，只改了最後一個分區的大小"
}

# Debian 的 rootfs：不同的區塊一定要是檔案系統自己的資料、少數空的區塊和日誌，或製卡工具改的那幾個檔
check_ext4() {
    r_=$(node_of "$1"); s8_=$(($2 / 8))
    command -v debugfs >/dev/null 2>&1 || { unsure "Debian 卡要在 Debian 製卡機上檢查，這台沒有 debugfs"; return; }
    [ -b "$r_" ] || { blockdev --rereadpt "$N" 2>/dev/null; sleep 2; }
    [ -b "$r_" ] || { unsure "沒有 $r_"; return; }
    dumpe2fs -h "$r_" > "$T/sb" 2>/dev/null || { ng "rootfs 讀不出檔案系統"; return; }
    if grep -q '^Last mounted on: *\/$' "$T/sb"; then
        BOOTED=1; unsure "這張卡開過機了，內容本來就會變；請改用 rk_mkbootcard check"; return
    fi
    if grep -q '^Filesystem features:.*needs_recovery' "$T/sb"; then ng "rootfs 沒有正常卸載，後處理沒做完"; return; fi
    e2fsck -fn "$r_" > "$T/fsck" 2>&1 || { ng "rootfs 檔案系統有錯（e2fsck）"; tail -n 3 "$T/fsck" | sed 's/^/      /'; return; }
    # 區塊 → inode → 路徑
    awk -v p="$2" -v e="$3" -v s="$s8_" '$1 * 8 >= p && $1 * 8 <= e { print $1 - s }' "$T/diff" > "$T/rb"
    awk '{ l = l " " $1; if (++n % 400 == 0) { print "icheck" l; l = "" } } END { if (l != "") print "icheck" l }' "$T/rb" > "$T/c1"
    debugfs -f "$T/c1" "$r_" 2>/dev/null | awk '$1 ~ /^[0-9]+$/ { print $1, ($2 ~ /^[0-9]+$/ ? $2 : 0) }' > "$T/bi"
    [ "$(wc -l < "$T/bi")" -eq "$(wc -l < "$T/rb")" ] || { unsure "debugfs 沒有查完 rootfs 的區塊"; return; }
    awk '$2 == 0 && $1 > 0 { print "testb " $1 }' "$T/bi" > "$T/c2"      # debugfs 不接受查第 0 塊；它是 superblock，一定在用
    z0_=$(awk '$2 == 0 && $1 == 0 { n++ } END { print n + 0 }' "$T/bi")
    debugfs -f "$T/c2" "$r_" 2>/dev/null > "$T/tb"
    fr_=$(grep -c "not in use" "$T/tb")
    me_=$(grep -c "marked in use" "$T/tb")
    [ $((fr_ + me_)) -eq "$(wc -l < "$T/c2")" ] || { unsure "debugfs 沒有查完 rootfs 的空區塊"; return; }
    me_=$((me_ + z0_))
    jr_=$(awk '$2 == 8 { n++ } END { print n + 0 }' "$T/bi")
    [ "$fr_" -le $MAXFREE ] || ng "rootfs 有 $fr_ 個空的區塊和映像不同，製卡工具不會動到這麼多"
    [ "$jr_" -le $MAXFREE ] || ng "rootfs 的日誌有 $jr_ 塊和映像不同，製卡工具不會動到這麼多"
    awk '$2 > 10 { print $2 }' "$T/bi" | sort -un > "$T/in"
    : > "$T/path"
    if [ -s "$T/in" ]; then
        debugfs -R "ncheck $(tr '\n' ' ' < "$T/in")" "$r_" 2>/dev/null | awk 'NR > 1 && $1 ~ /^[0-9]+$/ { print $1, $2 }' > "$T/path"
        [ "$(cut -d' ' -f1 "$T/path" | sort -un | wc -l)" -eq "$(wc -l < "$T/in")" ] || ng "rootfs 有不同的區塊找不到屬於哪個檔"
    fi
    b_=$(cut -d' ' -f2 "$T/path" | sed 's#^//*#/#' | grep -vxE '/|/etc|/etc/systemd/system|/etc/systemd/system/multi-user\.target\.wants|/usr/local|/usr/local/sbin|/usr/local/etc|/etc/fstab|/etc/rk_bootcard_info|/usr/local/sbin/rk_bootinfo|/usr/local/sbin/rk_emmc|/usr/local/etc/rk_boards')
    if [ -n "$b_" ]; then
        ng "rootfs 裡 $(echo "$b_" | wc -l) 個不該變的檔和映像不同，例如 $(echo "$b_" | head -n 1)"
    fi
    say "      rootfs：e2fsck 正常；不同的 $(wc -l < "$T/rb") 塊＝檔案系統資料 $me_、空區塊 $fr_、日誌 $jr_、檔案 $(awk '$2 > 0 && $2 != 8' "$T/bi" | wc -l)"
    # 製卡工具改過、加過的檔要是完整的：製卡時把每個檔的 sha256 記在 rk_bootcard_info（rk_mkbootcard 1.12 起）
    debugfs -R "cat /etc/rk_bootcard_info" "$r_" 2>/dev/null > "$T/info"
    if ! grep -q "^image_sha256=$SHA\$" "$T/info"; then ng "rootfs 裡沒有這次的製卡紀錄（/etc/rk_bootcard_info），後處理沒有寫進去"; return; fi
    want_=$(sed -n 's/^sums=//p' "$T/info")
    [ -n "$want_" ] || { unsure "製卡紀錄裡沒有各檔的 sha256，做卡的 rk_mkbootcard 太舊（要 1.12 以上）"; return; }
    sed -n 's/^sum=//p' "$T/info" > "$T/sums"
    [ "$(wc -l < "$T/sums")" -eq "$want_" ] && grep -q ' /etc/fstab$' "$T/sums" || { ng "製卡紀錄不完整"; return; }
    while read -r h_ f_; do
        g_=$(debugfs -R "cat $f_" "$r_" 2>/dev/null < /dev/null | sha256sum | cut -c1-64)
        [ "$g_" = "$h_" ] || ng "$f_ 和製卡時寫的不同"
    done < "$T/sums"
    if grep -q '^fstrim_timer=masked' "$T/info"; then
        debugfs -R "stat /etc/systemd/system/fstrim.timer" "$r_" 2>/dev/null | grep -q '/dev/null' || ng "fstrim.timer 沒有關掉"
    fi
    x_=$(awk -F: '/^Block count:/ { print $2 + 0 }' "$T/sb")
    awk -v a="$x_" -v b=$((($3 - $2 + 1) / 8)) 'BEGIN { exit !(b - a > 32768) }' && ng "rootfs 沒有擴大到分區大小"
    FS_OK=1
}

# Android 的 userdata：映像裡是全 0，製卡工具的 format 會做成 f2fs
check_f2fs() {
    r_=$(node_of "$1")
    if ! awk -v p="$2" '$1 * 8 >= p { f = 1 } END { exit !f }' "$T/diff"; then
        unsure "userdata 還沒格式化，或格式化沒有寫進去。先做 format 再檢查；要留給第一次開機自己格式化的，加 --no-format"
        return
    fi
    m_=$(dd if="$N" bs=4096 skip=$(($2 / 8)) count=1 2>/dev/null | od -An -v -tx1 -j 1024 -N 4 | tr -d ' \n')
    if [ "$m_" != 1020f5f2 ]; then ng "userdata 和映像不同，也不是格式化好的 f2fs"; return; fi
    command -v fsck.f2fs >/dev/null 2>&1 || { unsure "這台沒有 fsck.f2fs，userdata 沒有查"; return; }
    [ -b "$r_" ] || { blockdev --rereadpt "$N" 2>/dev/null; sleep 2; }
    [ -b "$r_" ] || { unsure "沒有 $r_"; return; }
    fsck.f2fs --dry-run "$r_" > "$T/fsck" 2>&1; rc_=$?
    # 好的卡也會印「Unreachable nat entries … [Ok..]」，所以只看 [Fail]，不看項目名稱
    if [ $rc_ != 0 ] || grep -qE '\[Fail\]|ASSERT|Can.t find valid' "$T/fsck"; then
        ng "userdata 的 f2fs 有錯（fsck.f2fs，結束碼 $rc_）"; tail -n 3 "$T/fsck" | sed 's/^/      /'
    elif ! grep -q '\[Ok' "$T/fsck"; then
        unsure "fsck.f2fs 沒有印出檢查結果，userdata 沒有查"
    else
        say "      userdata：已格式化成 f2fs，fsck.f2fs 正常"
        FS_OK=1
    fi
}

BOOTED=0 RAWLIKE=0 GPT_OK=0 FS_OK=0 BADP=
if [ $FULL = 1 ]; then
    say "[3/5] 分區表、檔案系統，和製卡工具後來改過的地方"
    dd if="$N" bs=1024 count=1024 of="$T/chead" 2>/dev/null
    parts "$T/head" > "$T/pi"
    [ -s "$T/pi" ] || stop "映像裡沒有分區表"
    : > "$T/pc"
    full_size "$T/chead" 1048576 && parts "$T/chead" > "$T/pc"
    : > "$T/where"
    if [ ! -s "$T/pc" ]; then
        ng "卡上沒有分區表，或讀不到"
    else
        check_gpt
        # 不同的區塊落在哪裡：0-4 是分區表，其他照卡上的分區表找
        awk -v pc="$T/pc" 'BEGIN { while ((getline x < pc) > 0) { split(x, a, " "); k++; num[k] = a[1]; nm[k] = a[2]; s[k] = a[3] + 0; e[k] = a[4] + 0
                                   if (!m || s[k] < m) m = s[k] } }
             { lo = $1 * 8; hi = lo + 7; w = "";
               if ($1 >= 0 && $1 <= 4) w = "- 分區表"; else for (i = 1; i <= k; i++) if (lo >= s[i] && hi <= e[i]) { w = num[i] " " nm[i]; break }
               if (w == "") w = (lo >= 64 && lo < m) ? "- 開機程式" : "- 分區以外";
               c[w]++; if (!(w in f)) f[w] = $1 }
             END { for (w in c) print w, c[w], f[w] }' "$T/diff" | sort > "$T/where"
        w_=$(awk '{ n += $3 } END { print n + 0 }' "$T/where")
        [ "$w_" = "$ND" ] || ng "有 $((ND - w_)) 塊不同，分不出在哪個分區"
        if [ $RAW = 1 ]; then
            FS_OK=1
            [ "$ND" = 0 ] || ng "加了 --raw，但卡和映像有 $ND 塊不同"
        elif [ $RAWLIKE = 0 ]; then      # 分區表還是原本的樣子，已經記成「還不知道」，後面的不用查
            while read -r p_ w_ a_ e_; do
                case "$w_" in
                    rootfs) check_ext4 "$p_" "$a_" "$e_" < /dev/null ;;
                    userdata) if [ $FMT = 1 ]; then check_f2fs "$p_" "$a_" < /dev/null; else FS_OK=1; fi ;;
                esac
            done < "$T/pc"
            [ $FS_OK = 1 ] || [ -n "$NG$UNSURE" ] || unsure "映像裡沒有 rootfs 也沒有 userdata，不知道後處理該長什麼樣"
        fi
        while read -r p_ w_ c_ f_; do
            case "$w_" in
                分區表) continue ;;
                rootfs) [ $RAW = 1 ] || continue ;;
                userdata) [ $RAW = 1 ] || [ $FMT = 0 ] || continue ;;
            esac
            [ -z "$BADP" ] || BADP="$BADP、"
            BADP="$BADP$w_ $c_ 塊（從第 $((f_ * 8)) 磁區）"
        done < "$T/where"
        if [ -n "$BADP" ]; then
            if [ $BOOTED = 1 ]; then say "      其他和映像不同的地方：$BADP（開過機就會這樣）"; else ng "讀回和映像不一樣：$BADP"; fi
        fi
        if [ "$ND" = 0 ]; then NOTE="${NOTE}整份映像 $MIB MiB 相符，"; else NOTE="${NOTE}整份映像 $MIB MiB 讀回比對過，後來改的地方也正常，"; fi
    fi
else
    say "[3/5] 略過（第 2 步沒過）"
fi

# ---- 4. 唯讀 ----
say "[4/5] 卡是不是唯讀"
WR_OK=0
if [ ! -e "/sys/block/$D" ] || [ "$(size_of "$D")" = 0 ]; then
    ng "卡在檢查中掉線了"
elif is_ro; then
    ng "卡是唯讀（讀卡機回報寫保護）"
elif [ $FULL = 0 ]; then
    say "      略過寫入測試（前面沒過，不再寫這張卡）"
elif [ -n "$NOWR" ]; then
    unsure "沒有做寫入測試（$NOWR）"
else
    hold; wr "$T/w0"; r_=$?; unhold
    if [ $r_ = 0 ]; then WR_OK=1; say "      寫得進去，讀回相符"; NOTE="${NOTE}還寫得進去。"; else wr_ng $r_; fi
fi
E2=$(io_err)
[ "$E2" -le "$E1" ] || [ $FULL = 0 ] || ng "檢查中有 $((E2 - E1)) 筆讀寫錯誤"

say "[5/5] 檢查結束"
# 最後一道：三項都要有「查過而且對」的證據，才能印可以用
if [ -z "$NG$UNSURE" ] && [ "$FULL$GPT_OK$FS_OK$WR_OK" != 1111 ]; then
    unsure "有一項沒有查到（比對 $FULL、分區表 $GPT_OK、檔案系統 $FS_OK、寫入 $WR_OK）"
fi
[ $((SIZE / 2048)) -gt "$MIB" ] && NOTE="${NOTE}映像後面的 $((SIZE / 2048 - MIB)) MiB 沒有查。"
finish
