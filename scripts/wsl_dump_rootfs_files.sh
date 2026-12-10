#!/bin/sh
# wk_claude/scripts/wsl_dump_rootfs_files.sh
# 唯讀：用 debugfs cat 把 rootfs 中指定檔案倒到本機目錄（不修改映像）
# 用法: sh wsl_dump_rootfs_files.sh <image> <rootfs_byte_offset> <out_dir> <file>...
IMG="$1?offset=$2"; OUT="$3"; shift 3
mkdir -p "$OUT"
for p in "$@"; do
  name=$(echo "$p" | sed 's|^/||; s|/|__|g')
  debugfs -R "cat $p" "$IMG" > "$OUT/$name" 2>/dev/null
  echo "$(wc -c < "$OUT/$name") $p"
done
