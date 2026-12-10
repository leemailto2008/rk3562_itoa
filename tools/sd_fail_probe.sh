#!/bin/bash
# sd_fail_probe.sh — 在指定的「時脈 + 取樣相位」下做幾種大小的讀取，列出 kernel 對卡下的每個命令、回應與錯誤。
#
# 用途：某個時脈下所有取樣相位都失敗時，用來分辨
#   - 命令的回應有沒有正常回來（回應逾時 -110、回應 CRC 錯 -84）；
#   - 單一 block 的讀（CMD17）會不會過，還是只有多 block（CMD18）失敗；
#   - 失敗之後卡回報的狀態（kernel 復原流程送的 CMD13 的回應值）。
# 唯讀，不寫卡。測試期間凍結卡上檔案系統的寫入；每一步之後暫存器對齊回 kernel 認定的設定。
# 讀取失敗時 kernel 會重新初始化卡並重試，所以 dd 多半仍回報成功，要看的是 kernel log。
# 暫存器來源：Rockchip RK3562 TRM V1.0 Part1 p.129（0xFF130140）、p.83 / p.1259（0xFF100628）。
#
# 用法：sd_fail_probe.sh <clksel低16bit|native> <取樣度數> [延遲格數]
#   例：sd_fail_probe.sh 0x0009 90      # GPLL/10 -> 卡 59.4 MHz，取樣 90 度
# 輸出請導到 /dev/shm（測試中檔案系統是凍結的）。
set -u
CLKSEL=0xff130140; SMP=0xff100628; DEV=/dev/mmcblk1; DBG=/sys/kernel/debug
CLKV=${1:?clksel}; DEG=${2:?degree}; NUM=${3:-0}
# 每一步是「名稱:bs:count:trace」。bs=512 時 dd 每次讀 1 個 block（CMD17），count=16 就是連續 16 次單一 block 讀。
# trace=1 會列出每個命令的送出與回應；trace=0 只記 dw_mmc 的資料錯誤與卡的重新初始化。
# 大筆讀取（256 block 以上）一律 trace=0：失敗時 kernel 會改成逐個 block 重讀，1 MiB 就是 2048 個命令，
# 命令層級的除錯訊息會把 kernel log 灌滿。每種大小重複 3 次（a、b、c），每次都重新套用測試的時脈與相位。
# 環境變數 PROBE_STEPS 可以換掉整份清單（sd_card_level.sh 的短讀預檢用「1blk_x16:512:16:0 8blk:4096:1:0」）。
STEPS="1blk_x16:512:16:1 8blk:4096:1:1 128blk:65536:1:1"
for n in 256 512 1024 2048; do for r in a b c; do STEPS="$STEPS ${n}blk_$r:$((n * 512)):1:0"; done; done
[ -n "${PROBE_STEPS:-}" ] && STEPS=$PROBE_STEPS
BASE=16777216   # 從卡的 16 MiB 處讀，和 sd_phase_sweep.sh 相同
KM=/dev/shm/probe_kmsg.txt; DAT=/dev/shm/probe_data.bin
rd() { io -4 -r "$1" | awk '{print $2}'; }
wr() { io -4 -w "$1" "$(printf '0x%08x' "$2")" >/dev/null; }
[ "$(id -u)" = 0 ] || { echo "[ERR] 要 root"; exit 1; }
case "$(readlink -f /sys/block/mmcblk1/device)" in *ff880000*) ;; *) echo "[ERR] mmcblk1 不在 TF 卡槽"; exit 1 ;; esac

MOUNTS=$(awk '$1 ~ /mmcblk1/ || $1 == "/dev/root" {print $2}' /proc/mounts | sort -r)
ORIG_CLK=$(rd $CLKSEL); ORIG_SMP=$(rd $SMP)
VAL=$(( ((NUM > 0 ? 1 : 0) << 11) | (NUM << 3) | ((DEG / 90) << 1) ))
WANT_SMP=$(printf '%08x' $VAL)
if [ "$CLKV" = native ]; then WANT_CLK=$ORIG_CLK; else WANT_CLK=$(printf '%08x' $((CLKV))); fi
# 先把會用到的程式都跑一次，確保凍結期間不需要再從卡上讀程式
for t in io dd sha256sum fsfreeze dmesg grep awk cut tr timeout sleep cat date sync sed head sort uniq wc rm; do $t --version >/dev/null 2>&1; done

# 測完對齊到「kernel 認定的設定」（理由見 sd_phase_sweep.sh 的說明）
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
dbg() {  # dbg <+p|-p> [trace]：dw_mmc 的資料錯誤一律開；trace=1（預設）再加 mmc core 的「送出命令」與「命令結束」
    echo "file dw_mmc.c $1" > $DBG/dynamic_debug/control 2>/dev/null
    if [ "$1" = -p ] || [ "${2:-1}" = 1 ]; then
        echo "func mmc_request_done $1" > $DBG/dynamic_debug/control 2>/dev/null
        echo "func mmc_mrq_pr_debug $1" > $DBG/dynamic_debug/control 2>/dev/null
    fi
}
thaw() { for m in $(echo "$MOUNTS" | sort); do fsfreeze -u "$m" 2>/dev/null; done; }
trap 'dbg -p; restore; thaw; rm -f $DAT' EXIT
ok() { [ "$(rd $SMP)" = "$WANT_SMP" ] && [ "$(rd $CLKSEL)" = "$WANT_CLK" ]; }
readone() {  # bs count -> 讀到 $DAT，回傳 dd 的 exit code
    timeout 60 dd if=$DEV of=$DAT bs="$1" skip=$((BASE / $1)) count="$2" iflag=direct 2>/dev/null
}

