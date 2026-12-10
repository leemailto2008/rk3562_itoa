#!/bin/bash
# sd_clk_check.sh — 確認直接寫 PERICLKSEL_CON16 是否真的改變 TF 卡的時脈：比較不同分頻下的直接讀取速度（唯讀）。
# 來源：RK3562 TRM V1.0 Part1 p.129（0xFF130140：[15:14] sel 0=gpll 1=cpll，[7:0] div）。卡時脈 = cclk / 2。
set -u
CLKSEL=0xff130140
DEV=/dev/mmcblk1
MIB=${1:-96}
rd() { io -4 -r "$1" | awk '{print $2}'; }
wr() { io -4 -w "$1" "$(printf '0x%08x' "$2")" >/dev/null; }
ORIG=$(rd $CLKSEL)
trap 'wr $CLKSEL $((0xc0ff0000 | 0x$ORIG & 0xc0ff))' EXIT
run() {  # $1=說明 $2=暫存器低 16 bit（空字串=不改）
    [ -n "$2" ] && wr $CLKSEL $((0xc0ff0000 | $2))
    local t0 t1 rc e0 e1
    e0=$(dmesg | grep -c "I/O error, dev mmcblk1")
    t0=$(date +%s%N)
    dd if=$DEV of=/dev/null bs=1M skip=2000 count="$MIB" iflag=direct 2>/dev/null; rc=$?
    t1=$(date +%s%N)
    e1=$(dmesg | grep -c "I/O error, dev mmcblk1")
    echo "CLKCHK $1 reg=0x$(rd $CLKSEL) rc=$rc ms=$(((t1 - t0) / 1000000)) MiB_per_s=$((MIB * 1000000000 / (t1 - t0 + 1))).$(((MIB * 10000000000 / (t1 - t0 + 1)) % 10)) new_ioerr=$((e1 - e0))"
    wr $CLKSEL $((0xc0ff0000 | 0x$ORIG & 0xc0ff))
    sleep 1
}
echo "CLKCHK card=$(cat /sys/block/mmcblk1/device/name) orig_reg=0x$ORIG read=${MIB}MiB"
run "native(as-booted)" ""
run "cpll/20=50M->card25M" 0x4013
run "gpll/15=79.2M->card39.6M" 0x000e
run "cpll/10=100M->card50M" 0x4009
run "native(as-booted)" ""
echo "CLKCHK after reg=0x$(rd $CLKSEL)"
