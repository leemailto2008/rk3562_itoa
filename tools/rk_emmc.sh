#!/bin/sh
# rk_emmc — 從 SD 卡開機（Config8）時，讓 Linux 看得到板上的 eMMC（一律唯讀）。
#
# 用法：rk_emmc status | on | off
#   status  腳位模式、eMMC 有沒有出現、唯讀旗標（只讀，不改任何東西）
#   on      把 eMMC 的 11 支腳切到 eMMC 功能，重新綁定 ff870000 的驅動，
#           出現後把整顆與每個分區都設成唯讀（blockdev --setro）
#   off     腳位改回 GPIO 並重綁驅動，eMMC 的區塊裝置消失（回到開機時的狀態）
# 只改執行中的暫存器與核心狀態，重開機就恢復；不寫 eMMC，也不掛載。
# 不提供讀寫模式：eMMC 是原廠 Android，照規定絕對不寫。
#
# 為什麼需要：
#   Config8 時 BootROM 不碰 eMMC，eMMC 的腳位停在重置值 0（GPIO）；
#   kernel DT 的 mmc@ff870000 沒有 pinctrl（mmc@ff880000 有），所以沒人把腳切過去，
#   控制器 probe 成功但找不到卡。Config7 開機時 BootROM 讀過 eMMC，腳位已經切好，所以看得到。
#   2026-12-15 在 rkb1（Config8）實測：切腳＋重綁後 eMMC 以 HS400ES 200 MHz、8-bit、1.8 V 出現。
#
# 依據（Rockchip RK3562 TRM V1.0 Part1.pdf）：
#   p.271      GPIO1_IOC_GPIO1A_IOMUX_SEL_L @0xFF060000：[31:16] write_enable、各欄位重置值 0 = GPIO、1 = EMMC
#   p.1322-1323 Table 18-1 EMMC Interface：
#              D0-D3 = GPIO1_A0-A3（GPIO1A_IOMUX_SEL_L 0xFF060000）
#              D4-D7 = GPIO1_A4-A7（GPIO1A_IOMUX_SEL_H 0xFF060004）
#              CMD = GPIO1_B0、CLK = GPIO1_B1、STRB = GPIO1_B2（GPIO1B_IOMUX_SEL_L 0xFF060008 [11:0]）
#   每個欄位 4 位元、值 1 = EMMC；寫入時上 16 位元是該位元的寫入致能，所以只動到 B0-B2，不碰 B3。

CTRL=ff870000
DRV=/sys/bus/platform/drivers/sdhci-dwcmshc
DEV=/sys/bus/platform/devices/$CTRL.mmc

die() { echo "[ERR] $*" >&2; exit 1; }

reg() { io -4 -r "$1" | awk '{print $2}'; }

emmc_blk() {
    for b in /sys/devices/platform/$CTRL.mmc/mmc_host/mmc*/mmc*:*/block/mmcblk*; do
        [ -d "$b" ] && { echo "${b##*/}"; return 0; }
    done
    return 1
}

pins_state() {
    a=$(reg 0xff060000); h=$(reg 0xff060004); b=$(reg 0xff060008)
    bl=$(( 0x$b & 0x0fff ))
    if [ "$(( 0x$a & 0xffff ))" -eq $(( 0x1111 )) ] && [ "$(( 0x$h & 0xffff ))" -eq $(( 0x1111 )) ] && [ "$bl" -eq $(( 0x111 )) ]; then
        echo emmc
    elif [ "$(( 0x$a & 0xffff ))" -eq 0 ] && [ "$(( 0x$h & 0xffff ))" -eq 0 ] && [ "$bl" -eq 0 ]; then
        echo gpio
    else
        echo mixed
    fi
}

