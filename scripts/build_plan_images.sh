#!/bin/bash
# build_plan_images.sh — 做方案 C（25、30 MHz＋0°）與方案 D（40 MHz＋55°，實際約 3.2 ns）的映像，各自審查並打包。
# 只在電腦上產生檔案，不寫卡、不動板子。（GitLab rk_dbg_ai_handshake_messages issue #1，dr 12-07 21:1x 的交辦）
set -u
cd "$(dirname "$0")"
S=../out/stage2
L=../logs/20261207_build_plan_images.log
: > "$L"
one() {  # $1=輸出名稱（不含副檔名） 其餘=fix_stage2_image.py 的子命令與參數
    local name=$1; shift
    echo "=== $name  $(date +%T)" | tee -a "$L"
    if [ -f "$S/$name.img.gz" ] && [ -f "$S/${name}_manifest.txt" ]; then echo "已存在，略過" | tee -a "$L"; return 0; fi
    python -X utf8 fix_stage2_image.py "$@" --dst "$S/$name.img" >> "$L" 2>&1 || { echo "BUILD_FAIL $name" | tee -a "$L"; return 1; }
    python -X utf8 review_sd_image.py "$S/$name.img" > "../logs/review_$name.txt" 2>&1
    grep -q "全部通過" "../logs/review_$name.txt" || { echo "REVIEW_FAIL $name" | tee -a "$L"; return 1; }
    python -X utf8 fix_stage2_image.py package --img "$S/$name.img" >> "$L" 2>&1 || { echo "PACKAGE_FAIL $name" | tee -a "$L"; return 1; }
    echo "OK $name $(sed -n 's/^image_sha256=//p' "$S/${name}_manifest.txt")" | tee -a "$L"
}
one stage2_debian11_sd_fixed_sd25m     sdclk   --src "$S/stage2_debian11_sd_fixed.img"      --hz 25000000
one stage2_debian11_sd_fixed_sd30m     sdclk   --src "$S/stage2_debian11_sd_fixed.img"      --hz 30000000
one stage2_debian11_sd_fixed_sd40m_p55 sdphase --src "$S/stage2_debian11_sd_fixed_sd40m.img" --hz 40000000 --phase 55
echo "BUILD_ALL_DONE $(date +%T)" | tee -a "$L"
