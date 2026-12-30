set -u
NEW=7fa1c6126ff387dc0b0d840a69622af78854a999fe1406d5f69cf0a7bf503bb6
BK=94371840
D=/dev/mmcblk1
[ "$(cat /sys/block/mmcblk1/device/name)" = "${CARD_NAME:?}" ] && [ "$(cat /sys/block/mmcblk1/size)" = 124824576 ] && [ "$(cat /sys/block/mmcblk1/mmcblk1p3/start)" = 32768 ] && [ "$(cat /sys/block/mmcblk1/mmcblk1p3/size)" = 131072 ] && [ "$(cat /sys/block/mmcblk1/mmcblk1p1/start)" = 16384 ] && [ "$(cat /sys/block/mmcblk1/mmcblk1p1/size)" = 8192 ] || { echo BOOTSWAP_TARGET_CHECK_FAILED; exit 1; }
LAST=0; for p in /sys/block/mmcblk1/mmcblk1p*; do e=$(( $(cat $p/start) + $(cat $p/size) )); [ $e -gt $LAST ] && LAST=$e; done
[ $BK -gt $LAST ] && [ $((BK + 131072 + 8192)) -lt $((124824576 - 64)) ] || { echo BOOTSWAP_BACKUP_AREA_BAD; exit 1; }
wget -q -O /dev/shm/boot_new.bin http://192.168.62.1:8000/boot_sd50m_p90.bin || { echo BOOTSWAP_FETCH_FAILED; exit 1; }
[ "$(sha256sum /dev/shm/boot_new.bin | cut -c1-64)" = "$NEW" ] || { echo BOOTSWAP_FETCH_SHA_BAD; exit 1; }
OLDB=$(dd if=${D}p3 bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
OLDU=$(dd if=${D}p1 bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
dd if=${D}p3 of=$D bs=1M seek=$((BK / 2048)) oflag=direct conv=fsync 2>/dev/null
dd if=${D}p1 of=$D bs=1M seek=$((BK / 2048 + 64)) oflag=direct conv=fsync 2>/dev/null
BKB=$(dd if=$D bs=1M skip=$((BK / 2048)) count=64 iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
BKU=$(dd if=$D bs=1M skip=$((BK / 2048 + 64)) count=4 iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
echo "BOOTSWAP old_boot=$OLDB backup_boot=$BKB"
echo "BOOTSWAP old_uboot=$OLDU backup_uboot=$BKU"
[ "$OLDB" = "$BKB" ] && [ "$OLDU" = "$BKU" ] || { echo BOOTSWAP_BACKUP_VERIFY_FAILED; exit 1; }
dd if=/dev/shm/boot_new.bin of=${D}p3 bs=1M oflag=direct conv=fsync 2>/dev/null
GOT=$(dd if=${D}p3 bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-64)
echo "BOOTSWAP new_boot_written=$GOT expected=$NEW"
[ "$GOT" = "$NEW" ] && echo BOOTSWAP_WRITE_VERIFY_OK || echo BOOTSWAP_WRITE_VERIFY_FAILED
rm -f /dev/shm/boot_new.bin; sync
echo "BOOTSWAP io_errors=$(dmesg | grep -c 'I/O error, dev mmcblk1')"
