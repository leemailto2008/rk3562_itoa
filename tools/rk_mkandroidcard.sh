#!/system/bin/sh
# rk_mkandroidcard — 在「從 TF 卡開的 Android」上，用 USB 讀卡機做 Android 開機卡（docs/reports/028 第 9 節）。
# Android 的 sgdisk 只吃長選項（--print、--info=N…），不能用 -p／-i。
# 只寫 USB 讀卡機裡的卡（/dev/block/sdX，sysfs 路徑要經過 usb），絕不碰開機用的 SD（mmcblk0）。
#
#   rk_mkandroidcard.sh list
#       列出 USB 讀卡機裡的卡和確認碼（sdX-<sectors>）。唯讀。
#   rk_mkandroidcard.sh write  <sdX> <確認碼> <image.img.gz> <manifest.txt>
#       寫入映像 → 讀回比對 sha256 → 備份 GPT 移到卡尾、userdata 擴到卡尾。
#   rk_mkandroidcard.sh format <sdX> <確認碼>
#       用 Android 自己的 make_f2fs 格式化 userdata，參數和 fs_mgr 第一次開機用的一樣
#       （-g android、project_quota、casefold utf8），只多加 -t 0：不 trim，不送 CMD38。
#   rk_mkandroidcard.sh setboot <sdX> <確認碼> <boot_p7.img> <sha256>
#       換 boot 分區（例如 SDR104 版），讀回比對。（2026-12-22 加）
#   rk_mkandroidcard.sh setblk <sdX> <確認碼> <block.bin> <sha256> <4K 編號> <原本前 8 碼,...>
#       換單一 4 KiB 區塊（例如 vendor 的 init.tune_io.rc），目前內容要是預期的其中之一，讀回比對。
set -u
set -o pipefail

say() { echo "[$(date +%H:%M:%S)] $*"; }
die() { echo "[$(date +%H:%M:%S)] ERR: $*"; exit 1; }

reset_reader() {
    # rkb1 的 Transcend 讀卡機常卡在「沒有媒體」（size 0、插卡沒有事件），重新授權 USB 裝置就好（12-15、12-17、12-18 都遇過）。
    # 只動 mass storage（interface class 08）的 USB 裝置，開機用的 SD 卡不在 USB 上，不受影響。
    for d in /sys/bus/usb/devices/*; do
        [ -f "$d/authorized" ] && [ -f "$d/idVendor" ] || continue
        case "$(cat "$d"/*:1.0/bInterfaceClass 2>/dev/null)" in 08) ;; *) continue ;; esac
        say "讀卡機 ${d##*/}（$(cat "$d/idVendor"):$(cat "$d/idProduct")）重新連線"
        echo 0 > "$d/authorized"; sleep 2; echo 1 > "$d/authorized"
    done
    sleep 6
}

unmount_vold_on() {
    # vold 會把剛開好 FW 的卡（整張 exFAT）自動掛成外部儲存；只卸載落在 $1（sdX）上的 public volume
    for vol in $(sm list-volumes public 2>/dev/null | cut -d' ' -f1); do
        mm=${vol#public:}
        blk=$(readlink -f "/sys/dev/block/${mm%,*}:${mm#*,}" 2>/dev/null)
        case "${blk##*/}" in "$1" | "$1"[0-9]*) say "卸載 vold 外部儲存 $vol（${blk##*/}）"; sm unmount "$vol" ;; esac
    done
    sleep 2
}

check_target() {
    dev=$1 tok=$2
    case "$dev" in sd[a-z]) ;; *) die "目標只能是 sdX（USB 讀卡機），收到 $dev" ;; esac
    [ -b "/dev/block/$dev" ] || die "沒有 /dev/block/$dev"
    real=$(readlink -f "/sys/block/$dev")
    case "$real" in */usb*) ;; *) die "/dev/block/$dev 不在 USB 上（$real）" ;; esac
    size=$(cat "/sys/block/$dev/size")
    [ "$size" -gt 0 ] || { reset_reader; size=$(cat "/sys/block/$dev/size" 2>/dev/null || echo 0); }
    [ "$size" -gt 0 ] || die "/dev/block/$dev 沒有媒體（讀卡機重新連線後還是沒有）"
    [ "$dev-$size" = "$tok" ] || die "確認碼不符：目前這張是 $dev-$size"
    unmount_vold_on "$dev"
    if grep -q "^/dev/block/$dev" /proc/mounts; then die "$dev 有分區正在掛載"; fi
    for mm in $(grep "^/dev/block/vold/public:" /proc/mounts | cut -d' ' -f1 | sed 's/.*public://' | sort -u); do
        blk=$(readlink -f "/sys/dev/block/${mm%,*}:${mm#*,}")
        case "${blk##*/}" in "$dev" | "$dev"[0-9]*) die "vold 還掛著 $dev 上的外部儲存（public:$mm）" ;; esac
    done
}

