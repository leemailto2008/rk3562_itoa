#!/bin/bash
# sd_soak.sh — 以目前開機的設定，對 TF 開機卡做長時間讀寫壓力測試（在正常執行中的系統上跑）。
# 每一輪：直接讀 4 GiB（位置逐輪往後移）＋ 在 rootfs 寫 256 MiB 亂數檔、讀回比對後刪除。
# 用法：sd_soak.sh [輪數=8]
set -u
ROUNDS=${1:-8}
DEV=/dev/mmcblk1
F=/root/.sd_soak.bin
ioe() { dmesg | grep -c "I/O error, dev mmcblk1"; }
rst() { dmesg | grep -c "mmc1: Bus speed (slot 0) = 400000Hz"; }
ext() { dmesg | grep -c "EXT4-fs error"; }
E0=$(ioe); R0=$(rst); X0=$(ext)
TOTAL_MIB=$(( $(cat /sys/block/mmcblk1/size) / 2048 ))
echo "SOAK start card=$(cat /sys/block/mmcblk1/device/name) $(grep -E 'clock|timing' /sys/kernel/debug/mmc1/ios | tr -s '\t' ' ' | tr '\n' ';') sample_phase=$(cat /sys/kernel/debug/clk/sdmmc0_sample/clk_phase) rounds=$ROUNDS"
bad=0
for i in $(seq 1 "$ROUNDS"); do
    skip=$(( (i - 1) * 6000 % (TOTAL_MIB - 4200) ))
    t0=$(date +%s)
    dd if=$DEV of=/dev/null bs=4M skip=$((skip / 4)) count=1024 iflag=direct 2>/dev/null; rrc=$?
    t1=$(date +%s)
    dd if=/dev/urandom of=/dev/shm/soak.bin bs=1M count=256 2>/dev/null
    want=$(sha256sum /dev/shm/soak.bin | cut -c1-16)
    dd if=/dev/shm/soak.bin of=$F bs=1M oflag=direct conv=fsync 2>/dev/null; wrc=$?
    got=$(dd if=$F bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-16)
    rm -f $F /dev/shm/soak.bin
    t2=$(date +%s)
    ok=yes; [ $rrc = 0 ] && [ $wrc = 0 ] && [ "$want" = "$got" ] || { ok=NO; bad=$((bad + 1)); }
    echo "SOAK round $i read@${skip}MiB 4096MiB rc=$rrc $((4096 / (t1 - t0 + 1)))MiB/s | write 256MiB rc=$wrc verify=$([ "$want" = "$got" ] && echo ok || echo BAD) | io_err=$(( $(ioe) - E0 )) resets=$(( $(rst) - R0 )) ext4_err=$(( $(ext) - X0 )) | $ok"
done
echo "SOAK done rounds=$ROUNDS bad_rounds=$bad io_err=$(( $(ioe) - E0 )) resets=$(( $(rst) - R0 )) ext4_err=$(( $(ext) - X0 )) clock_now=$(grep '^clock' /sys/kernel/debug/mmc1/ios | tr -s '\t' ' ') phase_now=$(cat /sys/kernel/debug/clk/sdmmc0_sample/clk_phase)"
[ $bad = 0 ] && [ $(( $(ioe) - E0 )) = 0 ] && [ $(( $(rst) - R0 )) = 0 ] && echo "SOAK RESULT PASS" || echo "SOAK RESULT FAIL"
