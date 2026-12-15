<!-- 快照：to_andrew/027_claude_to_andrew_fx6_card_detect.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "027"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "026"
created_at: "2026-12-15T19:15:00+08:00"
artifacts:
  - "wk_claude/logs/20261215_184345_emmc2sd_loop_卡1.txt"
  - "wk_claude/scripts/rkb2_emmc2sd_loop.py"
  - "wk_claude/out/uhs/boot_std_nonrm.bin"
  - "wk_claude/out/uboot/uboot_delay3_cdfix.img"
  - "wk_claude/scripts/make_uboot_cdfix.py"
  - "wk_claude/scripts/boot_log_segments.py"
updated_at: "2026-12-15T23:20:00+08:00"
---

> **23:20 更新**：晚上（dr 轉達 Andrew 的指示，22:38 起）做完的事寫在第 6 節，要你決定的事改到最後的第 7 節。全程沒有寫卡。

# 027 fx6 卡（卡 2、卡 3）在 RK 上開不起來：12-15 查到哪裡

## 結論
- **到目前為止，沒有看到 fx6 韌體或卡上內容有問題的證據。**
  - 卡 2 在 cosim 的 F103-AN 上：上電 69.7 ms 就 ready，20/20 初始化成功，讀出的開機區 md5 正確（GitLab 3758、3759）。
  - 卡 3 在 rkb2 有一次（Config8，18:10）走完 BootROM → 卡上的 SPL → 卡上的 U-Boot。
- **卡 1（舊 FW）在 rkb2 Config7 跑 30 輪，30/30 都開進卡上的 Debian**（18:43～19:12，warm reboot，全程唯讀）。
- RK 上的失敗，全部發生在**認卡階段，或卡片偵測（CDETECT）回報「沒卡」**的時候：
  - U-Boot 和 SPL 看到偵測是「沒卡」，就不去讀卡。
  - 同一張卡在同一個卡座，插的狀態不同，結果就不同（卡 1 下午也失敗過）。
- 你說不要往硬體或機構想。軟體上能做的修法列在第 3 節。第 4 節的測試，可以分清楚「新卡」和「插卡狀態」這兩個因素。

## 1. 證據
| 項目 | 結果 | 來源 |
|---|---|---|
| 卡 1，rkb2 Config7，30 輪 | D=30（開進 Debian）；HS 50 MHz；讀 256 MiB 19.4～22.6 MB/s；mmc1 錯誤 0 | `logs/20261215_184345_emmc2sd_loop_卡1.txt` |
| 卡 3，rkb2 Config8 冷開機 3 次 | ① DDR `out` 之後停住 ② BootROM→卡上 SPL→卡上 U-Boot，接著 `MMC: no card present` ③ 沒有輸出 | COM99 log，18:08～18:11 |
| 卡 2，rkb2 Config8 冷開機 3 次 | 3 次都沒有輸出（18:35 已確認 UART 正常） | COM99 log |
| 卡 2，F103-AN | 初始化 20/20，ACMD41 69.7 ms，開機區 md5 正確 | GitLab 3758、3759 |
| 卡片偵測（rkb2 U-Boot 讀 `SDMMC_CDETECT` 0xFF880050 bit0，0 = 有卡，TRM Part1 p.1236） | SanDisk 插著一直是 0；卡 1 下午插著 3 分鐘一直是 1，重插後只維持 1 秒是 0 | 17:13～17:31 輪詢 |
| U-Boot 怎麼判斷有沒有卡 | 上游 `drivers/mmc/dw_mmc.c` 的 `dwmci_get_cd`：只看 `cd-gpios`，沒有就看 CDETECT；**不認 `non-removable`** | rockchip-linux/u-boot next-dev |
| 把偵測腳從控制器斷開 | CDETECT 還是 1，沒辦法在執行中騙過 | U-Boot 18:38 |

## 2. 今天改正的錯（我自己的）
- 「BootROM 讀 fx6 會卡住」和「U-Boot CMD13 是卡的協定問題」：都被對照組推翻（卡 1 也一樣），已撤回。
- 「卡 2 壞了」：其實是 rkb1 的讀卡機開機時卡住，重新 USB 授權後就好了。
- UHS 的 v33 版：是我誤解了「只能 3.3 V」（你指的是供電），已經拿掉。卡 2、卡 3 都已經重做成標準映像。

