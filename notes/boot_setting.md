# RK3562 開機裝置設定 (Boot Device Setting) — PET-RK3562-P04

- 建立：2026-12-07（Claude）
- 範圍：RK3562 從哪個儲存裝置開機（eMMC / SD (TF) 卡 / SPI NAND / SPI NOR / USB），每一層由誰決定、設定在哪、證據在哪一頁文件或哪一份程式。
- 路徑皆相對於專案根目錄 `F:\21_prj_RockChip_RK3562\`。

**證據標記**

| 標記 | 意義 |
|---|---|
| 【TRM】 | `doc_msic/PET-RK3562-P04_開發板文件/Rockchip RK3562 TRM V1.0 Part1.pdf` / `Part2.pdf` |
| 【SCH】 | `doc_msic/PET-RK3562-P04_開發板文件/m1003_main_v1.3_20260831_ok.pdf`（V1.2 為 `M1003-MAIN-VER1.2-20260604.pdf`）。**這是 M1003 的圖，不是 PET 板自己的電路圖**，見 §10 |
| 【手冊】 | `doc_msic/PET-RK3562-P04_開發板文件/3795558655PET_RK3562_P04（标准款）安卓通用主板用户手册.pdf` |
| 【IMG】 | 從原廠映像檔直接解出的內容（附檔名與偏移） |
| 【LOG】 | `wk_claude/logs/` 內的實機 UART 紀錄（附行號） |
| 【實測】 | 2026-12-07 在實機上讀到的值 |
| 【SRC】 | 上游 Rockchip 原始碼（`rockchip-linux/u-boot` `next-dev` @ `1c535d65`、`rockchip-linux/kernel` `develop-5.10`）。板廠原始碼沒有提供，這裡是用映像內的字串與 DTB 對照出對應檔案，行號可能與板上版本略有出入 |

---

## 1. 結論 (Summary)

1. **晶片支援的開機裝置**：SPI NOR、SPI NAND、eMMC、SD 卡，另可經 USB OTG 下載。【TRM Part1 p.12】
2. **BootROM 的查找順序**：SPI NOR → SPI NAND → eMMC → SD 卡 → USB。【TRM Part1 p.13 Fig.1-1】
3. **硬體 Strap `SARADC0_BOOT`** 決定 BootROM 實際會試哪幾個裝置（10 種組合）。【SCH p.15】
4. **這塊 PET 板實測 `SARADC0_BOOT` = 681，對應 Config7：eMMC → SD 卡 → USB。**【實測】
   M1003 圖面畫的是 Config6（eMMC → USB），兩者不同，以實測為準。
5. **目前實際的開機路徑**：
   BootROM 從 **eMMC** 讀到 IDB（DDR 初始化 + SPL）→ SPL 依 `u-boot,spl-boot-order` 先找 **SD**、再找 eMMC 載入 U-Boot → U-Boot 沿用 SPL 交過來的裝置 → Kernel。
   所以：**插著有 U-Boot FIT 的 TF 卡 = 從 SD 開機；拔卡 = 從 eMMC 開機**，eMMC 不用改。【LOG】
6. **SPI NAND / SPI NOR**：晶片、SPL、U-Boot 都支援，但這塊板沒有 SPI Flash（SPL 探測 ID 全為 0；FSPI 與 eMMC 共用同一組腳；Kernel DTB 的 `sfc` 是 `disabled`）。
7. **並列式 NAND (Raw NAND)**：不在 TRM 的開機裝置清單內。U-Boot 環境變數裡的 `rknand` 只是通用腳本的字串。

---

## 2. 開機鏈與各層決策點 (Boot Chain)

```
上電
 │
 ├─ ① BootROM（晶片內建，不可改）
 │     讀 SARADC0_BOOT → 決定候選裝置 → 逐一找 ID Block (IDB)
 │     本板：eMMC → SD → USB (MaskROM)
 │
 ├─ ② DDR 初始化 + SPL（放在 IDB 內；本板目前來自 eMMC）
 │     依 SPL 內嵌 DTB 的 u-boot,spl-boot-order 找 U-Boot FIT
 │     SD → eMMC → SPI NAND → SPI NOR
 │
 ├─ ③ U-Boot（FIT = ATF + OP-TEE + U-Boot）
 │     開機裝置優先序：assign > atags（SPL 傳入）> rkimg_bootdev 掃描
 │     bootcmd：boot_android → boot_fit → bootrkp → distro_bootcmd
 │
 └─ ④ Kernel
       cmdline 帶 storagemedia=emmc|sd；root= 決定根檔案系統 (rootfs)
