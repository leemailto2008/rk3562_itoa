#!/bin/bash
# rk_mkbootcard — 在 RK3562 板子（Debian）上，用 USB 讀卡機把開機映像做成 TF 開機卡。
#
#   rk_mkbootcard list
#       列出 USB 讀卡機裡的卡與「確認碼」。唯讀。
#   rk_mkbootcard write --dev sdX --confirm <確認碼> [--image X.img.gz] [--grow half|full|none]
#                       [--keep-evdev] [--no-post]
#       寫入映像 -> 讀回比對 sha256 -> 後處理（備份 GPT 移到卡尾、擴充 rootfs、修正已知問題）。
#
# 映像放在 /opt/rk_bootcard/<名稱>.img.gz，旁邊要有 <名稱>_manifest.txt
# （image_bytes= / image_sha256= ，由 PC 端 fix_stage2_image.py package 產生）。
#
# 防呆：
#   - 只接受「USB、可卸除、有媒體」的 sdX；板載 eMMC (ff870000) 與板上 TF 卡槽 (ff880000) 一律拒絕。
#   - 不寫目前系統的開機碟；--confirm 必須等於 list 顯示的確認碼（裝置名-磁區數）。換裝置或換成不同容量的卡就失效；同容量的卡確認碼相同。
#   - 寫完一定讀回整份映像比對 sha256，不符就停，不做後處理。
#
# 注意：做好的卡和本機開機卡的分區名稱、PARTUUID 相同。卡留在讀卡機裡時最好不要重開這塊板子。
#       1.2 版起，做出來的卡 fstab 改用卡槽的 by-path，/oem 等分區不會再掛到讀卡機那張卡；
#       但 rootfs 仍靠 kernel 參數 root=PARTUUID 尋找，所以讀卡機留著卡開機仍有風險。
#       1.3 版起，做出來的卡會裝 /usr/local/sbin/rk_bootinfo（顯示 ADC 開機設定與這次從哪裡開機），
#       來源依序找 $IMG_DIR/rk_bootinfo、/usr/local/sbin/rk_bootinfo。
#       1.4 版起，/opt/rk_bootcard 有多個映像時一定要用 --image 指定（不再自動挑最新的檔案）。
set -u
set -o pipefail

VERSION="1.4 (2026-12-10)"
IMG_DIR="${RK_BOOTCARD_DIR:-/opt/rk_bootcard}"
LOG_DIR=/var/log/rk_mkbootcard
EMMC_CTRL=ff870000
SD_CTRL=ff880000
MAX_BYTES=$((256 * 1024 * 1024 * 1024))
MiB=1048576

say() { echo "[$(date +%H:%M:%S)] $*"; }
die() { echo "[ERR] $*" >&2; exit 1; }
sysattr() { cat "/sys/block/$1/$2" 2>/dev/null; }
token_of() { echo "$1-$(sysattr "$1" size)"; }

# 印出「為什麼不能當目標」；可以用就什麼都不印
target_problem() {
    local d=$1 path sz rootdev
    [[ $d =~ ^sd[a-z]+$ ]] || { echo "名稱要是 sdX（整顆裝置，不含 /dev/ 與分區號）"; return; }
    [ -b "/dev/$d" ] || { echo "/dev/$d 不存在"; return; }
    path=$(readlink -f "/sys/block/$d")
    case "$path" in *"$EMMC_CTRL"* | *"$SD_CTRL"*) echo "在板載 mmc 控制器上"; return ;; esac
    case "$path" in */usb*) ;; *) echo "不是 USB 裝置"; return ;; esac
    [ "$(sysattr "$d" removable)" = 1 ] || { echo "不是可卸除媒體（可能是 USB 硬碟）"; return; }
    sz=$(sysattr "$d" size)
    [ "${sz:-0}" -gt 0 ] || { echo "沒有媒體（讀卡機裡沒有卡）"; return; }
    [ $((sz * 512)) -le $MAX_BYTES ] || { echo "超過 256 GiB，不像 TF 卡"; return; }
    rootdev=$(basename "$(readlink -f "/sys/dev/block/$(mountpoint -d /)/..")")
    [ "$rootdev" != "$d" ] || { echo "是目前系統的開機碟"; return; }
}

