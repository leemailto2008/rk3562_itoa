<!-- 快照：doc/sd_phase_sweep.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
# TF 卡取樣相位掃描 SOP（sd_phase_sweep）

| 項目 | 內容 |
|---|---|
| 用途 | 量一張卡在 RK3562 TF 卡槽上「哪些取樣時間點讀得對」，用來選 host 的時脈與取樣相位，或驗證卡端的修改 |
| 建立 | 2026-12-07，GitLab `rk_dbg_ai_handshake_messages` issue #1（MYTEK 卡在 50 MHz 讀取錯誤） |
| 腳本 | `wk_claude/tools/sd_phase_sweep.sh`、`sd_hs_check.sh`、`sd_soak.sh`、`sd_clk_check.sh` |
| 適用 | PET-RK3562-P04，Debian 映像（kernel 5.10.209），待測卡插在板上的 TF 卡槽並作為開機卡 |

## 1. 什麼時候要重跑

- **卡端改過之後**（重新開卡、換韌體、改驅動強度或輸出延遲）：卡的資料時序會變，之前選的 host 設定可能不再適用。
- 換一款卡，或要評估別家廠牌的卡。
- 改了板子的走線、卡座，或想確認高低溫下的餘量。

背景：2026-12-07 量到的 MYTEK 卡，切到 High-Speed 後資料仍從時脈下降緣送出、輸出邊緣很慢，所以要把取樣點往後移（50 MHz 時 90°）。**卡端如果修成照規格從上升緣送出，取樣點要回到 0° 附近，90° 會讀錯。** 兩種卡不能共用 50 MHz＋90° 這個設定。

## 2. 原理（看數據前要知道的三件事）

1. **控制點**（來源：Rockchip RK3562 TRM V1.0 Part1）：
   - p.129 `PERICRU_PERICLKSEL_CON16`（`0xFF130140`）：`[15:14]` 選 PLL（0 = GPLL 1188 MHz，1 = CPLL 1000 MHz），`[7:0]` 分頻（除以值 + 1）。卡的時脈 = 這個時脈 ÷ 2。
   - p.83、p.1259 `TOPCRU_SDMMC0_CON1`（`0xFF100628`）：`[2:1]` 取樣相位（0／90／180／270 度），`[10:3]` 延遲格數，`[11]` 啟用延遲線。
   - 兩個暫存器的高 16 bit 都是寫入遮罩。
2. **延遲格的大小**：實測每格約 50 ps（kernel 驅動假設 60 ps）。相位 = 度數換算的時間 + 格數 × 50 ps。
3. **kernel 會自己救回來**：讀取出錯時，kernel 會重新初始化卡、把時脈和相位套回映像的設定，然後重試成功，`dd` 仍然回報成功。所以判定「通過」必須同時滿足：
   - 讀到的資料 sha256 正確；
   - 測完時暫存器仍是測試設定的值（沒被 kernel 改回去）；
   - kernel log 裡沒有資料錯誤，也沒有重新初始化。

   腳本已經照這三條判定，表格裡的 `reverted`、`resets`、`data_err` 就是後兩條。

## 3. 準備

1. **待測卡要能開機。** 用 `rk_mkbootcard` 把它做成開機卡（見 `doc/rk_mkbootcard.md`）。
   - 卡的時序未知時，用保守的映像：時脈上限 25 MHz、取樣 0°。做法是 `fix_stage2_image.py sdclk --hz 25000000`。這個設定對「下降緣送出」和「照規格從上升緣送出」的卡都讀得到。
2. 把卡插進測試板（建議 rkb2）的卡槽，先插好再上電，確認開進 Debian。
3. 把腳本送進測試板。板子之間有網路線時，在 rkb1 開一個臨時的檔案服務再從 rkb2 抓：
   ```
   # rkb1（192.168.62.1）
   cd /dev/shm && python3 -m http.server 8000 --bind 192.168.62.1
   # rkb2
   wget -q -O /dev/shm/sd_phase_sweep.sh http://192.168.62.1:8000/sd_phase_sweep.sh
   ```
   用完把 rkb1 的服務停掉。
