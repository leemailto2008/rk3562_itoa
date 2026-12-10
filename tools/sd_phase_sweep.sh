#!/bin/bash
# sd_phase_sweep.sh — 在 RK3562（Debian，從 TF 卡開機）上掃描 TF 卡槽 (SDMMC0) 的取樣相位，唯讀測試。
#
# 用途：GitLab rk_dbg_ai_handshake_messages issue #1。確認 MYTEK 卡在 SD High-Speed 50 MHz 失敗
#       是不是取樣時序問題，以及 host 端調相位能不能解。
#
# 做法（每一格）：
#   1. 凍結卡上所有檔案系統的寫入 (fsfreeze)，這段時間即使讀卡出錯也不會弄壞檔案系統。
#   2. 用 io 直接寫 CRU 暫存器：取樣相位，必要時把時脈切成 50 MHz。
#   3. dd 直接讀卡上固定的一段，算 sha256，和「目前正常設定」讀到的參考值比對。
#   4. 還原時脈與相位，解除凍結。
# 不寫卡，不改裝置樹；重開機後一切回到映像原本的設定。
#
# 暫存器（來源：Rockchip RK3562 TRM V1.0 Part1）：
#   p.129  PERICRU_PERICLKSEL_CON16 0xFF130140  [15:14] cclk_sdmmc0_sel (0=gpll 1=cpll)  [7:0] div（除以 div+1）
#   p.83 / p.1259  TOPCRU_SDMMC0_CON1 0xFF100628  [11] sample_sel  [10:3] sample_delaynum  [2:1] sample_degree
#   高 16 bit 是寫入遮罩。卡的時脈 = cclk_sdmmc0 / 2。
#
# 用法：sd_phase_sweep.sh [--clk 0xNNNN | --force50] [--mib N] [--phases "0:0 0:42 90:0 ..."]
#   --clk V    測試時把 PERICLKSEL_CON16 的低 16 bit 設成 V。0x4009 = CPLL/10（卡 50 MHz），0x000e = GPLL/15（卡 39.6 MHz）。
#              不給就用 kernel 目前的時脈。要測「不是映像預設」的時脈一律用這個參數，不要先用 debugfs 改時脈。
#   --force50  等同 --clk 0x4009。
#   --mib N    通過快速檢查後再讀 N MiB 做確認（預設 64）。
#   --phases   「度數:延遲格數」的清單。延遲格實測每格約 50 ps（kernel 驅動假設 60 ps）。
#
# 每一格測完，暫存器一律對齊到「kernel 認定的設定」（時脈看 clk 框架記的來源與頻率，相位看裝置樹），
# 不是還原成腳本啟動時讀到的值。原因：測試中 kernel 可能重新初始化過卡，兩者不一定相同；
# 寫回舊值會讓硬體和 kernel 的認知不一致（2026-12-07 曾因此讓卡短暫跑在 59 MHz）。
set -u
CLKSEL=0xff130140
SMP=0xff100628
DEV=/dev/mmcblk1
DBG=/sys/kernel/debug
CLKV=""
MIB=64
PHASES="0:0 0:42 90:0 90:42 180:0 180:42 270:0 270:42"
while [ $# -gt 0 ]; do
    case "$1" in
        --force50) CLKV=0x4009; shift ;;
        --clk) CLKV=$2; shift 2 ;;
        --mib) MIB=$2; shift 2 ;;
        --phases) PHASES=$2; shift 2 ;;
        *) echo "[ERR] 不認得的參數 $1"; exit 2 ;;
    esac
done

rd() { io -4 -r "$1" | awk '{print $2}'; }
wr() { io -4 -w "$1" "$(printf '0x%08x' "$2")" >/dev/null; }
readsha() { timeout 90 dd if=$DEV bs=1M skip=16 count="$1" iflag=direct 2>/dev/null | sha256sum | cut -c1-16; }
ioerr() { dmesg | grep -c "I/O error, dev mmcblk1"; }

[ "$(id -u)" = 0 ] || { echo "[ERR] 要 root"; exit 1; }
case "$(readlink -f /sys/block/mmcblk1/device)" in *ff880000*) ;; *) echo "[ERR] mmcblk1 不在 TF 卡槽"; exit 1 ;; esac
MOUNTS=$(awk '$1 ~ /mmcblk1/ || $1 == "/dev/root" {print $2}' /proc/mounts | sort -r)   # 最後才凍 /
ORIG_CLK=$(rd $CLKSEL); ORIG_SMP=$(rd $SMP)
echo "card=$(cat /sys/block/mmcblk1/device/name) cid=$(cat /sys/block/mmcblk1/device/cid)"
WANT_CLK=""; [ -n "$CLKV" ] && WANT_CLK=$(printf '%08x' $((CLKV)))
echo "before: CLKSEL_CON16=0x$ORIG_CLK SDMMC0_CON1=0x$ORIG_SMP ios_clock=$(grep clock: $DBG/mmc1/ios | tr -d '\t ' | tr '\n' ' ') test_clk=${CLKV:-kernel}"

# 先把會用到的程式都跑一次，確保凍結期間不需要再從卡上讀程式
for t in io dd sha256sum fsfreeze dmesg grep awk cut tr timeout sleep cat date sync sed head tail wc; do command -v $t >/dev/null || { echo "[ERR] 缺 $t"; exit 1; }; $t --version >/dev/null 2>&1; done
REF8=$(readsha 8); REF=$(readsha "$MIB")
echo "reference sha (8 MiB / $MIB MiB) = $REF8 / $REF"

