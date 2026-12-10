#!/bin/sh
# wk_claude/scripts/wsl_stat_rootfs.sh
# 唯讀：檢查 rootfs 內檔案是否存在（debugfs stat），不修改映像
# 用法: sh wsl_stat_rootfs.sh <image> <rootfs_byte_offset> <file>...
IMG="$1?offset=$2"; shift 2
for p in "$@"; do
  if debugfs -R "stat $p" "$IMG" 2>&1 | grep -q "^Inode:"; then
    echo "EXISTS  $p"
  else
    echo "absent  $p"
  fi
done