unmount_all() {
    local d=$1 name mp
    while read -r name mp; do
        [ -n "$mp" ] || continue
        [ "$mp" != "/" ] || die "/dev/$name 掛在 /，拒絕"
        say "卸載 /dev/$name（$mp）"
        umount "/dev/$name" || die "卸載 /dev/$name 失敗"
    done < <(lsblk -nro NAME,MOUNTPOINT "/dev/$d")
    if lsblk -nro MOUNTPOINT "/dev/$d" | grep -q .; then die "/dev/$d 仍有分區掛載中"; fi
}

reread_parts() {
    partprobe "/dev/$1" 2>/dev/null || partx -u "/dev/$1" 2>/dev/null
    udevadm settle
    unmount_all "$1"
}

# 做好的卡和本機開機卡分區名稱相同，移除它的分區節點時 systemd 可能把本機的 /oem 等掛載一起停掉；這裡補回來
heal_host_mounts() {
    local mp missing=0
    for mp in $(awk '$1 ~ /^PARTLABEL=/ {print $2}' /etc/fstab); do
        mountpoint -q "$mp" || missing=1
    done
    if [ $missing = 1 ]; then
        say "本機有 fstab 掛載點被卸掉，執行 mount -a 補回"
        mount -a || say "[WARN] mount -a 有錯誤，請手動檢查"
    fi
}

# 收尾：卸載、把這張卡的分區節點從 kernel 拿掉（避免和本機同名分區混淆），確認真的拿乾淨才算完成
detach() {
    local d=$1 i
    for i in 1 2 3 4 5; do
        unmount_all "$d"
        partx -d "/dev/$d" 2>/dev/null
        udevadm settle
        [ "$(lsblk -nro NAME "/dev/$d" | wc -l)" = 1 ] && break
        sleep 1
    done
    [ "$(lsblk -nro NAME "/dev/$d" | wc -l)" = 1 ] || die "/dev/$d 的分區節點拿不掉（可能又被掛載），先不要拔卡"
    heal_host_mounts
}

