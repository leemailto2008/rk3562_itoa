#!/system/bin/sh
# wk_claude/tools/rk_sdwrite.sh
# RK3562 板上寫 TF 卡工具（Android root shell / Debian 皆可，POSIX sh + toybox/busybox）
#
# 安全原則：
#   - 只寫 SDMMC0 控制器 (ff880000) 上、type=SD 的卡；eMMC 控制器 (ff870000) 一律拒絕。
#   - 每次寫入前都要 --confirm <卡名>:<sector數>，且必須與實卡一致（由 Andrew 確認後才給）。
#   - 寫入前自動卸載該卡所有掛載；若仍有掛載（例如正從這張卡開機）就中止。
#   - 寫完自動 drop cache 後讀回比對 sha256。
#   - Android mksh 只有 32 位元整數運算：位元組數一律交給 awk / toybox 處理。
#
# 用法：
#   rk_sdwrite.sh info
#   rk_sdwrite.sh write  --confirm SD32G:62333952 --img /data/local/tmp/x.img [--sha256 H]
#   rk_sdwrite.sh write  --confirm SD32G:62333952 --img /data/local/tmp/x.img.gz --gz --bytes N --sha256 H
#   nc -l -p 5000 </dev/null | rk_sdwrite.sh write --confirm SD32G:62333952 --img - --gz --bytes N --sha256 H
#        （--img - = 從 stdin 串流寫入，不落地；--bytes/--sha256 必給）
#   rk_sdwrite.sh verify --bytes N --sha256 H
#   rk_sdwrite.sh sdboot-off --confirm SD32G:62333952   # 備份並清除 SD 上的 U-Boot 區 → 下次開機 SPL 退回 eMMC(Android)
#   rk_sdwrite.sh sdboot-on  --confirm SD32G:62333952 --img <sdboot-off 產生的備份檔>

SD_HOST=ff880000
EMMC_HOST=ff870000
BS=4194304
UBOOT_LBA=16384      # 0x4000
UBOOT_SECTORS=8192   # 4 MiB：涵蓋 0x4000 與 0x5000 兩份 FIT
# 預設工作目錄 = 腳本所在目錄（Android 上放 tmpfs，如 /dev/rk；Debian 上在 SD rootfs）；不預設寫 eMMC 的 /data
WORKDIR=${RK_SDWRITE_DIR:-$(cd "$(dirname "$0")" && pwd)}

log() { echo "[rk_sdwrite] $*"; }
die() { echo "[rk_sdwrite][ERR] $*" >&2; exit 1; }

need() { for t in "$@"; do command -v "$t" >/dev/null 2>&1 || die "缺少工具: $t"; done; }

# $1 = 控制器位址 → 輸出 mmcblkN（整顆磁碟，排除 boot0/boot1/rpmb）
dev_of_host() {
    for b in /sys/block/mmcblk*; do
        [ -e "$b/device" ] || continue
        n=${b##*/}
        case "$n" in *boot*|*rpmb*) continue ;; esac
        p=$(readlink -f "$b/device")
        case "$p" in *"$1"*) echo "$n" ;; esac
    done
}

devnode() { if [ -b "/dev/block/$1" ]; then echo "/dev/block/$1"; else echo "/dev/$1"; fi; }

info() {
    for b in /sys/block/mmcblk*; do
        n=${b##*/}
        case "$n" in *boot*|*rpmb*) continue ;; esac
        [ -e "$b/device" ] || continue
        echo "$n type=$(cat "$b/device/type" 2>/dev/null) name=$(cat "$b/device/name" 2>/dev/null)" \
             "sectors=$(cat "$b/size") dev=$(cat "$b/dev") host=$(readlink -f "$b/device")"
    done
    echo "SD (host $SD_HOST)   = $(dev_of_host $SD_HOST)"
    echo "eMMC (host $EMMC_HOST) = $(dev_of_host $EMMC_HOST)"
}

