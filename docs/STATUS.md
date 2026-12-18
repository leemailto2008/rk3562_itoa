# 目前進度總整理（2026-12-18 15:50 更新）

細節與原始數字在 [reports/024](reports/024_claude_to_andrew_mytek_sample_phase.md)（第 1～23 節）與 [shared/PLAN1_SD_BOOT.md](shared/PLAN1_SD_BOOT.md)。
卡的量測討論在 GitLab `rk_dbg_ai_handshake_messages` issue #1（與 cosim：卡控制器韌體；dr：專案管理）。

## 0. 12-17／12-18 新進度（細節在 [reports/028](reports/028_claude_to_andrew_android_sd_boot_analysis.md)）

- **TF 卡也能開原廠 Android 13**（Config8）：boot／recovery 的 `boot_devices` 改成 SD、misc 寫 0；eMMC 在 Android 下也看不到。
  SanDisk：熱重開 15＋100 輪、冷開機 5 次，全部成功。
- **MYTEK 卡要用「nodiscard＋notrim」版**：9T24 FW 每筆抹除很慢（co-sim L1 約 0.67–3 s），Android 預設每分鐘兩百多筆小抹除。
  改 vendor fstab：`/data` nodiscard，userdata／cache／gzpeite／logo_rk 加 `notrim`（擋 vold idle maintenance 的 fstrim）；
  做卡時 userdata 先用 `make_f2fs -t 0` 格式化（擋第一次開機的整區 trim）。co-sim 在改 FW 的 CMD38（81 #1 3927）。
- **卡 1（fx7）第一次從 TF 卡開 Android**（rkb2）：熱重開 100/100、mmc 錯誤 0、CMD38 0；
  60 分鐘 4 KiB 隨機寫＋fsync 148,839 筆，最大 60 ms（SanDisk 同條件最大 960 ms）。
- 卡座：12-17 換新後（兩塊）熱重開 Debian 58/58；12-17 rkb1 卡槽和 MYTEK 卡接觸不穩（卡 1 掉出來一次、冷開機兩次 BootROM 讀不到）。
  **12-18 早上 rkb1 卡槽再換新**：卡 3（fx9）在 rkb1 Android 熱重開 15/15。
- **12-18**：卡 1（fx7）Android 冷開機 10/10、閒置一整夜沒事；卡 3 開成 fx9、做成 Android 卡，rkb1 熱重開 15/15；客戶看過 SD 開 Android 的展示。
- **12-18 下午 MYTEK 實卡 CMD38 實測**（Andrew 批准；report 028 §12）：卡 3 fx9（含 co-sim 的 CMD38 改法）vs 卡 1 fx7。
  256 MiB 刪檔的小筆抹除中位 6.6 ms vs 153 ms（快 20 倍以上），最慢一筆 395 ms vs 817 ms；兩張都沒有逾時、mmc 錯誤 0，
  保留檔 md5 OK，測完熱重開各 3/3。`/data` 在 nodiscard 下 fstrim 是 0 B：nodiscard＋notrim 版平常幾乎不送 CMD38。
- 冷開機的失敗：卡 3（fx6）rkb1 09:37 開進 Debian 後約 23 s 卡不回（只一次，沒有 mmc 錯誤行）；之後迴圈已改成掉卡時用 bash 內建讀 /dev/kmsg。

## 1. 一句話

- **TF 卡開機可以用了**：Debian 11（kernel 5.10.209）從 TF 卡開機，兩塊板子都驗證過；eMMC 上的原廠 Android 13 完全沒動。
- **直接 SD 開機（Config8）也通了**：rkb2 改了開機設定後，BootROM 直接執行卡上的第一階段程式，**SD 映像不用改**。
- **MYTEK 卡**：根因是卡在 High-Speed 模式用下降緣送資料、延遲太長；cosim 改韌體後，**第 0 級（不開輸出選項）**定為最終版，2、3 號卡全部通過驗收。1 號卡的「修正版 FW」還在查。

