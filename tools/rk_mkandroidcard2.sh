#!/system/bin/sh
# rk_mkandroidcard2 — rk_mkandroidcard 的修正版（2.0）。另存新檔，還沒用真的工具和卡測過；測過之前照舊用 rk_mkandroidcard.sh。
# 在「從 TF 卡開的 Android」上，用 USB 讀卡機做 Android 開機卡。只寫 USB 讀卡機裡的 /dev/block/sdX，絕不碰開機用的 SD（mmcblk0）和 eMMC。
#
#   rk_mkandroidcard2.sh list
#   rk_mkandroidcard2.sh write   <sdX> <確認碼> <image.img.gz> <manifest.txt>      寫映像 → 讀回比對 → 分區表移到卡尾、userdata 擴大
#   rk_mkandroidcard2.sh format  <sdX> <確認碼>                                    userdata 格式化成 f2fs（不 trim，不送 CMD38）→ 讀回檢查
#   rk_mkandroidcard2.sh setboot <sdX> <確認碼> <boot_p7.img> <sha256>              換 boot 分區
#   rk_mkandroidcard2.sh setblk  <sdX> <確認碼> <block.bin> <sha256> <4K 編號> <原本前 8 碼,...>   換單一 4 KiB 區塊
#
# 和舊版不同（docs/mkbootcard_1.12_review.md 的 A、B、L，做法照 rk_mkbootcard 1.13）：
#   - 確認碼多 8 碼，由讀卡機和卡的內容算出來。換卡、讀卡機重插、卡寫過一次，舊的就失效。每一步做完會印「下一步的確認碼」。
#   - 每次寫入之前都確認還是同一張卡：在空白區 LBA 56-63 寫一個記號，做完清掉（和 rk_card_verify 用同一塊、同一個開頭）。
#   - 分區表自己驗檢查碼，並確認系統看到的分區位置和卡上的一樣，不靠 sgdisk --verify 那句話。
#   - format 之後從卡上讀回，用 fsck.f2fs 檢查。
#   - 拿掉 finish：讀回比對沒做完的卡，重做 write。
#
# Android 的 sgdisk 只吃長選項；mksh 的算術只有 32 位元，超過的數字用 awk 算；toybox 的 dd 沒有 direct，所以每次讀之前先丟快取。
set -u
set -o pipefail
VERSION="2.0 (2026-12-27)"
MARK="RK_CARD_VERIFY temporary mark"
T='' LOCK='' GUARD='' TOK='' dev='' size=0

say() { echo "[$(date +%H:%M:%S)] $*"; }
die() { echo "[$(date +%H:%M:%S)] ERR: $*"; exit 1; }

cleanup() {
    if [ -n "$GUARD" ]; then      # 沒做完就停：還是同一張卡才清記號；清不掉也不影響開機，rk_card_verify 認得
        blk7 > "$T/x7"
        if cmp -s "$T/x7" "$GUARD"; then put7 "$T/zero"; fi
        GUARD=
    fi
    [ -n "$LOCK" ] && rm -rf "$LOCK"
    [ -n "$T" ] && rm -rf "$T"
    T='' LOCK=''
}

setup() {
    [ "$(id -u)" = 0 ] || die "要用 root 跑"
    for c_ in awk blockdev cat cmp cut date dd grep gzip head mkdir od readlink rm sed sgdisk sha256sum sort sync tail tr wc; do
        command -v "$c_" > /dev/null 2>&1 || die "這台沒有 $c_ 指令"
    done
    l_=/dev/rk_mkandroidcard2.lock
    if ! mkdir "$l_" 2>/dev/null; then
        p_=$(cat "$l_/pid" 2>/dev/null)
        [ -z "$p_" ] || [ ! -d "/proc/$p_" ] || die "另一個 rk_mkandroidcard2 正在跑（$p_），等它做完"
        rm -rf "$l_"; mkdir "$l_" || die "建不了鎖"
    fi
    LOCK=$l_
    trap cleanup EXIT
    trap 'die "中斷了，沒有做完"' INT TERM HUP
    echo $$ > "$LOCK/pid"
    T=/dev/rk_mkandroidcard2.$$
    mkdir "$T" || { T=; die "建不了暫存目錄"; }
    dd if=/dev/zero of="$T/zero" bs=4096 count=1 2>/dev/null
}