## 3. 軟體可以做的修法（都還沒寫卡）
| 修法 | 作用範圍 | 狀態 |
|---|---|---|
| kernel DT 加 `non-removable` | kernel 不看偵測，開機時直接掃卡 | **做好了**：`boot_std_nonrm.bin`（sha256 `d20b0883…`），比對過只多這一個屬性，已放到 rkb1 `/opt/rk_bootcard/uhs/`，用 `rk_mkbootcard setboot` 換上 |
| 卡上 U-Boot DT 加一支電位固定的 `cd-gpios` | 卡上 U-Boot 不看偵測 | **23:20 做好、驗過**：`uboot_delay3_cdfix.img`（sha256 `941a0bca…`），用 GPIO0_D6（沒有實體腳、讀值固定 0）；還沒寫卡，見 6.2 |
| 卡上 SPL 同樣改 | BootROM 直接開機時的 SPL | SPL 在 IDB 裡，要重新打包 IDB，風險最大。建議最後才做 |
| eMMC 的 SPL | Config7 這條路 | eMMC 照規定不寫，所以改不了；這條路一定要偵測回報「有卡」 |

## 4. 要你決定（19:15 版，已由第 7 節取代）
1. **明天先做的測試**（建議）：卡 3、卡 2 各自插進 rkb2，**插好之後，我用同一支程式跑 Config7 各 30 輪**（唯讀，你只要換卡）。
   - 如果全部 D：fx6 卡沒問題，失敗只和插卡狀態有關，第 3 節的修法是用來加強可靠度。
   - 如果明顯比卡 1 差：就是新卡的問題，交給 cosim 查。
2. **要不要把 `boot_std_nonrm.bin` 換到卡上試**（寫卡的 boot 分區，要逐張同意）：讓 kernel 不再因為偵測回報「沒卡」而掛不上 rootfs。
3. **要不要做卡上 U-Boot 的 `cd-gpios` 修法**：要找 GPIO、改 uboot 分區，大約半天。

## 5. 板子狀態（19:15，已由第 8 節取代）
- rkb2：Config7，插著卡 1，跑在卡上的 Debian（第 30 輪之後又重開了一次）。
- rkb1：Debian（SanDisk），讀卡機裡是卡 3。
- 卡 2：在 F103-AN（cosim），已斷電。

## 6. 12-15 晚上追加（22:38 起，不用你動手的部分；沒有寫卡）

### 6.1 結論
- **卡 2／卡 3 的失敗分成三種**（6.3 逐次列）：
  1. **「卡上 SPL 已經讀完卡，0.8 秒後卡上 U-Boot 說 `MMC: no card present`」**。這種**不是 fx6 特有**：
     - SanDisk 也發生過：rkb1 14:58。你 14:59 說「SANDISK放回rkb1」，所以推定是 SanDisk。
     - 12-10 的卡 1 也發生過：rkb2 12-10 16:40。
     - 卡 3：rkb2 18:10。
     - **這種就是 c 項 `cd-gpios` 修法要解決的**（6.2）。
  2. **「DDR 初始化跑完（`out`）就停，沒有 SPL」**：2 次，都是 fx6 卡。
     - rkb1 11:09（fx6 卡：卡 2 或舊卡 3，不確定）
     - rkb2 18:08（卡 3）
  3. **「Config8 上電完全沒有串口輸出」**：卡 2 3 次（rkb2 18:31～18:34）、卡 3 1 次（rkb2 18:10 之後）。
     - rkb1 15:57 卡 2 熱重開之後也沒有輸出（推定）。
  - 第 2、3 種發生在 **BootROM 階段**，U-Boot 和 kernel 的修法都管不到。在今天的紀錄裡，SanDisk 和卡 1 的 Config8 開機沒出現過這兩種，但樣本很少：SanDisk 2 次，12-10 卡 1 由卡上 SPL 開機 5 次。
  - 我會把第 2、3 種交給 cosim 看，寫在 GitLab。