cmd_list() {
    local d found=0 why
    echo "rk_mkbootcard $VERSION"
    for d in $(ls /sys/block | grep -E '^sd[a-z]+$'); do
        why=$(target_problem "$d")
        echo "------------------------------------------------------------"
        lsblk -o NAME,SIZE,TRAN,RM,VENDOR,MODEL,SERIAL,FSTYPE,PARTLABEL,MOUNTPOINT "/dev/$d"
        if [ -z "$why" ]; then
            found=1
            echo "=> 可用。確認碼： $(token_of "$d")"
        else
            echo "=> 不可用：$why"
        fi
    done
    [ $found = 1 ] || echo "沒有可用的 USB 讀卡機／卡。"
    echo "------------------------------------------------------------"
    echo "映像（$IMG_DIR）："
    ls -l "$IMG_DIR"/*.img.gz 2>/dev/null || echo "  （沒有映像）"
}

cmd_write() {
    local dev="" confirm="" img="" grow=half keep_evdev=0 post=1
    while [ $# -gt 0 ]; do
        case "$1" in
            --dev) dev=${2#/dev/}; shift 2 ;;
            --confirm) confirm=$2; shift 2 ;;
            --image) img=$2; shift 2 ;;
            --grow) grow=$2; shift 2 ;;
            --keep-evdev) keep_evdev=1; shift ;;
            --no-post) post=0; shift ;;
            *) die "不認得的參數：$1" ;;
        esac
    done
    [ "$(id -u)" = 0 ] || die "要用 root 執行"
    [ -n "$dev" ] || die "缺 --dev sdX"
    case "$grow" in half | full | none) ;; *) die "--grow 只能是 half / full / none" ;; esac

    local why; why=$(target_problem "$dev")
    [ -z "$why" ] || die "/dev/$dev 不能當目標：$why"
    local tok; tok=$(token_of "$dev")
    [ "$confirm" = "$tok" ] || die "確認碼不符。請先跑 list，再用 --confirm <確認碼>（目前這張卡是 $tok）"

    if [ -z "$img" ]; then
        # 1.4：不再自動挑「最新的檔案」（12-10 發現會挑到舊的 _sd25m）；只有一個映像時才自動用
        local n; n=$(ls "$IMG_DIR"/*.img.gz 2>/dev/null | wc -l)
        [ "$n" -le 1 ] || die "$IMG_DIR 裡有 $n 個映像，請用 --image 指定（目前 MYTEK 最終版用 stage2_debian11_sd_fixed.img.gz）"
        img=$(ls "$IMG_DIR"/*.img.gz 2>/dev/null | head -1)
    fi
    [ -f "$img" ] || die "找不到映像（$IMG_DIR/*.img.gz）"
    local man="${img%.img.gz}_manifest.txt"
    [ -f "$man" ] || die "找不到清單 $man"
    local raw sha
    raw=$(sed -n 's/^image_bytes=//p' "$man")
    sha=$(sed -n 's/^image_sha256=//p' "$man")
    [[ $raw =~ ^[0-9]+$ ]] && [[ $sha =~ ^[0-9a-f]{64}$ ]] || die "清單格式不對：$man"
    [ $((raw % MiB)) = 0 ] || die "映像大小不是 1 MiB 的整數倍：$raw"
    local total; total=$(sysattr "$dev" size)
    [ $((total * 512)) -ge "$raw" ] || die "卡太小：$((total * 512)) B < 映像 $raw B"

    mkdir -p "$LOG_DIR"
    local log="$LOG_DIR/$(date +%Y%m%d_%H%M%S)_$dev.log"
    exec > >(tee -a "$log") 2>&1
    say "rk_mkbootcard $VERSION  log=$log"
    say "目標 /dev/$dev（$tok）：$(lsblk -dno SIZE,VENDOR,MODEL,SERIAL "/dev/$dev" | tr -s ' ')"
    say "映像 $img（$((raw / MiB)) MiB，sha256 ${sha:0:16}…）  grow=$grow post=$post"

    # 這個系統有 usbmount：分區一出現就自動掛載，會和 fsck / resize2fs 搶，也會讓收尾拿不掉分區節點。
    # 製卡期間暫時遮蔽（--runtime 只寫 /run），結束時不論成敗都還原。
    systemctl mask --runtime usbmount@.service >/dev/null 2>&1
    trap 'systemctl unmask --runtime usbmount@.service >/dev/null 2>&1; systemctl reset-failed "usbmount@*" >/dev/null 2>&1' EXIT

    unmount_all "$dev"

    # ---- 1. 寫入 ----
    say "[1/4] 寫入映像…"
    local w0 prog rc t0=$SECONDS
    w0=$(awk '{print $7}' "/sys/block/$dev/stat")
    (while sleep 15; do
        say "      已寫 $((($(awk '{print $7}' "/sys/block/$dev/stat") - w0) * 512 / MiB)) / $((raw / MiB)) MiB"
    done) &
    prog=$!
    gunzip -c "$img" | dd of="/dev/$dev" bs=4M iflag=fullblock oflag=direct conv=fsync status=none
    rc=("${PIPESTATUS[@]}")
    kill $prog 2>/dev/null; wait $prog 2>/dev/null
    [ "${rc[0]}" = 0 ] && [ "${rc[1]}" = 0 ] || die "寫入失敗（gunzip=${rc[0]} dd=${rc[1]}）"
    sync; blockdev --flushbufs "/dev/$dev"
    say "      寫入完成，$((SECONDS - t0)) 秒"

    # ---- 2. 讀回比對 ----
    say "[2/4] 讀回 $((raw / MiB)) MiB 比對 sha256…"
    t0=$SECONDS
    local got
    got=$(dd if="/dev/$dev" bs=1M count=$((raw / MiB)) iflag=direct status=none | sha256sum | cut -d' ' -f1)
    [ "$got" = "$sha" ] || die "讀回 sha256 不符：$got（應為 $sha）。這張卡不可使用。"
    say "      VERIFY_OK（$((SECONDS - t0)) 秒）"

    if [ $post = 0 ]; then
        reread_parts "$dev"
        detach "$dev"
        say "BOOTCARD_OK（--no-post：未擴充、未修正）。可以拔卡。"
        return 0
    fi

    # ---- 3. 分區表 ----
    say "[3/4] 分區表：備份 GPT 移到卡尾，rootfs 擴充（$grow）"
    reread_parts "$dev"
    sgdisk -e "/dev/$dev" >/dev/null || die "sgdisk -e 失敗"
    local rn last_n
    rn=$(sgdisk -p "/dev/$dev" | awk '$1 ~ /^[0-9]+$/ && $NF == "rootfs" {print $1}')
    last_n=$(sgdisk -p "/dev/$dev" | awk '$1 ~ /^[0-9]+$/ && $2 + 0 > m {m = $2 + 0; n = $1} END {print n}')
    [ -n "$rn" ] || die "映像裡找不到名為 rootfs 的分區"
    local part="/dev/$dev$rn"
    if [ "$grow" != none ]; then
        [ "$rn" = "$last_n" ] || die "rootfs 不是最後一個分區，無法原地擴充"
        local info first oldend type uuid end
        info=$(sgdisk -i "$rn" "/dev/$dev")
        first=$(echo "$info" | sed -n 's/^First sector: \([0-9]*\).*/\1/p')
        oldend=$(echo "$info" | sed -n 's/^Last sector: \([0-9]*\).*/\1/p')
        type=$(echo "$info" | sed -n 's/^Partition GUID code: \([0-9A-Fa-f-]*\).*/\1/p')
        uuid=$(echo "$info" | sed -n 's/^Partition unique GUID: \([0-9A-Fa-f-]*\).*/\1/p')
        [ -n "$first" ] && [ -n "$oldend" ] && [ -n "$type" ] && [ -n "$uuid" ] || die "讀不到 rootfs 分區資訊"
        if [ "$grow" = full ]; then end=$(((total - 33) / 2048 * 2048 - 1)); else end=$((total / 2 / 2048 * 2048 - 1)); fi
        if [ "$end" -gt "$oldend" ]; then
            sgdisk -d "$rn" -n "$rn:$first:$end" -t "$rn:$type" -c "$rn:rootfs" -u "$rn:$uuid" "/dev/$dev" >/dev/null \
                || die "重建 rootfs 分區失敗"
            info=$(sgdisk -i "$rn" "/dev/$dev")
            echo "$info" | grep -qi "unique GUID: $uuid" && echo "$info" | grep -q "First sector: $first " \
                && echo "$info" | grep -q "Last sector: $end " || die "rootfs 分區寫入後檢查不符"
            say "      rootfs 分區 $first–$end（$(((end - first + 1) / 2048)) MiB），PARTUUID 不變"
        else
            say "      卡不夠大，rootfs 分區維持原樣"
        fi
    fi
    sgdisk -v "/dev/$dev" | grep -q "No problems found" || die "sgdisk -v 回報分區表有問題"
    reread_parts "$dev"
    [ -b "$part" ] || die "$part 沒出現"

    # ---- 4. 檔案系統 ----
    say "[4/4] rootfs：fsck、擴大檔案系統、修正已知問題"
    e2fsck -f -y "$part" >/dev/null 2>&1; rc=$?
    [ $rc -le 1 ] || die "e2fsck 失敗（rc=$rc）"
    resize2fs "$part" >/dev/null 2>&1 || die "resize2fs 失敗"
    local mnt; mnt=$(mktemp -d)
    mount "$part" "$mnt" || die "掛載 $part 失敗"
    if [ $keep_evdev = 0 ]; then
        # 沒接觸控螢幕時 evdev-rce 每 3 秒失敗重啟並寫 log；接上觸控螢幕後用 systemctl enable evdev-rce 開回來
        rm -f "$mnt/etc/systemd/system/multi-user.target.wants/evdev-rce.service"
    fi
    # fstab 的 PARTLABEL=xxx 改成板上 TF 卡槽的固定路徑 (by-path)。
    # 原因：每張開機卡的分區名稱都一樣，開機時 USB 讀卡機裡如果有另一張開機卡，
    # 用 PARTLABEL 會掛到讀卡機那張卡的 /oem、/userdata 等分區（2026-12-07 實際發生兩次）。
    local label num fixed=0
    for label in $(sed -n 's/^PARTLABEL=\([^[:space:]]*\)[[:space:]].*/\1/p' "$mnt/etc/fstab"); do
        num=$(sgdisk -p "/dev/$dev" | awk -v n="$label" '$1 ~ /^[0-9]+$/ && $NF == n {print $1}')
        [ -n "$num" ] || { say "[WARN] fstab 的 PARTLABEL=$label 在卡上找不到對應分區，保留原樣"; continue; }
        sed -i "s#^PARTLABEL=$label\([[:space:]]\)#/dev/disk/by-path/platform-$SD_CTRL.mmc-part$num\1#" "$mnt/etc/fstab"
        fixed=$((fixed + 1))
    done
    # 開機資訊指令：ADC 開機設定、BootROM／U-Boot／rootfs 各從哪裡來
    local bi bootinfo=no
    for bi in "$IMG_DIR/rk_bootinfo" /usr/local/sbin/rk_bootinfo; do [ -r "$bi" ] && break; bi=""; done
    if [ -n "$bi" ]; then
        mkdir -p "$mnt/usr/local/sbin" && install -m 0755 "$bi" "$mnt/usr/local/sbin/rk_bootinfo" && bootinfo=yes
        # 板子暱稱表（serial -> 暱稱），有就一起帶過去
        if [ -r /usr/local/etc/rk_boards ]; then
            mkdir -p "$mnt/usr/local/etc" && install -m 0644 /usr/local/etc/rk_boards "$mnt/usr/local/etc/rk_boards"
        fi
    else
        say "[WARN] 找不到 rk_bootinfo，卡上不裝"
    fi
    {
        echo "tool=rk_mkbootcard $VERSION"
        echo "made_at=$(date -Iseconds)"
        echo "made_on_cpu_serial=$(sed -n 's/^Serial[ \t]*: //p' /proc/cpuinfo)"
        echo "image=$(basename "$img")"
        echo "image_sha256=$sha"
        echo "grow=$grow"
        echo "evdev_rce=$([ $keep_evdev = 1 ] && echo kept || echo disabled)"
        echo "fstab_by_path=$fixed"
        echo "rk_bootinfo=$bootinfo"
    } > "$mnt/etc/rk_bootcard_info"
    local fsinfo; fsinfo=$(df -h --output=size,used,avail "$mnt" | tail -1 | tr -s ' ')
    umount "$mnt" || die "卸載 $mnt 失敗"
    rmdir "$mnt"
    sync; blockdev --flushbufs "/dev/$dev"
    say "      rootfs 容量/已用/可用 =$fsinfo"

    detach "$dev"
    say "BOOTCARD_OK  /dev/$dev 已完成，可以拔卡。（卡留在讀卡機時不要重開這塊板子）"
}

case "${1:-}" in
    list) cmd_list ;;
    write) shift; cmd_write "$@" ;;
    *) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
