#!/bin/bash
# rk_mkbootcard — 在 RK3562 板子（Debian）上，用 USB 讀卡機做 TF 開機卡，也能檢查、修復開機卡。
#
#   rk_mkbootcard list
#       列出 USB 讀卡機裡的卡與「確認碼」。唯讀。
#   rk_mkbootcard write --dev sdX --confirm <確認碼> [--image X.img.gz] [--grow half|full|none]
#                       [--keep-evdev] [--no-post] [--android]
#       寫入映像 -> 讀回比對 sha256 -> 後處理（備份 GPT 移到卡尾、擴充 rootfs、修正已知問題）。
#       --android（1.9）：Android 卡（build_android_sd_image.py 做的映像），後處理只有「備份 GPT 移到卡尾、
#       userdata 擴到卡尾」，不找 rootfs、不跑 e2fsck。必須同時給 --image。
#   rk_mkbootcard check --dev sdX [--image X.img.gz] [--quick]
#       唯讀檢查：分區表、開機區（IDB、uboot、boot）和映像比對、讀取測試、檔案系統。
#       最後一行是 CHECK_RESULT=OK | FIX | REMAKE，並印出建議的下一個指令。
#   rk_mkbootcard repair --dev sdX --confirm <確認碼> [--image X.img.gz] [--quick] [--allow-remake]
#       先做 check，再自動修：開機區從映像寫回、檔案系統 fsck。
#       需要整張重做（分區表不對、讀取錯誤、新開的卡）時，加 --allow-remake 才會接著做 write。
#   rk_mkbootcard setboot --dev sdX --confirm <確認碼> --boot <boot 分區檔>
#       只換 boot 分區（例如 $IMG_DIR/uhs/boot_uhs_100m.bin），寫完讀回比對；還原用 boot_std.bin。
#   rk_mkbootcard setuboot --dev sdX --confirm <確認碼> --uboot <uboot 分區檔>
#       只換 uboot 分區（例如 $IMG_DIR/uboot/uboot_delay3_cdfix.img），寫完讀回比對；還原用 uboot_delay3.img。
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
#       1.5 版起，有 check / repair。沒給 --image 時，優先用卡上 /etc/rk_bootcard_info 記錄的映像。
#       1.6 版起，有 setboot；check 把 $IMG_DIR/uhs/SHA256SUMS 裡的 boot 當成已知變體（不算錯）。
#       1.7 版起，做出來的卡也裝 /usr/local/sbin/rk_emmc（Config8 時讓 Linux 唯讀看到 eMMC），
#       來源依序找 $IMG_DIR/rk_emmc、/usr/local/sbin/rk_emmc。
#       1.8 版起，有 setuboot（只換 uboot 分區）；check 把 $IMG_DIR/uboot/SHA256SUMS 裡的 uboot 當成已知變體。
set -u
set -o pipefail

