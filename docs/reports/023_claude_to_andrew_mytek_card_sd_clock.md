<!-- 快照：to_andrew/023_claude_to_andrew_mytek_card_sd_clock.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "023"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "022"
created_at: "2026-12-07T18:45:00+08:00"
artifacts:
  - "wk_claude/scripts/fix_stage2_image.py"
  - "wk_claude/out/stage2/stage2_debian11_sd_fixed_sd40m.img.gz"
  - "wk_claude/out/stage2/stage2_debian11_sd_fixed_sd40m_manifest.txt"
  - "wk_claude/logs/review_stage2_debian11_sd_fixed_sd40m.txt"
  - "wk_claude/logs/20261207_rkb2_first_sd_boot_console.txt"
  - "wk_claude/logs/20261207_mytek_soak_40mhz.txt"
  - "wk_claude/logs/20261207_rkb1_mytek_sd40m_boot_console.txt"
---

# [023] MYTEK 59.5G 卡開不了機的原因與修正：TF 卡時脈上限改為 40 MHz

## 1. 現象
- 用 `rk_mkbootcard` 做的兩張 MYTEK 59.5G 卡（SDXC，卡名 `MYTEK`，製造商代碼 0），在 rkb1 和 rkb2 上都開不進 Debian。
- SPL、卡上的 U-Boot、kernel 都能從卡載入。kernel 把卡切到 50 MHz 高速模式 (SD high-speed) 之後，讀卡就出現 `blk_update_request: I/O error`，掛不上 rootfs 或找不到 init，接著 kernel panic 並循環重開。
- 同一張卡，U-Boot 用低速讀沒有問題；USB 讀卡機的寫入與讀回比對也通過。

## 2. 排查
| 測試 | 結果 |
|---|---|
| 對調：SanDisk 32G（`SD32G`）放 rkb2 | 正常開機，50 MHz 無錯誤 → rkb2 卡槽沒問題 |
| 對調：MYTEK 59.5G 放 rkb1 | I/O error、panic → 問題跟著卡走 |
| rkb2 的 eMMC SPL | 與 rkb1 同版（2017.09 `#lxh`，v1.07），會先試 TF 卡，**eMMC 不用改** |
| 原廠 Android（eMMC，kernel 5.10.157）熱插 MYTEK 卡 | 同樣 I/O error → 不是我做的映像造成的 |

在 rkb1 的 Android 下，用 debugfs（`/sys/kernel/debug/mmc0/clock`）直接調整時脈實測：

| 設定時脈 | 實際時脈 | 讀取（boot 區 32 MiB 的 sha256 對照映像） |
|---|---|---|
| 50 MHz | 50.0 MHz | **失敗**（I/O error） |
| 49 / 48 / 46 MHz | 45.69 MHz | 正確 |
| 44 MHz | 42.43 MHz | 正確 |
| 42 MHz | 41.67 MHz | 正確 |
| 40 MHz | 39.60 MHz | 正確 |
| 30 / 25 / 20 / 12.5 MHz | 29.7 / 25 / 20 / 12.5 MHz | 正確 |

- 寫入測試（卡的未分配區，16 MiB 亂數資料，寫入後讀回比對）：40 MHz 與 25 MHz 都一致。
- 長時間讀取：40 MHz 連續讀 4096 MiB，0 個 I/O error，時脈沒有被重設，約 17 MB/s。

結論：這款卡在這塊板子上，剛好 50 MHz 的高速模式讀不穩；45.7 MHz 以下正常。

## 3. 修正
- kernel 裝置樹 (device tree) 的 TF 卡槽節點 `/mmc@ff880000`：`max-frequency` 由 200000000 改為 **40000000**。
- FIT 的 fdt 與 resource 裡的 `rk-kernel.dtb` 同步修改，RSCE 的 SHA1 與 FIT 的兩個 sha256 都已更新。
- 工具：`fix_stage2_image.py sdclk --src <舊映像> --dst <新映像> --hz 40000000`。
- 新映像：`wk_claude/out/stage2/stage2_debian11_sd_fixed_sd40m.img`
  - sha256 `f231cfa3e175dafde0f600bbcfa2836179dbc348cbbc914fee2848b80461dce8`
  - `.gz` sha256 `3320dbc685fa7bfa0dbd166923f7248eebc3465111d751cc8a0d00803d7a02f2`
  - `review_sd_image.py`：全部通過。
- 選 40 MHz 的理由：比失敗點 50 MHz 低 20%，比實測通過的最高點 45.7 MHz 低 13%。如果之後在別張卡或高溫下出現 I/O error，把 `--hz` 改成 25000000 重做映像即可，代價是讀寫速度再降。

## 4. 實機驗證
- 第一張 MYTEK 卡只換了 64 MiB 的 boot 分區（在 rkb1 的 Android 下以 40 MHz 寫入，讀回 sha256 相符），然後重開 rkb1：
  - kernel：`Bus speed = 39600000Hz (slot req 40000000Hz)`，`new high speed SDXC card`，`MYTEK 59.5 GiB`。
  - rootfs 掛載成功，進到 root shell；0 個 I/O error，0 次 panic。
  - 開機後直接讀 1 GiB：成功，0 個 I/O error。
- 這張卡的 rootfs 在之前失敗的開機中被標了錯誤（`mounting fs with errors`），正式使用前要用新映像重做。

## 5. 還沒做的
- 把新映像放進製卡用的系統，兩張 MYTEK 卡都用新映像重做，再到 rkb2 驗證開機。
- 速度影響：TF 卡循序讀寫上限由 50 MHz 的理論 25 MB/s 降到約 20 MB/s，實測約 17 MB/s。
- 這個問題在原廠 Android 下同樣存在（MYTEK 卡當外接儲存會讀取錯誤），這次沒有處理，因為 eMMC 不寫。
