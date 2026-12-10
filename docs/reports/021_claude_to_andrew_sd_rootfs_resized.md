<!-- 快照：to_andrew/021_claude_to_andrew_sd_rootfs_resized.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "021"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "020"
created_at: "2026-12-07T14:26:00+08:00"
artifacts:
  - "wk_claude/logs/20261207_141249_debian_sd_layout_readonly_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/logs/20261207_141904_sd_resize_a_precheck_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/logs/20261207_142000_sd_resize_b_gpt_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/logs/20261207_142052_sd_resize_c_fs_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/logs/20261207_142347_sd_resize_final_check_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/scripts/cmds/sd_resize_a_precheck.txt"
  - "wk_claude/scripts/cmds/sd_resize_b_gpt.txt"
  - "wk_claude/scripts/cmds/sd_resize_c_fs.txt"
---

# [021] TF 卡 rootfs 擴到卡的一半：完成，reboot 驗證通過

Andrew 14:17 指示「擴到整張卡一半」。我的解讀：rootfs 從原起點延伸到卡的正中間（對齊 1 MiB），後半張卡留空。

## 1. 結果
| 項目 | 擴充前 | 擴充後 |
|---|---|---|
| p8 rootfs 分區 | sector 860160–9404415（4.07 GiB） | sector 860160–**31166463**（14.45 GiB） |
| 檔案系統 | 4027 MiB，可用 202 MiB（95%） | 14484 MiB，可用 **10236 MiB（27%）** |
| 備份分區表 (backup GPT) | 在 LBA 9,406,463（映像尾） | 在卡尾；`last-lba` = 62333918 |
| 未分配空間 | 約 25.2 GiB | 後半張卡約 **14.9 GiB** |

- p8 的起點、類型、分區 ID `614E0000-5344-4B53-8000-1D28000054A9`、名稱 `rootfs` 都沒變。
- p1–p7 逐字比對沒有變動。
- `sgdisk -v`：`No problems found`；`sfdisk` 之前的兩個警告已消失。

## 2. 做法（全程只寫 TF 卡 `mmcblk1` / ff880000，沒有碰 eMMC）
1. **A 段（唯讀 + 備份）**：確認控制器、卡容量、p8 起點與大小，以及 `/` 確實掛在 p8；備份分區表到 `/root/sd_gpt_before_resize_20261207.bin` 與 `.sfdisk`。
2. **B 段（寫分區表）**：`sgdisk -e` 把備份分區表移到卡尾；`sgdisk -d 8 -n 8:860160:31166463 -t … -c 8:rootfs -u 8:614E0000-…` 重建 p8。
3. **C 段（檔案系統）**：`partx -u --nr 8` 通知 kernel，`resize2fs /dev/mmcblk1p8` 在掛載中擴大（1068032 → 3788288 個 4K 區塊，約 1 秒）。
4. **reboot 驗證**：SPL MMC2 → TF 卡 U-Boot → FIT → kernel 認到 `mmcblk1: p1 … p8` → 掛上 rootfs → Debian 11。開機後 `df` 仍是 15G / 可用 10G，eMMC 沒有任何掛載。

## 3. 還沒做的
- 後半張卡（約 14.9 GiB）目前沒有分區，要怎麼用等你決定。
- `/oem`（13 MiB，100% 滿）和 `/userdata`（5 MiB）的檔案系統比它們 128 MiB 的分區小，這次沒動。
- 之後如果重寫整張映像，分區表會回到映像原本的配置（rootfs 4.07 GiB），要再跑一次這三段。
