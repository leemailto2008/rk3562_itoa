#!/bin/bash
# sd_hs_check.sh — 在指定的「時脈 + 取樣相位」下，對 TF 卡槽的卡做寫入與長時間讀取驗證。
#
# 寫入只落在卡的未分配區（rootfs 分區之後），不碰任何分區。測試期間凍結卡上檔案系統的寫入。
# 判定方式同 sd_phase_sweep.sh v2：資料正確、暫存器沒被 kernel 改回去、kernel log 沒有資料錯誤與重新初始化。
# 暫存器來源：Rockchip RK3562 TRM V1.0 Part1 p.129（0xFF130140）、p.83 / p.1259（0xFF100628）。
#
# 用法：sd_hs_check.sh <clksel低16bit|native> <取樣度數> [延遲格數] [讀取 MiB] [寫入 MiB]
#   例：sd_hs_check.sh 0x4009 90 0 1024 32     # CPLL/10 -> 卡 50 MHz，取樣 90 度
set -u
CLKSEL=0xff130140; SMP=0xff100628; DEV=/dev/mmcblk1; DBG=/sys/kernel/debug
CLKV=${1:?clksel}; DEG=${2:?degree}; NUM=${3:-0}; RMIB=${4:-1024}; WMIB=${5:-32}
rd() { io -4 -r "$1" | awk '{print $2}'; }
wr() { io -4 -w "$1" "$(printf '0x%08x' "$2")" >/dev/null; }
[ "$(id -u)" = 0 ] || { echo "[ERR] 要 root"; exit 1; }
case "$(readlink -f /sys/block/mmcblk1/device)" in *ff880000*) ;; *) echo "[ERR] mmcblk1 不在 TF 卡槽"; exit 1 ;; esac

# 未分配區：最後一個分區結尾之後再往後 1 GiB 的位置（以 MiB 計），確認落在卡的範圍內
TOTAL=$(cat /sys/block/mmcblk1/size)
LAST_END=0
for p in /sys/block/mmcblk1/mmcblk1p*; do e=$(( $(cat $p/start) + $(cat $p/size) )); [ $e -gt $LAST_END ] && LAST_END=$e; done
WOFF=$(( LAST_END / 2048 + 1024 ))
[ $(( (WOFF + WMIB + 64) * 2048 )) -lt $TOTAL ] || { echo "[ERR] 卡上沒有足夠的未分配區"; exit 1; }

MOUNTS=$(awk '$1 ~ /mmcblk1/ || $1 == "/dev/root" {print $2}' /proc/mounts | sort -r)
ORIG_CLK=$(rd $CLKSEL); ORIG_SMP=$(rd $SMP)
VAL=$(( ((NUM > 0 ? 1 : 0) << 11) | (NUM << 3) | ((DEG / 90) << 1) ))
WANT_SMP=$(printf '%08x' $VAL)
if [ "$CLKV" = native ]; then WANT_CLK=$ORIG_CLK; else WANT_CLK=$(printf '%08x' $((CLKV))); fi
for t in io dd sha256sum fsfreeze dmesg grep awk cut tr timeout sleep cat date sync sed head; do $t --version >/dev/null 2>&1; done
dd if=/dev/urandom of=/dev/shm/hs_pat.bin bs=1M count="$WMIB" 2>/dev/null
PAT=$(sha256sum /dev/shm/hs_pat.bin | cut -c1-16)

# 測完對齊到「kernel 認定的設定」，不是還原成啟動時的值（理由見 sd_phase_sweep.sh 的說明）
kernel_clk() {
    local par rate prate sel
    par=$(cat $DBG/clk/cclk_sdmmc0/clk_parent); rate=$(cat $DBG/clk/cclk_sdmmc0/clk_rate); prate=$(cat $DBG/clk/$par/clk_rate)
    case "$par" in gpll) sel=0 ;; cpll) sel=1 ;; *) return 1 ;; esac
    echo $(( (sel << 14) | ((prate + rate / 2) / rate - 1) ))
}
kernel_smp() {
    local f=/proc/device-tree/mmc@ff880000/rockchip,default-sample-phase deg=0 khz den num
    [ -f $f ] && deg=$(od -A n -t u1 $f | awk '{print $1 * 16777216 + $2 * 65536 + $3 * 256 + $4}')
    khz=$(( $(cat $DBG/clk/cclk_sdmmc0/clk_rate) / 2000 )); den=$(( khz * 36 * 6 ))
    num=$(( (10000000 * (deg % 90) + den / 2) / den )); [ $num -gt 255 ] && num=255
    echo $(( ((num > 0 ? 1 : 0) << 11) | (num << 3) | ((deg / 90) << 1) ))
}
restore() {
    local v
    if v=$(kernel_clk); then wr $CLKSEL $((0xc0ff0000 | v)); else wr $CLKSEL $((0xc0ff0000 | 0x$ORIG_CLK & 0xc0ff)); fi
    wr $SMP $((0x0ffe0000 | $(kernel_smp)))
}
thaw() { for m in $(echo "$MOUNTS" | sort); do fsfreeze -u "$m" 2>/dev/null; done; }
trap 'restore; thaw; rm -f /dev/shm/hs_pat.bin' EXIT
ok() { [ "$(rd $SMP)" = "$WANT_SMP" ] && [ "$(rd $CLKSEL)" = "$WANT_CLK" ]; }