```

| 層 | 誰決定開機裝置 | 設定放在哪 | 能不能改 |
|---|---|---|---|
| ① BootROM | `SARADC0_BOOT` 分壓電阻 | 板上兩顆電阻 | 要改焊 |
| ② SPL | `/chosen/u-boot,spl-boot-order` | SPL 內嵌的 DTB（在 IDB 裡） | 要重編 SPL 並重寫 IDB |
| ③ U-Boot | atags（來自 SPL），其次環境變數 `rkimg_bootdev` | `uboot.img` | 換 `uboot.img` 或改 env |
| ④ Kernel | `root=`、`storagemedia=` | `boot.img` 的 DTB `bootargs` + U-Boot 附加 | 換 `boot.img` |

---

## 3. ① BootROM 層

### 3.1 支援的開機裝置

| 裝置 | 資料寬度 | 介面 |
|---|---|---|
| Serial NOR Flash | 1-bit 或 4-bit | FSPI IO |
| Serial NAND Flash | 1-bit | FSPI IO |
| eMMC | 8-bit | eMMC |
| SDMMC Card | 4-bit | SDMMC |
| USB OTG | — | 下載程式碼 (download) 用 |

來源：【TRM Part1 p.12, §1.2 System Boot】

### 3.2 查找順序

`SPI NOR → SPI NAND → eMMC → SDMMC → 初始化 USB（等待下載）`

每一步檢查該裝置上的 ID Block，正確就把 DDR 初始化碼讀進 `SYSTEM_SRAM` 執行，再把後段載入 DDR 執行。
來源：【TRM Part1 p.13, Fig.1-1 RK3562 Boot Procedure Flow】

BootROM 位址：上電時 CPU 從 `0xFFFF0000` 取第一道指令；BootRom 36KB，可由 `PMU_SGRF_SOC_CON1[7:6]` 重映射 (remap)。【TRM Part1 p.10–11】

### 3.3 硬體 Strap：`SARADC0_BOOT`

`SARADC0_BOOT` 腳由 `Rup`（接 `VCC_1V8`）與 `Rdown`（接地）分壓，BootROM 依 ADC 值選開機模式。

| Config | Rup | Rdown | ADC 標稱值 | 開機模式 (Boot Mode) |
|---|---|---|---|---|
| Config1 | DNP | 100K | 0 | USB（MaskROM 模式） |
| Config2 | 100K | 12K | 114 | Do Not Use |
| Config3 | 100K | 27K | 228 | FSPI → USB |
| Config4 | 100K | 51K | 342 | Do Not Use |
| Config5 | 100K | 82K | 456 | Do Not Use |
| Config6 | 100K | 120K | 570 | eMMC → USB |
| **Config7** | 100K | 200K | **683** | **eMMC → SD Card → USB**（本板實測） |
| Config8 | 100K | 330K | 796 | SD Card → USB |
| Config9 | 100K | 820K | 910 | Do Not Use |
| Config10 | 100K | NC | 1023 | FSPI → eMMC → SD Card → USB |

來源：【SCH V1.3 p.15, `Config Table for SARADC0_BOOT`】；V1.2 p.15 的表與電阻值完全相同。

補充：
- M1003 圖面上 `R1502` = 100K、`R1503` = 120K，圖中 Config6 以紅字標示。【SCH p.15】
- SARADC 是 10-bit、輸入範圍 0–1.8V，與表中 0–1023 的刻度一致。【TRM Part2 p.1523, Chapter 23 SARADC】
- 表中 ADC 值是等間距（約每 114 一格）的標稱值，不是分壓公式的精確值（例：100K/120K 算出來是 558，表列 570）。
- **TRM 沒有記載這個 Strap**（Part1 全文搜尋 `boot` 只有 p.12–13 的流程），BootROM 內部的判定門檻沒有文件可查，只有電路圖這張表。

### 3.4 本板實測

在 SD 上的 Debian（kernel 5.10.209）經 adb 讀取，唯讀：

```
/sys/bus/iio/devices/iio:device0   name=ff730000.saradc
  in_voltage0_raw = 681   （連讀 8 次都是 681）
  in_voltage1_raw = 1020
  in_voltage_scale = 1.757812500   （= 1800 mV / 1024）
