<!-- 快照：doc/PLAN1_SD_BOOT.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
# Plan 1：RK3562 改造為 SD Card (TF Card) Boot 規格與執行計畫

- **計畫編號 (Plan ID)**：`plan1-sd-boot`
- **目標平台 (Target Platform)**：RockChip RK3562 — `PET-RK3562-P04` 主板 / `M1003` 電路設計 (V1.2 / V1.3)
- **目標 (Objective)**：使開發板可從 TF 卡 (SD Card) 完整開機進入目標作業系統 (OS)，同時保留板載 eMMC 的安全還原與切換機制。

---

## 1. 已知硬體與原廠資源盤點 (Verified Baseline)
來源：`doc_msic/PET-RK3562-P04_開發板文件/`
- **SoC**：RockChip RK3562（四核 Cortex-A53 64-bit ARM64，最高 2.0GHz）
- **記憶體 / 儲存**：2GB LPDDR4 + 16GB eMMC + 1× TF 卡槽（主板手冊 P3–P4）
- **燒錄與除錯介面**：Type-C 系統燒錄/調試口、1 個燒寫鍵 (Recovery/MaskROM)、TTL 串口（手冊 P4–P7）
- **電路圖**：
  - `M1003-MAIN-VER1.2-20260604.pdf`
  - `m1003_main_v1.3_20260831_ok.pdf`（33 頁，關鍵頁碼索引已初掃：eMMC/SDMMC/TF/BOOT/MASKROM/DEBUG 分布於 P5, P8, P9, P14, P15, P20, P23, P24, P27, P28, P29, P30, P31）
- **晶片技術手冊**：`Rockchip RK3562 TRM V1.0 Part1.pdf` / `Part2.pdf`
- **原廠映像與工具**（位於 `RK3562_P04_安卓一体屏_广州佩特科技/`）：
  - 映像：`PET_RK3562_P04_Debian.7z`、`PET_RK3562_P04_Ubuntu.7z`、`PET_RK3562_P04_Ubuntu_RT.7z`、`PET_RK3562_P04_Android.7z`
  - 工具：`RKDevTool.7z`、`GZPEITE_ToolChain.tar.xz`、`adb_工具.7z`、`SecureCRT_串口工具.7z`、`电脑端驱动程序_广州佩特.7z`

---

## 2. 階段拆解與檢核清單 (Bottom-Up Bring-up Stages)

依 Andrew 拍板之 **Bottom-Up 階段推進策略**：先打通 SD 卡 Bootloader，再載入 Kernel + DTB，最後加上客製 Debug 能力。

### Stage 0 — 硬體、BootROM 與原廠映像剖析 (Audit & Baseline)
- [x] **Phase 1.1A — RK3562 TRM BootROM 查證**：已目視確認 `TRM Part1 p.13` 順位，且實機證實 `PET-RK3562-P04` 插卡直接冷啟動 SD (`Bootdev(atags): mmc 1`)。
- [x] **Phase 1.1B — M1003 V1.3 vs V1.2 電路圖與 Debug UART 查證**：確認 M1003 `PMUIO1` 為 1.8V、`CON14` 為 NC、V1.3 新增 `J4200`；實機證實 `PET-RK3562-P04` `COM4 @ 115200` 全程輸出 DDR → OP-TEE → BL31 → U-Boot → Kernel。
- [x] **Phase 1.2 — 原廠映像剖析**：已拆解 Debian 11 與 Android 13 映像，確認兩者 U-Boot 同源、FIT 採 `UNLOCKED` + `Vboot=0` + SHA256 校驗、`rootfs.img` 為 4.07 GiB ext4 (`PARTLABEL`)。