# ---- 從卡上讀 ----
drop() { sync; blockdev --flushbufs "/dev/block/$dev" 2>/dev/null; echo 3 > /proc/sys/vm/drop_caches; }
rd_sec() { dd if="/dev/block/$dev" bs=512 skip="$1" count="$2" 2>/dev/null || echo ERR; }      # 起點磁區 磁區數
is_size() { [ "$(wc -c < "$1" 2>/dev/null || echo 0)" -eq "$2" ]; }
hx() { od -An -v -tx1 -j "$2" -N "$3" "$1" | tr -d ' \n'; }

# 卡的內容 8 碼：讀卡機接在哪裡、開頭 1 MiB、每個分區的前 8 KiB（檔案系統的 superblock 在裡面）、卡尾 33 個磁區
card_fp() {
    drop
    rd_sec 0 2048 > "$T/fp"
    {
        readlink -f "/sys/block/$dev"
        cat "$T/fp"
        if [ "$(hx "$T/fp" 512 8)" = 4546492050415254 ]; then
            od -An -v -tu8 -w128 -j 1024 -N 16384 "$T/fp" | awk -v z="$size" '$5 > 0 && $5 < z { print $5 }'
        else
            od -An -v -tu4 -w16 -j 446 -N 64 "$T/fp" | awk -v z="$size" '$3 > 0 && $3 < z { print $3 }'
        fi | while read -r s_; do rd_sec "$s_" 16; done
        rd_sec $((size - 33)) 33
    } | sha256sum | cut -c1-8
}
token() { echo "$dev-$size-$(card_fp)"; }

# ---- 記號：確認還是同一張卡 ----
blk7() { drop; dd if="/dev/block/$dev" bs=4096 skip=7 count=1 2>/dev/null; }
put7() { [ -b "/dev/block/$dev" ] && dd if="$1" of="/dev/block/$dev" bs=4096 seek=7 count=1 conv=notrunc,fsync 2>/dev/null; }
# $1 = 要重新核對的確認碼；空白 = 剛整份寫過、比對過，不用
guard_begin() {
    [ -z "$1" ] || [ "$(token)" = "$1" ] || die "/dev/block/$dev 和剛才確認的不是同一張卡，或內容變過了。沒有寫入，請重新 list"
    blk7 > "$T/old7"
    is_size "$T/old7" 4096 || die "卡的開頭讀不到"
    cmp -s "$T/old7" "$T/zero" || [ "$(head -c ${#MARK} "$T/old7")" = "$MARK" ] || die "第 56～63 磁區不是空的，不是這套工具做的卡。沒有寫入"
    { echo "$MARK"; dd if=/dev/urandom bs=4096 count=1 2>/dev/null; } | head -c 4096 > "$T/mark"
    is_size "$T/mark" 4096 || die "做不出記號"
    GUARD=$T/mark
    put7 "$GUARD" || die "寫不進卡（可能變成唯讀了）"
    same_card
}
same_card() {
    [ -n "$GUARD" ] || die "內部錯誤：還沒有寫記號就要寫卡"
    [ -b "/dev/block/$dev" ] && blk7 > "$T/x7" && cmp -s "$T/x7" "$GUARD" \
        || die "/dev/block/$dev 已經不是同一張卡，或讀不到了。停在這裡，原本那張沒有做完"
}
guard_end() {
    same_card
    put7 "$T/zero" && blk7 > "$T/x7" && cmp -s "$T/x7" "$T/zero" || die "記號清不掉，卡可能變成唯讀了"
    GUARD=
}