```

- 681 最接近 Config7 的 683（距 Config6 的 570、Config8 的 796 都超過 110）。
- 681 也符合 100K / 200K 的分壓計算值（1023 × 200 / 300 = 682）。
- 通道 0 = `SARADC0_BOOT` 是依電路圖腳位排列（`SARADC0_BOOT`、`SARADC0_IN1` … `IN7`）推定【SCH p.15】；通道 1 讀到 1020（上拉、沒按鍵）與 `adc-keys` 用通道 1 的設定相符，可作旁證。
- 原始輸出：`wk_claude/tmp/boot_setting/adb_saradc_read.txt`

**推論**：依 Config7，eMMC 的 IDB 無效時 BootROM 會接著讀 SD 卡。這一步還沒在實機上驗證（需要讓 eMMC 的 IDB 失效，屬破壞性操作）。

旁證：SD 卡 LBA `0x40` 已放了 Debian 版 IDB，但每次開機印出的 SPL 版本都是 eMMC 上那一份（見 §5.1），表示 BootROM 先讀 eMMC。【LOG `20261207_103019_stage2_first_boot_COM4_115200.log` L95】

### 3.5 MaskROM / USB 下載

| 方式 | 說明 | 來源 |
|---|---|---|
| 燒寫鍵 `SW1` | 板背面絲印 `maskrom` / `SW1` / `KEY`。斷電 → 接 Type-C → 按住燒寫鍵 → 上電 → 進 MaskROM | 【手冊 p.2 背面照、p.6、p.8】 |
| 測試點（M1003） | `TP9200`（經 `R5905` 100R 接 `SARADC0_BOOT`）短接 `TP9201`（GND），ADC = 0 → Config1 | 【SCH V1.3 p.31；V1.2 p.30】 |
| RKDevTool 切換 | 系統開著時 RKDevTool 認到 ADB 裝置，按「切換」進 Loader 模式；Loader 可再切到 MaskROM | 【手冊 p.7】【RKDevTool `开发工具使用文档_v1.0.pdf` p.5–6】 |
| SPL 熱鍵 `Ctrl+B` | 板上 SPL 內含字串 `ctrl+b: Bootrom download!`；**未實測** | 【IMG】Android `MiniLoaderAll.bin` `FlashBoot`+`0x31adc`；【SRC】`arch/arm/mach-rockchip/spl.c` L171–178 |

MaskROM 下可做的事：下載 Boot 到 DDR（不寫儲存）、燒 Loader（產生 IDBlock 寫入儲存）、擦除（`emmc|nor|nand`）、多儲存裝置切換。【RKDevTool 文檔 p.3、p.8、p.9】

### 3.6 IDB 的位置與內容

- eMMC / SD 卡：**LBA `0x40`（第 64 個磁區）**。
  - 【SRC】`cmd/rkimgtest.c` L28 讀第 64 區塊，L35 / L50 比對標頭 `0xFCDC8C3B`（舊）或 `RKNS` / `RRNS`（新）。
  - 【LOG】`wk_claude/logs/review_stage2_debian11_sd_fixed.txt` L27–29：SD 映像 LBA `0x40` magic = `RKNS`。
- 內容來自 `MiniLoaderAll.bin` 的三個 loader 項目：`FlashHead`（`RKNS` 標頭）+ `FlashData`（DDR 初始化 `rk3562_ddr_1332MHz_v1.09`）+ `FlashBoot`（SPL）。這三項在檔案內以 RC4 逐磁區加密。【IMG】
- SPI NOR / SPI NAND 上 IDB 放在哪：沒有查到文件，未確認。

---

## 4. 板上各儲存介面現況 (Storage Interfaces)

| 裝置 | 控制器 / 基址 | 腳位 | 本板狀態 | 來源 |
|---|---|---|---|---|
| eMMC | `EMMC` `0xFF870000`（`rockchip,rk3562-dwcmshc`） | `GPIO1_A0–A7` = D0–D7、`GPIO1_B0` = CMD、`GPIO1_B1` = CLK、`GPIO1_B2` = STRB；VCCIO2 | 有。`AJNB4R` 14.6 GiB，HS400 Enhanced Strobe | 【TRM Part1 p.10、p.271–272、Ch.18 p.1264】【SCH p.14、p.23】【LOG】 |
| SD / TF 卡 | `SDMMC0` `0xFF880000`（`rockchip,rk3562-dw-mshc`） | `GPIO1_B3`–`GPIO1_C0` = D0–D3 / CMD / CLK；VCCIO3；卡偵測 `SDMMC0_DETN` = `GPIO0_A4` | 有。4-bit | 【TRM Part1 p.10、p.272、Ch.17 p.1202】【SCH p.12、p.14、p.24】 |
| SPI NOR / SPI NAND | `SFC`（FSPI）`0xFF860000`（`rockchip,sfc`） | `FSPI_D0–D3` / `CSN0` / `CLK` / `CSN1` 與 eMMC 的 D0–D3 / CMD / CLK / STRB **共用同一組腳** | 沒有 SPI Flash | 見下 |
| SDIO（WiFi） | `SDMMC1` `0xFF890000` | — | 不是開機裝置 | 【IMG】Kernel DTB |
| USB OTG | Type-C `J3`（DEBUG） | — | MaskROM / Loader 下載、adb | 【手冊 p.2、p.4、p.7–8】 |

**FSPI 與 eMMC 共用腳位**：`GPIO1_IOC_GPIO1A_IOMUX_SEL_L`（`0xFF060000`+`0x0000`）中 `gpio1a0_sel`：`1` = `EMMC_D0`、`2` = `FSPI_D0`；`GPIO1B_IOMUX_SEL_L` 中 `gpio1b0_sel`：`1` = `EMMC_CMD`、`2` = `FSPI_CSN0`，`gpio1b1_sel`：`1` = `EMMC_CLK`、`2` = `FSPI_CLK`。【TRM Part1 p.271–272】
所以同一塊板上 eMMC 與 SPI Flash 只能擇一。電路圖註明 `Default: eMMC`，方塊圖寫 `eMMC5.1 or SPI Flash`。【SCH p.14、p.9】

**判定沒有 SPI Flash 的依據**：
- SPL 開機時探測 SFC，回傳 ID 全為 0：`sfc cmd=00H(6BH-x4)` / `unknown raw ID 0 0 0` / `unrecognized JEDEC id bytes: 00, 00, 00`。【LOG `20261204_183057_boot_reboot_android_sdfat_COM4_115200.log` L97–99】
- Kernel DTB 中 `/spi@ff860000`（`rockchip,sfc`）`status = "disabled"`（Android 與 Debian 都是）。【IMG】
- M1003 電路圖的目錄頁列有 `43.Flash-SPI_Flash(option)`，但實際 33 頁中沒有這一頁。【SCH p.2】

**TF 卡槽的版本差異（M1003）**：V1.2 沒有 TF 卡槽；V1.3 新增 `J4200`（`TF1007FH`）、SD 電源開關 `Q2201`（`VCC3V3_SYS` → `VCC3V3_SD`，由 `SDMMC_PWREN_L` 控制）、`SDMMC0_D0` / `CMD` 上拉位 `R1412` / `R1413`（`NC/10K`）。【SCH V1.3 p.14、p.20、p.24】

FSPI 控制器本身支援 Serial NOR / Serial NAND、Single/Dual/Quad IO、2 個 CS#。【TRM Part2 p.1383, Chapter 15 FSPI】

---

## 5. ② SPL 層

### 5.1 板上跑的是哪一份 SPL

| 位置 | SPL 版本字串 | 來源檔 |
|---|---|---|
| **eMMC（實際執行）** | `U-Boot SPL 2017.09-g3aa32998d6d-250107 #lxh (Jan 08 2025 - 17:06:21), fwver: v1.07` | Android `MiniLoaderAll.bin` 的 `FlashBoot`（偏移 `0x341bc`，大小 `0x40000`） |
| SD 卡 LBA `0x40`（目前沒被執行） | `U-Boot SPL 2017.09 (Nov 03 2026 - 20:22:37)` | Debian `MiniLoaderAll.bin` 的 `FlashBoot`（偏移 `0x341bc`，大小 `0x3d800`） |

