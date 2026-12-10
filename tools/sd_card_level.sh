#!/bin/bash
# sd_card_level.sh — 一張卡在某一級輸出延遲下的整套量測（GitLab issue #1 note 3196、3197）。
#
# 在板子上自己跑完，不靠串口或 adb 連線撐著。結果寫到 /dev/shm/card_level.txt，最後一行是 CARD_LEVEL_DONE。
# 啟動：nohup setsid bash sd_card_level.sh <代號> [連續讀幾 GiB，預設 4] [步驟，預設 period,fine,read,period2,freq] > /dev/null 2>&1 < /dev/null &
# 進度：grep -c '^===' /dev/shm/card_level.txt；tail -n 1 /dev/shm/card_level.txt
# 環境變數 FREQS 可以換掉頻率清單，格式「clksel:MHz」用空白隔開。
#
# 步驟（可用第三個參數挑選、換順序）：
#   period  50 MHz，整個週期每 1 ns 一個取樣點（20 點），找出失敗區在哪裡。
#   fine    失敗區前後各 2 ns 的範圍，每 0.25 ns 一點，整組重複 3 次。失敗區繞過 0° 也照樣處理。
#           留 2 ns 是因為 1 ns 掃描每點只量一次，邊緣上時過時不過的點會讓範圍估得太窄（2 號卡在 rkb1 遇過）。
#   period2 暖機後再掃整個週期 2 次（1 ns 一點），看轉換區以外有沒有偶發的失敗。預設排在 read 之後。
#   read    50 MHz＋0°（kernel 原本的設定）：寫 32 MiB 讀回，連續讀 N GiB，資料錯誤依種類計數。
#   freq    由低到高 7 個頻率（49.5～66 MHz），每個頻率 8 個取樣點。停止規則見下。
#           環境變數 HIGH 可以再列出 66 MHz 以上的頻率（格式同 FREQS）；只有前面全部乾淨才會做，
#           而且每個頻率先在 0° 和 90° 做短的讀（單一 block 16 次、8 block 一次），沒問題才做 8 點。
# 停止規則（cosim，note 3205 第 3 節）：某個頻率「8 點全部失敗」，或「轉換區以外的取樣點出現逾時」，
# 就停在那個頻率，不再往上。卡的失效頻段裡有機率把卡弄到當掉（要斷電才恢復），所以不刻意掃進去。
#   轉換區以外：取樣時間不在「fine 步驟量到的失敗範圍前後各 1.5 ns」之內（每個週期重複一次）。
#   逾時：dw_mmc 的資料錯誤狀態含 0x200（讀資料逾時）、0x400（host 逾時）或 0x2000（起始位元錯）。
#   轉換區以外只有 CRC 類的錯誤時不停，只在 FREQ 那一行標出來。
#   沒有跑 fine（不知道轉換區在哪）時只套用「8 點全錯」這一條；也可以用環境變數 WIN=起點ps:終點ps 指定。
# read 排在 freq 前面：拉高時脈掃描時卡有可能當掉（2026-12-08，3 號卡在 66 MHz 出現
# 「card never left busy state」，斷電才恢復），先把 50 MHz 的結果拿到手。
# freq 每掃完一個頻率就檢查 kernel log，看到卡當掉就停，並標出是哪個頻率。
# period、fine、freq 用 sd_phase_sweep.sh（唯讀），read 用 sd_hs_check.sh（只寫卡上未分配的區域）。
# 時間換算：延遲格實測每格約 50 ps，所以 1 ns = 20 格，0.25 ns = 5 格；50 MHz 一個週期 = 400 格。
set -u
D=$(dirname "$(readlink -f "$0")"); S=$D/sd_phase_sweep.sh; H=$D/sd_hs_check.sh; P=$D/sd_fail_probe.sh
O=/dev/shm/card_level.txt; MED=/dev/shm/card_level_medium.txt; JR=/dev/shm/card_level_journal.txt
FN=/dev/shm/card_level_fine.txt; FQ=/dev/shm/card_level_freq.txt
LABEL=${1:-unlabelled}; GIB=${2:-4}; STEPS=${3:-period,fine,read,period2,freq}
FREQS=${FREQS:-0x000b:49.5 0x4009:50.0 0x000a:54.0 0x4008:55.6 0x0009:59.4 0x4007:62.5 0x0008:66.0}
HIGH=${HIGH:-}
MARGIN=1500                      # ps，轉換區前後多留的範圍
WA=""; WB=""                     # 轉換區（失敗範圍）的起點與終點，ps，相對 0°；可以超過一個週期
[ -n "${WIN:-}" ] && { WA=${WIN%%:*}; WB=${WIN##*:}; }
exec > $O 2>&1
DEVD=/sys/block/mmcblk1/device
temp() { cat /sys/class/thermal/thermal_zone0/temp; }
ph() { echo "$(( $1 / 100 * 90 )):$(( $1 % 100 ))"; }   # 週期內第幾格 -> 「度數:延遲格數」
hung() { dmesg | grep -c "mmc1: card never left busy state"; }
HUNG0=$(hung)

echo "=== card=$(cat $DEVD/name) label=$LABEL steps=$STEPS cid=$(cat $DEVD/cid) sectors=$(cat /sys/block/mmcblk1/size) temp=$(temp) time=$(date +%F_%T) info=$(cat /etc/rk_bootcard_info 2>/dev/null | tr '\n' ';' | cut -c1-400)"

step_period() {
    local P="" t
    for t in $(seq 0 20 380); do P="$P $(ph $t)"; done
    echo "=== 50MHz whole period, 1 ns step; uptime_s=$(cut -d. -f1 /proc/uptime) temp=$(temp)"
    bash $S --clk 0x4009 --mib 16 --phases "$P" > $MED 2>&1
    grep -v '^before:\|^reference sha\|^SWEEP_DONE' $MED
}

step_period2() {   # 暖機後（排在連續讀之後）再掃整個週期 2 次，看轉換區以外有沒有偶發的失敗
    # 起因：2026-12-09，3 號卡第 4 級，開機後約 70 秒的第一次掃描在 6.0、7.0 ns 各失敗一次，之後重複 60 多次都沒再出現。
    local P="" t
    for t in $(seq 0 20 380); do P="$P $(ph $t)"; done
    echo "=== 50MHz whole period again, 1 ns step x2, after the long read; uptime_s=$(cut -d. -f1 /proc/uptime) temp=$(temp)"
    bash $S --clk 0x4009 --mib 16 --phases "$P $P" 2>&1 | grep --line-buffered -v '^before:\|^reference sha\|^SWEEP_DONE'
}

step_fine() {   # 需要 period 步驟留下的 $MED
    local i s len best bs a b span start count reps k r F ALL nfail deg delay reg quick full rest base t fa fb
    [ -f $MED ] || { echo "=== 50MHz fine: skipped, the whole-period sweep has not been run"; return; }
    for i in $(seq 0 19); do pass[$i]=0; done
    while read -r deg delay reg quick full rest; do
        case "$deg" in ''|*[!0-9]*) continue ;; esac
        case "$delay" in ''|*[!0-9]*) continue ;; esac
        i=$(( (deg / 90 * 100 + delay) / 20 ))
        [ "$quick" = PASS ] && [ "$full" = PASS ] && pass[$i]=1
    done < $MED
    nfail=0; for i in $(seq 0 19); do [ "${pass[$i]}" = 0 ] && nfail=$((nfail + 1)); done
    if [ $nfail = 0 ]; then echo "=== 50MHz fine: skipped, no failing point in the 1 ns sweep"; return; fi
    if [ $nfail = 20 ]; then echo "=== 50MHz fine: skipped, every point of the 1 ns sweep failed"; return; fi
    # 失敗區 = 最長的一段連續通過之外的部分
    best=0; bs=0
    for s in $(seq 0 19); do
        [ "${pass[$s]}" = 1 ] && [ "${pass[$(( (s + 19) % 20 ))]}" = 0 ] || continue
        len=0; while [ $len -lt 20 ] && [ "${pass[$(( (s + len) % 20 ))]}" = 1 ]; do len=$((len + 1)); done
        [ $len -gt $best ] && { best=$len; bs=$s; }
    done
    a=$(( (bs + best) % 20 )); b=$(( (bs + 19) % 20 ))        # 失敗區的第一點與最後一點（ns）
    span=$(( (b - a + 20) % 20 + 1 ))
    start=$(( (a * 20 - 40 + 400) % 400 )); count=$(( (span - 1) * 4 + 17 ))
    reps=3; [ $count -gt 53 ] && reps=1
    F=""; for k in $(seq 0 $((count - 1))); do F="$F $(ph $(( (start + k * 5) % 400 )))"; done
    ALL=""; for r in $(seq 1 $reps); do ALL="$ALL $F"; done
    echo "=== 50MHz fine x$reps: fail region ${a}..${b} ns in the 1 ns sweep ($nfail failing points, $span spanned); fine range $(( (a + 18) % 20 )) to $(( (b + 2) % 20 )) ns, 0.25 ns step, $count points"
    bash $S --clk 0x4009 --mib 16 --phases "$ALL" | grep --line-buffered -v '^before:\|^reference sha\|^SWEEP_DONE' | tee $FN
    # 轉換區的範圍留給 freq 步驟用。先用 1 ns 掃描的結果（前後各放寬 1 ns），細掃有失敗的點就改用細掃的。
    base=$(( a * 20 - 40 ))                                   # 細掃第一點，延遲格數，可以是負的
    WA=$(( (a - 1) * 1000 )); WB=$(( (a + span) * 1000 ))
    i=0; fa=""; fb=""
    while read -r deg delay reg quick full rest; do
        case "$deg" in ''|*[!0-9]*) continue ;; esac
        case "$delay" in ''|*[!0-9]*) continue ;; esac
        k=$(( i % count )); i=$((i + 1))
        if [ "$quick" = PASS ] && [ "$full" = PASS ]; then continue; fi
        t=$(( base + k * 5 ))
        if [ -z "$fa" ] || [ $t -lt $fa ]; then fa=$t; fi
        if [ -z "$fb" ] || [ $t -gt $fb ]; then fb=$t; fi
    done < $FN
    if [ -n "$fa" ]; then WA=$(( fa * 50 )); WB=$(( fb * 50 )); fi
    echo "WINDOW transition region for the stop rule: ${WA}..${WB} ps after 0 deg (fine rows read: $i, failing extent in fine sweep: ${fa:-none}..${fb:-none} elements), margin $MARGIN ps each side"
}

