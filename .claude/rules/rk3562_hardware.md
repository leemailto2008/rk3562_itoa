# RockChip RK3562 硬體查證與燒錄安全規範 (Hardware & Flashing Rules)

## 1. 硬體文件實證原則 (Evidence-First Hardware Verification)
- 查閱 `F:\21_prj_RockChip_RK3562\doc_msic\PET-RK3562-P04_開發板文件\` 時，可使用本機 Python (`pymupdf`) 精準檢索 PDF 頁面，嚴禁憑記憶推猜 RK3562 細節（不可將 RK3566 / RK3568 / RK3588 的暫存器或 BootROM 行為直接套用到 RK3562，必須逐項在 RK3562 TRM 確認）。
- 每個硬體結論必須附帶來源：
  - 例：`來源：Rockchip RK3562 TRM V1.0 Part1.pdf, p.XX`
  - 例：`來源：m1003_main_v1.3_20260831_ok.pdf, p.24 (SDMMC0 / TF Card)`

## 2. 防變磚與磁碟寫入保護 (Anti-Brick & Disk Safety)
- **禁止擅自執行破壞性磁碟或燒錄指令**：任何對實體 SD 卡、USB 磁碟、或板載 eMMC 執行 Raw Write (`dd`、`diskpart`、`RKDevTool` 擦除/燒寫) 之前：
  1. 必須確認原廠 eMMC 備份或 MaskROM 救磚路徑已驗證。
  2. 必須先向 Andrew 確認目標裝置編號與操作步驟。
- 解壓原廠壓縮檔（`.7z` / `.tar.xz`）一律輸出至 `wk_claude/tmp/`，切勿寫入 `doc_msic/`。

## 3. Plan 1 (SD Card Boot) 技術關注點
- **BootROM 啟動優先順序**：確認 RK3562 BootROM 查表順序（FSPI / eMMC / SDMMC0），以及當 eMMC 已存在有效 `idbloader` 時是否會阻擋 SD 卡啟動。
- **硬體層**：檢查 M1003 電路圖上 TF 卡槽的電源切換（3.3V / 1.8V `VCCIO_SD`）、`SDMMC0_DET`、上拉電阻與 eMMC 斷開/MaskROM 測試點。
- **軟體層**：檢查 SPL / U-Boot (`u-boot-spl` / `uboot.img`) 的 `boot_targets`、DTS 中 `sdmmc0` 節點狀態、以及 Kernel `cmdline` / `fstab` 對 `mmcblk` rootfs 掛載路徑的影響。

