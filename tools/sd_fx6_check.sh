#!/bin/bash
# sd_fx6_check.sh — 唯讀檢查 TF 卡槽裡的卡（cosim note 3657 第 1～3 項；第 4 項用 sd_reinit.py --readonly）。
#
#   1. 模式：ios（時脈、timing、訊號電壓）、vccio_sd 電壓、GPIO2_IOC_IO_VSEL0（VCCIO3 硬體偵測到的電壓）、
#      開機時 kernel 認卡的訊息（new ... card、tuning）。
#   2. 讀取：從卡的開頭循序讀 2 GiB（O_DIRECT，不經快取）×3，記下速度。
#   3. 錯誤：讀之前、讀之後各數一次 kernel 訊息裡 mmc1／mmcblk1 的錯誤、逾時、CRC、tuning、reset。
#
# 完全不寫卡（只用 dd if=卡 of=/dev/null）。不碰 eMMC。
# 用法：bash sd_fx6_check.sh [每次讀幾 MiB，預設 2048] [次數，預設 3]
set -u
MIB=${1:-2048}; N=${2:-3}
D=/dev/mmcblk1; S=/sys/block/mmcblk1; IOS=/sys/kernel/debug/mmc1/ios
say() { echo "[$(date +%H:%M:%S)] $*"; }
readlink -f $S/device | grep -q ff880000 || { echo "FX6_ERR mmcblk1 不在 TF 卡槽"; exit 1; }
errs() { dmesg | grep -E "mmc1|mmcblk1" | grep -Eic "error|timeout|crc|tuning|retun|reset|fail|recovery|-84|-110|did not respond"; }

say "== FX6_CHECK host=$(sed -n 's/^Serial[ \t]*: //p' /proc/cpuinfo) uptime=$(cut -d' ' -f1 /proc/uptime)s"
say "card name=$(cat $S/device/name) cid=$(cat $S/device/cid) scr=$(cat $S/device/scr 2>/dev/null) size=$(cat $S/size)"
say "label: $(grep -h '^card_label=' /etc/rk_bootcard_info 2>/dev/null | tail -n 1)"
say "rootfs: $(findmnt -no SOURCE /)"
say "-- 1. 模式"
sed 's/^/      /' $IOS
for r in /sys/class/regulator/regulator.*; do
    [ "$(cat $r/name)" = vccio_sd ] && say "vccio_sd = $(cat $r/microvolts) uV（min $(cat $r/min_microvolts) / max $(cat $r/max_microvolts)）"
done
if command -v io >/dev/null; then
    v=$(io -4 -r 0xff060300 | awk '{print $2}')
    say "GPIO2_IOC_IO_VSEL0 = 0x$v（bit13 VCCIO3：$([ $((0x$v >> 13 & 1)) = 1 ] && echo 3.3V || echo 1.8V)；bit0 來源：$([ $((0x$v & 1)) = 1 ] && echo 暫存器 || echo 硬體偵測)）"
fi
say "開機時 kernel 認卡："
dmesg | grep -E "mmc1: (new|host does not support|tuning|Problem|card )|mmc_host mmc1: Bus speed" | tail -n 12 | sed 's/^/      /'

say "-- 2. 讀取 ${MIB} MiB × $N（O_DIRECT）"
E0=$(errs)
for i in $(seq 1 $N); do
    t0=$(date +%s.%N)
    if dd if=$D of=/dev/null bs=4M count=$((MIB / 4)) iflag=direct status=none; then rc=ok; else rc="FAIL($?)"; fi
    t1=$(date +%s.%N)
    say "read#$i $rc $(awk -v m=$MIB -v a=$t0 -v b=$t1 'BEGIN{printf "%.1f s, %.1f MB/s", b-a, m*1.048576/(b-a)}')"
done
E1=$(errs)

say "-- 3. 錯誤"
say "kernel 錯誤類訊息：讀之前 $E0 行，讀之後 $E1 行（新增 $((E1 - E0))）"
if [ $((E1 - E0)) -gt 0 ]; then
    dmesg | grep -E "mmc1|mmcblk1" | grep -Ei "error|timeout|crc|tuning|retun|reset|fail|recovery|-84|-110|did not respond" | tail -n $((E1 - E0)) | sed 's/^/      /'
fi
say "ios（結束時）：$(sed -n 's/^clock:[ \t]*//p;s/^timing spec:[ \t]*//p;s/^signal voltage:[ \t]*//p' $IOS | tr '\n' ' ')"
say "FX6_CHECK_DONE"
