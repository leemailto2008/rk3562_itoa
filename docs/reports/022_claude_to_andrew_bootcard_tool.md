<!-- 快照：to_andrew/022_claude_to_andrew_bootcard_tool.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "022"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "021"
created_at: "2026-12-07T17:05:00+08:00"
artifacts:
  - "wk_claude/tools/rk_mkbootcard.sh"
  - "wk_claude/scripts/serial_run.py"
  - "wk_claude/scripts/board_id.py"
  - "wk_claude/boards.json"
  - "wk_claude/logs/20261207_164319_mkbootcard_sda_rkb1.log"
---

# [022] 製卡工具 rk_mkbootcard：在 rkb1 上用 USB 讀卡機做開機卡（第一張已完成）

## 1. 工具
- 位置：rkb1 的 `/usr/local/sbin/rk_mkbootcard`（原始檔 `wk_claude/tools/rk_mkbootcard.sh`，版本 1.1）。
- 映像：rkb1 的 `/opt/rk_bootcard/stage2_debian11_sd_fixed.img.gz`（1.67 GB，已核對 sha256）和旁邊的 `_manifest.txt`。
- 用法（在 rkb1 的 root shell）：
  1. `rk_mkbootcard list`：列出讀卡機裡的卡和「確認碼」（唯讀）。
  2. `rk_mkbootcard write --dev sda --confirm <確認碼>`：製卡。
  - 選項：`--grow half|full|none`（rootfs 擴到卡的一半／整張／不擴，預設 half）、`--keep-evdev`、`--no-post`（只寫映像）。
- 流程：寫入 → 讀回整份映像比對 sha256 → 備份分區表移到卡尾、擴充 rootfs → fsck、擴大檔案系統、停用 evdev-rce → 把卡從系統卸乾淨。
- 59.5G 的卡實測：寫入 344 秒，讀回比對 257 秒，後處理 15 秒，共約 10 分鐘。

## 2. 防呆
- 只接受「USB、可卸除、有媒體」的 `sdX`。eMMC（ff870000）、板上 TF 卡槽（ff880000）、分區名、不存在的裝置一律拒絕（實測 5 種都拒絕）。
- `--confirm` 必須等於 `list` 顯示的確認碼（裝置名-磁區數）；換卡或換裝置就失效。
- 讀回的 sha256 不符就停，不做後處理。
- 製卡期間暫時遮蔽 rkb1 的自動掛載服務 usbmount（只寫 `/run`，結束自動還原）。
  - 第一次製卡（1.0 版）時，usbmount 在收尾那一刻又掛上卡的一個分區。我手動卸掉後才改出 1.1 版，並用同一張卡實測：分區重新出現時沒有被自動掛載，收尾後卡上沒有任何分區節點或掛載。

## 3. 第一張卡（59.5G，Transcend 讀卡機 `sda`）
- 讀回 sha256 = `ee12296e…b91d0ee1`，`VERIFY_OK`。
- rootfs 分區 860160–62410751（29.3 GiB），PARTUUID 不變；檔案系統 29G，可用 24G。
- `evdev-rce` 已停用；卡內 `/etc/rk_bootcard_info` 記錄製卡資訊。
- 沒有 `first_boot_flag`，所以第一次開機會跑原廠的首次開機設定（這一輪 rootfs 是 sync 掛載，重開一次就恢復）。

## 4. 注意
- 做好的卡和 rkb1 自己的開機卡分區名稱、PARTUUID 相同。**卡留在讀卡機時不要重開 rkb1**，否則 rkb1 可能掛錯 rootfs。
- 這張卡是原始映像做的，不含 rkb1 上後來加的設定（`rkb-eth` 發 IP、ssh 公鑰）。這是刻意的：兩塊板子都發 IP 會衝突。
- 待驗證：rkb2 的 eMMC SPL 是否和 rkb1 一樣會先試 TF 卡。放卡開機看 log 就知道。