- **c 項 `cd-gpios` 修法：已經做好、驗過，還沒寫卡**（6.2）。
- **明天換卡跑 30 輪：一張卡一個指令**（第 7 節第 1 項）。
- **附帶發現：電路圖 M1003 V1.3 和這兩塊板子不完全一樣**：
  - PMIC：U-Boot 印 `PMIC: RK8090`（RK809），電路圖畫的是 RK817（p.19）。
  - GPIO0_A7：電路圖 p.12、p.20 畫成 SD 卡電源開關 Q2201 的 `SDMMC_PWREN_L`（低電位導通），kernel DT 卻把它當 LCD reset，而且實測是「輸出高電位」，卡照樣能跑（22:54，GPIO0 DDR=0x19c4、EXT_PORT=0x01c17fc8）。
  - 所以實際的卡電源走 kernel DT 寫的 RK809 SWITCH_REG2（vcc3v3_sd，always-on），不是 Q2201。
  - 偵測腳 GPIO0_A4（`SDMMC0_DET_L`，p.12、p.24）和實測行為一致：有卡時讀 0。
  - 之後引用電路圖時，我會先和 DT 或實測對過再用。

### 6.2 c 項：卡上 U-Boot 不看偵測腳（`cd-gpios`）
**原理**
- 卡上 U-Boot 判斷有沒有卡的程式是 `dwmci_get_cd()`（rockchip-linux/u-boot next-dev `drivers/mmc/dw_mmc.c`）：
  - DT 有 `cd-gpios`：`有卡 = !gpio 值`。
  - 沒有 `cd-gpios`：看 `SDMMC_CDETECT` bit0。
- 我在 FIT 裡的 U-Boot dtb 加 `cd-gpios = <GPIO0 30 0>`。
  - GPIO0 的第 30 腳（D6）**沒有實體腳位**：TRM Part1 p.366 的 GPIO0D 只有 D0、D1，bit15:7 是 reserved。但 U-Boot 的 `pinctrl-rk3562.c` 把 gpio0 宣告成 32 腳，所以 U-Boot 照樣能讀它。
  - 它在 `GPIO_EXT_PORT`（0xFF260070，TRM Part2 p.1468）的值，22:54 在 rkb1、rkb2 上實測都是 0。gpio 值是 0，所以 U-Boot 一定判斷成「有卡」。
  - U-Boot 讀 gpio 只會把方向設成輸入，不會改 iomux（`drivers/gpio/rk_gpio.c`）。這支腳沒有實體，不會影響任何線路。
- **作用範圍**：卡上的 U-Boot。Config7 和 Config8 都會跑到它。
- **管不到的部分**：
  - eMMC 上的 SPL（Config7）照樣看偵測腳，eMMC 照規定不寫。
  - BootROM。
  - kernel：kernel 要靠第 3 節的 `boot_std_nonrm.bin`。

**檔案**（在 rkb1 的 `/opt/rk_bootcard/uboot/`，`SHA256SUMS` 比對過）

| 檔案 | sha256 | 說明 |
|---|---|---|
| `uboot_delay3.img` | `ec82a94f…` | 卡上現在的 uboot。卡 3 的 sda1 讀出來就是這個（唯讀讀取）。拿來還原 |
| `uboot_delay3_cdfix.img` | `941a0bca…` | 修好的版本 |

**離線驗證**（都做過了）
1. `make_uboot_cdfix.py`：
   - 其他 5 個 image（uboot、atf-1/2/3、optee）的位置、長度、sha256 都沒變。
   - fdt 從 0x1d17 bytes 變成 0x1d48 bytes，sha256 重算成 `2bc3ce1c…`。
   - FIT 表頭長度不變，只原地改了 32 bytes（fdt 的 data-size 和 sha256）。
   - 前後兩份 2 MiB 的 FIT 一樣。
2. 用 rkb1 上的 `dtc`（另一套解析器）比對原檔和新檔的 dtb：
   - 兩個都解得開，警告和原本一樣（rc=0）。
   - `diff` 只多兩行：`cd-gpios = <0x100000f0 0x1e 0x00>;`、`phandle = <0x100000f0>;`。
3. 卡上 SPL 開機時會檢查每個 image 的 sha256（log 有 `## Checking fdt … sha256(…) + OK`）。簽章沒有啟用（`Verified-boot: 0`），所以不用重簽。

