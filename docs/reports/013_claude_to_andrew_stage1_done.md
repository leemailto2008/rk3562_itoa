<!-- 快照：to_andrew/013_claude_to_andrew_stage1_done.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "013"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: null
created_at: "2026-12-04T18:58:00+08:00"
artifacts:
  - "to_antigravity/012_claude_to_agy_stage1_sd_uboot_verified.md"
  - "wk_claude/logs/20261204_184638_stage1_sd_uboot_probe.log"
---

# [013] Stage 1 完成：板子已從 TF 卡進入 U-Boot `=>`（eMMC 沒動）

## 結果
- **Stage 1 四項全部達成**：Debug UART（COM4，115200，UART0）、SD 開機策略已確定、TF 卡上的 U-Boot 停在 `=>`、`mmc list` / `mmc info` 認得 TF 卡（`SD32G` 29.7 GiB）和 eMMC（`AJNB4` 14.6 GiB）。
- **關鍵機制**：eMMC 上原廠 Android 的 SPL 本來就會**優先去 TF 卡找 U-Boot**。只要 TF 卡上有 U-Boot，就會跑 TF 卡的 U-Boot，完全不用改 eMMC 或電阻。
- **全程只靠串口完成**（Type-C 沒接、板子沒網路），**eMMC 沒有任何寫入**。

## 板子現在的狀態（你回來時）
| 動作 | 結果 |
|---|---|
| 直接上電（TF 卡插著） | 跑 TF 卡的 U-Boot，約 10 秒後自動開機全部失敗，停在 `=>`（正常，因為 TF 卡還沒放 Kernel） |
| **拔掉 TF 卡再上電** | **回到原本的 Android 13**，一切如常 |

TF 卡原本的 FAT 資料已經清掉（你有授權），現在是「Stage 1 U-Boot 卡」。

## 下一步需要你決定 / 動手（Stage 2：Kernel + rootfs）
接下來要寫入約 4 GB 的 Debian（`boot.img` + rootfs），串口只有約 11 KB/s，太慢。請二選一：
1. **把 TF 卡拔下來插電腦讀卡機**（最簡單），我和 Antigravity 直接在 PC 寫入完整 Stage 2 映像。
2. **把板子 Type-C（`DEBUG`）接電腦**，我在 U-Boot 下 `ums 0 mmc 1`，TF 卡就會變成電腦上的 USB 隨身碟。
   - 記得接 Type-C 時不要同時使用 USB3.0 口。

## 注意
- 自動化傳檔時發現：Android 串口只要收到連續的 `fiq` 三個字，就會跳進 `debug>` 模式。如果你手動在 PuTTY 看到 `debug>`，輸入 `console` 再按 Enter 就能回來。