# ---- 分區表 ----
hdr() { od -An -v -tu1 -N 92 "$1" | awk '{ for (i = 1; i <= NF; i++) b[n++] = $i }
        function v(o, l,  r) { r = 0; while (--l >= 0) r = r * 256 + b[o + l]; return r }
        function x(o, l,  s, i) { s = ""; for (i = 0; i < l; i++) s = s sprintf("%02x", b[o + i]); return s }
        END { printf "%s %.0f %.0f %.0f %.0f %.0f %.0f %.0f %s %s", x(0, 8), v(12, 4), v(80, 4), v(84, 4), v(24, 8), v(32, 8), v(48, 8), v(72, 8), x(16, 4), x(88, 4) }'; }
crc_of() { gzip -c < "$1" | tail -c 8 | head -c 4 | od -An -v -tx1 | tr -d ' \n'; }       # GPT 用的 CRC32 和 gzip 檔尾的一樣
hdr_bad() {      # 表頭磁區的檔、16 KiB 項目的檔、應該在第幾磁區。有問題才印
    is_size "$1" 512 && is_size "$2" 16384 || { echo "讀不到"; return; }
    f1_=$1 f2_=$2 at_=$3
    set -- $(hdr "$1")
    [ "${1:-}" = 4546492050415254 ] || { echo "沒有簽章"; return; }
    [ "$2 $3 $4" = "92 128 128" ] || { echo "格式不對"; return; }
    set -- "$f1_" "$f2_" "$at_" "$5" "$9" "${10}"
    { head -c 16 "$1"; head -c 4 "$T/zero"; head -c 92 "$1" | tail -c 72; } > "$T/h0"
    [ "$(crc_of "$T/h0")" = "$5" ] || { echo "表頭的檢查碼不對"; return; }
    [ "$(crc_of "$2")" = "$6" ] || { echo "分區項目的檢查碼不對"; return; }
    [ "$4" = "$3" ] || echo "表頭記的位置不對"
}
# 主表、備份都完整，備份在卡尾，系統看到的分區和卡上的一樣。有問題才印
gpt_problem() {
    drop
    rd_sec 1 1 > "$T/h1"; rd_sec 2 32 > "$T/e1"
    b_=$(hdr_bad "$T/h1" "$T/e1" 1); [ -z "$b_" ] || { echo "主表：$b_"; return; }
    set -- $(hdr "$T/h1")
    [ "$6" = $((size - 1)) ] || { echo "備份不在卡尾"; return; }
    rd_sec $((size - 1)) 1 > "$T/h2"
    set -- $(hdr "$T/h2")
    [ "${8:-0}" = $((size - 33)) ] || { echo "備份：項目的位置不對"; return; }
    rd_sec $((size - 33)) 32 > "$T/e2"
    b_=$(hdr_bad "$T/h2" "$T/e2" $((size - 1))); [ -z "$b_" ] || { echo "備份：$b_"; return; }
    cmp -s "$T/e1" "$T/e2" || { echo "備份和主表不同"; return; }
    od -An -v -tu8 -w128 "$T/e1" | awk '{ n++ } $5 > 0 { printf "%d %.0f %.0f\n", n, $5, $6 - $5 + 1 }' > "$T/parts"
    while read -r n_ f_ z_; do
        [ "$(cat "/sys/block/$dev/$dev$n_/start" 2>/dev/null) $(cat "/sys/block/$dev/$dev$n_/size" 2>/dev/null)" = "$f_ $z_" ] \
            || { echo "系統看到的第 $n_ 分區和卡上寫的不同"; return; }
    done < "$T/parts"
}
reread() {
    i_=0
    until blockdev --rereadpt "/dev/block/$dev" 2>/dev/null; do
        i_=$((i_ + 1)); [ $i_ -lt 5 ] || die "系統重讀分區表失敗（可能有分區被掛載）"
        sleep 1
    done
    sleep 1
}
part_no() { sgdisk --print "/dev/block/$dev" | awk -v n="$1" '$1 ~ /^[0-9]+$/ && $NF == n { print $1 }'; }

# ---- 讀卡機 ----
reset_reader() {
    # rkb1 的 Transcend 讀卡機常卡在「沒有媒體」（size 0、插卡沒有事件），重新授權 USB 裝置就好。只動 mass storage 的 USB 裝置
    for d in /sys/bus/usb/devices/*; do
        [ -f "$d/authorized" ] && [ -f "$d/idVendor" ] || continue
        case "$(cat "$d"/*:1.0/bInterfaceClass 2>/dev/null)" in 08) ;; *) continue ;; esac
        say "讀卡機 ${d##*/}（$(cat "$d/idVendor"):$(cat "$d/idProduct")）重新連線"
        echo 0 > "$d/authorized"; sleep 2; echo 1 > "$d/authorized"
    done
    sleep 6
}
unmount_vold_on() {     # vold 會把剛開好的卡（整張 exFAT）自動掛成外部儲存；只卸載落在 $1（sdX）上的
    for vol in $(sm list-volumes public 2>/dev/null | cut -d' ' -f1); do
        mm=${vol#public:}
        blk=$(readlink -f "/sys/dev/block/${mm%,*}:${mm#*,}" 2>/dev/null)
        case "${blk##*/}" in "$1" | "$1"[0-9]*) say "卸載 vold 外部儲存 $vol（${blk##*/}）"; sm unmount "$vol" ;; esac
    done
    sleep 2
}
mounted() {
    grep -q "^/dev/block/$dev" /proc/mounts && return 0
    for mm in $(grep "^/dev/block/vold/public:" /proc/mounts | cut -d' ' -f1 | sed 's/.*public://' | sort -u); do
        blk=$(readlink -f "/sys/dev/block/${mm%,*}:${mm#*,}")
        case "${blk##*/}" in "$dev" | "$dev"[0-9]*) return 0 ;; esac
    done
    return 1
}