### Stage 1 — SD Card Boot / Bootloader Bring-up (已完成 — 見 `to_antigravity/012` & `to_andrew/013`)
- [x] 驗證實體板子 Debug UART (`COM4 @ 115200 8N1`, UART0 `0xff210000`)，抓取原機 Android 13 基準與冷開機完整 Log (`wk_claude/logs/20261204_183057_boot_reboot_android_sdfat_COM4_115200.log`)。
- [x] 實測確立真正 SD 開機機制：eMMC 原廠 SPL (`U-Boot SPL 2017.09`) 依 `spl-boot-order` **優先檢查 TF 卡 (`MMC2`) 的 U-Boot FIT**，故無須清空板載 Android eMMC 或改焊電阻，插卡直接載入 TF 卡上的 Debian U-Boot (`Nov 03 2026 - 20:22:37`)，拔卡自動回退原機 Android 13。
- [x] 在 U-Boot Console (`=>`) 驗證 `mmc list`、`mmc dev 1`、`mmc info` (`SD32G` 29.7 GiB 4-bit 52MHz)、`part list mmc 1`、`rkimgtest mmc 1` (`rc=0`) 與 `boot` 自動跳過 AVB 落入 `boot_fit` 全數通過 (`wk_claude/logs/20261204_184638_stage1_sd_uboot_probe.log`, `20261204_185034_stage1_sd_uboot_autoboot.log`)。

### Stage 2 — Load Kernel + DTB + Full Debian 11 Rootfs (準備寫卡實測)
- [x] 產出並全量驗證 FIT SHA256：`uboot_delay3.img` (`bootdelay=3`) 與 `boot_debug_lv7_sd.img` (`loglevel=7`, 獨立 SD `PARTUUID=614e0000-5344`)。
- [x] 實作並產出完整 eMMC 隔離版 Debian 11 SD 系統映像 `wk_antigravity/out/stage2_debian11_sd_debug.img`（含全零 4 MiB `misc`、`sd_oem`/`sd_userdata`/`sd_gzpeite`/`sd_logo_rk` 分區與同步修補之 `/etc/fstab` + `nofail`，防止誤掛 Android eMMC F2FS `userdata`）。
- [x] (2026-12-07, Claude) 修正 Antigravity 映像的 review 016 問題，產出 `wk_claude/out/stage2/stage2_debian11_sd_fixed.img`：
  - resource `rk-kernel.dtb` 的 bootargs 改成與 FIT fdt 一致；
  - rootfs 停用 `dtb_update.sh`；
  - udev 不為 eMMC (`ff870000.mmc`) 建 `/dev/block/by-name`；
  - `review_sd_image.py` 全部通過。原版 `stage2_debian11_sd_debug.img` 不寫卡。
- [x] (2026-12-07) 卡不離板：經 Type-C J3 USB adb（`adb forward` + 板上 `nc`）串流，由 `rk_sdwrite.sh` 寫入 TF 卡，`VERIFY_OK`。
  - `reboot` 後 SPL 自動從 TF 卡開機 → Debian 11 (kernel 5.10.209) root shell；
  - 掛載點全部在 SD，eMMC 無掛載，`/dev/block/by-name` 只剩 SD 分區（`to_andrew/019`）。
- [x] 驗證 SPL A/B metadata (`misc` LBA `0x6000`+2048 `\0AB0`) 多次重開後 `tries-remain: 7` 是否遞減，必要時設定開機自動標記 `successful=1`。
  - (2026-12-07) reboot 前後 misc 逐位元組相同，CRC `79f1e5bf` 不變。tries 沒有被扣，不需要標記 `successful=1`（`to_andrew/020`）。
- [x] (2026-12-07) 停用 `evdev-rce.service`：沒接觸控螢幕時它每 3 秒失敗重啟並寫 log。首次開機的 `remount,sync` 也已在 reboot 後解除。接上觸控螢幕後要 `systemctl enable` 開回來（`to_andrew/020`）。
- [x] (2026-12-07) 補正備份 GPT 位置（`sgdisk -e`）並擴充 rootfs。依 Andrew 指示擴到卡的一半：
  - p8 = sector 860160–31166463（14.45 GiB），起點、類型、PARTUUID、名稱都不變；線上 `resize2fs`。
  - rootfs 容量 15G，可用 10G（27%）；後半張卡約 14.9 GiB 未分配。reboot 驗證開機正常（`to_andrew/021`）。
