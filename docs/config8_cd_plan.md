# Config8 三張卡：卡座和 FW 怎麼分（跑之前定好）

- 寫於 2026-12-17 00:0x（`date`），rk。依據 subclaude 12-16 23:35 的唯讀審查（交握 `to_claude/20261216-2335_subclaude_review_rk_cd_poll_config8_plan.md`），我複核後採用。
- 用到的程式：`scripts/rkb2_emmc2sd_loop.py`、`scripts/cd_poll_run.py`、`tools/sd_cd_poll.py`（都只讀，不寫卡）。

## 1. 每一輪怎麼分

| 類 | 意思 |
|---|---|
| A | SPL 讀不到卡，改開 eMMC |
| B | 卡上的 U-Boot 認不到卡 |
| C | 卡上的 kernel 沒認到卡（等不到 rootfs） |
| D | 開進卡上的 Debian，檢查正常 |
| D-resp | 開好了、沒掉卡，但 dmesg 有 mmc 錯誤行（例如初始化 -110 後重試成功） |
| E | 開進 Debian 之後卡掉了或不回 |
| M | 開了 eMMC 的 Android，沒看到 SPL 的判斷（可能是開機設定跳格，見第 5 節） |
| X | 其他；「沒有開機輸出」另外記怎麼恢復的 |

A、B、C、E 再分兩種：

- **-cd（偵測腳有動過）**：`-123`、`no card present`、`mmc1: card xxxx removed`、CDETECT bit0 = 1。
- **-resp（偵測腳沒說沒卡，卡不回或回錯）**：`-110`、`-84`、`voltage select`、`cmd index is N, ret is -110`、I/O error、EXT4 錯誤。
- 沒有後綴：沒有任何 mmc 錯誤行。

為什麼 `-123` 算 -cd（upstream Linux v5.10；RK 版 kernel 未複核）：

- `drivers/mmc/host/dw_mmc.c` `dw_mci_request()`：`dw_mci_get_cd()` 回 0 時直接回 `-ENOMEDIUM`（-123）。這張卡的 kernel DT 沒有 `cd-gpios`、`broken-cd`、`non-removable`（`tmp/rk-kernel_sd50m_p90.dtb`），所以 `get_cd()` 讀的就是 CDETECT。
- `drivers/mmc/core/core.c` `mmc_start_request()`：卡被標成 removed 時也回 `-ENOMEDIUM`。
- 同一個檔的 `_mmc_detect_card_removed()`：問卡（CMD13）失敗才標 removed；`mmc_detect_card_removed()` 只在有偵測變化（`detect_change`，由偵測中斷設定）時才去問。
- 所以 `-123` 出現時，偵測腳一定讀到過沒卡，或發生過偵測中斷。卡本身可能同時也不回，-cd 不排除卡的問題。

## 2. 偵測腳輪詢（每張卡第一次開進 D 時跑 120 秒）

- CDETECT：0xFF880050 bit0，去彈跳之後的值，kernel 看的就是它（TRM Part1 p.1236、p.1261）。開始時記下 DEBNCE（0xFF880064，p.1246）。
- 原始腳位：GPIO0 0xFF260000（DT `gpio@ff260000`）+ GPIO_EXT_PORT 0x70 bit4 = GPIO0_A4 = SDMMC0_DETN（TRM Part2 p.1468、p.1475、p.1476；Part1 p.364）。這個值沒有去彈跳，比 DEBNCE 短的彈跳也看得到。
  - TRM 只寫 EXT_PORT「不論方向都反映腳位」（Part2 p.1466），**沒寫腳位切到 SDMMC0_DETN 功能時是否照樣反映**。所以開始時會印 RAW 和 CDETECT 是否一致；不一致就只看 CDETECT。
  - SPL、U-Boot 的 DEBNCE 不一定和 Linux 一樣，所以 Linux 下看起來乾淨，不代表 U-Boot 階段（B-cd）也乾淨。
- 分四段做固定動作，板子每段開始印 `SEG`，Andrew 在 PuTTY 7011 看得到：

| 段 | 時間 | 動作 |
|---|---|---|
| 1 | 0～30 s | 不碰（HANDS OFF） |
| 2 | 30～60 s | 壓卡的中間 5 下（PRESS CENTER x5） |
| 3 | 60～90 s | 推卡的邊緣 5 下，不要拔（PUSH EDGE x5） |
| 4 | 90～120 s | 不碰（HANDS OFF） |

- 三張卡（含 SanDisk）用同樣的步驟，結果每段分開統計。

## 3. 跑法：兩段鏡像順序

換卡時腳本先從串口關機，看到 `reboot: Power down` 才說可以換卡。