echo "PROBE card=$(cat /sys/block/mmcblk1/device/name) orig clk=0x$ORIG_CLK smp=0x$ORIG_SMP -> test clk=0x$WANT_CLK smp=0x$WANT_SMP (deg=$DEG delay=$NUM) temp=$(cat /sys/class/thermal/thermal_zone0/temp)"
# 參考值：用目前正常的設定先讀一次
REFS=""
for s in $STEPS; do
    IFS=: read -r name bs cnt trace <<< "$s"
    readone "$bs" "$cnt"; REFS="$REFS $name=$(sha256sum < $DAT | cut -c1-16)"
done
echo "PROBE reference:$REFS"

sync; for m in $MOUNTS; do fsfreeze -f "$m" 2>/dev/null; done
RUN="$$_$(date +%s)"
echo "PROBE_MARK $RUN" > /dev/kmsg
dmesg -w > $KM 2>/dev/null &
KP=$!
RES=""
for s in $STEPS; do
    IFS=: read -r name bs cnt trace <<< "$s"
    echo "PROBE_STEP ${RUN}_$name" > /dev/kmsg
    dbg +p "$trace"
    wr $SMP $((0x0ffe0000 | VAL))
    [ "$CLKV" != native ] && wr $CLKSEL $((0xc0ff0000 | CLKV))
    t0=$(date +%s%N); readone "$bs" "$cnt"; rc=$?; t1=$(date +%s%N)
    kept=yes; ok || kept=NO
    dbg -p
    restore
    got=$(sha256sum < $DAT | cut -c1-16)
    RES="$RES $name:rc=$rc:kept=$kept:ms=$(((t1 - t0) / 1000000)):sha=$got"
    sleep 1
done
echo "PROBE_END $RUN" > /dev/kmsg
thaw
sleep 2
kill $KP 2>/dev/null; wait $KP 2>/dev/null

for s in $STEPS; do
    IFS=: read -r name bs cnt trace <<< "$s"
    r=$(echo "$RES" | tr ' ' '\n' | grep "^$name:")
    want=$(echo "$REFS" | tr ' ' '\n' | grep "^$name=" | cut -d= -f2)
    seg=$(awk -v a="PROBE_STEP ${RUN}_$name" 'index($0, a) {on = 1; next} /PROBE_STEP|PROBE_END/ {on = 0} on' $KM | grep -E "mmc1:|mmcblk1|ff880000")
    n=$(echo "$seg" | grep -c .)
    if [ "$trace" = 0 ]; then
        # 大筆讀取：一行摘要。first_err_ms 是「這一步開始」到「第一個資料錯誤」經過的毫秒數
        t_mark=$(grep -F "PROBE_STEP ${RUN}_$name" $KM | head -n 1 | sed 's/^\[ *\([0-9.]*\)\].*/\1/')
        t_err=$(echo "$seg" | grep "data error, status" | head -n 1 | sed 's/^\[ *\([0-9.]*\)\].*/\1/')
        first="-"; [ -n "$t_err" ] && [ -n "$t_mark" ] && first=$(awk -v a="$t_mark" -v b="$t_err" 'BEGIN {printf "%.0f", (b - a) * 1000}')
        echo "PROBE big $name $(echo "$r" | cut -d: -f2-4 | tr ':' ' ') data=$([ "$(echo "$r" | sed 's/.*sha=//')" = "$want" ] && echo match || echo DIFFER) resets=$(echo "$seg" | grep -c 'Bus speed (slot 0) = 400000Hz') first_err_ms=$first data_err=$(echo "$seg" | sed -n 's/.*data error, status \(0x[0-9a-f]*\).*/\1/p' | sort | uniq -c | awk '{printf "%s[%s] ", $2, $1}')"
        continue
    fi
    echo "PROBE === step $name (bs=$bs count=$cnt) $(echo "$r" | cut -d: -f2-4 | tr ':' ' ') data=$([ "$(echo "$r" | sed 's/.*sha=//')" = "$want" ] && echo match || echo DIFFER) log_lines=$n"
    echo "PROBE   resets=$(echo "$seg" | grep -c 'Bus speed (slot 0) = 400000Hz') data_err=$(echo "$seg" | sed -n 's/.*data error, status \(0x[0-9a-f]*\).*/\1/p' | sort | uniq -c | awk '{printf "%s[%s] ", $2, $1}')"
    echo "PROBE   req_done: $(echo "$seg" | sed -n 's/.*mmc1: req done [(<]\(CMD[0-9]*\)[)>]: \(-*[0-9]*\):.*/\1:\2/p' | sort | uniq -c | awk '{printf "%s[%s] ", $2, $1}')"
    echo "PROBE   cmd13_resp: $(echo "$seg" | sed -n 's/.*mmc1: req done (CMD13): \(-*[0-9]*\): \([0-9a-f]*\) .*/\1:\2/p' | sort | uniq -c | awk '{printf "%s[%s] ", $2, $1}')"
    echo "PROBE   data_xfer: $(echo "$seg" | sed -n 's/.*bytes transferred: \(-*[0-9]*\).*/\1/p' | sort | uniq -c | awk '{printf "err=%s[%s] ", $2, $1}')"
    # 命令軌跡：去掉主機名與前綴，只留時間與內容，最多 40 行
    echo "$seg" | sed -e 's/^\[ *\([0-9.]*\)\] /\1 /' -e 's/dwmmc_rockchip ff880000.mmc: /dw: /' | cut -c1-110 | head -n 40 | sed 's/^/PROBE   | /'
done
echo "PROBE after clk=0x$(rd $CLKSEL) smp=0x$(rd $SMP) ios=$(grep '^clock' $DBG/mmc1/ios | tr -s ' \t' ' ') io_err_total=$(dmesg | grep -c 'I/O error, dev mmcblk1')"
rm -f $KM
echo "PROBE_DONE"