VERSION="1.9 (2026-12-17)"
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
    local dev="" confirm="" img="" grow=half keep_evdev=0 post=1 android=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --dev) dev=${2#/dev/}; shift 2 ;;
            --confirm) confirm=$2; shift 2 ;;
            --image) img=$2; shift 2 ;;
            --grow) grow=$2; shift 2 ;;
            --keep-evdev) keep_evdev=1; shift ;;
            --no-post) post=0; shift ;;
            --android) android=1; shift ;;
            *) die "不認得的參數：$1" ;;
        esac
    done
    [ "$(id -u)" = 0 ] || die "要用 root 執行"
    [ -n "$dev" ] || die "缺 --dev sdX"
    [ $android = 0 ] || [ -n "$img" ] || die "--android 要同時用 --image 指定 Android 映像"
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

    if [ $android = 1 ]; then
        # Android 卡：只搬備份 GPT、把最後一個分區 userdata 擴到卡尾（名稱、type、unique GUID 不變）。
        # userdata 開頭在映像裡是全 0，Android 第一次開機看到沒有 f2fs 會自己格式化（fstab 有 formattable）。
        say "[3/3] 分區表（Android）：備份 GPT 移到卡尾，userdata 擴到卡尾"
        reread_parts "$dev"
        sgdisk -e "/dev/$dev" >/dev/null || die "sgdisk -e 失敗"
        local un last_n info first type uuid end
        un=$(sgdisk -p "/dev/$dev" | awk '$1 ~ /^[0-9]+$/ && $NF == "userdata" {print $1}')
        last_n=$(sgdisk -p "/dev/$dev" | awk '$1 ~ /^[0-9]+$/ && $2 + 0 > m {m = $2 + 0; n = $1} END {print n}')
        [ -n "$un" ] && [ "$un" = "$last_n" ] || die "userdata 不是最後一個分區（userdata=$un 最後=$last_n）"
        info=$(sgdisk -i "$un" "/dev/$dev")
        first=$(echo "$info" | sed -n 's/^First sector: \([0-9]*\).*/\1/p')
        type=$(echo "$info" | sed -n 's/^Partition GUID code: \([0-9A-Fa-f-]*\).*/\1/p')
        uuid=$(echo "$info" | sed -n 's/^Partition unique GUID: \([0-9A-Fa-f-]*\).*/\1/p')
        [ -n "$first" ] && [ -n "$type" ] && [ -n "$uuid" ] || die "讀不到 userdata 分區資訊"
        end=$(((total - 34) / 2048 * 2048 - 1))
        sgdisk -d "$un" -n "$un:$first:$end" -t "$un:$type" -c "$un:userdata" -u "$un:$uuid" "/dev/$dev" >/dev/null \
            || die "重建 userdata 分區失敗"
        info=$(sgdisk -i "$un" "/dev/$dev")
        echo "$info" | grep -qi "unique GUID: $uuid" && echo "$info" | grep -q "First sector: $first " \
            && echo "$info" | grep -q "Last sector: $end " || die "userdata 分區寫入後檢查不符"
        sgdisk -v "/dev/$dev" | grep -q "No problems found" || die "sgdisk -v 回報分區表有問題"
        say "      userdata $first–$end（$(((end - first + 1) / 2048)) MiB）"
        reread_parts "$dev"
        detach "$dev"
        say "BOOTCARD_OK（Android）/dev/$dev 已完成，可以拔卡。（卡留在讀卡機時不要重開這塊板子）"
        return 0
    fi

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
    # Config8 時切 eMMC 腳位、唯讀看 eMMC 的指令
    local ei emmctool=no
    for ei in "$IMG_DIR/rk_emmc" /usr/local/sbin/rk_emmc; do [ -r "$ei" ] && break; ei=""; done
    if [ -n "$ei" ]; then
        mkdir -p "$mnt/usr/local/sbin" && install -m 0755 "$ei" "$mnt/usr/local/sbin/rk_emmc" && emmctool=yes
    else
        say "[WARN] 找不到 rk_emmc，卡上不裝"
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
        echo "rk_emmc=$emmctool"
    } > "$mnt/etc/rk_bootcard_info"
    local fsinfo; fsinfo=$(df -h --output=size,used,avail "$mnt" | tail -1 | tr -s ' ')
    umount "$mnt" || die "卸載 $mnt 失敗"
    rmdir "$mnt"
    sync; blockdev --flushbufs "/dev/$dev"
    say "      rootfs 容量/已用/可用 =$fsinfo"

    detach "$dev"
    say "BOOTCARD_OK  /dev/$dev 已完成，可以拔卡。（卡留在讀卡機時不要重開這塊板子）"
}

# ======== 1.5：檢查（唯讀）與修復 ========
# 只拿「使用中不會改變」的區域和映像比對 sha256：開機程式 IDB（第 64 磁區到第一個分區前），
# 以及名為 uboot / trust / boot / resource / recovery 的分區。
# misc、gzpeite、logo、oem、userdata、rootfs 使用中會寫入，改用檔案系統檢查。
CMP_NAMES=" uboot trust boot resource recovery "
SHM_HEAD=""
MASKED_BY_US=0
REF_PARTS=()    # "編號 名稱 起點 終點"（映像的 GPT）
REF_REGIONS=()  # "名稱 起點 磁區數"（要比對的區域）