檔案位置：`wk_antigravity/tmp/android_unpacked/stage2/MiniLoaderAll.bin`、`wk_antigravity/tmp/debian_unpacked/stage2/MiniLoaderAll.bin`（解自 `doc_msic/…/烧写镜像/PET_RK3562_P04_Android.7z` / `PET_RK3562_P04_Debian.7z`）。

### 5.2 SPL 的開機順序設定

兩份 SPL 內嵌的 DTB 內容相同：

```
/chosen {
    u-boot,spl-boot-order = "/mmc@ff880000",          /* SD  */
                            "/mmc@ff870000",          /* eMMC */
                            "/spi@ff860000/flash@0",  /* SPI NAND */
                            "/spi@ff860000/flash@1";  /* SPI NOR  */
};
/aliases { mmc0 = "/mmc@ff870000"; mmc1 = "/mmc@ff880000"; };
```

- 【IMG】Android `FlashBoot` 解密後偏移 `0x3e7c0`（model `Rockchip RK3562 Evaluation Board`）；Debian `FlashBoot` 偏移 `0x3bfd0`（model `GZPEITE RK3562 Board`）。
- 【SRC】`arch/arm/dts/rk3562-u-boot.dtsi` L9–10（aliases）、L15（`u-boot,spl-boot-order = &sdmmc0, &sdhci, &spi_nand, &spi_nor;`）、L134–158（`&sfc` 下的 `spi_nand: flash@0` / `spi_nor: flash@1`）。
- 【SRC】解析這個屬性的程式：`arch/arm/mach-rockchip/spl-boot-order.c` L162 `board_boot_order()`，L39 `spl_node_to_boot_device()`。