echo "HSCHK card=$(cat /sys/block/mmcblk1/device/name) orig clk=0x$ORIG_CLK smp=0x$ORIG_SMP -> test clk=0x$WANT_CLK smp=0x$WANT_SMP (deg=$DEG delay=$NUM) write@${WOFF}MiB ${WMIB}MiB read ${RMIB}MiB"
echo "file dw_mmc.c +p" > $DBG/dynamic_debug/control 2>/dev/null
sync; for m in $MOUNTS; do fsfreeze -f "$m" 2>/dev/null; done
RUN="$$_$(date +%s)"
echo "HSCHK_MARK $RUN" > /dev/kmsg
dmesg -w > /dev/shm/hs_kmsg.txt 2>/dev/null &
KP=$!
wr $SMP $((0x0ffe0000 | VAL))
[ "$CLKV" != native ] && wr $CLKSEL $((0xc0ff0000 | CLKV))

t0=$(date +%s%N)
dd if=/dev/shm/hs_pat.bin of=$DEV bs=1M seek=$WOFF oflag=direct conv=fsync 2>/dev/null; wrc=$?
t1=$(date +%s%N)
w_ok=no; ok && w_ok=yes
back=$(dd if=$DEV bs=1M skip=$WOFF count="$WMIB" iflag=direct 2>/dev/null | sha256sum | cut -c1-16)
rb_ok=no; ok && rb_ok=yes
t2=$(date +%s%N)
timeout 600 dd if=$DEV of=/dev/null bs=4M skip=500 count=$((RMIB / 4)) iflag=direct 2>/dev/null; rrc=$?
t3=$(date +%s%N)
rd_ok=no; ok && rd_ok=yes
restore
thaw
sleep 2
kill $KP 2>/dev/null; wait $KP 2>/dev/null
echo "file dw_mmc.c -p" > $DBG/dynamic_debug/control 2>/dev/null
log=$(sed -n "/HSCHK_MARK $RUN\$/,\$p" /dev/shm/hs_kmsg.txt)
resets=$(echo "$log" | grep -c "mmc1: Bus speed (slot 0) = 400000Hz")
derr=$(echo "$log" | grep -c "data error, status")
ioe=$(echo "$log" | grep -c "I/O error, dev mmcblk1")
echo "HSCHK write rc=$wrc regs_kept=$w_ok ${WMIB}MiB in $(((t1 - t0) / 1000000)) ms"
echo "HSCHK readback pattern=$PAT got=$back match=$([ "$PAT" = "$back" ] && echo yes || echo NO) regs_kept=$rb_ok"
echo "HSCHK soak read rc=$rrc regs_kept=$rd_ok ${RMIB}MiB in $(((t3 - t2) / 1000000)) ms = $((RMIB * 1000000000 / (t3 - t2 + 1))) MiB/s"
echo "HSCHK kernel log: resets=$resets data_errors=$derr io_errors=$ioe"
if [ $wrc = 0 ] && [ $rrc = 0 ] && [ "$PAT" = "$back" ] && [ $w_ok = yes ] && [ $rb_ok = yes ] && [ $rd_ok = yes ] && [ "$resets" = 0 ] && [ "$derr" = 0 ] && [ "$ioe" = 0 ]; then
    echo "HSCHK RESULT PASS"
else
    echo "HSCHK RESULT FAIL"
fi
rm -f /dev/shm/hs_kmsg.txt
echo "HSCHK after clk=0x$(rd $CLKSEL) smp=0x$(rd $SMP)"