- [x] (2026-12-07) 製卡工具 `rk_mkbootcard`（rkb1 上，USB 讀卡機）：寫入、讀回比對、擴充 rootfs、停用 evdev-rce；第一張 59.5G 卡 `VERIFY_OK`（`to_andrew/022`）。
- [x] (2026-12-07) rkb2 的 eMMC SPL 與 rkb1 同版，會先試 TF 卡，eMMC 不用改；SanDisk 32G 卡在 rkb2 正常開機。
- [x] (2026-12-07) MYTEK 59.5G 卡在 50 MHz 高速模式 I/O error：裝置樹 `/mmc@ff880000` `max-frequency` 改 40 MHz，新映像 `stage2_debian11_sd_fixed_sd40m.img`；rkb1 用 MYTEK 卡開機成功（`to_andrew/023`）。
- [x] (2026-12-07) 兩張 MYTEK 卡用 40 MHz 映像重做；rkb2 用其中一張開機成功。
- [x] (2026-12-07) MYTEK 卡根因確認：HS 模式仍從下降緣送資料、DAT 輸出慢（cosim 模擬＋相位掃描）。host 端 50 MHz＋取樣 90° 可全速使用（方案 A，rkb2 開機與 29 分鐘壓力測試通過）。細節見 `to_andrew/024`、`doc/sd_phase_sweep.md`、GitLab issue #1。
- [x] (2026-12-08) 過夜測試通過：rkb2（未修正的 MYTEK 卡，方案 A）8 小時 47 分讀 664 GiB，rkb1（SanDisk，原始設定）讀 668 GiB，資料錯誤、卡重新初始化、I/O error 都是 0；室溫（SoC 41–47 °C）。方案 A、B、C（25／30 MHz）、D 的映像都已備好。細節見 `to_andrew/024` 第 12、13 節、GitLab issue #1 note 3126、3136。
- [x] (2026-12-08) Andrew 決定：卡端要修，由 cosim 改卡的韌體（進行中）；修好後 host 端目標是 50 MHz＋取樣 0°，也就是原始映像 `stage2_debian11_sd_fixed.img`。方案 A（90°）只適用未修正的卡，修好的卡不能用。
- [x] (2026-12-08) cosim 改好韌體的新 MYTEK 卡在 rkb2 實測：50 MHz 可取樣範圍約 −7.5 到 ＋10.25 ns（舊卡 1.1 到 10.6 ns），50 MHz＋取樣 0° 的寫入讀回與連續讀 1 GiB 通過；卡上的開機分區已換成原始的 50 MHz＋0° 版並開機驗證（`wk_claude/tools/sd_boot_swap.sh`）。數據見 GitLab issue #1 note 3165、`to_andrew/024` 第 17 節。
- [x] (2026-12-08) 新卡拉高時脈掃描（執行中強制時脈，50–100 MHz）：8x MHz 可用但取樣要 90° 或 180°，0° 可用到約 74 MHz；59.4、62.5 MHz 與 99 MHz 以上所有取樣點都失敗，SanDisk 對照組在這些頻率正常。原因 cosim 在查。數據見 GitLab issue #1 note 3169、3170，`to_andrew/024` 第 18 節。
- [x] (2026-12-08) 三張新韌體的卡（卡內輸出延遲第 7 級）量完：50 MHz＋0° 都通過（各讀 4 GiB 零錯誤），但 49.5–66 MHz 之間三張都有所有取樣點都失敗的頻率（1、3 號卡 59.4／62.5 MHz，2 號卡 54.0／55.6 MHz）。cosim 判定第 7 級不當最終版。3 號卡在 66 MHz 當掉一次，斷電後恢復。rkb1 與 rkb2 的差異小於 0.25 ns。數據見 GitLab issue #1 note 3194、3196、3204、3208，`to_andrew/024` 第 19 節。
- [x] (2026-12-09) 韌體選級第一輪（cosim note 3197）量完，都在 rkb1：3 號卡第 4 級、2 號卡第 5 級、1 號卡第 6 級。50 MHz＋0° 三張都通過（各讀 4 GiB 零錯誤），但沒有一級全部過準則：第 5、6 級在 62.5 MHz 所有取樣點都失敗，第 4 級在 71.4 MHz；每降一級卡內延遲只少約 0.5 ns，固定的部分約 5.9 ns。細節見 `to_andrew/024` 第 21 節。
- [x] (2026-12-09) 韌體選級第二輪：2 號卡第 0 級不開選項在 rkb1 五條準則全部通過（49.5–99 MHz 沒有失效頻段，50 MHz 轉換區 8.25–9.50 ns，50 MHz＋0° 讀 4 GiB 零錯誤，不斷電重新初始化 3 輪都回來）；1 號卡第 0 級開選項開機時第一筆寫入就失敗，淘汰。cosim 定最終版為第 0 級不開選項（note 3317、3320）。細節見 `to_andrew/024` 第 22 節。
- [x] (2026-12-09) 3 號卡第 0 級不開選項在 rkb1 驗收全部通過：50 MHz 轉換區 8.00–9.00 ns，49.5–99 MHz 沒有失效頻段，50 MHz＋0° 寫入讀回與讀 4 GiB 零錯誤，不斷電重新初始化 3 輪都回來；和 2 號卡幾乎一樣。第 1 次量到一半掉卡，原因是卡沒插緊（`to_andrew/024` 第 22.8 節）。
- [x] (2026-12-10) 1 號卡修正版 FW（第 0 級 HS 時序＋4 項修正，`5a2d982b`）重新製卡後在 rkb2（Config8）跑整套驗收，A～D 全過：50 MHz 轉換區 8.00–9.00 ns，49.5–99 MHz 沒有全錯頻率，50 MHz＋0° 讀 4 GiB 零錯誤，不斷電重新初始化 3/3。99 MHz 有一個轉換區外的單點（4.63 ns），重掃 3 次沒有重現。前一晚用讀卡器燒的那次第一筆寫入就失敗，重開卡後沒有再出現。GitLab issue #1 note 3370、3372；`to_andrew/024` 第 23.7、23.8 節。
- [ ] 2 號卡第 0 級加溫後重掃轉換區與高頻：Andrew 12-10 指示先擱置，要做時他再說。
- [x] (2026-12-10) 3 號卡重新製卡（被拔出時 rootfs 受損），已從 rkb1 讀卡機拔出；下次開機要補標籤。
- [ ] 卡當掉後 kernel 無法自己幫卡斷電（卡槽電源在裝置樹是常開）：韌體定下來後評估改裝置樹，讓 kernel 的重置流程能關卡的電。
- [x] (2026-12-10) rkb2 開機設定可切 Config7／Config8，兩種都實測通過。Config7（ADC 680–681）：沒插卡時從 eMMC 開 Android，重焊沒影響原本開機。Config8（ADC 829）：BootROM 直接執行卡上第 64 磁區的第一階段程式（DDR v1.09＋卡上 SPL `Nov 03 2026 - 20:22:37`，第一次被執行），接著載入卡上 U-Boot（`Bootdev(atags): mmc 1`）→ Debian，用 3 號卡第 0 級，沒有 I/O error。SD 映像不用改。ADC 829 比 Config8 標稱 796 高 33，離 Config9（Do Not Use，910）的中間點 853 只差 24，建議把跳線電阻調到讓 ADC 接近 796。細節見 `to_andrew/024` 第 23 節。
- [ ] （可選）Config8 不插卡上電，確認停在 USB MaskROM（救援路徑）；ADC 調回 796 附近後再開一次機。

