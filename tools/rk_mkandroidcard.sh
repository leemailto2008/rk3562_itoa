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
set -u
set -o pipefail

say() { echo "[$(date +%H:%M:%S)] $*"; }
die() { echo "[$(date +%H:%M:%S)] ERR: $*"; exit 1; }

check_target() {
    dev=$1 tok=$2
    case "$dev" in sd[a-z]) ;; *) die "目標只能是 sdX（USB 讀卡機），收到 $dev" ;; esac
    [ -b "/dev/block/$dev" ] || die "沒有 /dev/block/$dev"
    real=$(readlink -f "/sys/block/$dev")
    case "$real" in */usb*) ;; *) die "/dev/block/$dev 不在 USB 上（$real）" ;; esac
    size=$(cat "/sys/block/$dev/size")
    [ "$size" -gt 0 ] || die "/dev/block/$dev 沒有媒體"
    [ "$dev-$size" = "$tok" ] || die "確認碼不符：目前這張是 $dev-$size"
    if grep -q "^/dev/block/$dev" /proc/mounts; then die "$dev 有分區正在掛載"; fi
    if grep -q "^/dev/block/vold/public" /proc/mounts; then die "vold 掛了外部儲存，先確認不是這張卡"; fi
}

cmd_list() {
    found=0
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
    say "FORMAT_OK $part（不 trim）。可以拔卡。"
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

case "${1:-}" in
    list) cmd_list ;;
    finish) shift; cmd_finish "$@" ;;
    write) shift; cmd_write "$@" ;;
    format) shift; cmd_format "$@" ;;
    *) die "用法：list | write <sdX> <確認碼> <img.gz> <manifest> | format <sdX> <確認碼>" ;;
esac
