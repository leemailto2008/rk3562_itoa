#!/bin/sh
# rk_bootinfo — 顯示 RK3562 的開機設定（SARADC0_BOOT 的 ADC 值）與這次是從哪裡開機的。
# 唯讀：只讀 sysfs、/proc 與兩個儲存裝置的第 64 磁區，不寫任何東西。
# Debian（卡上）與 Android（eMMC）都能跑；讀第 64 磁區要 root。
#
# 用法：rk_bootinfo [-n 取樣次數]（預設 8）
#
# 判斷依據（wk_claude/notes/boot_setting.md、to_andrew/024 第 20、23 節）：
#   - Config 表：m1003_main_v1.3_20260831_ok.pdf p.15（Config Table for SARADC0_BOOT）。
#     BootROM 的判定門檻沒有文件，這裡用相鄰標稱值的中點「推定」。
#   - 第一階段（DDR 初始化＋SPL）是誰：kernel cmdline 的 androidboot.fwver。
#     eMMC 上的 SPL（v1.07, #lxh）會回報 spl-v1.07；卡上的 SPL（Nov 03 2026 20:22:37）不回報。
#     2026-12-10 在 rkb2 實測：Config7 有 spl-v1.07，Config8 沒有。
#     若以後把 eMMC 那份第一階段寫到卡上，這個判斷就不成立。
#   - U-Boot 從哪裡載 kernel：cmdline 的 storagemedia（U-Boot 依 SPL 交來的開機裝置設定）。
#   - rootfs：/ 的 major:minor 對到控制器 ff880000（SD）或 ff870000（eMMC）。

N=8
if [ "$1" = "-n" ] && [ -n "$2" ]; then N=$2; fi

SD_CTRL=ff880000
EMMC_CTRL=ff870000

cmdline_val() {
    tr ' ' '\n' < /proc/cmdline | sed -n "s/^$1=//p" | head -n 1
}

# ---- 板子 ----
serial=$(sed -n 's/^Serial[[:space:]]*:[[:space:]]*//p' /proc/cpuinfo | head -n 1)
# 暱稱表：/usr/local/etc/rk_boards，每行「<cpu serial> <暱稱>」（由 PC 端 boards.json 產生，不進 git）
board=""
if [ -r /usr/local/etc/rk_boards ]; then
    board=$(awk -v s="$serial" '$1 == s {print $2; exit}' /usr/local/etc/rk_boards)
fi
[ -n "$board" ] || board="未登記"
echo "板子：$board（CPU serial $serial）"

# ---- ADC：SARADC0_BOOT = saradc@ff730000 ch0 ----
adc=""
for d in /sys/bus/iio/devices/iio:device*; do
    [ -r "$d/in_voltage0_raw" ] || continue
    case "$(readlink -f "$d" 2>/dev/null)" in
        *ff730000*) adc="$d/in_voltage0_raw"; break ;;
    esac
    [ -z "$adc" ] && adc="$d/in_voltage0_raw"
done

if [ -z "$adc" ]; then
    echo "ADC：讀不到（找不到 saradc 的 in_voltage0_raw）"
else
    i=0; sum=0; min=9999; max=0
    while [ "$i" -lt "$N" ]; do
        v=$(cat "$adc")
        sum=$((sum + v))
        [ "$v" -lt "$min" ] && min=$v
        [ "$v" -gt "$max" ] && max=$v
        i=$((i + 1))
    done
    avg=$(( (sum + N / 2) / N ))
    mv=$(( (avg * 1800 + 511) / 1023 ))

    # Config 表（標稱值、開機順序）
    nominals="0 114 228 342 456 570 683 796 910 1023"
    best=1; bestd=99999; k=1
    for nv in $nominals; do
        dd_=$((avg - nv)); [ "$dd_" -lt 0 ] && dd_=$((-dd_))
        if [ "$dd_" -lt "$bestd" ]; then bestd=$dd_; best=$k; fi
        k=$((k + 1))
    done
    set -- $nominals
    eval "nom=\${$best}"
    lo=0; hi=1023
    if [ "$best" -gt 1 ]; then eval "pv=\${$((best - 1))}"; lo=$(( (pv + nom + 1) / 2 )); fi
    if [ "$best" -lt 10 ]; then eval "nx=\${$((best + 1))}"; hi=$(( (nom + nx) / 2 )); fi
    case "$best" in
        1) mode="USB（MaskROM）" ;;
        3) mode="FSPI → USB" ;;
        6) mode="eMMC → USB" ;;
        7) mode="eMMC → SD 卡 → USB" ;;
        8) mode="SD 卡 → USB" ;;
        10) mode="FSPI → eMMC → SD 卡 → USB" ;;
        *) mode="Do Not Use（電路圖標示不使用）" ;;
    esac
    m_lo=$((avg - lo)); m_hi=$((hi - avg))
    margin=$m_lo; [ "$m_hi" -lt "$margin" ] && margin=$m_hi
    echo "ADC：$avg（$N 次 $min～$max，約 ${mv} mV）→ Config$best：$mode"
    echo "     標稱 $nom；推定門檻 $lo～$hi，最近的邊界還差 $margin"
