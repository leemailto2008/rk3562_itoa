#!/bin/bash
# sd_boot_swap.sh — 在執行中的系統上，把 TF 開機卡的 boot 分區換成另一版（各版只差在裝置樹的 TF 卡時脈與取樣相位）。
#
# 流程：檢查目標 → 檢查新檔的大小與 sha256 → 把目前的 boot（64 MiB）與 uboot（4 MiB）備份到卡的未分配區並讀回比對
#       → 寫入新的 boot → 讀回比對。任何一步不對就停，不會往下寫。
# 只寫 TF 卡槽（ff880000）上的卡；不碰 eMMC。這一步會寫卡，動手前要先給 Andrew 確認。
#
# 用法：bash sd_boot_swap.sh <新的 boot 分區檔（64 MiB）> <它的 sha256> <卡回報的名稱>
# 還原：U-Boot 下 mmc dev 1; mmc read 0x60000000 0x5A00000 0x20000; mmc write 0x60000000 0x8000 0x20000; reset
#       （0x5A00000 = 備份位置 94371840 sectors；0x8000 = boot 分區起點；0x20000 = 64 MiB）
set -u
F=${1:?新的 boot 分區檔}; NEW=${2:?sha256}; NAME=${3:?卡回報的名稱（cat /sys/block/mmcblk1/device/name）}
BK=94371840
D=/dev/mmcblk1
S=/sys/block/mmcblk1
readlink -f $S/device | grep -q 'ff880000' || { echo BOOTSWAP_NOT_TF_SLOT; exit 1; }
[ "$(cat $S/device/name)" = "$NAME" ] && [ "$(cat $S/size)" = 124824576 ] \
    && [ "$(cat $S/mmcblk1p3/start)" = 32768 ] && [ "$(cat $S/mmcblk1p3/size)" = 131072 ] \
    && [ "$(cat $S/mmcblk1p1/start)" = 16384 ] && [ "$(cat $S/mmcblk1p1/size)" = 8192 ] || { echo BOOTSWAP_TARGET_CHECK_FAILED; exit 1; }
LAST=0; for p in $S/mmcblk1p*; do e=$(( $(cat $p/start) + $(cat $p/size) )); [ $e -gt $LAST ] && LAST=$e; done
[ $BK -gt $LAST ] && [ $((BK + 131072 + 8192)) -lt $((124824576 - 64)) ] || { echo BOOTSWAP_BACKUP_AREA_BAD; exit 1; }
[ "$(stat -c %s "$F")" = 67108864 ] || { echo BOOTSWAP_FILE_SIZE_BAD; exit 1; }
[ "$(sha256sum "$F" | cut -c1-64)" = "$NEW" ] || { echo BOOTSWAP_FILE_SHA_BAD; exit 1; }
[ "$(head -c 4 "$F" | od -An -tx1 | tr -d ' ')" = d00dfeed ] || { echo BOOTSWAP_FILE_NOT_FIT; exit 1; }
OLDB=$(dd if=${D}p3 bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
OLDU=$(dd if=${D}p1 bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
if [ "$OLDB" = "$NEW" ]; then echo "BOOTSWAP boot 分區已經是這一版，不需要寫入"; echo BOOTSWAP_ALREADY; exit 0; fi
dd if=${D}p3 of=$D bs=1M seek=$((BK / 2048)) oflag=direct conv=fsync 2>/dev/null
dd if=${D}p1 of=$D bs=1M seek=$((BK / 2048 + 64)) oflag=direct conv=fsync 2>/dev/null
BKB=$(dd if=$D bs=1M skip=$((BK / 2048)) count=64 iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
BKU=$(dd if=$D bs=1M skip=$((BK / 2048 + 64)) count=4 iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
echo "BOOTSWAP old_boot=$OLDB backup_boot=$BKB"
echo "BOOTSWAP old_uboot=$OLDU backup_uboot=$BKU"
[ "$OLDB" = "$BKB" ] && [ "$OLDU" = "$BKU" ] || { echo BOOTSWAP_BACKUP_VERIFY_FAILED; exit 1; }
dd if="$F" of=${D}p3 bs=1M oflag=direct conv=fsync 2>/dev/null
GOT=$(dd if=${D}p3 bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
echo "BOOTSWAP new_boot_written=$GOT expected=$NEW"
sync
echo "BOOTSWAP io_errors=$(journalctl -k -b --no-pager 2>/dev/null | grep -c 'I/O error, dev mmcblk1')"
[ "$GOT" = "$NEW" ] && echo BOOTSWAP_WRITE_VERIFY_OK || { echo BOOTSWAP_WRITE_VERIFY_FAILED; exit 1; }