cleanup() {
    [ -z "$SHM_HEAD" ] || rm -f "$SHM_HEAD"
    if [ $MASKED_BY_US = 1 ]; then
        systemctl unmask --runtime usbmount@.service >/dev/null 2>&1
        systemctl reset-failed "usbmount@*" >/dev/null 2>&1
    fi
}

u64() { od -An -t u8 -j "$2" -N 8 "$1" | tr -d ' '; }
u32() { od -An -t u4 -j "$2" -N 4 "$1" | tr -d ' '; }

# 遮蔽 usbmount（別人已經遮蔽就不動，結束時也不解除）、重讀分區表
prep_card() {
    if [ ! -e /run/systemd/system/usbmount@.service ]; then
        systemctl mask --runtime usbmount@.service >/dev/null 2>&1 && MASKED_BY_US=1
    fi
    trap cleanup EXIT
    # 1.6：先讓 kernel 自己重掃分區表（BLKRRPART），這樣 uevent 才有 PARTNAME。
    # partprobe／partx 用 BLKPG 加回來的分區節點沒有 PARTNAME（12-14 卡 2 製卡後 check 讀不到紀錄）。
    blockdev --rereadpt "/dev/$1" 2>/dev/null || partprobe "/dev/$1" 2>/dev/null || partx -u "/dev/$1" 2>/dev/null
    udevadm settle
}

# 分區的 GPT 名稱：先看 uevent 的 PARTNAME，沒有就用 blkid 直接讀 GPT
part_name() {
    local n
    n=$(sed -n 's/^PARTNAME=//p' "/sys/class/block/$1/uevent" 2>/dev/null)
    [ -n "$n" ] || n=$(blkid -p -o value -s PART_ENTRY_NAME "/dev/$1" 2>/dev/null)
    echo "$n"
}