# 目標和確認碼。對了就馬上卸載；卸載會改到卡的內容，所以之後認的是 TOK，不是使用者打的那個
target() {
    dev=$1
    case "$dev" in sd[a-z]) ;; *) die "目標只能是 sdX（USB 讀卡機），收到 $dev" ;; esac
    [ -b "/dev/block/$dev" ] || die "沒有 /dev/block/$dev"
    case "$(readlink -f "/sys/block/$dev")" in */usb*) ;; *) die "/dev/block/$dev 不在 USB 上" ;; esac
    size=$(cat "/sys/block/$dev/size")
    [ "$size" -gt 0 ] || die "/dev/block/$dev 沒有媒體。請先 list（會讓讀卡機重新連線）"
    [ "$(token)" = "$2" ] || die "確認碼不符：換過卡、讀卡機重插過，或卡的內容變了。沒有寫入。請重新 list，看清楚是不是要寫的那張"
    unmount_vold_on "$dev"
    if mounted; then die "$dev 有分區正在掛載"; fi
    TOK=$(token)
}
next_token() { echo "  => 下一步的確認碼：$(token)"; }

cmd_list() {
    found=0
    reset_reader
    for s in /sys/block/sd*; do [ -e "$s" ] && unmount_vold_on "${s##*/}"; done
    for s in /sys/block/sd*; do
        [ -e "$s" ] || continue
        dev=${s##*/}
        size=$(cat "$s/size")
        case "$(readlink -f "$s")" in */usb*) usb=usb ;; *) usb=NOT-USB ;; esac
        echo "$dev  $((size / 2048)) MiB  $(cat "$s/device/vendor" 2>/dev/null | tr -s ' ') $(cat "$s/device/model" 2>/dev/null | tr -s ' ')  $usb"
        if [ "$size" -gt 0 ] && [ "$usb" = usb ]; then echo "  => 確認碼：$(token)"; found=$((found + 1)); fi
    done
    [ $found -gt 0 ] || echo "沒有可用的 USB 讀卡機／卡。"
    [ $found -le 1 ] || echo "注意：有 $found 張卡。請只留要寫的那一張。"
    echo "開機碟：$(readlink -f /dev/block/by-name/super)（不會被寫）"
}