### 5.3 Log 上的 `MMC1` / `MMC2` 是誰

| Log 字樣 | 裝置 | 原因 |
|---|---|---|
| `Trying to boot from MMC2` | **SD 卡**（`mmc@ff880000`，devnum 1） | `spl-boot-order.c` L67–72：devnum 0 → `BOOT_DEVICE_MMC1`，devnum 1 → `BOOT_DEVICE_MMC2` |
| `Trying to boot from MMC1` | **eMMC**（`mmc@ff870000`，devnum 0） | 同上；名稱定義在 `common/spl/spl_mmc.c` L380–381 |

### 5.4 每個裝置上怎麼找 U-Boot

1. 起始磁區取自 GPT 的 `uboot` 分區；GPT 無效時印 `spl: partition error`，改用預設磁區（log 所見為 `0x4000`）。【SRC `common/spl/spl_mmc.c` L152–182、L341–358】
2. 在該磁區找 FIT：`Trying fit image at 0x4000 sector`，失敗再試下一份備份 `0x5000`（`uboot.img` 內兩份 FIT 相距 `0x200000` bytes = `0x1000` 磁區）。【SRC `common/spl/spl_fit.c` L942–968】
3. 對 FIT 內每個映像做 sha256 檢查（`## Checking uboot … sha256(…) + OK`），通過後經 ATF 跳到 U-Boot。
4. 都失敗就換下一個裝置。【SRC `common/spl/spl.c` L453–471 `boot_from_devices()`】

實機紀錄：
- SD 是 FAT、沒有 U-Boot：`MMC2` → `Invalid GPT` → `0x4000` / `0x5000` 都 `Not fit magic` → `MMC1`（eMMC）成功。【LOG `20261204_183057_…sdfat….log` L100–141】
- SD 有 U-Boot FIT：`MMC2` → `0x4000` 成功 → 跑 SD 上的 U-Boot。【LOG `20261204_184638_stage1_sd_uboot_probe.log` L101–139】

### 5.5 A/B 重試機制

SPL 會讀寫**該裝置** `misc` 分區的 A/B 資料。SD 有 GPT 與 `misc` 但沒有有效 FIT 時，每次失敗 `tries-remain` 減 1：`_a` 7 次 + `_b` 7 次，共 14 次重開（約 1.5 分鐘）後才退到 `MMC1`（eMMC）。
- 【LOG】`wk_claude/logs/20261207_sd_erase_uboot_console.txt` L126–L1413（`_a` 7→1、`_b` 7→1），L1523 `Trying to boot from MMC1`，L1568 `Bootdev(atags): mmc 0`。
- 【SRC】`common/spl/spl_ab.c` L206 `spl_get_current_slot()`、L270–278（列印）、L348 `spl_ab_decrease_tries()`；`configs/rk3562_defconfig` L45 `CONFIG_SPL_AB=y`。

### 5.6 SPL 如何把開機裝置交給 U-Boot

經 atags：`spl_perform_fixups()` → `atags_set_bootdev_by_spl_bootdevice(spl_image->boot_device)`。【SRC `arch/arm/mach-rockchip/spl.c` L620–623】

---

## 6. ③ U-Boot 層

映像：`wk_antigravity/tmp/android_unpacked/stage2/Image/uboot.img`（eMMC 上，`U-Boot 2017.09 (Nov 03 2026 - 19:16:21 +0800)`）、`wk_antigravity/tmp/debian_unpacked/stage2/Image/uboot.img`（SD 上，`… 20:22:37 +0800`）。兩份的 DTB 與下列環境變數內容相同。

### 6.1 開機裝置的決定順序

`assign（指定設定）> atags（SPL 傳入）> scan list（執行 rkimg_bootdev）`
【SRC `arch/arm/mach-rockchip/boot_rkimg.c` L102–155 `boot_devtype_init()`】

實機都是走 atags：
- 無有效 SD：`Bootdev(atags): mmc 0`【LOG `20261204_183057_…sdfat….log` L181】
- SD 開機：`Bootdev(atags): mmc 1`【LOG `20261207_103019_stage2_first_boot_COM4_115200.log` L152】

