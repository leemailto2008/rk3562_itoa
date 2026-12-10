#!/bin/bash
# sd_recheck.sh — 50 MHz 下，把指定的一段取樣時間重複掃很多次，看偶發的失敗會不會再出現。
#
# 用途：sd_card_level.sh 的 1 ns 掃描每點只量一次。轉換區以外出現單次失敗時（2026-12-09，3 號卡第 4 級，
# 6.0 和 7.0 ns 各一次，細掃 3 次都沒再出現），用這支把那一段重複量，估出現的機率。
# 唯讀（用 sd_phase_sweep.sh）。在板子上自己跑完，結果在 /dev/shm/recheck.txt，最後一行 SWEEP_DONE。
#
# 啟動：nohup setsid bash sd_recheck.sh <代號> <起點格數> <終點格數> <每步格數> <重複次數> > /dev/null 2>&1 < /dev/null &
#   格數是 50 MHz 一個週期內的延遲格（每格約 50 ps，一個週期 400 格）；例：80 170 10 6 = 4.0～8.5 ns、每 0.5 ns、6 次。
set -u
D=$(dirname "$(readlink -f "$0")")
LABEL=${1:?label}; A=${2:?start}; B=${3:?end}; STEP=${4:?step}; REPS=${5:?reps}
P=""; for t in $(seq $A $STEP $B); do P="$P $(( t % 400 / 100 * 90 )):$(( t % 400 % 100 ))"; done
ALL=""; for r in $(seq 1 $REPS); do ALL="$ALL $P"; done
exec > /dev/shm/recheck.txt 2>&1
echo "=== 50MHz recheck $LABEL: elements $A..$B step $STEP x$REPS temp=$(cat /sys/class/thermal/thermal_zone0/temp) time=$(date +%T)"
bash $D/sd_phase_sweep.sh --clk 0x4009 --mib 16 --phases "$ALL"
