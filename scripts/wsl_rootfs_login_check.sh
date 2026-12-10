#!/bin/sh
# wk_claude/scripts/wsl_rootfs_login_check.sh
# 唯讀：查 rootfs 的串口登入設定與待修改檔案的現況（debugfs 不加 -w）
# 用法: sh wsl_rootfs_login_check.sh <image> <rootfs_byte_offset>
IMG="$1?offset=$2"
d() { echo "### $*"; debugfs -R "$*" "$IMG" 2>/dev/null; }
debugfs -V 2>&1 | head -1
d "ls -l /etc/udev/rules.d"
d "stat /etc/init.d/rockchip.sh" | head -8
d "ls -l /etc/systemd/system/getty.target.wants"
d "ls -l /etc/systemd/system/serial-getty@.service.d"
d "ls -l /etc/systemd/system/serial-getty@ttyFIQ0.service.d"
d "ls -l /lib/systemd/system/serial-getty@.service.d"
echo "### serial-getty ExecStart"
debugfs -R "cat /lib/systemd/system/serial-getty@.service" "$IMG" 2>/dev/null | grep -E '^ExecStart'
for f in /etc/systemd/system/serial-getty@.service.d/override.conf /etc/systemd/system/serial-getty@ttyFIQ0.service.d/override.conf /etc/systemd/system/getty@.service.d/override.conf; do
  echo "### $f"; debugfs -R "cat $f" "$IMG" 2>/dev/null
done
echo "### shadow: root/linaro password field type (hash not printed)"
debugfs -R "cat /etc/shadow" "$IMG" 2>/dev/null | awk -F: '$1=="root"||$1=="linaro"||$1=="debian"||$1=="rock"{p=$2; t=(p==""?"EMPTY":(p ~ /^[!*]/?"LOCKED("substr(p,1,1)")":"HASH(" substr(p,1,3) ")")); print $1, t}'
echo "### passwd users with shells"
debugfs -R "cat /etc/passwd" "$IMG" 2>/dev/null | awk -F: '$7 ~ /(bash|sh)$/ {print $1, $3, $7}'
echo "### securetty / inittab"
debugfs -R "cat /etc/securetty" "$IMG" 2>/dev/null | grep -i fiq