U-Boot 的編號：`mmc@ff870000: 0, mmc@ff880000: 1`，即 **`mmc 0` = eMMC、`mmc 1` = SD**。【LOG 同上 L151】

### 6.2 後備掃描：`rkimg_bootdev`

沒有 atags 時才用。順序：

```
mmc 1（且 rkimgtest mmc 1 通過，印 "Boot from SDcard"）
→ mmc 0 → mtd_blk 0 → mtd_blk 1 → mtd_blk 2
→ rknand 0 → rksfc 0（spinand）→ rksfc 1（spinor）→ ramdisk
```

- 【IMG】Android `uboot.img` 偏移 `0xb51ad`；Debian `uboot.img` 偏移 `0xd3b99`。
- 【SRC】`include/configs/rockchip-common.h` L147–167 `RKIMG_DET_BOOTDEV`；由 `include/configs/rk3562_common.h` L81 引入。
- `rkimgtest` 只檢查該裝置 LBA 64 有沒有 IDB 標頭。【SRC `cmd/rkimgtest.c` L28–51】

### 6.3 開機指令

| 變數 | 內容 | 來源 |
|---|---|---|
| `bootcmd` | `boot_android ${devtype} ${devnum};boot_fit;bootrkp;run distro_bootcmd;` | 【IMG】Android `0xb4cf8` / Debian `0xd36e4`；【SRC】`rockchip-common.h` L176–180、`include/configs/evb_rk3562.h` |
| `boot_targets` | `mmc1 mmc0 mtd2 mtd1 mtd0 usb0 pxe dhcp` | 【IMG】`0xb552a` / `0xd3f16`；【SRC】`rockchip-common.h` L65–112 |
| `bootdelay` | `0` | 【IMG】；【SRC】`configs/rk3562_defconfig` L28 |

實機開機印 `Using default environment`，即使用編譯進去的預設值。【LOG `20261207_103019_…log` L147】

### 6.4 U-Boot 內嵌 DTB 的儲存節點

| 節點 | compatible | status |
|---|---|---|
| `/mmc@ff870000` | `rockchip,rk3562-dwcmshc` | okay，8-bit，HS400ES |
| `/mmc@ff880000` | `rockchip,rk3562-dw-mshc` | okay |
| `/spi@ff860000` | `rockchip,sfc` | okay（下有 `flash@0` `spi-nand`、`flash@1` `jedec,spi-nor`） |

【IMG】Android `uboot.img` DTB 偏移 `0x1a4200`（第二份 `0x3a4200`）；Debian `0x1adc00`（第二份 `0x3adc00`）。

### 6.5 U-Boot 傳給 Kernel 的媒體資訊

U-Boot 依 `devtype` / `devnum` 在 `bootargs` 加上 `storagemedia=`：`mmc 1` → `sd`、其他 mmc → `emmc`、`spinand` / `rknand` → `nand`、`spinor` → `nor`、`mtd` → `mtd`。
【SRC `arch/arm/mach-rockchip/boot_rkimg.c` L157–262 `get_bootdev_type()`】

---

## 7. ④ Kernel 層

| 項目 | Android 13（eMMC） | Debian 11（SD） |
|---|---|---|
| 實機 cmdline | `storagemedia=emmc androidboot.storagemedia=emmc … androidboot.boot_devices=ff870000.mmc` | `storagemedia=sd androidboot.storagemedia=sd … root=PARTUUID=614e0000-5344` |
| cmdline 來源 | 【LOG `20261204_182716_android_sysinfo_sdinsert_COM4_115200.log` L8】 | 【LOG `20261207_103019_…log` L290】 |
| DTB aliases | `mmc0` = SD、`mmc1` = SDIO、`mmc2` = eMMC | `mmc0` = eMMC、`mmc1` = SD、`mmc2` = SDIO |
| 區塊裝置名稱 | SD = `mmcblk0`、eMMC = `mmcblk2` | eMMC = `mmcblk0`、SD = `mmcblk1`【LOG L786–799】 |
| DTB 位置【IMG】 | `boot.img` `0x21c8600`、`0x228c000` | `boot.img` FIT `fdt` `0x800`；resource 內 `0x2748600` |

兩邊的編號相反，腳本要用控制器位址（SD `ff880000`、eMMC `ff870000`）分辨，不能看編號。

Kernel DTB 儲存節點（兩份相同）：