step_read() {
    local MARK to crc other s hit
    echo "=== native 50MHz 0deg: write 32 MiB + read back, then read $GIB GiB"
    MARK="CARD_LEVEL_MARK $$_$(date +%s)"
    echo "$MARK" > /dev/kmsg
    bash $H native 0 0 $((GIB * 1024)) 32
    sleep 3
    journalctl --sync 2>/dev/null
    journalctl -k -b --no-pager -o short-monotonic 2>/dev/null | sed -n "/$MARK\$/,\$p" > $JR
    to=0; crc=0; other=0
    for s in $(sed -n 's/.*data error, status \(0x[0-9a-f]*\).*/\1/p' $JR); do
        hit=0
        [ $(( s & 0x200 )) != 0 ] && { to=$((to + 1)); hit=1; }
        [ $(( s & 0x80 )) != 0 ] && { crc=$((crc + 1)); hit=1; }
        [ $hit = 0 ] && other=$((other + 1))
    done
    echo "LEVEL read ${GIB}GiB at native 50MHz 0deg: data_timeout=$to data_crc=$crc data_other=$other resets=$(grep -c 'mmc1: Bus speed (slot 0) = 400000Hz' $JR) io_err=$(grep -c 'I/O error, dev mmcblk1' $JR) mmc_err_lines=$(grep -c -E 'mmc1: .*(error|timeout)|mmcblk1: .*(error|timeout)' $JR) journal_lines=$(wc -l < $JR)"
}

