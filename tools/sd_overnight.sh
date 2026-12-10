#!/bin/bash
# sd_overnight.sh — TF 開機卡的長時間測試（唯讀為主），在正常執行中的系統上背景跑。
#
# 每一輪：直接讀 4 GiB（位置逐輪往後移，走完整張卡再從頭）＋ 讀 boot 分區 64 MiB 比對 sha256（抓「讀到錯的資料但沒報錯」）。
# 每 WEVERY 輪做一次小量寫入：在 rootfs 寫 WMIB MiB 亂數檔、讀回比對後刪除。預設每 10 輪 64 MiB，一晚約 1 GiB，不傷卡。
# 另外每分鐘記一行：SoC 溫度、TF 卡時脈與取樣相位、累計的 mmc 錯誤數。
# kernel log 用 dmesg -w 邊跑邊篩，只留 mmc 相關的行；包含「重試後成功、沒有 I/O error」的資料錯誤（需要 dw_mmc 動態除錯）。
# 結束時另外從 systemd journal 把整段測試期間重查一次；summary 的 filter_selftest 與 journal_recheck 兩行說明這兩個來源是否有效。
#
# 用法：nohup setsid bash sd_overnight.sh <秒數> [WEVERY=10] [WMIB=64] > /root/sd_overnight/run.out 2>&1 &
# 輸出：/root/sd_overnight/<時間>_{cycles,minute,kmsg}.log 與 <時間>_summary.txt；最新一次的前綴寫在 /root/sd_overnight/latest
set -u
DUR=${1:?seconds}; WEVERY=${2:-10}; WMIB=${3:-64}
DEV=/dev/mmcblk1
OUT=/root/sd_overnight
DBG=/sys/kernel/debug
mkdir -p $OUT
TAG=$(date +%Y%m%d_%H%M%S)
LOG=$OUT/${TAG}_cycles.log; MIN=$OUT/${TAG}_minute.log; KM=$OUT/${TAG}_kmsg.log; SUM=$OUT/${TAG}_summary.txt
echo "$OUT/$TAG" > $OUT/latest
: > $KM
END=$(( $(date +%s) + DUR ))
TOTAL_MIB=$(( $(cat /sys/block/mmcblk1/size) / 2048 ))
state() { echo "clock=$(grep '^clock' $DBG/mmc1/ios | awk '{print $2}') phase=$(cat $DBG/clk/sdmmc0_sample/clk_phase)"; }
cnt() { grep -c -E "$1" $KM; }

echo "file dw_mmc.c +p" > $DBG/dynamic_debug/control 2>/dev/null
PAT="data error, status|mmc1: Bus speed \(slot 0\) = 400000Hz|I/O error, dev mmcblk1|EXT4-fs (error|warning)|mmc1: (error|card)|mmcblk1: (error|recover)"
echo "OVERNIGHT_MARK $TAG" > /dev/kmsg
# 範圍的結尾故意用一個永遠不會出現的字串，不能用 $（最後一行）：
# sed 要判斷「是不是最後一行」得先讀到下一行，在 dmesg -w 這種不會結束的輸入上，每一行都會晚一行才輸出。
( dmesg -w | sed -u -n "/OVERNIGHT_MARK $TAG\$/,/__NEVER_MATCH__/p" | grep --line-buffered -E "$PAT|OVERNIGHT_SELFTEST" >> $KM ) &
KP=$!
# 篩選管線的自我檢查：開始和結束各注入一行測試訊息，兩行都被篩到才算管線整段時間有效。
sleep 1; echo "OVERNIGHT_SELFTEST start $TAG" > /dev/kmsg
( while [ "$(date +%s)" -lt $END ]; do
      echo "$(date +%F_%T) temp=$(cat /sys/class/thermal/thermal_zone0/temp) $(state) data_err=$(cnt 'data error, status') resets=$(cnt '400000Hz') io_err=$(cnt 'I/O error') ext4=$(cnt 'EXT4-fs') cycles=$(awk '/^CYCLE/ {n++} END {print n + 0}' $LOG 2>/dev/null || echo 0) load=$(cut -d' ' -f1 /proc/loadavg) flt=$(kill -0 $KP 2>/dev/null && echo up || echo DOWN)" >> $MIN
      sleep 60
  done ) &
MP=$!