# 解析並驗證 SD；成功時設定 SD / SDNODE / SD_SECTORS
resolve_sd() {
    SD=$(dev_of_host $SD_HOST)
    EMMC=$(dev_of_host $EMMC_HOST)
    [ -n "$SD" ] || die "找不到 $SD_HOST 上的卡（卡沒插？）"
    [ "$(echo "$SD" | wc -w)" -eq 1 ] || die "$SD_HOST 上找到多個裝置: $SD"
    [ "$SD" != "$EMMC" ] || die "SD 與 eMMC 解析到同一裝置 $SD"
    [ "$(cat /sys/block/$SD/device/type)" = SD ] || die "$SD 的 type 不是 SD"
    if [ -n "$EMMC" ]; then
        [ "$(cat /sys/block/$EMMC/device/type)" = MMC ] || die "$EMMC 的 type 不是 MMC，拓撲異常"
    fi
    SD_SECTORS=$(cat /sys/block/$SD/size)
    SD_NAME=$(cat /sys/block/$SD/device/name | tr -d ' ')
    [ -n "$CONFIRM" ] || die "寫入動作必須帶 --confirm <卡名>:<sector數>（先經 Andrew 確認）"
    [ "$CONFIRM" = "$SD_NAME:$SD_SECTORS" ] || die "確認字串 '$CONFIRM' 與實卡 '$SD_NAME:$SD_SECTORS' 不符"
    SDNODE=$(devnode "$SD")
    [ -b "$SDNODE" ] || die "$SDNODE 不是區塊裝置"
    log "目標 = $SDNODE ($SD_NAME, $SD_SECTORS sectors, host $SD_HOST)；eMMC = ${EMMC:-無}（不會寫）"
}

# 列出掛在 SD（含其分區）上的掛載點
sd_mounts() {
    mmlist=$(cat /sys/block/$SD/dev /sys/block/$SD/$SD*/dev 2>/dev/null)
    while read -r src mnt rest; do
        [ -b "$src" ] || continue
        hm=$(stat -L -c '%t:%T' "$src" 2>/dev/null) || continue
        dm="$(printf '%d' 0x${hm%:*}):$(printf '%d' 0x${hm#*:})"
        for m in $mmlist; do [ "$m" = "$dm" ] && echo "$src $mnt"; done
    done < /proc/mounts
}

unmount_sd() {
    if command -v sm >/dev/null 2>&1; then
        # sm 一律 </dev/null：write --img - 時 stdin 是資料串流，不能被其他指令讀走
        sm list-volumes all </dev/null 2>/dev/null | while read -r vol state rest; do
            case "$vol" in public:*)
                v=${vol#public:}; mm="${v%,*}:${v#*,}"
                if cat /sys/block/$SD/dev /sys/block/$SD/$SD*/dev 2>/dev/null | grep -qx "$mm"; then
                    log "sm unmount $vol"; sm unmount "$vol" </dev/null
                fi ;;
            esac
        done
        sleep 2
    fi
    sd_mounts | while read -r src mnt; do log "umount $mnt ($src)"; umount "$mnt"; done
    left=$(sd_mounts)
    [ -z "$left" ] || die "仍有掛載在 SD 上（可能正從這張卡開機），拒絕寫入：$left"
}

flush_caches() {
    sync
    echo 3 > /proc/sys/vm/drop_caches 2>/dev/null
    blockdev --flushbufs "$SDNODE" 2>/dev/null
}

verify() {  # $1=bytes $2=sha256
    log "讀回驗證 $1 bytes ..."
    got=$(head -c "$1" "$SDNODE" | sha256sum | cut -d' ' -f1)
    if [ "$got" = "$2" ]; then log "VERIFY_OK sha256=$got"; return 0; fi
    log "VERIFY_FAIL got=$got want=$2"; return 1
}