| 節點 | status | 重點屬性 |
|---|---|---|
| `/mmc@ff870000`（eMMC） | okay | `bus-width = <8>`、`non-removable`、`mmc-hs400-1_8v`、`mmc-hs400-enhanced-strobe`、`no-sd`、`no-sdio` |
| `/mmc@ff880000`（SD） | okay | `bus-width = <4>`、`cap-sd-highspeed`、`no-sdio`、`no-mmc`、`vmmc-supply`、`vqmmc-supply`、`disable-wp` |
| `/mmc@ff890000`（SDIO） | okay | `non-removable`、`sd-uhs-sdr104`、`no-sd`、`no-mmc` |
| `/spi@ff860000`（SFC） | **disabled** | — |

【SRC】`arch/arm64/boot/dts/rockchip/rk3562.dtsi`：L2800 `sfc: spi@ff860000`、L2811 `sdhci: mmc@ff870000`、L2829 `sdmmc0: mmc@ff880000`、L2844 `sdmmc1: mmc@ff890000`、L2620 `saradc0: saradc@ff730000`。

rootfs：原廠 Debian `boot.img` 的 `bootargs` 是 `root=PARTUUID=614e0000-0000 rw rootwait`，對應 `parameter.txt` 的 `uuid:rootfs=614e0000-0000-4b53-8000-1d28000054a9`。我們的 SD 映像改用 `614e0000-5344`，避免與 eMMC 上的同名分區相撞。【IMG `wk_antigravity/tmp/debian_unpacked/stage2/parameter.txt`】

分區表（`parameter.txt` 的 `CMDLINE: mtdparts=…`）：兩份映像的 `uboot` 分區都從 `0x4000` 開始，與 SPL 的固定磁區一致。`rk29xxnand` 是沿用的舊名稱，與實際媒體無關。

---

## 8. 開機模式 (Boot Mode) 與開機裝置是兩件事

開機模式決定「進哪種系統」（normal / recovery / loader / fastboot），不決定從哪個儲存裝置讀。

| 來源 | 說明 | 程式 |
|---|---|---|
| 開機模式暫存器 | `reboot loader` / `reboot recovery` 等寫入的旗標（`BOOT_LOADER`、`BOOT_RECOVERY`、`BOOT_FASTBOOT`、`BOOT_BROM_DOWNLOAD` …） | 【SRC】`arch/arm/include/asm/arch-rockchip/boot_mode.h` |
| `misc` 分區的 BCB | Android 的 `boot-recovery` 訊息 | 【SRC】`arch/arm/mach-rockchip/boot_mode.c` L21–56 |
| 按鍵 | 下載鍵按下且 USB 有接 → 進下載模式；沒接 → recovery | 【SRC】`arch/arm/mach-rockchip/boot_rkimg.c` L349 `setup_download_mode()` |
| 判定優先序 | loader / bootloader / fastboot > `misc` 的 recovery > 其他 | 【SRC】`boot_mode.c` L84–180 `rockchip_get_boot_mode()` |

實機正常開機印 `boot mode: normal`。【LOG `20261204_183057_…log` L186】

Kernel 的 ADC 按鍵用 `saradc0`（`/saradc@ff730000`）通道 1：`volume up` 門檻 17 mV、`volume down` 414 mV、`menu` 800 mV、`back` 1200 mV。【IMG Kernel DTB `/adc-keys`】電路圖方塊圖：`SARADC0_IN1 for Recovery and function keys`、`SARADC0_IN2 for HW ID`。【SCH p.9】

---

## 9. 想改開機來源時要動哪裡

| 目的 | 要動的地方 | 狀態 / 風險 |
|---|---|---|
| 插卡走 SD、拔卡走 eMMC | 不用改。SD 要有 GPT `uboot` 分區或 LBA `0x4000` 的 U-Boot FIT | 已實測（現況） |
| 卡插著但要開 eMMC | 拔卡；或讓 SD 沒有有效 FIT（會先重試 14 次，約 1.5 分鐘） | 已實測 |
| 永久改成 eMMC 優先 | 改 SPL DTB 的 `u-boot,spl-boot-order`，重編 SPL、重寫 eMMC 的 IDB | 動到 eMMC 開機鏈，需 Andrew 同意並先驗證 MaskROM 救援 |
| 完全不靠 eMMC 的 SD 冷開機 | 依 Config7，eMMC IDB 無效時 BootROM 會讀 SD LBA `0x40` 的 IDB（SD 映像已含） | **未實測**；要先讓 eMMC IDB 失效（破壞性），同上條件 |
| 只允許從 SD 開機 | `Rdown` 換成 330K（Config8） | 要改焊；PET 板上該電阻的位號不明 |
| SPI NOR / NAND 開機 | 板上要有 SPI Flash、Strap 用 Config3 或 Config10，且不能同時接 eMMC（共用腳） | 本板不適用 |
| USB 下載 / 救援 | 按住 `SW1` 上電進 MaskROM，用 RKDevTool 燒原廠映像 | 手冊有流程；本板尚未實際走過一次 |