REF=$(dd if=$DEV bs=1M skip=16 count=64 iflag=direct 2>/dev/null | sha256sum | cut -c1-16)
echo "START $(date +%F_%T) card=$(cat /sys/block/mmcblk1/device/name) $(state) duration=${DUR}s write_every=$WEVERY write_mib=$WMIB ref_sha=$REF temp=$(cat /sys/class/thermal/thermal_zone0/temp)" > $LOG
i=0; bad=0; wr=0; wbad=0
while [ "$(date +%s)" -lt $END ]; do
    i=$((i + 1))
    skip=$(( (i - 1) * 4096 % (TOTAL_MIB - 4200) ))
    t0=$(date +%s)
    dd if=$DEV of=/dev/null bs=4M skip=$((skip / 4)) count=1024 iflag=direct 2>/dev/null; rrc=$?
    t1=$(date +%s)
    got=$(dd if=$DEV bs=1M skip=16 count=64 iflag=direct 2>/dev/null | sha256sum | cut -c1-16)
    refok=ok; [ "$got" = "$REF" ] || refok=BAD
    w="-"
    if [ $((i % WEVERY)) = 0 ]; then
        dd if=/dev/urandom of=/dev/shm/ovn.bin bs=1M count="$WMIB" 2>/dev/null
        want=$(sha256sum /dev/shm/ovn.bin | cut -c1-16)
        dd if=/dev/shm/ovn.bin of=/root/.sd_overnight.bin bs=1M oflag=direct conv=fsync 2>/dev/null; wrc=$?
        back=$(dd if=/root/.sd_overnight.bin bs=1M iflag=direct 2>/dev/null | sha256sum | cut -c1-16)
        rm -f /root/.sd_overnight.bin /dev/shm/ovn.bin
        wr=$((wr + 1)); w=ok
        [ $wrc = 0 ] && [ "$want" = "$back" ] || { w=BAD; wbad=$((wbad + 1)); }
    fi
    [ $rrc = 0 ] && [ $refok = ok ] && [ "$w" != BAD ] || bad=$((bad + 1))
    echo "CYCLE $i $(date +%T) read@${skip}MiB rc=$rrc $((4096 / (t1 - t0 + 1)))MiB/s ref=$refok write=$w temp=$(cat /sys/class/thermal/thermal_zone0/temp)" >> $LOG
done
echo "OVERNIGHT_SELFTEST end $TAG" > /dev/kmsg
sleep 3
ST_S=$(grep -c "OVERNIGHT_SELFTEST start $TAG" $KM); ST_E=$(grep -c "OVERNIGHT_SELFTEST end $TAG" $KM)
kill $MP 2>/dev/null; pkill -P $KP 2>/dev/null; kill $KP 2>/dev/null
echo "file dw_mmc.c -p" > $DBG/dynamic_debug/control 2>/dev/null
# 第二個獨立來源：從 systemd journal 把這次測試期間的 kernel 訊息整段重查（不經過上面的管線）。
# journal 裡找不到開始標記（沒有 journald 或已被輪替掉）時 JL=0，視為沒有這個來源。
journalctl --sync 2>/dev/null
jr() { journalctl -k -b --no-pager -o short-monotonic 2>/dev/null | sed -n "/OVERNIGHT_MARK $TAG\$/,\$p"; }
JL=$(jr | wc -l); JE=$(jr | grep -c -E "$PAT")
flt_ok=no; [ "$ST_S" = 1 ] && [ "$ST_E" = 1 ] && flt_ok=yes
jr_ok=no; [ "$JL" -gt 0 ] && jr_ok=yes
{
    echo "card=$(cat /sys/block/mmcblk1/device/name) cid=$(cat /sys/block/mmcblk1/device/cid)"
    echo "start=$(sed -n '1p' $LOG | awk '{print $2}') end=$(date +%F_%T) $(state)"
    echo "cycles=$i read_gib=$((i * 4)) bad_cycles=$bad write_checks=$wr write_bad=$wbad written_mib=$((wr * WMIB))"
    echo "data_errors=$(cnt 'data error, status') card_resets=$(cnt '400000Hz') io_errors=$(cnt 'I/O error') ext4_msgs=$(cnt 'EXT4-fs')"
    awk -F'temp=' '/temp=[0-9]/ {split($2, a, " "); t = a[1] / 1000; if (n == 0 || t < mn) mn = t; if (t > mx) mx = t; s += t; n++} END {printf "temp_c min=%.1f max=%.1f avg=%.1f samples=%d\n", mn, mx, s / n, n}' $MIN
    awk '/^CYCLE/ {split($6, a, "MiB"); v = a[1] + 0; if (n == 0 || v < mn) mn = v; if (v > mx) mx = v; s += v; n++} END {printf "read_speed_mib_s min=%d max=%d avg=%.1f\n", mn, mx, s / n}' $LOG
    echo "filter_selftest start=$ST_S end=$ST_E ok=$flt_ok"
    echo "journal_recheck available=$jr_ok lines=$JL matches=$JE"
    if [ $bad != 0 ] || [ "$(cnt 'data error, status')" != 0 ] || [ "$(cnt '400000Hz')" != 0 ] || [ "$(cnt 'I/O error')" != 0 ] || [ "$JE" != 0 ]; then
        echo "RESULT FAIL"
    elif [ $flt_ok = no ] && [ $jr_ok = no ]; then
        echo "RESULT INCONCLUSIVE (kernel log 沒有有效的監看來源)"
    else
        echo "RESULT PASS"
    fi
} > $SUM
echo "OVERNIGHT_DONE $SUM"