period_ps() {   # CLKSEL 低 16 bit -> 卡的時脈週期（ps）。卡的時脈 = PLL /(div+1) / 2；GPLL 1188 MHz、CPLL 1000 MHz
    local v=$(( $1 )) sel div
    sel=$(( (v >> 14) & 3 )); div=$(( (v & 0xff) + 1 ))
    if [ $sel = 1 ]; then echo $(( 2000 * div )); else echo $(( 2000000 * div / 1188 )); fi
}

inwin() {   # inwin <取樣時間 ps> <週期 ps>：落在轉換區（含前後 MARGIN）回傳 0。不知道轉換區時一律回傳 0
    local j x
    [ -z "$WA" ] && return 0
    for j in -1 0 1 2; do
        x=$(( $1 + j * $2 ))
        [ $x -ge $(( WA - MARGIN )) ] && [ $x -le $(( WB + MARGIN )) ] && return 0
    done
    return 1
}

freq_one() {   # freq_one <clksel:MHz>：掃 8 個取樣點；回傳 1 表示要停，不再往上
    local c=$1 T npass=0 nrow=0 nout=0 nother=0 list="" deg delay reg quick full rev resets derr ms rest t to tok s
    T=$(period_ps ${c%%:*})
    echo "=== ${c#*:} MHz clk=${c%%:*} period_ps=$T temp=$(temp)"
    bash $S --clk ${c%%:*} --mib 16 2>&1 | grep --line-buffered -E "^[0-9]+ +[0-9]+ +0x|ERR" | tee $FQ
    if [ "$(hung)" != "$HUNG0" ]; then
        echo "=== CARD_HUNG after ${c#*:} MHz: kernel reports 'card never left busy state'; remaining frequencies skipped"
        return 1
    fi
    while read -r deg delay reg quick full rev resets derr ms rest; do
        case "$deg" in ''|*[!0-9]*) continue ;; esac
        case "$delay" in ''|*[!0-9]*) continue ;; esac
        nrow=$((nrow + 1))
        if [ "$quick" = PASS ] && [ "$full" = PASS ]; then npass=$((npass + 1)); continue; fi
        t=$(( deg / 90 * T / 4 + delay * 50 ))
        inwin $t $T && continue
        to=0
        for tok in ${rest%%|*}; do
            s=${tok%x*}
            case "$s" in 0x*) [ $(( s & 0x2600 )) != 0 ] && to=1 ;; esac
        done
        if [ $to = 1 ]; then nout=$((nout + 1)); list="$list $deg:$delay@${t}ps"; else nother=$((nother + 1)); list="$list ($deg:$delay@${t}ps)"; fi
    done < $FQ
    echo "FREQ ${c#*:} MHz: pass=$npass/$nrow outside_window_timeout=$nout outside_window_other=$nother window=${WA:-unknown}..${WB:-unknown}ps points:${list:- none}"
    if [ $nrow -gt 0 ] && [ $npass = 0 ]; then
        echo "=== STOP_RULE at ${c#*:} MHz: all $nrow sample points failed; higher frequencies skipped"
        return 1
    fi
    if [ $nout -gt 0 ]; then
        echo "=== STOP_RULE at ${c#*:} MHz: timeout outside the transition region at$list; higher frequencies skipped"
        return 1
    fi
    return 0
}