### Stage 3 — 加上客製 Debug 能力 (Custom Debug Layer)
- [ ] 啟用完整 `earlycon` / Serial Console Debug、調整 U-Boot `bootdelay` 與互動式環境變數 (env)。
- [ ] 依需求整合 Debug 工具與通道（網路 SSH / Netconsole / ADB / 記憶體與暫存器讀寫工具 `devmem` / `i2c-tools` / `mmc-utils` 等）。
- [ ] 產出可重現的建卡腳本與 SOP，並驗證拔卡回退 / eMMC 還原無變磚風險。

---

## 3. 雙 AI 初始分工 (Initial Division of Labor)
> **2026-12-07 更新**：Andrew 指示 Antigravity 的工作改由 Claude 全部接手（映像建置、SOP、修正）。`wk_antigravity/` 的產出只作為唯讀輸入。

- **Claude (`wk_claude`)**：負責 **Phase 1.1A（RK3562 TRM BootROM 啟動順序與 SDMMC0 規格查證）** 與 **Phase 1.1B（M1003 V1.3 vs V1.2 電路圖 SDMMC0 / eMMC / Debug UART / MaskROM 腳位查證）**。
- **Antigravity (`wk_antigravity`)**：負責 **Phase 1.2（原廠映像結構剖析、工具鏈盤點與 U-Boot/DTB SD 啟動參數檢查）**，並整合雙方發現提出 Plan 1 實作方案草案。
- **交叉審核**：雙方各自產出報告後透過 `to_antigravity/` 與 `to_claude/` 互審，彙整最終方案與待確認事項至 `to_andrew/`。