| 順序 | 卡 | 輪數 | 指令（在 `wk_claude/scripts` 下） |
|---|---|---|---|
| 1 | 卡 1（還活著才跑） | 15 | `python rkb2_emmc2sd_loop.py --config 8 --card 卡1_C8_s1 --rounds 15 --swap --cd-poll 120 --wait-on-silent` |
| 2 | fx6 卡（卡 2） | 15 | `--card 卡2fx6_C8_s1 --rounds 15 --swap --cd-poll 120 --wait-on-silent` |
| 3 | SanDisk | 30（前後各 15 分開算） | `--card SanDisk_C8 --rounds 30 --swap --cd-poll 120 --wait-on-silent` |
| 4 | fx6 卡（卡 2） | 15 | `--card 卡2fx6_C8_s2 --rounds 15 --swap --wait-on-silent` |
| 5 | 卡 1 | 15 | `--card 卡1_C8_s2 --rounds 15 --swap --wait-on-silent` |

- 每條都加 `--meta`：卡的 FW、卡座最後處理的時間（問 Andrew）、映像（卡上 `/etc/rk_bootcard_info` 第一次 D 會自動記）。
- 冷開機（每段第 1 輪、重上電後）和熱重開分開統計。
- 「沒有開機輸出」時：先請 Andrew 拔插 12V，卡不動；5 分鐘內還是沒輸出，再請他把卡拔出重插。統計分「重上電就好」「提示重插卡後才好」「重插卡也不好」。
- 換卡會變成 4 次（原本 2 次），多花 Andrew 幾分鐘，換到的是看得出時間的影響：同一張卡前後兩段如果差很多，就是卡座在這段時間變了（被壓過、溫度、調整過），不能算到卡上。

## 4. 判讀門檻（Fisher 精確檢定，雙尾，p < 0.05；我重算過，和 subclaude 的表一致）

| 一組失敗 | 另一組至少要失敗幾次才算有差（各 30 輪） |
|---|---|
| 0/30 | 6/30（p = 0.024） |
| 1/30 | 8/30 |
| 2/30 | 9/30 |
| 3/30 | 11/30 |

- 0 對 3 的 p = 0.24，0 對 5 的 p = 0.052：**沒到門檻就是「判不出」，不是「一樣」**。
- 30 輪 0 次失敗，只能說失敗率 95% 信心低於 9.5%；判不出時，在失敗少的那一組加到 60 輪（0/60 對 6/60 起算有差）。
- 失敗 = D 以外的所有類；-cd、-resp 另外各自比一次。

## 5. 判讀表

| 結果 | 判讀 |
|---|---|
| 三張卡（含 SanDisk）都有 -cd | 卡座、偵測開關，和 FW 無關 |
| 只有 MYTEK 卡有 -cd，SanDisk 沒有（到門檻） | 卡的外形、接點和這個卡座配不起來，還是和 FW 無關 |
| fx6 卡的 -resp 比卡 1 多（到門檻） | 只能說「這兩張卡不同」。卡 1 和卡 2 是不同的實體卡，要歸到 FW，得用**同一張卡**換 FW 對照（第 6 節） |
| 同一張卡前後兩段差很多 | 時間的影響（卡座在變），這段資料不拿來比卡 |
| 沒有開機輸出（X） | BootROM 階段，輪詢看不到，分不出來；看是「重上電就好」還是「要重插卡」，後者才指向接觸 |
| M（開了 eMMC Android） | 可能是 BootROM 讀到的開機設定跳格：rkb2 的 Config8 ADC 實測 829，標稱 796，下一格 910（`docs/STATUS.md`）。另外統計，不算成卡的問題（未證實） |
| 輪詢第 2、3 段有 CHG／RAW，第 1、4 段沒有 | 壓、推會讓偵測腳跳：接觸問題。三張卡都有就是卡座；只有某張卡有，就是那張卡和卡座的配合 |

## 6. 第二步（要 Andrew 本人批准，結果出來再決定要不要做）

1. **同卡換 FW**：卡 3 先用 fx6 跑一組（15＋15），重開成 5a2d982b，再跑一組。重開要 Andrew 在 agy 視窗說「換 fx」，重開完再說「換 fx6」把 .83 換回來。
   - 也可以重開成 delay00（卡 3 在 12-09、12-10 穩的時候跑的版本，見 81 #1 3843）。兩個在上電、初始化、HS 的路上等價，差在寫入路徑有沒有 F28。
2. **哪張卡跑出 B-cd**：用 `scripts/make_uboot_cdfix.py` 做的「U-Boot 不看偵測腳」版重做那張卡再跑。B-cd 消失、改成開得起來，就是偵測腳；換成 B-resp，就是卡不回。要寫卡，要 Andrew 逐張確認。

## 7. 還沒驗到的

- 板子上用 `/dev/mem` 讀暫存器：只在 WSL 用假暫存器乾跑過。不行的話，開始時會印 `CDPOLL_ERROR`，改成用板子上的 `io` 讀。
- RAW 腳位在 SDMMC0_DETN 功能下是否反映實際電位（見第 2 節）。
- RK 版 kernel 的 dw_mmc、mmc core 是否和 upstream v5.10 一樣（第 1 節的 -123 推論）。
