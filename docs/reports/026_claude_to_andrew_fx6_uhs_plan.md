<!-- 快照：to_andrew/026_claude_to_andrew_fx6_uhs_plan.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "026"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: null
created_at: "2026-12-14T18:30:00+08:00"
artifacts:
  - "wk_claude/out/uhs/boot_uhs_100m.bin"
  - "wk_claude/out/uhs/boot_uhs_150m.bin"
  - "wk_claude/scripts/fix_stage2_image.py"
  - "wk_claude/tools/sd_fx6_check.sh"
  - "wk_claude/tools/sd_reinit.py"
  - "wk_claude/tools/rk_mkbootcard.sh"
---

# fx6 卡（卡 2／3）在 RK3562 上的測試：12-14 晚上的進度、明天要你決定的事

## 一句話
- **卡 2 已經製好卡**（你 12-14 確認寫入的那次）。
- 用**現在的映像，卡只會跑 HS 50 MHz／3.3 V**，測不到 fx6 新加的 SDR104 功能。
- 我已經在電腦上做好兩版**開 UHS 的 boot 分區檔**（100 MHz、150 MHz），也驗證過。要上卡得寫卡的 boot 分區，等你逐張同意。

## 1. 今晚做完的

| 項目 | 結果 |
|---|---|
| 卡 2（fx6）製卡 | rkb1 讀卡機，寫入 353 秒、讀回 sha256 相符，18:15 `BOOTCARD_OK`。卡還在 rkb1 讀卡機裡，已卸載 |
| 卡 1、卡 3 修復（12-10） | 開機區都沒壞，只修了沒正常卸載的檔案系統，都是 `REPAIR_OK` |
| 製卡工具 1.5 | 多了 `check`（唯讀檢查）和 `repair`（自動修，必要時整張重做）。見 SOP 第 10.0 節 |
| UHS 根據 | TRM、電路圖、DT、rkb1 上實際讀到的暫存器值，見第 2 節 |
| UHS 版 boot 分區檔 | `out/uhs/boot_uhs_100m.bin`（sha256 `46db1290…`）、`boot_uhs_150m.bin`（`2e1bea88…`）。dtb 只改 3 處，獨立驗證通過 |
| 製卡工具 1.6 | 加 `setboot`（只換 boot 分區）。修掉 1.5 的 bug：剛製卡完馬上 `check`，會讀不到分區名稱。卡 2 製卡後的 `check` 全部 OK |
| rkb1 上的 boot 檔 | `/opt/rk_bootcard/uhs/`：`boot_std.bin`、`boot_uhs_100m.bin`、`boot_uhs_150m.bin`，sha256 都和電腦上的一致 |
| 測試腳本 | `sd_fx6_check.sh`（模式、讀 2 GiB ×3、錯誤數，唯讀）；`sd_reinit.py --readonly`（不寫卡的不斷電重新初始化） |
| GitLab | note 3661（SDR104 測不到的原因）、3669（進度和明天的計畫）。也請 cosim 回答 fx6／fx3 在 1.8 V 下 CMD0 後的預期回應 |

## 2. 為什麼現在的映像測不到 SDR104，UHS 版改了什麼

| 項目 | 現況 | 來源 |
|---|---|---|
| 卡槽節點 `mmc@ff880000` | 只有 `cap-sd-highspeed`，沒有 UHS 旗標 | DT（rkb1 實查） |
| 卡槽 I/O 電壓 `vccio_sd` | RK817 LDO5，DT 鎖在 3.3 V | DT；SCH V1.3 p.19 |
| 硬體能不能切 1.8 V | 可以：LDO5 電壓可程式設定；SDMMC0 的上拉電阻接在 VCCIO_SD | SCH V1.3 p.19、p.14 |
| SoC 腳位電壓模式 | 硬體自動偵測（`GPIO2_IOC_IO_VSEL0` bit0 = 0，rkb1 實讀 `0x2070`），不用驅動切換 | TRM Part1 p.306–307 |
| SDMMC 支援的 UHS 模式 | 文件寫到 SDR50（100 MHz）／DDR50；SDR104 只在 tuning 段落出現，要實測 | TRM Part1 p.1253、p.1260–1261 |

UHS 版改的 3 處：
1. 卡槽加 `sd-uhs-sdr104`；
2. `max-frequency` 改成 100 或 150 MHz；
3. LDO5 最低電壓改成 1.8 V。

## 3. fx6 為什麼剛好能在這塊板子上驗
- 卡槽供電 `vcc3v3_sd` 在 DT 是常開，kernel 重新初始化時卡不會真的斷電。
- 1.8 V 下送 CMD0 之後，卡停在 1.8 V，kernel 要靠「卡還回報支援 SDR50／SDR104」才能切回 1.8 V。
- cosim 說 fx3 以前只回報到 SDR25（要斷電才回得來），fx6 修的就是這點。所以 `sd_reinit.py --readonly` 在 UHS 下跑，就是 fx6 的實測。
- **cosim 的預期（note 3670，依 L1 模擬，還沒在實卡上驗過）**：

| 卡 | S18A | CMD6 第 1 組支援 | 預期結果 |
|---|---|---|---|
| fx6 | 0 | `0x801F`（SDR12～DDR50） | Linux 的補救成立，回到 1.8 V／UHS，讀取正常 |
| fx3、卡 1（3c7d42f） | 0 | `0x8003`（只有 SDR12、SDR25） | 補救不成立。推測會出現 CRC 錯、逾時，或一直重試 |