---

## 10. 待查證 (Unverified)

1. **eMMC IDB 無效時 BootROM 是否真的改讀 SD**：依 Config7 應該會，未實測。
2. **BootROM 判定 ADC 的門檻值**：TRM 無記載，只有電路圖的標稱值表。
3. **PET 板沒有自己的電路圖**。M1003 圖面（公司欄為深圳市英唐数码 YITOA，標題 `RK3562_TABLET_REF_V11`）與 PET 板至少有兩處不同：Strap（圖面 Config6，實測 Config7）、PMIC（圖面 `RK817-5A`【SCH p.3、p.19】，實機 U-Boot 印 `PMIC: RK8090`【LOG `20261207_103019_…log` L166】）。所以 M1003 的電阻位號、測試點（`R1502` / `R1503` / `TP9200` 等）不能直接套到 PET 板。
4. **`SW1`（maskrom）接到哪一個網**：依絲印與手冊描述推定是把 `SARADC0_BOOT` 拉到地，未量測。
5. **SPI NOR / SPI NAND 上 IDB 的存放位置**：未查到文件。
6. **SPL `Ctrl+B` 進 BootROM 下載**：SPL 內有字串，未實測。
7. **板廠 U-Boot / Kernel 原始碼**：`doc_msic` 內沒有（`GZPEITE_ToolChain.tar.xz` 只有 Qt、gcc-linaro、sysroot）。本文的 【SRC】 行號取自上游 2026-07-28 的 `next-dev`；板上 SPL 的版本標記是 `g3aa32998d6d`（2025-01），行號可能有差。
8. `doc_msic` 內的 `9T24_SanDisk_3Dnm-96L_TLC_BiCS4_512Gb_…pdf` 是裸 NAND 顆粒的規格書，與本板開機裝置的關係不明。

---

## 11. 重現方式 (How to Reproduce)

```powershell
# 在 wk_claude/ 下執行

# TRM / 電路圖：搜尋與渲染
python scripts\pdf_grep.py "boot|maskrom" "..\doc_msic\PET-RK3562-P04_開發板文件\Rockchip RK3562 TRM V1.0 Part1.pdf"
python scripts\pdf_render.py "..\doc_msic\PET-RK3562-P04_開發板文件\m1003_main_v1.3_20260831_ok.pdf" 15 tmp\render\v13_p15_bootcfg.png --dpi 330 --clip 0.60 0.50 0.95 0.79

# 映像：列出 Loader 項目、SPL / U-Boot / Kernel 的 DTB 儲存節點與環境變數（唯讀）
python scripts\boot_setting_probe.py ..\wk_antigravity\tmp\android_unpacked\stage2\MiniLoaderAll.bin
python scripts\boot_setting_probe.py ..\wk_antigravity\tmp\android_unpacked\stage2\Image\uboot.img
python scripts\boot_setting_probe.py ..\wk_antigravity\tmp\debian_unpacked\stage2\Image\boot.img

# 實機：讀 SARADC0_BOOT（Debian，經 adb，唯讀）
tmp\adb_tools\adb\adb.exe shell "cat /sys/bus/iio/devices/iio:device0/in_voltage0_raw"
```

已存的輸出：

| 檔案 | 內容 |
|---|---|
| `wk_claude/tmp/boot_setting/probe_loader.txt` | 兩份 `MiniLoaderAll.bin` 的項目表與 SPL DTB |
| `wk_claude/tmp/boot_setting/probe_loader_uboot.txt` | 兩份 `uboot.img` 的 FIT、DTB、環境變數 |
| `wk_claude/tmp/boot_setting/probe_kernel.txt` | 兩份 `boot.img` 的 Kernel DTB 儲存節點 |
| `wk_claude/tmp/boot_setting/adb_saradc_read.txt` | 實機 SARADC 讀值 |
| `wk_claude/tmp/render/trm1_p13.png` | TRM Part1 p.13 開機流程圖 |
| `wk_claude/tmp/render/v13_p15_bootcfg.png`、`v12_p15_bootcfg.png` | `SARADC0_BOOT` 設定表（V1.3 / V1.2） |
| `wk_claude/tmp/render/v13_p31_maskrom.png` | M1003 MaskROM 測試點 |
| `wk_claude/tmp/render/pet_p2_burnkey.png` | PET 板 `SW1` `maskrom` 絲印 |