precheck() {   # precheck <clksel:MHz>：66 MHz 以上，先在 0° 和 90° 做短的讀；回傳 1 表示不要做 8 點
    local c=$1 T d n bad
    T=$(period_ps ${c%%:*})
    echo "=== ${c#*:} MHz clk=${c%%:*} short-read pre-check at 0 and 90 deg, period_ps=$T temp=$(temp)"
    for d in 0 90; do
        if [ -n "$WA" ] && inwin $(( d / 90 * T / 4 )) $T; then echo "PRECHECK ${c#*:} MHz ${d}deg: skipped, this sample point is inside the transition region"; continue; fi
        PROBE_STEPS="1blk_x16:512:16:0 8blk:4096:1:0" bash $P ${c%%:*} $d 2>&1 | grep --line-buffered -E "^PROBE big|ERR" > $FQ
        sed "s/^/PRECHECK ${c#*:} MHz ${d}deg: /" $FQ
        n=$(grep -c "^PROBE big" $FQ)
        bad=$(grep "^PROBE big" $FQ | grep -c -v -E "rc=0 kept=yes ms=[0-9]+ data=match resets=0 first_err_ms=- ")
        if [ "$(hung)" != "$HUNG0" ]; then echo "=== CARD_HUNG in the pre-check at ${c#*:} MHz ${d}deg"; return 1; fi
        if [ "$n" != 2 ] || [ "$bad" != 0 ]; then
            echo "=== STOP_RULE at ${c#*:} MHz: short reads at ${d}deg are not clean ($bad of $n); 8-point sweep skipped, higher frequencies skipped"
            return 1
        fi
    done
    return 0
}

step_freq() {
    local c
    for c in $FREQS; do freq_one $c || return 1; done
    for c in $HIGH; do
        precheck $c || return 1
        freq_one $c || return 1
    done
    return 0
}

# 看門狗：卡當掉時，正在跑的掃描會卡在解除凍結那一步出不來，所以另外用一個背景迴圈盯著 kernel log。
# 看到卡當掉就在結果檔寫下標記並結束，讓電腦端不用空等。
( while sleep 5; do
      if [ "$(hung)" != "$HUNG0" ]; then
          echo "=== CARD_HUNG at $(date +%T): kernel reports 'card never left busy state'. The card needs a power cycle; the step above is incomplete"
          echo "CARD_LEVEL_DONE"
          break
      fi
  done ) &
WD=$!

for st in $(echo "$STEPS" | tr ',' ' '); do
    case "$st" in
        period) step_period ;;
        fine) step_fine ;;
        read) step_read ;;
        period2) step_period2 ;;
        freq) step_freq || break ;;
        *) echo "=== unknown step $st, skipped" ;;
    esac
done

echo "=== end: clk=$(io -4 -r 0xff130140 | tr -s ' ' | cut -d' ' -f2) smp=$(io -4 -r 0xff100628 | tr -s ' ' | cut -d' ' -f2) ios=$(grep '^clock' /sys/kernel/debug/mmc1/ios | tr -s ' \t' ' ') hung=$(( $(hung) - HUNG0 )) kerr_io=$(journalctl -k -b --no-pager 2>/dev/null | grep -c 'I/O error, dev mmcblk1') ext4=$(journalctl -k -b --no-pager 2>/dev/null | grep -c -E 'EXT4-fs (error|warning)') temp=$(temp) time=$(date +%T)"
kill $WD 2>/dev/null
rm -f $MED $JR $FN $FQ
echo "CARD_LEVEL_DONE"