fi

# ---- 第一階段與 U-Boot ----
fwver=$(cmdline_val androidboot.fwver)
spl=$(echo "$fwver" | tr ',' '\n' | sed -n 's/^spl-//p')
media=$(cmdline_val storagemedia)
s1="?"
if [ -n "$spl" ]; then
    stage1="eMMC 上的 SPL（回報 spl-$spl）→ BootROM 是從 eMMC 開的"; s1="eMMC"
elif [ -n "$fwver" ]; then
    stage1="卡上的 SPL（沒有回報 spl 版本）→ BootROM 是從 SD 卡開的"; s1="SD 卡"
else
    stage1="不明（cmdline 沒有 androidboot.fwver）"
fi
echo "第一階段（DDR＋SPL）：$stage1"
echo "U-Boot 載 kernel 的裝置（storagemedia）：${media:-不明}"
case "$media" in sd) m1="SD 卡" ;; emmc) m1="eMMC" ;; *) m1="?" ;; esac

# ---- rootfs ----
rootmm=""
while read -r _id _pid mm _root mp _rest; do
    [ "$mp" = "/" ] && rootmm=$mm
done < /proc/self/mountinfo
rootdev="不明"; rootwhere=""
if [ -n "$rootmm" ] && [ -e "/sys/dev/block/$rootmm" ]; then
    rp=$(readlink -f "/sys/dev/block/$rootmm")
    rootdev=${rp##*/}
    case "$rp" in
        *$SD_CTRL*) rootwhere="SD 卡" ;;
        *$EMMC_CTRL*) rootwhere="eMMC" ;;
        *) rootwhere="其他（例如 Android 的 dm 裝置）" ;;
    esac
fi
echo "rootfs：$rootdev（$rootwhere）"

# ---- 兩個儲存裝置：卡名、時脈、第 64 磁區有沒有開機程式 ----
for ctrl in $SD_CTRL $EMMC_CTRL; do
    [ "$ctrl" = "$SD_CTRL" ] && label="SD 卡槽" || label="eMMC"
    card=""; blk=""; host=""
    for h in /sys/devices/platform/$ctrl.mmc/mmc_host/mmc*; do
        [ -d "$h" ] || continue
        host=${h##*/}
        for c in "$h"/mmc*:*; do
            [ -d "$c" ] || continue
            card=$(cat "$c/name" 2>/dev/null)
            for b in "$c"/block/mmcblk*; do [ -d "$b" ] && blk=${b##*/}; done
        done
    done
    if [ -z "$card" ]; then
        why=""
        # eMMC 腳位（GPIO1_A0 = EMMC_D0）還是 GPIO 就是 Config8 沒人切腳位（TRM Part1 p.271、p.1322）
        if [ "$ctrl" = "$EMMC_CTRL" ] && command -v io >/dev/null 2>&1; then
            a=$(io -4 -r 0xff060000 2>/dev/null | awk '{print $2}')
            [ -n "$a" ] && [ $(( 0x$a & 0xf )) -eq 0 ] && why="（腳位還是 GPIO：SD 開機時沒人切過去；要看 eMMC 用 rk_emmc on，唯讀）"
        fi
        echo "$label：沒有卡$why"
        continue
    fi
    clk=""
    if [ -r "/sys/kernel/debug/$host/ios" ]; then
        clk=$(sed -n 's/^clock:[[:space:]]*//p' "/sys/kernel/debug/$host/ios" | head -n 1)
        tim=$(sed -n 's/^timing spec:[[:space:]]*[0-9]* (\(.*\))/\1/p' "/sys/kernel/debug/$host/ios" | head -n 1)
        clk="，時脈 $clk${tim:+，$tim}"
    fi
    idb="讀不到（要 root）"
    if [ -n "$blk" ] && [ -r "/dev/$blk" ]; then
        magic=$(dd if="/dev/$blk" bs=512 skip=64 count=1 2>/dev/null | head -c 4)
        case "$magic" in
            RKNS|RRNS) idb="有開機程式（$magic）" ;;
            *) idb="沒有開機程式" ;;
        esac
    fi
    echo "$label：$card（$blk$clk）；第 64 磁區：$idb"
done

# ---- 卡的標籤（rk_mkbootcard 製卡時寫的）----
if [ -r /etc/rk_bootcard_info ]; then
    made=$(sed -n 's/^made_at=//p' /etc/rk_bootcard_info | head -n 1)
    lab=$(sed -n 's/^card_label=//p' /etc/rk_bootcard_info | tail -n 1)
    echo "開機卡：made_at=${made:-?}${lab:+；$lab}"
fi

echo "==> 這次開機：Config${best:-?}，BootROM 從 $s1 讀第一階段 → U-Boot 從 $m1 載 kernel → rootfs 在 ${rootwhere:-?}"