cmd_status() {
    a=$(reg 0xff060000); h=$(reg 0xff060004); b=$(reg 0xff060008)
    echo "腳位：GPIO1A_IOMUX_SEL_L=0x$a  GPIO1A_IOMUX_SEL_H=0x$h  GPIO1B_IOMUX_SEL_L=0x$b → $(pins_state)"
    if blk=$(emmc_blk); then
        ios=/sys/kernel/debug/$(basename "$(dirname "$(readlink -f /sys/block/$blk/device)")")/ios
        clk=$(sed -n 's/^clock:[[:space:]]*//p' "$ios" 2>/dev/null | head -n 1)
        tim=$(sed -n 's/^timing spec:[[:space:]]*[0-9]* (\(.*\))/\1/p' "$ios" 2>/dev/null | head -n 1)
        rw=0; for p in /sys/block/$blk/ro /sys/block/$blk/$blk*/ro; do [ "$(cat "$p")" = 0 ] && rw=$((rw + 1)); done
        echo "eMMC：/dev/$blk $(cat /sys/block/$blk/device/name)，$(( $(cat /sys/block/$blk/size) / 2097152 )) GiB，時脈 ${clk:-?}${tim:+，$tim}"
        if [ "$rw" -eq 0 ]; then echo "唯讀：整顆與所有分區都是唯讀"; else echo "唯讀：有 $rw 個不是唯讀（rk_emmc on 會補設）"; fi
        mnt=$(grep "^/dev/$blk" /proc/mounts)
        [ -n "$mnt" ] && echo "[WARN] 有掛載：$mnt"
    else
        echo "eMMC：沒出現"
    fi
    echo "EMMC_STATUS=$(emmc_blk >/dev/null && echo present || echo absent)"
}

set_ro() {
    blk=$1
    for d in /dev/$blk /dev/${blk}p* /dev/${blk}boot0 /dev/${blk}boot1; do
        [ -b "$d" ] && blockdev --setro "$d"
    done
}

cmd_on() {
    if blk=$(emmc_blk); then
        echo "eMMC 已經在了（/dev/$blk），只補設唯讀"
        set_ro "$blk"; cmd_status; return 0
    fi
    [ -e "$DEV" ] || die "沒有 $CTRL.mmc 這個裝置"
    [ -d "$DRV" ] || die "沒有 sdhci-dwcmshc 驅動"
    io -4 -w 0xff060000 0xffff1111
    io -4 -w 0xff060004 0xffff1111
    io -4 -w 0xff060008 0x0fff0111
    [ "$(pins_state)" = emmc ] || die "腳位沒切成功：$(reg 0xff060000) $(reg 0xff060004) $(reg 0xff060008)"
    [ -e "$DEV/driver" ] && echo "$CTRL.mmc" > "$DRV/unbind"
    sleep 1
    echo "$CTRL.mmc" > "$DRV/bind" || die "bind 失敗"
    i=0
    while [ $i -lt 10 ]; do
        blk=$(emmc_blk) && break
        sleep 1; i=$((i + 1))
    done
    [ -n "$blk" ] || { dmesg | grep -i "mmc0\|$CTRL" | tail -n 8; die "重綁後 10 秒內 eMMC 沒出現"; }
    udevadm settle 2>/dev/null
    set_ro "$blk"
    cmd_status
}

cmd_off() {
    blk=$(emmc_blk) && grep -q "^/dev/$blk" /proc/mounts && die "/dev/$blk 有掛載，先卸載"
    [ -e "$DEV/driver" ] && echo "$CTRL.mmc" > "$DRV/unbind"
    io -4 -w 0xff060000 0xffff0000
    io -4 -w 0xff060004 0xffff0000
    io -4 -w 0xff060008 0x0fff0000
    echo "$CTRL.mmc" > "$DRV/bind"
    echo "腳位改回 GPIO，驅動重新綁定（回到開機時的狀態：控制器在、沒有卡）"
    cmd_status
}

[ "$(id -u)" = 0 ] || die "要 root"
command -v io >/dev/null || die "找不到 io 工具"
case "$1" in
    status) cmd_status ;;
    on) cmd_on ;;
    off) cmd_off ;;
    *) sed -n '2,10p' "$0"; exit 2 ;;
esac
