#!/bin/bash
# fix_fstab_bypath.sh — 把「正在執行的系統」的 /etc/fstab 由 PARTLABEL=xxx 改成板上 TF 卡槽的固定路徑 (by-path)。
#
# 原因：每張開機卡的分區名稱都一樣。開機時 USB 讀卡機裡如果有另一張開機卡，
#       PARTLABEL 會解析到讀卡機那張卡，/oem、/userdata、/gzpeite、/mnt/logo 就掛錯了。
# 做法：依目前開機卡（卡槽 ff880000）上的分區名稱找出分區號，改寫 fstab；原檔備份成 /etc/fstab.bak_<日期>。
# 只改 /etc/fstab 一個檔案，可用備份還原。
set -u
SD_CTRL=ff880000
FSTAB=/etc/fstab

rootdisk=$(basename "$(readlink -f "/sys/dev/block/$(mountpoint -d /)/..")")
case "$(readlink -f "/sys/block/$rootdisk")" in
    *"$SD_CTRL"*) ;;
    *) echo "[ERR] 目前的 rootfs 不在板上 TF 卡槽（$rootdisk），不處理"; exit 1 ;;
esac

labels=$(sed -n 's/^PARTLABEL=\([^[:space:]]*\)[[:space:]].*/\1/p' "$FSTAB")
[ -n "$labels" ] || { echo "[OK] fstab 沒有 PARTLABEL 項目，不需修改"; exit 0; }

bak="$FSTAB.bak_$(date +%Y%m%d)"
[ -e "$bak" ] || cp -a "$FSTAB" "$bak"
for label in $labels; do
    num=""
    for p in /sys/block/"$rootdisk"/"$rootdisk"p*; do
        [ "$(sed -n 's/^PARTNAME=//p' "$p/uevent")" = "$label" ] && num=$(cat "$p/partition")
    done
    [ -n "$num" ] || { echo "[WARN] 開機卡上找不到名為 $label 的分區，保留原樣"; continue; }
    link="/dev/disk/by-path/platform-$SD_CTRL.mmc-part$num"
    [ -b "$link" ] || { echo "[WARN] $link 不存在，$label 保留原樣"; continue; }
    sed -i "s#^PARTLABEL=$label\([[:space:]]\)#$link\1#" "$FSTAB"
    echo "[OK] PARTLABEL=$label -> $link"
done
echo "--- 修改後（備份：$bak）"
grep -E 'by-path|PARTLABEL' "$FSTAB"