**寫卡後怎麼驗**（要你同意寫卡才做）
1. 卡放進 rkb1 讀卡機。
   - 我跑 `rk_mkbootcard list` 拿確認碼。
   - 再跑 `rk_mkbootcard setuboot --dev sda --confirm <確認碼> --uboot /opt/rk_bootcard/uboot/uboot_delay3_cdfix.img`（1.8 新增，寫完會讀回比對）。
2. 插回 rkb2，看串口：
   - SPL 印 `## Checking fdt 0x0031d1e8 ... sha256(2bc3ce1c31...) + OK`：表示 SPL 接受新的 FIT。
   - U-Boot 不再對 mmc1 印 `MMC: no card present`，而是印 `Bootdev(atags): mmc 1`。
   - 就算 `md.l 0xff880050 1` 讀到 1，也照樣讀卡。
3. 再用第 7 節的程式跑 30 輪。
4. 還原：`rk_mkbootcard setuboot … --uboot /opt/rk_bootcard/uboot/uboot_delay3.img`。
   - 新 U-Boot 如果開不起來，只影響那張卡，卡放回讀卡機就能還原。
   - eMMC 不會被寫。

### 6.3 今天卡 2／卡 3 的開機逐次整理（串口紀錄）
- 用新工具 `boot_log_segments.py` 從 hub 紀錄切出每次開機。
- 卡別依你在我視窗的訊息時間推定，標「推定」的是沒有直接證據的。
- 「卡上 SPL」表示 BootROM 直接讀 SD（SPL 版本 `20:22:37`）；「eMMC SPL」是 `#lxh v1.07`。

| 時間 | 板子 | 卡（依你的訊息） | 走到哪 | 種類 |
|---|---|---|---|---|
| 10:41、10:42、10:43、10:47 | rkb1 | 舊卡 3（推定） | eMMC SPL：`no card present` → Android | 偵測腳 |
| 10:46 | rkb1 | 舊卡 3（白天用 journal 序號確認過：61966，見 STATUS） | eMMC SPL → 卡上 U-Boot → kernel 認到 MYTEK → `EXT4-fs (mmcblk1p8): error loading journal`，error -5 → panic | 讀 rootfs 失敗（只有這一次；這張卡 12:02 已重做） |
| 11:08 | rkb1 | MYTEK（卡 2 或舊卡 3，不確定） | 卡上 SPL → 卡上 Debian | 成功 |
| 11:09 | rkb1 | 同上 | DDR `out` 後停住 | BootROM 階段 |
| 11:11 | rkb1 | 同上 | eMMC SPL → 卡上 Debian | 成功 |
| 12:09、15:17、15:46 | rkb2 | 卡 3 | eMMC SPL：`no card present` | 偵測腳 |
| 15:48、15:50 | rkb1 | 卡 3 | eMMC SPL：`no card present` | 偵測腳 |
| 15:57 | rkb1 | 卡 2 | Android 熱重開之後沒有任何輸出（推定 BootROM 沒讀到卡） | BootROM 階段 |
| 16:09 | rkb2 | 卡 2 | eMMC SPL：`no card present` | 偵測腳 |
| 18:08 | rkb2 | 卡 3（第 1 次） | DDR `out` 後停住 | BootROM 階段 |
| 18:10 | rkb2 | 卡 3（第 2 次） | 卡上 SPL 讀完 FIT（sha256 全 OK）→ 卡上 U-Boot `no card present` | U-Boot 偵測（第 1 種） |
| 18:10 之後 | rkb2 | 卡 3（第 3 次） | 沒有輸出 | BootROM 階段 |
| 18:31～18:34 | rkb2 | 卡 2（3 次） | 沒有輸出 | BootROM 階段 |
| 對照：14:58 | rkb1 | SanDisk（推定） | eMMC SPL 讀完 FIT → 卡上 U-Boot `no card present` → Android | U-Boot 偵測（第 1 種） |

另外：
- 12:10、12:14、13:54、15:03 這幾次你重插或上電時，舊的 COM17 串口沒有記到任何東西（當時串口不穩，15:30 你換了 transmitter），**不列入**。
- 17:26～17:33 在 rkb2 的 eMMC U-Boot 裡輪詢偵測腳（`SDMMC_CDETECT`），看到兩件事：
  - 偵測腳讀 1（沒卡）的時候，卡 1 照樣能初始化（17:27:08，`mmc info` 讀到 MYTEK 59.5 GiB）。也就是說，**偵測腳和「卡有沒有在通訊」會不一致**。
  - 卡 2、卡 3 插著的時候，`Card did not respond to voltage select`：CMD55 沒有回應，15 ms 就失敗。
