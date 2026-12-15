# 測試平台（2026-12-10）

## 兩塊板子

| 暱稱 | 串口 | 串口 hub（我／Andrew） | adb | 開機設定 | 平常用途 |
|---|---|---|---|---|---|
| rkb1 | COM4（FTDI，115200） | 7000 ／ 7001 | Type-C J3 接電腦（卡上 Debian 也有 adb，USB 2207:0006；12-15 實測正常） | **Config8（12-14 起，ADC 830；原本 Config7、681）** | 製卡（USB 讀卡機）、修卡（`rk_mkbootcard check／repair`）、量測 |
| rkb2 | COM99（FTDI，115200；12-15 起，舊的 CH343／COM17 已換掉） | 7010 ／ 7011 | 沒接 Type-C；經 rkb1＋LAN | **平常放 Config8**（ADC 829；可切回 Config7） | 照產品方式直接從 SD 開機，測卡 |

- 用 CPU serial 認板子（`scripts/board_id.py`），不要用 COM 號碼，也不要用卡（卡會換板子）。序號在本機的 `boards.json`。
- 兩塊板子的 eMMC 都是原廠 Android 13，**不寫**。
- Debian 下：eMMC = `mmcblk0`、TF 卡 = `mmcblk1`；Android 下：TF 卡 = `mmcblk0`、eMMC = `mmcblk2`。工具一律用控制器位址分辨（TF 卡 `ff880000`、eMMC `ff870000`）。
- rkb2 卡槽要把卡**壓到底**才偵測得到：沒偵測到時 eMMC 的 SPL 印 `MMC: no card present`，接著開 eMMC 的 Android。
- Config8 時 Linux 看不到 eMMC：eMMC 的 11 支腳停在重置值 GPIO（12-15 rkb1 實讀 `0xFF060000=0`、`0xFF060004=0`、`0xFF060008` 低 12 位元 = 0；TRM Part1 p.271、p.1322～1323），kernel DT 的 eMMC 節點沒有 pinctrl。要看 eMMC 就用 `rk_emmc on`（執行中切腳位＋重綁驅動，一律唯讀，重開機恢復）；永久修見 to_andrew/025。
- 卡槽的 SD 只跑 HS 50 MHz／3.3 V：DT 沒開 UHS，`vccio_sd`（RK809 LDO5）鎖 3.3 V，`vcc3v3_sd`（RK809 SWITCH_REG2）常開（不能斷電重設卡）。
- **電路圖 M1003 V1.3 和板子不完全一樣**（12-15 查到）：板上 PMIC 是 RK809（kernel DT `rockchip,rk809`、U-Boot 印 `PMIC: RK8090`），電路圖 p.19 畫 RK817；電路圖 p.12／p.20 的 GPIO0_A7 = `SDMMC_PWREN_L`（卡電源 PMOS Q2201），但 kernel DT 把 GPIO0_A7 當 LCD reset、實測輸出高電位，卡照常運作。偵測腳 GPIO0_A4（`SDMMC0_DET_L`）和實測一致。引用電路圖前先和 DT 或實測對照。UHS 版 boot 分區檔在 `out/uhs/`（to_andrew/026）。
- rkb1 的 usbmount 已永久關閉（12-10），卡插進讀卡機不會被自動掛載；要恢復用 `systemctl unmask usbmount@.service`。
- rkb2 的串口轉接器跟著板子斷電消失，hub 會自動重開；開 hub 時加 `--wait-port` 才錄得到上電第一行。

## 串口

- 115200 8N1，UART0（`0xff210000`）；DDR、SPL、BL31、U-Boot、kernel 都印在這裡。
- Debian 開機後是 root shell（`root@gzpeite`）；Android 是 `console:/ #`（ttyFIQ0）。
- Android 的 kernel 訊息預設不印到串口（printk 1）。要看：`echo 7 > /proc/sys/kernel/printk`（重開後失效）。
- **不要連續送出 f、i、q**：會切到 FIQ debugger。
- 停在 U-Boot：U-Boot banner 出來後連送 Ctrl+C（`uboot_probe.py`）。

## adb 與 LAN

- rkb1 的 Type-C J3 接電腦就是 adb（root，Windows 11 自動裝驅動）；`tmp/adb_tools/adb/adb.exe`，約 15～25 MB/s。
- 兩塊板子的網路孔直接對接（1000 Mbps）。rkb1 的 SanDisk 卡上有 NetworkManager 設定 `rkb-eth`：`192.168.62.1/24`，**會發 DHCP**，所以 rkb1 的網路孔不要接到公司網路。rkb2 拿到 `192.168.62.10`。
- 電腦 → rkb2：
  - Debian：串口下指令，檔案用 `scripts/rkb2_put.py`（經 rkb1 的臨時 HTTP）。
  - Android：`scripts/rkb2_adb.py up`（rkb2 開 TCP adb → rkb1 adb forward 2222→22 → ssh -L 15555 → `adb connect 127.0.0.1:15555`）。rkb2 每次重開要重跑。
- WiFi（RTL8723DS，只有 2.4 GHz）兩塊板子都像是沒接天線，不能用。

## 卡

| 卡 | 說明 |
|---|---|
| SanDisk 32G（SDHC） | 參考卡，任何設定都正常；平常在 rkb1 卡槽，帶 `rkb-eth` 與電腦的 ssh 公鑰 |
| MYTEK 1、2、3 號（59.5 GB SDXC） | cosim 的卡韌體測試卡；2、3 號是第 0 級最終版；1 號是修正版 FW（12-10） |

- 卡分不出彼此（CID 相同）：用卡上 `/etc/rk_bootcard_info` 的 `made_at` 和 `card_label=` 那一行。
- 做好的開機卡和本機開機卡的分區名稱、PARTUUID 相同：**讀卡機裡有開機卡時不要重開 rkb1**。
- 卡要先插緊再上電。上電後才插卡，SPL 會直接改從 eMMC 開。

## 救援

- Config8 沒卡時會怎樣：**還沒有可靠的實測**。12-15 rkb1 雖然 Linux 讀到 ADC 830，但當天 7 次開機 BootROM 都先讀 eMMC，連插著正常的 SanDisk 時也一樣（12-14 同一張卡、同一個 ADC 是直接從卡開）。所以那幾次「沒卡 → eMMC」不能當成 Config8 的行為。Andrew 說之前用 Config9 開時，也沒有開到 eMMC。RK3562 TRM 沒有寫 SARADC 怎麼選開機裝置，只有 Fig.1-1（Part1 p.13）的固定順序。
- 卡上 U-Boot 壞掉（Config7）→ eMMC 的 SPL 先重試 14 次（約 1.5 分鐘）再開 eMMC 的 Android。
- 按住 SW1 上電進 MaskROM，用 RKDevTool 燒原廠映像（手冊有流程，本板還沒實際走過）。
