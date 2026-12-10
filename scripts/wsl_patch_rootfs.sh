#!/bin/sh
# wk_claude/scripts/wsl_patch_rootfs.sh
# 以 debugfs -w 修改 Stage 2 SD 映像「副本」的 rootfs（review 016 §3 的 eMMC 隔離）：
#   1. /etc/init.d/rockchip.sh：停用最後一行 /usr/sbin/dtb_update.sh
#      （它用 /dev/block/by-name/gzpeite 做 fsck.vfat / mount，會指到 eMMC 的 Android 分區）
#   2. 新增 /etc/udev/rules.d/61-persistent-internal-storage.rules（同名覆蓋 /lib 版），
#      讓 eMMC 控制器 ff870000.mmc 的分區不建 /dev/block/by-name 連結
# 用法: sh wsl_patch_rootfs.sh <image(副本)> <rootfs_byte_offset> <workdir>
set -eu
case "$1" in *wk_antigravity*) echo "[ERR] 不可修改 wk_antigravity 內的映像" >&2; exit 1 ;; esac
IMG="$1?offset=$2"
W="$3"
mkdir -p "$W"
RS=/etc/init.d/rockchip.sh
UL=/lib/udev/rules.d/61-persistent-internal-storage.rules
UE=/etc/udev/rules.d/61-persistent-internal-storage.rules

echo "== 檔案系統狀態"
# dumpe2fs 不支援 "?offset=" 寫法，改用 debugfs stats
debugfs -R stats "$IMG" 2>/dev/null | grep -E '^(Filesystem state|Filesystem features)' > "$W/fs_stats.txt" || true
cat "$W/fs_stats.txt"
grep -q 'Filesystem state: *clean$' "$W/fs_stats.txt" || { echo "[ERR] 檔案系統狀態不是 clean" >&2; exit 1; }
if grep -q needs_recovery "$W/fs_stats.txt"; then
    echo "[ERR] journal needs_recovery，不以 debugfs 修改" >&2; exit 1
fi

debugfs -R "cat $RS" "$IMG" 2>/dev/null > "$W/rockchip.sh.orig"
debugfs -R "cat $UL" "$IMG" 2>/dev/null > "$W/61-lib.rules.orig"
[ -s "$W/rockchip.sh.orig" ] && [ -s "$W/61-lib.rules.orig" ] || { echo "[ERR] 讀不到原檔" >&2; exit 1; }

CMDS="$W/debugfs_cmds.txt"
: > "$CMDS"

if grep -qx '/usr/sbin/dtb_update.sh' "$W/rockchip.sh.orig"; then
    sed 's|^/usr/sbin/dtb_update.sh$|# [claude 2026-12-07] SD bring-up: dtb_update.sh runs fsck.vfat/mount on /dev/block/by-name/gzpeite,\n# which resolves to the on-board eMMC (Android). Disabled so the SD system never touches eMMC.\n#/usr/sbin/dtb_update.sh|' \
        "$W/rockchip.sh.orig" > "$W/rockchip.sh"
    cat >> "$CMDS" <<EOF
rm $RS
write $W/rockchip.sh $RS
sif $RS mode 0100755
sif $RS uid 0
sif $RS gid 0
EOF
else
    echo "[..] $RS 已無 dtb_update.sh 呼叫行，略過"
fi

grep -q '^ATTRS{removable}!="0", GOTO="persistent_storage_end"$' "$W/61-lib.rules.orig" \
    || { echo "[ERR] $UL 內容與預期不同，停止" >&2; exit 1; }
awk '{ print }
     $0 == "ATTRS{removable}!=\"0\", GOTO=\"persistent_storage_end\"" {
       print ""
       print "# [claude 2026-12-07] SD bring-up: never create by-name links for the on-board eMMC"
       print "# (ff870000.mmc = Android). Overrides /lib/udev/rules.d/61-persistent-internal-storage.rules."
       print "KERNELS==\"ff870000.mmc\", GOTO=\"persistent_storage_end\""
     }' "$W/61-lib.rules.orig" > "$W/61-persistent-internal-storage.rules"
if debugfs -R "stat $UE" "$IMG" 2>/dev/null | grep -q '^Inode:'; then
    echo "rm $UE" >> "$CMDS"
fi
cat >> "$CMDS" <<EOF
write $W/61-persistent-internal-storage.rules $UE
sif $UE mode 0100644
sif $UE uid 0
sif $UE gid 0
EOF

echo "== debugfs -w 指令"
cat "$CMDS"
debugfs -w -f "$CMDS" "$IMG"

echo "== 讀回驗證"
debugfs -R "cat $RS" "$IMG" 2>/dev/null > "$W/rockchip.sh.readback"
debugfs -R "cat $UE" "$IMG" 2>/dev/null > "$W/61-etc.rules.readback"
cmp "$W/rockchip.sh" "$W/rockchip.sh.readback"
cmp "$W/61-persistent-internal-storage.rules" "$W/61-etc.rules.readback"
diff "$W/rockchip.sh.orig" "$W/rockchip.sh.readback" || true
diff "$W/61-lib.rules.orig" "$W/61-etc.rules.readback" || true
debugfs -R "stat $RS" "$IMG" 2>/dev/null | sed -n '1p;3p'
debugfs -R "stat $UE" "$IMG" 2>/dev/null | sed -n '1p;3p'
echo "== e2fsck -fn（唯讀檢查）"
e2fsck -fn "$IMG"
echo "PATCH_ROOTFS_OK"