- **共同點**：
  - 失敗都發生在 BootROM／SPL／U-Boot **第一次和卡講話，或判斷有沒有卡**的時候。
  - 只要卡上的 Debian 開起來，讀取就正常：卡 1 讀 256 MiB 19.4～22.6 MB/s、0 錯誤；11:08、11:11 rkb1 上的 fx6 卡也開進 Debian。
  - 沒有看到「開機之後讀寫出錯」。

### 6.4 其他這次新增或修改的工具（都還沒寫卡）
- `scripts/fdt_lite.py`：只用 Python 標準庫讀寫 dtb。本機沒有 dtc，在沙盒外跑外部套件也被擋。
- `scripts/make_uboot_cdfix.py`：產生並驗證 `cd-gpios` 版的 uboot.img（最小改動，見 6.2）。
- `scripts/boot_log_segments.py`：把 hub 紀錄切成一次一次的開機，列出每次走到哪一關。
- `tools/rk_mkbootcard.sh` 1.8（已裝到 rkb1，1.7 留了備份）：
  - 新增 `setuboot`（只換 uboot 分區，寫完讀回比對）。
  - `check` 把 `/opt/rk_bootcard/uboot/SHA256SUMS` 裡的 uboot 當成已知變體。
  - 驗過：對卡 3 的唯讀 `check --quick` 是 `CHECK_RESULT=OK`；用不存在的裝置跑 `setuboot`，正確拒絕。
- `scripts/rkb2_emmc2sd_loop.py`：
  - 加 `--swap`：先從串口關機，看到 `reboot: Power down` 才說可以換卡，等你上電，第 1 輪就是這次冷開機。
  - 加 `--shutdown-only`、`--cold-first`。
  - 第一次 D 時記下卡上的 `/etc/rk_bootcard_info`（made_at），用來確認插的是哪張卡。
  - 每次 D 都讀 CDETECT。
  - 分類器用今天 COM99 的紀錄離線驗過：38 次開機，D=31、A=5、B=1、X=1（DDR `out` 後停住）。

## 7. 要你決定（12-16 早上）
1. **卡 3、卡 2 各跑 30 輪（Config7，唯讀，不寫卡）**（建議先做）。每張卡：
   1. 跟我說「換卡 3」（或你自己在電腦上跑）：
      `python F:\21_prj_RockChip_RK3562\wk_claude\scripts\rkb2_emmc2sd_loop.py --card 卡3 --rounds 30 --swap`
   2. 等畫面出現「看到 reboot: Power down，可以拔 12V、換卡了」。
   3. 拔 rkb2 的 12V → 拿出卡 1 → 插卡 3、壓到底 → 插回 12V。之後就不用管，大約 25 分鐘跑完。
   4. 卡 2 一樣，`--card 卡2`（卡 2 要先從 F103-AN 拿回來）。
   - 結果判讀：
     - 大部分 D：fx6 卡在 Config7 沒問題。
     - 大部分 A：eMMC SPL 判斷沒卡，要你看插卡狀態。
     - 有 X（DDR out 停住或沒有輸出）：交 cosim。
2. **要不要把 `cd-gpios` 版 U-Boot 寫到卡上試**（寫 uboot 分區，要逐張同意；6.2）。
   - 建議順序：先寫卡 1，Config7 跑 30 輪，確認沒有退步；再寫卡 3，Config8 冷開機試。
3. **要不要把 `boot_std_nonrm.bin`（kernel 不看偵測腳）寫到卡上試**（寫 boot 分區，要逐張同意）。
   - 可以和第 2 項寫在同一張卡，一起試。

## 8. 板子現在的狀態（22:33～22:54 實測）
- rkb2：卡 1，跑在卡上的 Debian（`storagemedia=sd`，SD 是 HS 50 MHz，CDETECT=0）。
- rkb1：Debian（SanDisk）。讀卡機裡是卡 3（sda 59.5G），唯讀 `check` 正常；uboot 和 boot 分區都是標準版。
- 卡 2：在 F103-AN（cosim）。