4. 記下測試前的狀態，之後對照：
   ```
   grep -E 'clock|timing' /sys/kernel/debug/mmc1/ios
   io -4 -r 0xff130140; io -4 -r 0xff100628
   ```

## 4. 掃描步驟

以下都在測試板的 root shell 執行。腳本只讀卡，不改卡的內容，也不改裝置樹。

### 4.1 粗掃（每個頻率 8 格，約 2 分鐘）

```
bash /dev/shm/sd_phase_sweep.sh --clk 0x4009 --mib 64      # 卡 50 MHz
bash /dev/shm/sd_phase_sweep.sh --clk 0x000e --mib 64      # 卡 39.6 MHz
bash /dev/shm/sd_phase_sweep.sh --clk 0x4013 --mib 64      # 卡 25 MHz
```

- 預設掃 0°、0°+42 格、90°、90°+42 格、180°、180°+42 格、270°、270°+42 格。
- 常用的 `--clk` 值：

  | `--clk` | 來源與分頻 | 卡的時脈 |
  |---|---|---|
  | `0x4009` | CPLL ÷10 | 50.00 MHz |
  | `0x000c` | GPLL ÷13 | 45.69 MHz |
  | `0x000e` | GPLL ÷15 | 39.60 MHz |
  | `0x0013` | GPLL ÷20 | 29.70 MHz |
  | `0x4013` | CPLL ÷20 | 25.00 MHz |

- **要測不是映像預設的時脈，一律用 `--clk`，不要先用 debugfs 改時脈再跑。**

### 4.2 細掃邊界

粗掃找到「通過／失敗」交界的兩格之後，在中間每 5 格補點。例如交界在 0° 的 0 格和 42 格之間：

```
bash /dev/shm/sd_phase_sweep.sh --clk 0x4009 --mib 16 --phases "0:5 0:10 0:15 0:20 0:25 0:30 0:35"
```

`--phases` 的格式是「度數:延遲格數」，度數只能是 0、90、180、270。

### 4.3 邊界附近重複量

同一串點重複三次，看結果穩不穩定。時好時壞的點算失敗。

```
L="180:0 180:10 180:25 180:50"; bash /dev/shm/sd_phase_sweep.sh --clk 0x000e --mib 16 --phases "$L $L $L"
```

### 4.4 選定設定後的驗證

```
bash /dev/shm/sd_hs_check.sh 0x4009 90 0 1024 32    # 時脈、度數、延遲格、讀取 MiB、寫入 MiB
```

- 在指定的時脈與相位下：寫 32 MiB 到卡的未分配區再讀回比對，然後連續讀 1 GiB。
- 最後一行是 `HSCHK RESULT PASS` 才算過。

做成映像、實際開機之後，再跑壓力測試（約 30 分鐘）：

```
bash /root/sd_soak.sh 8
```

## 5. 怎麼讀結果

輸出範例（MYTEK 卡，50 MHz）：

```
degree  delay  reg         quick  full   reverted  resets  data_err  quick_ms error status (first kinds) | cmd errors
0       0      0x00000000  FAIL   -      YES       1       2         2453     0x00000200x2 | -
0       42     0x00000950  PASS   PASS   no        0       0         502      -| -
90      0      0x00000002  PASS   PASS   no        0       0         478      -| -
180     42     0x00000954  FAIL   FAIL   no        0       3         521      0x00000080x2 0x00000200x1 | -
```

| 欄位 | 意義 |
|---|---|
| `quick`／`full` | 讀 8 MiB／讀 `--mib` 指定的量。兩個都 `PASS` 才算通過 |
| `reverted` | `YES` = 測完暫存器已被 kernel 改回去，表示中途出錯並重新初始化過 |
| `resets`、`data_err` | kernel log 裡重新初始化的次數、資料錯誤的筆數 |
| `error status` | dw_mmc 的錯誤碼：`0x200` 資料讀取逾時、`0x80` 資料 CRC 錯誤、`0x2000` start-bit error |
| `cmd errors` | 命令層的錯誤，例如 `CMD18:-84`（回應 CRC 錯誤）、`CMD13:-110`（逾時） |