- **12-14 fx6（卡 2、3 重開）**：卡 2 已製卡。現在的映像只會跑 HS 50 MHz／3.3 V（DT 沒開 UHS、LDO5 鎖 3.3 V），測不到 fx6 的 SDR104；UHS 版 boot 分區檔已做好、驗證過，還沒上卡。**12-15**：
  - Andrew 說這類卡（6601）只能用 3.3 V，但決定照樣試 UHS 版。
  - 卡 2 的 boot 換成 UHS 100M（`46db1290…`）。
  - 卡 3（fx6，`made_at=2026-12-15T12:02:10`）先寫標準映像，boot 先換 UHS 150M，再換成較安全的 `boot_uhs_100m_v33.bin`（`a42d0beb…`）：有 UHS 旗標，但 vccio_sd 鎖 3.3 V，用來先看卡會不會回 S18A=1，不讓板子真的降到 1.8 V。
  - 卡 2 在讀卡機裡檢查全部 OK（rootfs 乾淨、Mount count 1）。10:46 panic 的是舊卡 3，不是卡 2：journal 序號 61966，新卡只有 4。
  - 卡 3 在 rkb2 卡槽：12:09 偵測不到卡；12:15 拔 12V 之後，rkb2 一直沒有開起來（串口、網路都沒有動靜）。
  - **晚上**：
    - 卡 2、卡 3 重做成標準映像。
    - 卡 1 在 rkb2 Config7（eMMC 的 SPL → SD）跑 30 輪，30/30 開進 Debian。
    - 卡 2 在 F103-AN 上初始化 20/20 成功。
    - 失敗都和卡片偵測（CDETECT）或認卡階段的接觸有關，沒有看到 fx6 有問題的證據。
    - 已做好 kernel `non-removable` 的 boot 檔，還沒上卡。
    - 見 `docs/reports/027`。見 `docs/reports/026`。
  - **23:20（Andrew 下班後，不寫卡）**：
    - 卡上 U-Boot 不看偵測腳的 `cd-gpios` 版 uboot.img 做好、驗過（`941a0bca…`），還沒寫卡。
    - 「卡上 SPL 讀完卡，接著卡上 U-Boot 說 no card present」這種失敗，SanDisk（rkb1 14:58，推定）和 12-10 的卡 1 也有，不是 fx6 特有。
    - 「DDR out 後停住」2 次、「Config8 完全沒輸出」4 次，只在 fx6 卡看到（BootROM 階段），交 cosim。
    - 明天換卡跑 30 輪：`rkb2_emmc2sd_loop.py --card 卡3 --rounds 30 --swap`。
    - 電路圖 M1003 V1.3 和板子不完全一樣（PMIC 是 RK809；GPIO0_A7 不是卡電源開關）。
- **12-10 卡 1、卡 3 掉卡後修復**：開機區都沒壞，只有檔案系統沒正常卸載；用製卡工具 1.5 的 `check`／`repair` 修好。

## 2. 開機（Plan 1）

| 項目 | 狀態 |
|---|---|
| Stage 1：卡上只放 U-Boot，驗證 SPL 會先找 TF 卡 | 完成（12-04） |
| Stage 2：完整 Debian 開機卡（板上寫卡，不拔卡） | 完成（12-07） |
| 製卡工具 `rk_mkbootcard`（在 rkb1 上用 USB 讀卡機做卡） | 完成，1.3 版（12-10 起每張卡帶 `rk_bootinfo`） |
| rkb2 開機設定 Config7／Config8 切換 | Andrew 改好（12-10），兩種都實測通過 |
| 直接 SD 開機（Config8） | 通過：卡上 SPL 第一次被執行，`Bootdev(atags): mmc 1` → Debian |

開機鏈（細節見 [notes/boot_setting.md](../notes/boot_setting.md)）：

```
Config7（原本）：BootROM → eMMC 第 64 磁區（DDR v1.09 + SPL v1.07）→ SPL 先找 TF 卡 → 卡上 U-Boot → 卡上 kernel／rootfs
                 沒插卡：SPL 改載 eMMC 的 U-Boot → Android 13
Config8（直接 SD）：BootROM → 卡上第 64 磁區（DDR v1.09 + 卡上 SPL）→ 卡上 U-Boot → 卡上 kernel／rootfs
                 沒插卡：未確認（12-15 rkb1 當天 BootROM 一律先讀 eMMC，那次的資料不算數）
```