- **電氣注意**：補救切回 1.8 V 之前，有幾個命令是 3.3 V 的 host 對著 1.8 V 的卡在送，卡的腳位耐不耐還不知道。所以卡 1 的 UHS 重新初始化排在 fx6 驗完之後，次數也要少。

## 4. 明天要你決定／動手的

| # | 事情 | 會不會寫卡 | 需要你 |
|---|---|---|---|
| 1 | 卡 2 從 rkb1 讀卡機拿出來，放進某塊板子的卡槽開機（rkb1 要先把 SanDisk 拿出來；rkb2 也可以，但 Config 未知） | 不寫 | 換卡、決定用哪塊板子 |
| 2 | 卡 2 在 HS 下跑 `sd_fx6_check.sh` 和 `sd_reinit.py --readonly`；卡 1 也跑一次當基準 | 不寫 | 換卡 |
| 3 | ~~（12-15 取消：Andrew 說卡 2 用的控制器，SD 介面只能用 3.3 V，所以這類卡不跑 UHS 1.8 V。第 3、4 項不做，第 2 項的 HS 3.3 V 測試照做）~~ 卡 2 的 boot 分區換成 UHS 100 MHz 版。**最快的做法**：卡 2 現在就在 rkb1 讀卡機裡，用 `rk_mkbootcard setboot --dev sda --confirm sda-124824576 --boot /opt/rk_bootcard/uhs/boot_uhs_100m.bin`（寫完讀回比對；還原就寫 `boot_std.bin`，檔案都已經放在 rkb1 上）。卡已經在別的板子開機時，改用 `sd_boot_swap.sh` | **只寫 boot 分區** | **逐張同意** |
| 4 | UHS 開機：看是否進 SDR104／1.8 V，再跑第 2 項的兩支腳本；過了再試 150 MHz | 不寫 | — |
| 5 | 卡 3 到手後照 2～4 做 | 製卡時寫 | 換卡、同意寫卡 |

## 5. 風險與還原
- **UHS 開不起來**（kernel 在 1.8 V 下初始化失敗）：從串口進 U-Boot 還原備份：
  `mmc dev 1; mmc read 0x60000000 0x5A00000 0x20000; mmc write 0x60000000 0x8000 0x20000; reset`
- **跑過 UHS 後熱重開**：卡和 LDO5 可能還停在 1.8 V，這時 BootROM／SPL 的行為沒驗證過。所以 UHS 測完一律關機，再拔插 12V。
- 這些都不碰 eMMC。

## 6. 其他觀察（12-15 10:30 實測後更正）
- **rkb1 是 Config8**：ADC 830（以前 681）。BootROM 直接從 SanDisk 開機。
- **Config8 時 Linux 看不到 eMMC，原因已在 rkb1 上確認**：
  - 實讀 eMMC 的 11 支腳的腳位選擇暫存器，全部還是重置值 0（GPIO）：`0xFF060000=0`、`0xFF060004=0`、`0xFF060008=0x1000`（B0～B2 = 0）。依據：TRM Part1 p.271（重置值 0 = GPIO、1 = EMMC）、p.1322～1323 Table 18-1（D0～D7 = GPIO1_A0～A7，CMD／CLK／STRB = GPIO1_B0～B2）。
  - 也就是 SD 開機時 BootROM 不碰 eMMC，kernel DT 的 eMMC 節點又沒有 pinctrl，所以沒人把腳位切過去。控制器有 probe，只是找不到卡。
  - 驗證：在執行中把這 11 支腳切到 eMMC，再重綁驅動，eMMC 立刻出現：HS400ES 200 MHz、8-bit、1.8 V，14.6 GiB，17 個分區，CID 和 rkb1 登記的一致。全程唯讀、不掛載，重開機就恢復。log：`logs/20261215_rkb1_emmc_iomux_test.txt`、`logs/20261215_rkb1_rk_emmc_cycle.txt`。
  - 做成工具 `rk_emmc status|on|off`，`on` 一律唯讀。已裝在 rkb1，rk_mkbootcard 1.7 之後做的卡也會裝。`rk_bootinfo` 看不到 eMMC 時會說明原因。要永久修，就照 [025](025_claude_to_andrew_config8_emmc_dt_adc.md) 在卡上 DT 補 pinctrl（要寫卡，還沒做）。
- **rkb2**：電腦端從 12-11 10:54 起看不到它的串口轉接器（CH343，COM17）和 USB。rkb1 從 12-14 17:12 開機以來，網路線一直沒有連線（carrier 0）。判斷是斷電或線沒接。
- **adb：前面寫「電腦看不到兩塊板子的 adb」是錯的。**
  - 卡上的 Debian 本來就有 adb：`usbdevice.service` 開 `ffs.adb`，USB ID 是 2207:0006。Android 的 adb 是 2207:0017。
  - rkb1 從 12-14 17:12:01 開機起，USB 就是 `CONFIGURED`。12-15 的 `adb devices` 看得到 rkb1，我也已經用它傳檔、下指令。
  - 錯誤原因：我在 12-14 17:09 查 adb，那時 rkb1 還沒開機（17:11:56 才開），之後沒有再查一次就寫進報告。rkb2 沒有 adb，因為它整台都不在線上。
- **我的疏失**：今晚卡 2 正在 rkb1 串口前景寫入時，我又往同一個串口送了兩次查詢。查詢在等提示字元那一步就逾時離開了，沒有送 Ctrl+C，寫入沒有受影響（最後 `BOOTCARD_OK`）。之後串口有前景工作時，我只看 log，不送指令。