freeze() { sync; for m in $MOUNTS; do fsfreeze -f "$m" 2>/dev/null; done; }   # vfat 不支援凍結，略過
thaw() { for m in $(echo "$MOUNTS" | sort); do fsfreeze -u "$m" 2>/dev/null; done; }
kernel_clk() {  # 依 kernel 記的來源 PLL 與頻率，算出 CLKSEL 低 16 bit 應該是多少
    local par rate prate sel
    par=$(cat $DBG/clk/cclk_sdmmc0/clk_parent); rate=$(cat $DBG/clk/cclk_sdmmc0/clk_rate); prate=$(cat $DBG/clk/$par/clk_rate)
    case "$par" in gpll) sel=0 ;; cpll) sel=1 ;; *) return 1 ;; esac
    echo $(( (sel << 14) | ((prate + rate / 2) / rate - 1) ))
}
kernel_smp() {  # 依裝置樹的 rockchip,default-sample-phase（沒有就是 0），用 kernel 驅動的公式算出 SDMMC0_CON1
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
trap 'restore; thaw' EXIT

echo "file dw_mmc.c +p" > $DBG/dynamic_debug/control 2>/dev/null
reqdbg() { echo "func mmc_request_done $1" > $DBG/dynamic_debug/control 2>/dev/null; }
# 判定方式（v2）：讀取出錯時 kernel 會重新初始化卡，並把時脈與相位套回映像的設定，之後重試成功，dd 仍然回報成功。
# 所以「讀到的資料正確」不夠，還要確認測完時暫存器仍是我設的值、kernel log 裡沒有重新初始化。
# kernel log 用 dmesg -w 邊跑邊存到 tmpfs，避免除錯訊息太多把標記沖掉。
reverted() {  # 暫存器被 kernel 改回去了嗎
    [ "$(rd $SMP)" != "$want_smp" ] && return 0
    [ -n "$CLKV" ] && [ "$(rd $CLKSEL)" != "$WANT_CLK" ] && return 0
    return 1
}
printf "%-7s %-6s %-11s %-6s %-6s %-9s %-7s %-9s %-8s %s\n" degree delay reg quick full reverted resets data_err quick_ms "error status (first kinds) | cmd errors"
RUN="$$_$(date +%s)"   # 每次執行唯一，避免把前一次執行留在 kernel log 裡的錯誤算進來
N=0
for ph in $PHASES; do
    N=$((N + 1)); deg=${ph%%:*}; num=${ph##*:}
    val=$(( ((num > 0 ? 1 : 0) << 11) | (num << 3) | ((deg / 90) << 1) ))
    want_smp=$(printf '%08x' $val)
    K=/dev/shm/sweep_kmsg_$N.txt
    freeze
    echo "SWEEP_MARK ${RUN}_$N" > /dev/kmsg
    dmesg -w > $K 2>/dev/null &
    KP=$!
    wr $SMP $((0x0ffe0000 | val))
    [ -n "$CLKV" ] && wr $CLKSEL $((0xc0ff0000 | CLKV))
    got_smp=$(rd $SMP)
    reqdbg +p
    t0=$(date +%s%N); q=$(readsha 8); t1=$(date +%s%N)
    reqdbg -p
    rev=no; reverted && rev=YES
    full="-"
    if [ "$q" = "$REF8" ] && [ $rev = no ]; then
        q=PASS
        f=$(readsha "$MIB")
        reverted && rev=YES
        if [ "$f" = "$REF" ] && [ $rev = no ]; then full=PASS; else full=FAIL; fi
    else
        q=FAIL
    fi
    restore
    thaw
    sleep 2
    kill $KP 2>/dev/null; wait $KP 2>/dev/null
    log=$(sed -n "/SWEEP_MARK ${RUN}_$N\$/,\$p" $K)
    resets=$(echo "$log" | grep -c "mmc1: Bus speed (slot 0) = 400000Hz")
    derr=$(echo "$log" | grep -c "data error, status")
    if [ "$resets" -gt 0 ] || [ "$derr" -gt 0 ]; then
        [ "$q" = PASS ] && q=FAIL
        [ "$full" = PASS ] && full=FAIL
    fi
    bits=$(echo "$log" | sed -n 's/.*data error, status \(0x[0-9a-f]*\).*/\1/p' | sort | uniq -c | sort -rn | head -3 | awk '{printf "%sx%s ", $2, $1}')
    cmde=$(echo "$log" | sed -n 's/.*mmc1: req done (\(CMD[0-9]*\)): \(-[0-9]*\):.*/\1:\2/p' | sort | uniq -c | sort -rn | head -3 | awk '{printf "%sx%s ", $2, $1}')
    printf "%-7s %-6s %-11s %-6s %-6s %-9s %-7s %-9s %-8s %s| %s\n" "$deg" "$num" "0x$got_smp" "$q" "$full" "$rev" "$resets" "$derr" "$(((t1 - t0) / 1000000))" "${bits:--}" "${cmde:--}"
    rm -f $K
done
echo "file dw_mmc.c -p" > $DBG/dynamic_debug/control 2>/dev/null
echo "after: CLKSEL_CON16=0x$(rd $CLKSEL) SDMMC0_CON1=0x$(rd $SMP) ios_clock=$(grep clock: $DBG/mmc1/ios | tr -d '\t ' | tr '\n' ' ') total_ioerr=$(ioerr)"
echo "SWEEP_DONE"