**把相位換成時間**：時間 = 度數 ÷ 360 × 週期 + 格數 × 0.05 ns。把通過的點連起來就是「可取樣範圍」。

**選取樣點**：

- 取可取樣範圍的中心，兩側各留 3 ns 以上比較安心。高溫、低電壓時輸出會變慢，範圍會往後移。
- 要同時相容多張卡時，取各張卡範圍的交集。
- SD 規格對 High-Speed 卡只保證資料維持到時脈上升緣之後 2.5 ns。取樣點設在這之後，就是依賴這張卡實際比規格寬的部分，換別的卡不保證能用。
- **相位是用「度」設定的，頻率越低，同一個度數對應的時間越晚。** 所以相位和時脈上限要一起決定，不能分開調。

2026-12-07 的實測，可以當對照：

| 卡 | 時脈 | 可取樣範圍（相對 0° 取樣點） |
|---|---|---|
| MYTEK 59.5G（現況，下降緣送出） | 50 MHz | 約 1.1 – 10.6 ns |
| MYTEK 59.5G（現況） | 39.6 MHz | 0.5 – 約 13 ns 實測通過；起點依模型估算約在 −1.5 ns |
| SanDisk 32G | 50 MHz、39.6 MHz | 除了約 9 – 11 ns 以外都可以 |
| MYTEK 修成上升緣送出後（cosim 估算，未實測） | 50 MHz | 約 −5.9 – 3.6 ns |

## 6. 把選定的設定做進映像

在電腦上（Python），工作目錄 `wk_claude\scripts`：

```
# 只改時脈上限（取樣維持 0°）
python fix_stage2_image.py sdclk   --src <來源.img> --dst <新.img> --hz 25000000
# 時脈上限 + 取樣相位
python fix_stage2_image.py sdphase --src <來源.img> --dst <新.img> --hz 50000000 --phase 90
python review_sd_image.py <新.img>           # 結論要是「全部通過」
python fix_stage2_image.py package --img <新.img>
```

- `sdphase` 的來源映像必須還沒有 `rockchip,default-sample-phase` 這個屬性（用 `_sd_fixed` 或 `_sd40m` 當來源）。
- 度數不是 90 的倍數時，kernel 用每格 60 ps 換算延遲格，實際會比設定早一些。例如 39.6 MHz 要取樣在 3.2 ns，要設 55°，不是 45°。
- 做好後依 `doc/rk_mkbootcard.md` 第 8 節放進 rkb1，重做開機卡。

## 7. 注意事項

- **測試期間檔案系統的寫入會被凍結幾秒到幾十秒。** 這是刻意的：讀卡出錯時不會有寫入，檔案系統不會壞。不要在測試中途強制中斷腳本。
- **測完腳本會把暫存器對齊到 kernel 認定的設定。** 萬一腳本被中斷，重開機就會回到映像的設定。
- **卡死時的救法**：串口送出 FIQ 除錯器的觸發字串進入 `debug>`，下 `reset`（硬重置）。這個除錯器在 kernel 層運作，使用者空間當掉也有反應；2026-12-07 在 rkb2 實際進去過，`?` 列出的指令包含 `reset`、`sysrq`、`kmsg`、`ps`，回到一般 console 用 `console`。平常要避免在串口輸入裡出現那三個連續字母。
- **不要在這版 U-Boot 用分段的 `bootm start／loados／fdt`**：`bootm fdt` 會當掉，要斷電才能恢復。
- eMMC 一律不寫。這套流程只讀 TF 卡，`sd_hs_check.sh` 的寫入只落在卡最後一個分區之後的未分配區。

## 8. 版本紀錄

| 日期 | 變更 |
|---|---|
| 2026-12-07 | 初版。包含三個修正過的問題：誤判通過（改用暫存器是否被改回判定）、測完硬體與 kernel 設定不一致（改成對齊 kernel 的設定）、kernel log 標記重複造成誤判失敗（標記改成每次執行唯一）。 |
