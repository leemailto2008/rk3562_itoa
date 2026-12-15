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
---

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
| 卡上 U-Boot DT 加一支電位固定的 `cd-gpios` | 卡上 U-Boot 不看偵測 | 要先找一支一定讀得到固定電位的 GPIO，再改 uboot 分區的 FIT（和改 boot 分區的做法一樣）。還沒做 |
| 卡上 SPL 同樣改 | BootROM 直接開機時的 SPL | SPL 在 IDB 裡，要重新打包 IDB，風險最大。建議最後才做 |
| eMMC 的 SPL | Config7 這條路 | eMMC 照規定不寫，所以改不了；這條路一定要偵測回報「有卡」 |

## 4. 要你決定
1. **明天先做的測試**（建議）：卡 3、卡 2 各自插進 rkb2，**插好之後，我用同一支程式跑 Config7 各 30 輪**（唯讀，你只要換卡）。
   - 如果全部 D：fx6 卡沒問題，失敗只和插卡狀態有關，第 3 節的修法是用來加強可靠度。
   - 如果明顯比卡 1 差：就是新卡的問題，交給 cosim 查。
2. **要不要把 `boot_std_nonrm.bin` 換到卡上試**（寫卡的 boot 分區，要逐張同意）：讓 kernel 不再因為偵測回報「沒卡」而掛不上 rootfs。
3. **要不要做卡上 U-Boot 的 `cd-gpios` 修法**：要找 GPIO、改 uboot 分區，大約半天。

## 5. 板子現在的狀態
- rkb2：Config7，插著卡 1，跑在卡上的 Debian（第 30 輪之後又重開了一次）。
- rkb1：Debian（SanDisk），讀卡機裡是卡 3。
- 卡 2：在 F103-AN（cosim），已斷電。