cmd_write() {
    need dd sha256sum head awk stat
    if [ "$IMG" = - ]; then
        [ -n "$BYTES" ] && [ -n "$SHA" ] || die "--img -（stdin 串流）需同時給 --bytes 與 --sha256"
    elif [ -z "$IMG" ] || [ ! -f "$IMG" ]; then
        die "--img 檔案不存在: $IMG"
    elif [ -n "$GZ" ]; then
        [ -n "$BYTES" ] && [ -n "$SHA" ] || die "--gz 需同時給 --bytes 與 --sha256（解壓後映像的大小與雜湊）"
    else
        BYTES=$(stat -c %s "$IMG")
        if [ -z "$SHA" ]; then log "計算映像 sha256 ..."; SHA=$(sha256sum "$IMG" | cut -d' ' -f1); fi
    fi
    resolve_sd
    echo "$BYTES $SD_SECTORS" | awk '{ if ($1 > $2 * 512) exit 1 }' || die "映像 $BYTES bytes 大於卡容量"
    echo "$BYTES" | awk '{ if ($1 % 512) exit 1 }' || die "映像大小不是 512 的倍數"
    unmount_sd
    resolve_sd   # 寫入前最後一次重驗
    log "開始寫入 $IMG -> $SDNODE（$BYTES bytes）"
    t0=$(date +%s)
    # 注意：只用 conv=fsync，不可加 conv=sync（管線短讀會被補零而破壞資料）
    if [ "$IMG" = - ] && [ -n "$GZ" ]; then
        gunzip -c | dd of="$SDNODE" bs=$BS conv=fsync || die "dd 失敗"
    elif [ "$IMG" = - ]; then
        dd of="$SDNODE" bs=$BS conv=fsync || die "dd 失敗"
    elif [ -n "$GZ" ]; then
        gunzip -c "$IMG" | dd of="$SDNODE" bs=$BS conv=fsync || die "dd 失敗"
    else
        dd if="$IMG" of="$SDNODE" bs=$BS conv=fsync || die "dd 失敗"
    fi
    t1=$(date +%s)
    log "寫入完成，耗時 $((t1 - t0)) 秒"
    flush_caches
    verify "$BYTES" "$SHA" || die "驗證失敗"
    log "WRITE_DONE"
}

cmd_sdboot_off() {
    # U-Boot 原始區 (LBA 0x4000-0x5FFF) 不屬於任何檔案系統，不需卸載；可在從 SD 開機的 Debian 內執行
    need dd sha256sum
    resolve_sd
    bk="$WORKDIR/sd_uboot_region_$(date +%Y%m%d_%H%M%S).bin"
    dd if="$SDNODE" of="$bk" bs=512 skip=$UBOOT_LBA count=$UBOOT_SECTORS 2>/dev/null || die "備份失敗"
    log "已備份 SD U-Boot 區到 $bk（sha256 $(sha256sum "$bk" | cut -d' ' -f1)）"
    resolve_sd
    dd if=/dev/zero of="$SDNODE" bs=512 seek=$UBOOT_LBA count=$UBOOT_SECTORS conv=fsync 2>/dev/null || die "清除失敗"
    flush_caches
    log "SDBOOT_OFF：下次開機 SPL 找不到 SD 上的 FIT，會退回 eMMC（Android）"
}

cmd_sdboot_on() {
    need dd
    [ -f "$IMG" ] || die "--img 需指定 sdboot-off 產生的備份檔"
    [ "$(stat -c %s "$IMG")" = $((UBOOT_SECTORS * 512)) ] || die "備份檔大小不是 $((UBOOT_SECTORS * 512)) bytes"
    resolve_sd
    dd if="$IMG" of="$SDNODE" bs=512 seek=$UBOOT_LBA count=$UBOOT_SECTORS conv=fsync 2>/dev/null || die "還原失敗"
    flush_caches
    log "SDBOOT_ON：已還原 SD U-Boot 區，下次開機由 SD 的 U-Boot 啟動"
}

[ "$(id -u)" = 0 ] || die "需要 root"
ACTION=$1; [ $# -gt 0 ] && shift
CONFIRM= IMG= GZ= BYTES= SHA=
while [ $# -gt 0 ]; do
    case "$1" in
        --confirm) CONFIRM=$2; shift 2 ;;
        --img)     IMG=$2; shift 2 ;;
        --gz)      GZ=1; shift ;;
        --bytes)   BYTES=$2; shift 2 ;;
        --sha256)  SHA=$2; shift 2 ;;
        *) die "未知參數: $1" ;;
    esac
done

case "$ACTION" in
    info) info ;;
    write) cmd_write ;;
    verify) need head sha256sum; [ -n "$BYTES" ] && [ -n "$SHA" ] || die "需 --bytes 與 --sha256"
            SD=$(dev_of_host $SD_HOST); SDNODE=$(devnode "$SD"); verify "$BYTES" "$SHA" ;;
    sdboot-off) cmd_sdboot_off ;;
    sdboot-on) cmd_sdboot_on ;;
    *) sed -n '2,20p' "$0"; exit 2 ;;
esac