cmd_write() {
    [ $# = 4 ] || die "用法：write <sdX> <確認碼> <image.img.gz> <manifest.txt>"
    img=$3 man=$4
    [ -f "$img" ] && [ -f "$man" ] || die "找不到映像或清單"
    bytes=$(sed -n 's/^image_bytes=//p' "$man")
    sha=$(sed -n 's/^image_sha256=//p' "$man")
    case "$bytes" in '' | *[!0-9]*) die "清單沒有 image_bytes" ;; esac
    [ ${#sha} = 64 ] || die "清單沒有 image_sha256"
    mib=$(awk -v b="$bytes" 'BEGIN { if (b % 1048576) print "x"; else printf "%d", b / 1048576 }')
    [ "$mib" != x ] || die "映像大小不是 1 MiB 的整數倍"
    target "$1" "$2"
    [ $((size / 2048)) -ge "$mib" ] || die "卡太小：$((size / 2048)) MiB < 映像 $mib MiB"
    say "目標 /dev/block/$dev（$TOK，$((size / 2048)) MiB），映像 $img（$mib MiB）"

    say "[1/3] 寫入映像…"
    [ "$(token)" = "$TOK" ] && [ -b "/dev/block/$dev" ] || die "卡換過了。沒有寫入，請重新 list"
    t0=$(date +%s)
    gzip -dc "$img" | dd of="/dev/block/$dev" bs=4m conv=notrunc,fsync 2>&1 | tail -n 1 || die "寫入失敗"
    say "      寫入完成，$(($(date +%s) - t0)) 秒"

    say "[2/3] 讀回 $mib MiB 比對 sha256…"
    t0=$(date +%s)
    drop
    got=$(dd if="/dev/block/$dev" bs=1m count="$mib" 2>/dev/null | sha256sum | cut -d' ' -f1)
    [ "$got" = "$sha" ] || die "讀回 sha256 不符：$got（應為 $sha）。這張卡不可使用。"
    say "      VERIFY_OK（$(($(date +%s) - t0)) 秒）。還沒做完，先不要拔卡"
    guard_begin ""

    say "[3/3] 分區表：備份 GPT 移到卡尾，userdata 擴到卡尾"
    reread
    same_card
    sgdisk --move-second-header "/dev/block/$dev" > /dev/null || die "sgdisk --move-second-header 失敗"
    un=$(part_no userdata)
    last=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $2 + 0 > m {m = $2 + 0; n = $1} END {print n}')
    [ -n "$un" ] && [ "$un" = "$last" ] || die "userdata 不是最後一個分區（userdata=$un 最後=$last）"
    info=$(sgdisk --info="$un" "/dev/block/$dev")
    first=$(echo "$info" | sed -n 's/^First sector: \([0-9]*\).*/\1/p')
    type=$(echo "$info" | sed -n 's/^Partition GUID code: \([0-9A-Fa-f-]*\).*/\1/p')
    guid=$(echo "$info" | sed -n 's/^Partition unique GUID: \([0-9A-Fa-f-]*\).*/\1/p')
    [ -n "$first" ] && [ -n "$type" ] && [ -n "$guid" ] || die "讀不到 userdata 分區資訊"
    end=$(((size - 34) / 2048 * 2048 - 1))
    same_card
    sgdisk --delete="$un" --new="$un:$first:$end" --typecode="$un:$type" --change-name="$un:userdata" \
        --partition-guid="$un:$guid" "/dev/block/$dev" > /dev/null || die "重建 userdata 分區失敗"
    reread
    p_=$(gpt_problem); [ -z "$p_" ] || die "分區表沒有寫好（$p_），這張卡不可使用"
    [ "$(awk -v n="$un" '$1 == n { printf "%.0f", $2 + $3 - 1 }' "$T/parts")" = "$end" ] || die "userdata 沒有擴大，分區表沒有寫好"
    guard_end
    say "      userdata 分區 $un：$first–$end（$(((end - first + 1) / 2048)) MiB）"
    say "WRITE_OK /dev/block/$dev。下一步：format（userdata 先格式化、不 trim）"
    next_token
}

cmd_format() {
    [ $# = 2 ] || die "用法：format <sdX> <確認碼>"
    target "$1" "$2"
    reread
    p_=$(gpt_problem); [ -z "$p_" ] || die "分區表不對（$p_）。沒有格式化"
    un=$(part_no userdata)
    [ -n "$un" ] || die "找不到 userdata 分區"
    part="/dev/block/$dev$un"
    [ -b "$part" ] || die "$part 沒出現"
    first=$(cat "/sys/block/$dev/$dev$un/start")
    guard_begin "$TOK"
    say "[f2fs] make_f2fs -g android -O project_quota,extra_attr -O casefold -C utf8 -t 0 $part"
    make_f2fs -g android -O project_quota,extra_attr -O casefold -C utf8 -t 0 "$part" 2>&1 | tail -n 12 || die "make_f2fs 失敗"
    same_card
    rd_sec "$first" 8 > "$T/sb"
    is_size "$T/sb" 4096 && [ "$(hx "$T/sb" 1024 4)" = 1020f5f2 ] || die "格式化沒有寫進去（讀回不是 f2fs）"
    fsck.f2fs --dry-run "$part" > "$T/fsck" 2>&1; rc_=$?
    if [ $rc_ != 0 ] || grep -qE '\[Fail\]|ASSERT|Can.t find valid' "$T/fsck" || ! grep -q '\[Ok' "$T/fsck"; then
        tail -n 3 "$T/fsck"; die "userdata 格式化之後檢查有錯（fsck.f2fs，結束碼 $rc_）"
    fi
    guard_end
    say "FORMAT_OK $part（不 trim），讀回檢查正常。"
    next_token
    say "還差一步，檢查過才算可以用（要換 boot 的話，先檢查再 setboot）。執行下面這行，畫面說拔卡再拔、說插回再插回："
    echo "    sh /data/local/tmp/rk_card_verify.sh $dev $dev-$size <剛才寫的 .img.gz>"
}

file_sha_ok() {
    [ -f "$1" ] || die "找不到 $1"
    [ ${#2} = 64 ] || die "sha256 要給完整 64 碼"
    got=$(sha256sum "$1" | cut -d' ' -f1)
    [ "$got" = "$2" ] || die "$1 的 sha256 是 $got，不是 $2"
}

cmd_setboot() {
    [ $# = 4 ] || die "用法：setboot <sdX> <確認碼> <boot_p7.img> <sha256>"
    img=$3 want=$4
    file_sha_ok "$img" "$want"
    target "$1" "$2"
    reread
    p_=$(gpt_problem); [ -z "$p_" ] || die "分區表不對（$p_）。沒有寫入"
    bn=$(part_no boot)
    [ -n "$bn" ] || die "找不到 boot 分區"
    part="/dev/block/$dev$bn"
    [ -b "$part" ] || die "$part 沒出現"
    psize=$(($(cat "/sys/block/$dev/$dev$bn/size") / 2))   # KiB，32 位元算術夠用
    [ "$psize" = "$(($(wc -c < "$img") / 1024))" ] || die "boot 分區 $psize KiB，和檔案大小不同"
    guard_begin "$TOK"
    say "boot = $part（$psize KiB），寫入 $(echo "$want" | cut -c1-16)…"
    dd if="$img" of="$part" bs=1m conv=notrunc,fsync 2>&1 | tail -n 1 || die "寫入失敗"
    blockdev --flushbufs "$part"
    same_card
    got=$(sha256sum "$part" | cut -d' ' -f1)
    [ "$got" = "$want" ] || die "讀回 sha256 不符：$got"
    guard_end
    say "SETBOOT_OK $part 讀回相符"
    next_token
}

cmd_setblk() {
    [ $# = 6 ] || die "用法：setblk <sdX> <確認碼> <block.bin> <sha256> <4K 編號> <原本 sha256 前 8 碼,...>"
    blk=$3 want=$4 idx=$5 olds=$6
    file_sha_ok "$blk" "$want"
    is_size "$blk" 4096 || die "$blk 不是 4096 bytes"
    case "$idx" in '' | *[!0-9]*) die "4K 編號要是數字" ;; esac
    [ "$idx" -ge 256 ] && [ ${#idx} -le 9 ] || die "4K 編號 $idx 不在分區裡"
    target "$1" "$2"
    cur=$(dd if="/dev/block/$dev" bs=4096 skip="$idx" count=1 2>/dev/null | sha256sum | cut -d' ' -f1)
    if [ "$cur" = "$want" ]; then say "SETBLK_OK 第 $idx 塊已經是要的內容，沒有寫"; next_token; return 0; fi
    c8_=$(echo "$cur" | cut -c1-8)
    case ",$olds," in *",$c8_,"*) ;; *) die "第 $idx 塊目前是 $c8_，不在預期的 $olds 裡。沒有寫入" ;; esac
    guard_begin "$TOK"
    say "第 $idx 塊：$c8_ → $(echo "$want" | cut -c1-8)"
    dd if="$blk" of="/dev/block/$dev" bs=4096 seek="$idx" count=1 conv=notrunc,fsync 2>&1 | tail -n 1 || die "寫入失敗"
    same_card
    got=$(dd if="/dev/block/$dev" bs=4096 skip="$idx" count=1 2>/dev/null | sha256sum | cut -d' ' -f1)
    [ "$got" = "$want" ] || die "讀回 sha256 不符：$got"
    guard_end
    say "SETBLK_OK 第 $idx 塊讀回相符"
    next_token
}

echo "rk_mkandroidcard2 $VERSION"
cmd=${1:-}
[ $# -gt 0 ] && shift
case "$cmd" in
    list | write | format | setboot | setblk) setup; "cmd_$cmd" "$@" ;;
    *) die "用法：list | write <sdX> <確認碼> <img.gz> <manifest> | format <sdX> <確認碼> | setboot <sdX> <確認碼> <p7.img> <sha256> | setblk <sdX> <確認碼> <blk.bin> <sha256> <4K 編號> <原本前 8 碼,...>" ;;
esac