cmd_list() {
    found=0
    reset_reader
    for s in /sys/block/sd*; do
        [ -e "$s" ] && unmount_vold_on "${s##*/}"
    done
    for s in /sys/block/sd*; do
        [ -e "$s" ] || continue
        dev=${s##*/}
        size=$(cat "$s/size")
        real=$(readlink -f "$s")
        vend=$(cat "$s/device/vendor" 2>/dev/null | tr -s ' ')
        model=$(cat "$s/device/model" 2>/dev/null | tr -s ' ')
        case "$real" in */usb*) usb=usb ;; *) usb=NOT-USB ;; esac
        echo "$dev  $((size / 2048)) MiB  $vend $model  $usb"
        if [ "$size" -gt 0 ] && [ "$usb" = usb ]; then
            echo "  => 確認碼：$dev-$size"
            found=1
        fi
    done
    [ $found = 1 ] || echo "沒有可用的 USB 讀卡機／卡。"
    echo "開機碟：$(readlink -f /dev/block/by-name/super)（不會被寫）"
}

cmd_write() {
    [ $# = 4 ] || die "用法：write <sdX> <確認碼> <image.img.gz> <manifest.txt>"
    check_target "$1" "$2"
    img=$3 man=$4
    [ -f "$img" ] && [ -f "$man" ] || die "找不到映像或清單"
    bytes=$(sed -n 's/^image_bytes=//p' "$man")
    sha=$(sed -n 's/^image_sha256=//p' "$man")
    case "$bytes" in '' | *[!0-9]*) die "清單沒有 image_bytes" ;; esac
    [ ${#sha} = 64 ] || die "清單沒有 image_sha256"
    # Android 的 mksh 算術只有 32 位元（12-17 第一次跑時 size*512 溢位，誤判「卡太小」），大數一律用 awk 算
    mib=$(awk -v b="$bytes" 'BEGIN { if (b % 1048576) print "x"; else printf "%d", b / 1048576 }')
    [ "$mib" != x ] || die "映像大小不是 1 MiB 的整數倍"
    card_mib=$((size / 2048))
    [ "$card_mib" -ge "$mib" ] || die "卡太小：$card_mib MiB < 映像 $mib MiB"
    say "目標 /dev/block/$dev（$dev-$size，$card_mib MiB），映像 $img（$mib MiB，sha256 ${sha%${sha#????????????????}}…）"

    say "[1/3] 寫入映像…"
    t0=$(date +%s)
    gzip -dc "$img" | dd of="/dev/block/$dev" bs=4m conv=fsync 2>&1 | tail -n 1 || die "寫入失敗"
    sync
    blockdev --flushbufs "/dev/block/$dev"
    say "      寫入完成，$(($(date +%s) - t0)) 秒"

    say "[2/3] 讀回 $mib MiB 比對 sha256…"
    t0=$(date +%s)
    echo 3 > /proc/sys/vm/drop_caches
    got=$(dd if="/dev/block/$dev" bs=1m count="$mib" 2>/dev/null | sha256sum | cut -d' ' -f1)
    [ "$got" = "$sha" ] || die "讀回 sha256 不符：$got（應為 $sha）。這張卡不可使用。"
    say "      VERIFY_OK（$(($(date +%s) - t0)) 秒）"

    say "[3/3] 分區表：備份 GPT 移到卡尾，userdata 擴到卡尾"
    blockdev --rereadpt "/dev/block/$dev" 2>/dev/null
    sgdisk --move-second-header "/dev/block/$dev" >/dev/null || die "sgdisk --move-second-header 失敗"
    un=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $NF == "userdata" {print $1}')
    last=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $2 + 0 > m {m = $2 + 0; n = $1} END {print n}')
    [ -n "$un" ] && [ "$un" = "$last" ] || die "userdata 不是最後一個分區（userdata=$un 最後=$last）"
    info=$(sgdisk --info="$un" "/dev/block/$dev")
    first=$(echo "$info" | sed -n 's/^First sector: \([0-9]*\).*/\1/p')
    type=$(echo "$info" | sed -n 's/^Partition GUID code: \([0-9A-Fa-f-]*\).*/\1/p')
    guid=$(echo "$info" | sed -n 's/^Partition unique GUID: \([0-9A-Fa-f-]*\).*/\1/p')
    [ -n "$first" ] && [ -n "$type" ] && [ -n "$guid" ] || die "讀不到 userdata 分區資訊"
    end=$(((size - 34) / 2048 * 2048 - 1))
    sgdisk --delete="$un" --new="$un:$first:$end" --typecode="$un:$type" --change-name="$un:userdata" \
        --partition-guid="$un:$guid" "/dev/block/$dev" >/dev/null \
        || die "重建 userdata 分區失敗"
    sgdisk --verify "/dev/block/$dev" | grep -q "No problems found" || die "sgdisk --verify 回報分區表有問題"
    blockdev --rereadpt "/dev/block/$dev" 2>/dev/null
    say "      userdata 分區 $un：$first–$end（$(((end - first + 1) / 2048)) MiB）"
    say "WRITE_OK /dev/block/$dev。下一步：format $dev $dev-$size（userdata 先格式化、不 trim）"
}

cmd_format() {
    [ $# = 2 ] || die "用法：format <sdX> <確認碼>"
    check_target "$1" "$2"
    un=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $NF == "userdata" {print $1}')
    [ -n "$un" ] || die "找不到 userdata 分區"
    part="/dev/block/$dev$un"
    [ -b "$part" ] || { blockdev --rereadpt "/dev/block/$dev"; sleep 2; }
    [ -b "$part" ] || die "$part 沒出現"
    say "[f2fs] make_f2fs -g android -O project_quota,extra_attr -O casefold -C utf8 -t 0 $part"
    make_f2fs -g android -O project_quota,extra_attr -O casefold -C utf8 -t 0 "$part" 2>&1 | tail -n 12 \
        || die "make_f2fs 失敗"
    sync
    say "FORMAT_OK $part（不 trim）。"
    say "還差一步，檢查過才算可以用（要換 boot 的話，先檢查再 setboot）。執行下面這行，畫面說拔卡再拔、說插回再插回："
    echo "    sh /data/local/tmp/rk_card_verify.sh $dev $dev-$size <剛才寫的 .img.gz>"
}

cmd_finish() {
    # write 的第 3 步單獨跑（讀回比對被中止時用）：備份 GPT 移到卡尾、userdata 擴到卡尾
    [ $# = 2 ] || die "用法：finish <sdX> <確認碼>"
    check_target "$1" "$2"
    blockdev --rereadpt "/dev/block/$dev" 2>/dev/null
    sgdisk --move-second-header "/dev/block/$dev" >/dev/null || die "sgdisk --move-second-header 失敗"
    un=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $NF == "userdata" {print $1}')
    last=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $2 + 0 > m {m = $2 + 0; n = $1} END {print n}')
    [ -n "$un" ] && [ "$un" = "$last" ] || die "userdata 不是最後一個分區（userdata=$un 最後=$last）"
    info=$(sgdisk --info="$un" "/dev/block/$dev")
    first=$(echo "$info" | sed -n 's/^First sector: \([0-9]*\).*/\1/p')
    type=$(echo "$info" | sed -n 's/^Partition GUID code: \([0-9A-Fa-f-]*\).*/\1/p')
    guid=$(echo "$info" | sed -n 's/^Partition unique GUID: \([0-9A-Fa-f-]*\).*/\1/p')
    [ -n "$first" ] && [ -n "$type" ] && [ -n "$guid" ] || die "讀不到 userdata 分區資訊"
    end=$(((size - 34) / 2048 * 2048 - 1))
    sgdisk --delete="$un" --new="$un:$first:$end" --typecode="$un:$type" --change-name="$un:userdata" \
        --partition-guid="$un:$guid" "/dev/block/$dev" >/dev/null || die "重建 userdata 分區失敗"
    sgdisk --verify "/dev/block/$dev" | grep -q "No problems found" || die "sgdisk --verify 回報分區表有問題"
    blockdev --rereadpt "/dev/block/$dev" 2>/dev/null
    say "FINISH_OK userdata 分區 $un：$first–$end（$(((end - first + 1) / 2048)) MiB）"
}

file_sha_ok() {
    # $1 檔案 $2 完整 sha256（64 碼）
    [ -f "$1" ] || die "找不到 $1"
    [ ${#2} = 64 ] || die "sha256 要給完整 64 碼"
    got=$(sha256sum "$1" | cut -d' ' -f1)
    [ "$got" = "$2" ] || die "$1 的 sha256 是 $got，不是 $2"
}

cmd_setboot() {
    # 換 boot 分區（例如 SDR104 版 p7）。檔案大小必須等於分區大小（整個分區照寫）。
    [ $# = 4 ] || die "用法：setboot <sdX> <確認碼> <boot_p7.img> <sha256>"
    check_target "$1" "$2"
    img=$3 want=$4
    file_sha_ok "$img" "$want"
    bn=$(sgdisk --print "/dev/block/$dev" | awk '$1 ~ /^[0-9]+$/ && $NF == "boot" {print $1}')
    [ -n "$bn" ] || die "找不到 boot 分區"
    part="/dev/block/$dev$bn"
    [ -b "$part" ] || { blockdev --rereadpt "/dev/block/$dev"; sleep 2; }
    [ -b "$part" ] || die "$part 沒出現"
    psize=$(($(cat "/sys/block/$dev/$dev$bn/size") / 2))   # KiB，32 位元算術夠用
    fsize=$(($(wc -c < "$img") / 1024))
    [ "$psize" = "$fsize" ] || die "boot 分區 $psize KiB，檔案 $fsize KiB，大小不同"
    old=$(sha256sum "$part" | cut -d' ' -f1)
    say "boot = $part（$psize KiB），目前 sha256 ${old%${old#????????????????}}…，寫入 ${want%${want#????????????????}}…"
    dd if="$img" of="$part" bs=1m conv=fsync 2>&1 | tail -n 1 || die "寫入失敗"
    sync; blockdev --flushbufs "$part"; echo 3 > /proc/sys/vm/drop_caches
    got=$(sha256sum "$part" | cut -d' ' -f1)
    [ "$got" = "$want" ] || die "讀回 sha256 不符：$got"
    say "SETBOOT_OK $part 讀回相符（原本 ${old%${old#????????????????}}…）"
}

cmd_setblk() {
    # 換卡上第 <4K 編號> 個 4 KiB 區塊（例如 vendor 的 init.tune_io.rc 那塊）。
    # <原本 sha256 前 8 碼> 可給多個（逗號分隔），目前內容不在其中就停；已經是新內容也直接回報。
    [ $# = 6 ] || die "用法：setblk <sdX> <確認碼> <block.bin> <sha256> <4K 編號> <原本 sha256 前 8 碼,...>"
    check_target "$1" "$2"
    blk=$3 want=$4 idx=$5 olds=$6
    file_sha_ok "$blk" "$want"
    [ "$(wc -c < "$blk")" = 4096 ] || die "$blk 不是 4096 bytes"
    case "$idx" in '' | *[!0-9]*) die "4K 編號要是數字" ;; esac
    cur=$(dd if="/dev/block/$dev" bs=4096 skip="$idx" count=1 2>/dev/null | sha256sum | cut -d' ' -f1)
    if [ "$cur" = "$want" ]; then say "SETBLK_OK 第 $idx 塊已經是 ${want%${want#????????}}，沒有寫"; return 0; fi
    case ",$olds," in *",${cur%${cur#????????}},"*) ;; *) die "第 $idx 塊目前是 ${cur%${cur#????????}}，不在預期的 $olds 裡" ;; esac
    say "第 $idx 塊：${cur%${cur#????????}} → ${want%${want#????????}}"
    dd if="$blk" of="/dev/block/$dev" bs=4096 seek="$idx" count=1 conv=notrunc,fsync 2>&1 | tail -n 1 || die "寫入失敗"
    sync; blockdev --flushbufs "/dev/block/$dev"; echo 3 > /proc/sys/vm/drop_caches
    got=$(dd if="/dev/block/$dev" bs=4096 skip="$idx" count=1 2>/dev/null | sha256sum | cut -d' ' -f1)
    [ "$got" = "$want" ] || die "讀回 sha256 不符：$got"
    say "SETBLK_OK 第 $idx 塊讀回相符"
}

case "${1:-}" in
    list) cmd_list ;;
    finish) shift; cmd_finish "$@" ;;
    write) shift; cmd_write "$@" ;;
    format) shift; cmd_format "$@" ;;
    setboot) shift; cmd_setboot "$@" ;;
    setblk) shift; cmd_setblk "$@" ;;
    *) die "用法：list | write <sdX> <確認碼> <img.gz> <manifest> | format <sdX> <確認碼> | setboot <sdX> <確認碼> <p7.img> <sha256> | setblk <sdX> <確認碼> <blk.bin> <sha256> <4K 編號> <原本前 8 碼,...>" ;;
esac