- DDR 初始化在 eMMC 與卡上是**同一份**（sha256 相同）；只有 SPL 不同。
- 分辨從哪裡開：kernel cmdline 的 `androidboot.fwver` 有 `spl-v1.07` = eMMC 的 SPL；沒有 = 卡上的 SPL。`rk_bootinfo` 直接印出來。
- ADC（`SARADC0_BOOT`）：Config7 實測 680～681（標稱 683）；rkb2 的 Config8 實測 829（標稱 796，下一格 Config9「Do Not Use」910），餘裕偏小，Andrew 自行調整。
- **Config8 時 Linux 看不到 eMMC（12-15 在 rkb1 實測確認）**：eMMC 的腳位停在 GPIO（TRM Part1 p.271、p.1322～1323），因為卡上 kernel 的 DT 裡 eMMC 節點沒有 pinctrl，而 Config8 時 BootROM 不碰 eMMC。在執行中切腳位＋重綁驅動後，eMMC 以 HS400ES 200 MHz 出現。工具是 `rk_emmc on`（一律唯讀）；永久修要在卡上 DT 補 pinctrl。

## 3. MYTEK 卡（59.5 GB SDXC，卡內控制器韌體由 cosim 負責）

| 階段 | 結論 |
|---|---|
| 根因（12-07） | 卡在 HS 模式從下降緣送 DAT，輸出慢；host 50 MHz＋0° 取樣落在邊緣，Debian 開機 I/O error |
| host 端繞道（12-07～08） | 50 MHz＋90° 取樣可用（過夜 8 h 47 min、664 GiB 零錯誤），但卡修好後不能並存，已不採用 |
| 卡韌體選級 | 第 7 級（12-08）、第 4／5／6 級（12-09 上午）都有整段頻率全錯；**第 0 級不開選項 = 最終版**（12-09 下午） |
| 2 號卡第 0 級 | 50 MHz 轉換區 8.25～9.50 ns；49.5～99 MHz 沒有全錯頻率；50 MHz＋0° 讀 4 GiB 零錯誤；不斷電重新初始化 3/3 |
| 3 號卡第 0 級 | 8.00～9.00 ns；其他同 2 號卡；也已在 rkb2 用 Config8 直接開機 |
| 開輸出選項（0r） | 第一筆寫入就 I/O error，淘汰 |
| 1 號卡「修正版 FW」（12-10） | 前一晚用讀卡器燒的那次第一筆寫入就失敗；重開卡、重新製卡後在 rkb2（Config8）跑整套驗收 **A～D 全過**：8.00–9.00 ns、到 99 MHz 沒有全錯頻率、4 GiB 零錯誤、重新初始化 3/3；99 MHz 一個轉換區外單點不重現 |

驗收準則（cosim）：沒有全錯頻段；50 MHz 轉換區起點 ≥ 4.0 ns、終點 ≤ 13.0 ns；50 MHz＋0° 寫入讀回與讀 4 GiB 零錯誤；延遲遠小於時脈高電位時間。

量測上學到的事：
- 新卡**第一次開機**時，廠商 `/etc/init.d/rockchip.sh` 把 `/` 改成 `sync` 掛載且不改回，小塊寫入只有約 0.5 MB/s；重開一次就恢復。量寫入速度要避開第一次開機。
- 卡沒插緊時 kernel 會判成拔卡（`error -123`、`pre recovery failed`），rootfs 掛在被刪掉的舊磁碟上，之後所有程式都 EIO；這不是時序問題。`boot_timeline.py` 的「掉卡」欄就是在抓這個。
- 冷開機後 40～75 秒內偶有單點失敗（2、3 號卡各一次），熱開機沒有；目前不當問題，溫度測試時一起看。

## 4. 還沒做的事

1. 3 號卡 12-10 在 rkb2 執行中被拔出、rootfs 受損，已重新製卡；下次開機補標籤。
2. 2 號卡第 0 級加溫測試：Andrew 指示先擱置，要做時他再說。
3. 三張卡交給 Andrew 插到 F103-AN，讓 cosim 唯讀確認卡上韌體版本。
4. Config8 不插卡上電會怎樣：還沒確認。12-15 rkb1 Linux 讀 ADC 830，但 BootROM 每次都先讀 eMMC（插 SanDisk 也一樣），原因待查（BootROM 取樣當下的電壓？跳線？）。ADC 調回 796 附近後再開一次。
5. 若需要從卡上系統存取 eMMC：現在可以先用 `rk_emmc on`（唯讀，不改卡）；永久修是卡上 DT 補 eMMC pinctrl。修法、驗證步驟、風險與 ADC 跳線電阻建議已擬好：[reports/025](reports/025_claude_to_andrew_config8_emmc_dt_adc.md)（還沒動手）。
6. `kmsg_logger.py` 在 mmc 除錯訊息全開時會漏記錄，待改。
