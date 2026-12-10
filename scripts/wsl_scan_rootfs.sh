#!/bin/sh
# wk_claude/scripts/wsl_scan_rootfs.sh
# 唯讀：以 debugfs（不加 -w）掃描 SD 映像 rootfs 中開機時可能動到分區的輔助腳本
# 用法: sh wsl_scan_rootfs.sh <image> <rootfs_byte_offset>
IMG="$1?offset=$2"
for d in /usr/bin /usr/sbin /usr/local/bin /etc/init.d /etc/udev/rules.d /lib/udev/rules.d /etc/systemd/system /lib/systemd/system /etc/systemd/system/multi-user.target.wants /etc/systemd/system/sysinit.target.wants; do
  debugfs -R "ls $d" "$IMG" 2>/dev/null | tr -s ' ' '\n' \
    | grep -iE 'resize|helper|partition|mount-|rockchip|firstboot|first-boot|expand|usbdevice|gzpeite|by-name|^61-|fs-|growpart|init\.sh' \
    | sed "s|^|$d/|"
done | sort -u