# 卡上名為 rootfs 的分區
card_rootfs() {
    local p
    for p in /sys/block/"$1"/"$1"*; do
        [ -r "$p/uevent" ] || continue
        [ "$(part_name "${p##*/}")" = rootfs ] && { echo "/dev/${p##*/}"; return 0; }
    done
    return 1
}

# 卡上的製卡紀錄（debugfs 預設唯讀開啟）
card_info() {
    local r
    r=$(card_rootfs "$1") || return 1
    debugfs -R "cat /etc/rk_bootcard_info" "$r" 2>/dev/null
}

# 卡上第 N 個分區：「起點 磁區數 名稱」
card_part() {
    local p="/sys/block/$1/$1$2"
    [ -r "$p/start" ] || return 1
    echo "$(cat "$p/start") $(cat "$p/size") $(part_name "$1$2")"
}

# 映像：--image 指定的 > 卡上紀錄的映像（在 $IMG_DIR 裡才算）> $IMG_DIR 只有一個映像時用那一個
pick_image() {
    local img=$1 hint=${2:-} n
    if [ -z "$img" ] && [ -n "$hint" ] && [ -f "$IMG_DIR/$hint" ]; then img="$IMG_DIR/$hint"; fi
    if [ -z "$img" ]; then
        n=$(ls "$IMG_DIR"/*.img.gz 2>/dev/null | wc -l)
        [ "$n" -le 1 ] || { echo "[ERR] $IMG_DIR 裡有 $n 個映像，卡上也沒有紀錄，請用 --image 指定（目前 MYTEK 最終版用 stage2_debian11_sd_fixed.img.gz）" >&2; return 1; }
        img=$(ls "$IMG_DIR"/*.img.gz 2>/dev/null | head -1)
    fi
    [ -f "$img" ] || { echo "[ERR] 找不到映像 $img" >&2; return 1; }
    echo "$img"
}

# 解析映像的 GPT，填 REF_PARTS / REF_REGIONS；映像開頭（到最後一個要比對的分區）放到 /dev/shm
build_ref() {
    local img=$1 gpt="/dev/shm/rk_gpt_$$.bin" elba n esz i off first last name minfirst=0 maxend=0
    { gunzip -c "$img" 2>/dev/null || true; } | head -c $((2 * MiB)) > "$gpt"
    [ "$(dd if="$gpt" bs=1 skip=512 count=8 status=none)" = "EFI PART" ] || { rm -f "$gpt"; die "映像開頭沒有 GPT：$img"; }
    elba=$(u64 "$gpt" 584); n=$(u32 "$gpt" 592); esz=$(u32 "$gpt" 596)
    REF_PARTS=(); REF_REGIONS=()
    for ((i = 0; i < n && i < 128; i++)); do
        off=$((elba * 512 + i * esz))
        [ $((off + esz)) -le $((2 * MiB)) ] || break
        first=$(u64 "$gpt" $((off + 32)))
        [ "${first:-0}" -gt 0 ] || continue
        last=$(u64 "$gpt" $((off + 40)))
        name=$(dd if="$gpt" bs=1 skip=$((off + 56)) count=72 status=none | tr -d '\0')
        REF_PARTS+=("$((i + 1)) $name $first $last")
        if [ $minfirst = 0 ] || [ "$first" -lt $minfirst ]; then minfirst=$first; fi
        case "$CMP_NAMES" in
            *" $name "*)
                REF_REGIONS+=("$name $first $((last - first + 1))")
                [ "$last" -le $maxend ] || maxend=$last
                ;;
        esac
    done
    rm -f "$gpt"
    [ ${#REF_PARTS[@]} -gt 0 ] || die "映像的 GPT 裡沒有分區"
    REF_REGIONS=("idb 64 $((minfirst - 64))" "${REF_REGIONS[@]}")
    [ $maxend -ge $minfirst ] || maxend=$((minfirst - 1))
    SHM_HEAD="/dev/shm/rk_ref_$$.bin"
    { gunzip -c "$img" 2>/dev/null || true; } | head -c $(((maxend + 1) * 512)) > "$SHM_HEAD"
    [ "$(stat -c %s "$SHM_HEAD")" = $(((maxend + 1) * 512)) ] || die "從映像取出開頭失敗"
}

# 區域的 sha256：檔案或裝置、起點磁區、磁區數；讀不到就印 ERR
region_sha() {
    local f=$1 s=$2 c=$3 fl=skip_bytes,count_bytes out
    [ -b "$f" ] && fl="$fl,direct"
    out=$(dd if="$f" bs=1M iflag=$fl skip=$((s * 512)) count=$((c * 512)) status=none | sha256sum) || { echo ERR; return 1; }
    echo "${out%% *}"
}

# 檢查核心。結果放在 R_LAYOUT（ok/bad）、R_READ（ok/err/skip）、R_BADREG、R_BADFS、R_RESULT（OK/FIX/REMAKE）
do_check() {
    local dev=$1 img=$2 quick=$3
    local item num name first last s c ref got cs csz cname p fs rc
    R_LAYOUT=ok; R_READ=ok; R_BADREG=(); R_BADFS=(); R_RESULT=OK

    say "[1/4] 分區表（和映像比對）"
    for item in "${REF_PARTS[@]}"; do
        read -r num name first last <<< "$item"
        if ! read -r cs csz cname < <(card_part "$dev" "$num"); then
            say "      p$num $name：卡上沒有這個分區"; R_LAYOUT=bad; continue
        fi
        if [ "$cs" != "$first" ] || [ "$cname" != "$name" ]; then
            say "      p$num：卡上是 $cname 起點 $cs，映像是 $name 起點 $first"; R_LAYOUT=bad
        elif [ "$name" = rootfs ]; then
            [ $((cs + csz - 1)) -ge "$last" ] || { say "      p$num rootfs 比映像小"; R_LAYOUT=bad; }
        elif [ "$csz" != $((last - first + 1)) ]; then
            say "      p$num $name 大小 $csz，映像是 $((last - first + 1))"; R_LAYOUT=bad
        fi
    done
    say "      分區表：$([ $R_LAYOUT = ok ] && echo OK || echo 不對)（${#REF_PARTS[@]} 個分區）"

    say "[2/4] 開機區（和映像比對 sha256）"
    for item in "${REF_REGIONS[@]}"; do
        read -r name s c <<< "$item"
        ref=$(region_sha "$SHM_HEAD" "$s" "$c")
        got=$(region_sha "/dev/$dev" "$s" "$c")
        [ "$got" != ERR ] || R_READ=err
        if [ "$got" = "$ref" ]; then
            say "      $name（第 $s 磁區起 $c 個）OK  ${ref:0:16}"
        elif [ "$name" = boot ] && [ -r "$IMG_DIR/uhs/SHA256SUMS" ] && grep -q "^$got " "$IMG_DIR/uhs/SHA256SUMS"; then
            # 1.6：已知的 boot 變體（例如 UHS 版），不算錯
            say "      $name（第 $s 磁區起 $c 個）是已知變體 $(grep "^$got " "$IMG_DIR/uhs/SHA256SUMS" | awk '{print $2}')  ${got:0:16}"
        elif [ "$name" = uboot ] && [ -r "$IMG_DIR/uboot/SHA256SUMS" ] && grep -q "^$got " "$IMG_DIR/uboot/SHA256SUMS"; then
            # 1.8：已知的 uboot 變體（例如 cd-gpios 版），不算錯
            say "      $name（第 $s 磁區起 $c 個）是已知變體 $(grep "^$got " "$IMG_DIR/uboot/SHA256SUMS" | awk '{print $2}')  ${got:0:16}"
        else
            say "      $name（第 $s 磁區起 $c 個）不符  卡 ${got:0:16} ／ 映像 ${ref:0:16}"
            R_BADREG+=("$item")
        fi
    done

    if [ "$quick" = 1 ]; then
        say "[3/4] 讀取測試：略過（--quick）"
        [ $R_READ = err ] || R_READ=skip
    else
        local raw mib e0 e1 r0 prog t0=$SECONDS
        raw=$(sed -n 's/^image_bytes=//p' "${img%.img.gz}_manifest.txt" 2>/dev/null)
        [[ ${raw:-} =~ ^[0-9]+$ ]] || raw=$((last * 512))
        mib=$((raw / MiB))
        say "[3/4] 讀取測試：從頭讀 $mib MiB（映像範圍），約 $((mib / 20 / 60 + 1)) 分鐘"
        e0=$(dmesg | grep -c "I/O error, dev $dev")
        r0=$(awk '{print $3}' "/sys/block/$dev/stat")
        (while sleep 15; do
            say "      已讀 $((($(awk '{print $3}' "/sys/block/$dev/stat") - r0) * 512 / MiB)) / $mib MiB"
        done) &
        prog=$!
        dd if="/dev/$dev" of=/dev/null bs=4M count=$((mib / 4)) iflag=direct status=none; rc=$?
        kill $prog 2>/dev/null; wait $prog 2>/dev/null
        e1=$(dmesg | grep -c "I/O error, dev $dev")
        if [ $rc = 0 ] && [ "$e1" = "$e0" ]; then
            say "      讀取 OK（$((SECONDS - t0)) 秒，0 個 I/O 錯誤）"
        else
            say "      讀取有錯誤：dd rc=$rc，kernel I/O 錯誤 $((e1 - e0)) 筆"; R_READ=err
        fi
    fi

    say "[4/4] 檔案系統（唯讀檢查）"
    for item in "${REF_PARTS[@]}"; do
        read -r num name first last <<< "$item"
        p="/dev/$dev$num"
        [ -b "$p" ] || continue
        fs=$(blkid -o value -s TYPE "$p" 2>/dev/null)
        case "$fs" in
            ext2 | ext3 | ext4)
                if dumpe2fs -h "$p" 2>/dev/null | grep -q "^Filesystem features:.*needs_recovery"; then
                    say "      p$num $name $fs：沒有正常卸載（journal 要重播），要修"; R_BADFS+=("$num $name $fs"); continue
                fi
                e2fsck -fn "$p" >/dev/null 2>&1; rc=$?
                if [ $rc = 0 ]; then say "      p$num $name $fs OK"
                else say "      p$num $name $fs：有錯誤（e2fsck -fn rc=$rc），要修"; R_BADFS+=("$num $name $fs"); fi
                ;;
            vfat)
                if ! command -v fsck.vfat >/dev/null 2>&1; then say "      p$num $name vfat：沒有 fsck.vfat，略過"; continue; fi
                fsck.vfat -n "$p" >/dev/null 2>&1; rc=$?
                if [ $rc = 0 ]; then say "      p$num $name vfat OK"
                else say "      p$num $name vfat：有錯誤或沒有正常卸載（rc=$rc），要修"; R_BADFS+=("$num $name vfat"); fi
                ;;
            "") ;;  # 原始資料分區（uboot、misc、boot）
            *) say "      p$num $name $fs：這種檔案系統不檢查" ;;
        esac
    done

    if [ $R_LAYOUT = bad ] || [ $R_READ = err ]; then R_RESULT=REMAKE
    elif [ ${#R_BADREG[@]} -gt 0 ] || [ ${#R_BADFS[@]} -gt 0 ]; then R_RESULT=FIX
    else R_RESULT=OK; fi
}

# check / repair 共用的開頭：參數檢查、log、遮蔽 usbmount、讀卡上紀錄、選映像、建參考
CK_DEV=""; CK_IMG=""
begin_card_job() {
    local job=$1 dev=$2 img=$3 info hint
    [ "$(id -u)" = 0 ] || die "要用 root 執行"
    [ -n "$dev" ] || die "缺 --dev sdX"
    local why; why=$(target_problem "$dev")
    [ -z "$why" ] || die "/dev/$dev 不能當目標：$why"
    mkdir -p "$LOG_DIR"
    local log="$LOG_DIR/$(date +%Y%m%d_%H%M%S)_${job}_$dev.log"
    exec > >(tee -a "$log") 2>&1
    say "rk_mkbootcard $VERSION $job  log=$log"
    say "目標 /dev/$dev（$(token_of "$dev")）：$(lsblk -dno SIZE,VENDOR,MODEL "/dev/$dev" | tr -s ' ')"
    prep_card "$dev"
    info=$(card_info "$dev")
    if [ -n "$info" ]; then
        say "卡上的製卡紀錄：$(echo "$info" | grep -E '^(made_at|image|card_label)=' | tr '\n' ' ')"
        hint=$(echo "$info" | sed -n 's/^image=//p' | tail -n 1)
    else
        say "卡上沒有製卡紀錄（沒有 rootfs 分區，或沒有 /etc/rk_bootcard_info）"; hint=""
    fi
    img=$(pick_image "$img" "$hint") || exit 1
    say "參考映像 $img"
    build_ref "$img"
    CK_DEV=$dev; CK_IMG=$img
}

cmd_check() {
    local dev="" img="" quick=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --dev) dev=${2#/dev/}; shift 2 ;;
            --image) img=$2; shift 2 ;;
            --quick) quick=1; shift ;;
            *) die "不認得的參數：$1" ;;
        esac
    done
    begin_card_job check "$dev" "$img"
    dev=$CK_DEV; img=$CK_IMG
    if lsblk -nro MOUNTPOINT "/dev/$dev" | grep -q .; then
        die "/dev/$dev 有分區掛載中。check 是唯讀的，不會幫你卸載；要修請用 repair（會先卸載）"
    fi
    do_check "$dev" "$img" "$quick"
    detach "$dev"
    local tok; tok=$(token_of "$dev")
    case $R_RESULT in
        OK) say "結果：卡上資料正常。開不了機的話，先檢查卡有沒有插好、壓到底。" ;;
        FIX) say "結果：要修：${#R_BADREG[@]} 個開機區不符、${#R_BADFS[@]} 個檔案系統要修。"
             say "修復指令：rk_mkbootcard repair --dev $dev --confirm $tok --image $img" ;;
        REMAKE) say "結果：要整張重做（分區表 $R_LAYOUT、讀取 $R_READ）。卡上資料會全部清掉。"
             say "重做指令：rk_mkbootcard repair --dev $dev --confirm $tok --image $img --allow-remake" ;;
    esac
    echo "CHECK_RESULT=$R_RESULT"
}

cmd_repair() {
    local dev="" confirm="" img="" quick=0 remake=0 item name s c num fs p rc
    while [ $# -gt 0 ]; do
        case "$1" in
            --dev) dev=${2#/dev/}; shift 2 ;;
            --confirm) confirm=$2; shift 2 ;;
            --image) img=$2; shift 2 ;;
            --quick) quick=1; shift ;;
            --allow-remake) remake=1; shift ;;
            *) die "不認得的參數：$1" ;;
        esac
    done
    [ -n "$dev" ] || die "缺 --dev sdX"
    local tok; tok=$(token_of "$dev")
    [ "$confirm" = "$tok" ] || die "確認碼不符。請先跑 list，再用 --confirm <確認碼>（目前這張卡是 $tok）"
    begin_card_job repair "$dev" "$img"
    dev=$CK_DEV; img=$CK_IMG
    unmount_all "$dev"
    do_check "$dev" "$img" "$quick"

    case $R_RESULT in
        OK)
            detach "$dev"
            say "REPAIR_OK  不用修，卡上資料正常。可以拔卡。"
            return 0 ;;
        REMAKE)
            if [ $remake = 0 ]; then
                detach "$dev"
                die "要整張重做（分區表 $R_LAYOUT、讀取 $R_READ）。確定要的話加 --allow-remake（卡上資料會全部清掉）"
            fi
            say "要整張重做 → 改跑 write（同一個確認碼、同一個映像）"
            cleanup; trap - EXIT
            exec "$0" write --dev "$dev" --confirm "$confirm" --image "$img" ;;
    esac

    for item in "${R_BADREG[@]}"; do
        read -r name s c <<< "$item"
        say "寫回 $name（第 $s 磁區起 $c 個）…"
        dd if="$SHM_HEAD" of="/dev/$dev" bs=1M iflag=skip_bytes,count_bytes oflag=seek_bytes,direct \
            skip=$((s * 512)) seek=$((s * 512)) count=$((c * 512)) conv=fsync status=none || die "寫入 $name 失敗"
        [ "$(region_sha "/dev/$dev" "$s" "$c")" = "$(region_sha "$SHM_HEAD" "$s" "$c")" ] \
            || die "$name 寫完讀回不符，這張卡可能有問題"
        say "      $name 寫回，讀回比對 OK"
    done
    for item in "${R_BADFS[@]}"; do
        read -r num name fs <<< "$item"
        p="/dev/$dev$num"
        say "修 p$num $name（$fs）…"
        case "$fs" in
            ext*)
                e2fsck -fy "$p" 2>&1 | tail -n 3; rc=${PIPESTATUS[0]}
                [ "$rc" -lt 4 ] || die "e2fsck $p 修不好（rc=$rc），要整張重做"
                e2fsck -fn "$p" >/dev/null 2>&1 || die "$p 修完再檢查還有錯誤，要整張重做" ;;
            vfat)
                fsck.vfat -a "$p" 2>&1 | tail -n 3; rc=${PIPESTATUS[0]}
                [ "$rc" -le 1 ] || die "fsck.vfat $p 失敗（rc=$rc）"
                fsck.vfat -n "$p" >/dev/null 2>&1 || die "$p 修完再檢查還有錯誤" ;;
        esac
        say "      p$num $name 修好，再檢查 OK"
    done
    sync; blockdev --flushbufs "/dev/$dev"
    detach "$dev"
    say "REPAIR_OK  /dev/$dev 修好了（開機區 ${#R_BADREG[@]} 個、檔案系統 ${#R_BADFS[@]} 個）。可以拔卡。"
}

# ======== 1.6：換 boot 分區（例如 UHS 版）；1.8：同一套流程也換 uboot 分區 ========
# set_partition <分區名 boot|uboot> <指令名> <還原檔> <參數…>
set_partition() {
    local pname=$1 cmd=$2 restore=$3; shift 3
    local dev="" confirm="" file="" part got want tag
    tag=$(echo "$cmd" | tr a-z A-Z)
    while [ $# -gt 0 ]; do
        case "$1" in
            --dev) dev=${2#/dev/}; shift 2 ;;
            --confirm) confirm=$2; shift 2 ;;
            --boot|--uboot) file=$2; shift 2 ;;
            *) die "不認得的參數：$1" ;;
        esac
    done
    [ "$(id -u)" = 0 ] || die "要用 root 執行"
    [ -n "$dev" ] && [ -n "$file" ] || die "用法：$cmd --dev sdX --confirm <確認碼> --$pname <$pname 分區檔>"
    local why; why=$(target_problem "$dev")
    [ -z "$why" ] || die "/dev/$dev 不能當目標：$why"
    local tok; tok=$(token_of "$dev")
    [ "$confirm" = "$tok" ] || die "確認碼不符（目前這張卡是 $tok）"
    [ -f "$file" ] || die "找不到 $file"
    want=$(sha256sum "$file" | cut -c1-64)
    if [ -r "$(dirname "$file")/SHA256SUMS" ]; then
        grep -q "^$want  $(basename "$file")$" "$(dirname "$file")/SHA256SUMS" || die "$file 的 sha256 和旁邊 SHA256SUMS 記的不同"
    fi
    [ "$(head -c 4 "$file" | od -An -tx1 | tr -d ' ')" = d00dfeed ] || die "$file 開頭不是 FIT（d00dfeed）"
    if [ "$pname" = uboot ]; then
        # Rockchip uboot.img：同一份 FIT 放兩次（0 和 2 MiB），兩份要一樣
        [ "$(stat -c %s "$file")" = $((4 * MiB)) ] || die "$file 不是 4 MiB"
        cmp -s <(head -c $((2 * MiB)) "$file") <(tail -c $((2 * MiB)) "$file") || die "$file 前後兩份 FIT 不一樣"
    fi
    mkdir -p "$LOG_DIR"
    local log="$LOG_DIR/$(date +%Y%m%d_%H%M%S)_${cmd}_$dev.log"
    exec > >(tee -a "$log") 2>&1
    say "rk_mkbootcard $VERSION $cmd  log=$log"
    say "目標 /dev/$dev（$tok）：$(lsblk -dno SIZE,VENDOR,MODEL "/dev/$dev" | tr -s ' ')；新 $pname：$file（sha256 ${want:0:16}…）"
    prep_card "$dev"
    part=$(for p in /sys/block/"$dev"/"$dev"*; do
        [ "$(part_name "${p##*/}")" = "$pname" ] && echo "${p##*/}"; done | head -n 1)
    [ -n "$part" ] || die "卡上找不到名為 $pname 的分區（這張卡還沒做成開機卡？）"
    [ $(($(cat /sys/block/"$dev"/"$part"/size) * 512)) = "$(stat -c %s "$file")" ] || die "$pname 分區大小和檔案大小不同"
    unmount_all "$dev"
    got=$(dd if="/dev/$part" bs=1M iflag=direct status=none | sha256sum | cut -c1-64)
    if [ "$got" = "$want" ]; then
        detach "$dev"
        say "${tag}_OK  $pname 分區已經是這一版，沒有寫入。"
        return 0
    fi
    say "目前 $pname sha256 ${got:0:16}…（還原：$cmd --$pname $restore）"
    dd if="$file" of="/dev/$part" bs=1M oflag=direct conv=fsync status=none || die "寫入 /dev/$part 失敗"
    got=$(dd if="/dev/$part" bs=1M iflag=direct status=none | sha256sum | cut -c1-64)
    [ "$got" = "$want" ] || die "寫完讀回 sha256 不符：$got"
    sync; blockdev --flushbufs "/dev/$dev"
    detach "$dev"
    say "${tag}_OK  /dev/$part 已換成 $(basename "$file")，讀回比對相符。可以拔卡。"
}

cmd_setboot() { set_partition boot setboot "$IMG_DIR/uhs/boot_std.bin" "$@"; }
cmd_setuboot() { set_partition uboot setuboot "$IMG_DIR/uboot/uboot_delay3.img" "$@"; }

case "${1:-}" in
    list) cmd_list ;;
    write) shift; cmd_write "$@" ;;
    check) shift; cmd_check "$@" ;;
    repair) shift; cmd_repair "$@" ;;
    setboot) shift; cmd_setboot "$@" ;;
    setuboot) shift; cmd_setuboot "$@" ;;
    *) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
