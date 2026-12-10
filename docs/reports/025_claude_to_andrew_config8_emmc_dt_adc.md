<!-- 快照：to_andrew/025_claude_to_andrew_config8_emmc_dt_adc.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "025"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: null
created_at: "2026-12-10T13:45:00+08:00"
artifacts:
  - "to_andrew/024_claude_to_andrew_mytek_sample_phase.md"
  - "wk_claude/scripts/fix_stage2_image.py"
  - "wk_claude/tools/rk_bootinfo.sh"
---

# [025] Config8 時 Linux 看不到 eMMC：DT 修法（擬案，還沒動手）＋ ADC 829 的跳線電阻建議

這份是離線整理的（dr 12-10 交辦）：沒碰板子、沒寫卡、沒寫 eMMC。要不要做、什麼時候做，由你決定。

## 1. 結論

- **原因**：卡上 kernel 的裝置樹（DT）裡，eMMC 控制器 `mmc@ff870000` 沒有指定腳位設定（`pinctrl`）。
  - eMMC 的 11 支腳（GPIO1_A0～A7、B0～B2）上電預設是 GPIO。
  - Config7 時，BootROM 讀 eMMC 會順便把它們切成 eMMC 功能，所以 Linux 看得到 eMMC。
  - Config8 時，BootROM 不碰 eMMC，腳位一直停在 GPIO，Linux 就看不到。
  - DT 和 TRM 都已經確認；腳位暫存器實際的值還沒在板子上讀，讀法見第 4 節第 0 步。
- **修法**：在卡上 kernel DT 的 `mmc@ff870000` 加兩個屬性，把同一份 DT 裡已經定義好的 eMMC 腳位群組接上去。
  - 只改 TF 卡 boot 分區裡的 DT。
  - 不動 eMMC、SPL、U-Boot，也不動 Android。
- **建議**：只有在「要從卡上的系統讀寫或燒錄 eMMC」時才做。現在 Config8 看不到 eMMC，反而保護了 eMMC 上的 Android 不被誤寫。
- **ADC 829**：能用，但離下一格的推定門檻只剩 24 格。照你的接法換一顆電阻，就能回到 796 附近，見第 6 節。

## 2. 證據

**卡上 kernel DT**（映像 `stage2_debian11_sd_fixed.img` 的 boot 分區；FIT 的 `fdt` 和 resource 的 `rk-kernel.dtb` 兩份完全相同，各 150494 bytes）

| 節點 | `pinctrl-names` | `pinctrl-0` |
|---|---|---|
| `mmc@ff880000`（TF 卡槽） | `default` | `sdmmc0-bus4`、`sdmmc0-clk`、`sdmmc0-cmd`、`sdmmc0-det` |
| `mmc@ff870000`（eMMC） | **沒有** | **沒有** |

eMMC 的腳位群組其實已經定義在同一份 DT 裡，只是沒有節點引用它們：

| 群組（`/pinctrl/emmc/…`） | phandle | 腳位 → 功能、上拉與驅動強度 |
|---|---|---|
| `emmc-bus8` | 537 | GPIO1_A0～A7 → 功能 1，pull-up，drv-level-2 |
| `emmc-clk` | 538 | GPIO1_B1 → 功能 1，pull-up，drv-level-2 |
| `emmc-cmd` | 539 | GPIO1_B0 → 功能 1，pull-up，drv-level-2 |
| `emmc-strb` | 540 | GPIO1_B2 → 功能 1，pull-none |

- 原廠 Android 的 kernel DT（eMMC 上的 `boot.img`）和 U-Boot 的 DT，eMMC 節點同樣沒有 pinctrl。原廠一直是靠 BootROM 先把腳位設好。
- 和 FSPI 共用的腳位：GPIO1_A0～A3、B0、B1、B2 在 FSPI 是功能 2（DT 的 `/pinctrl/fspi/…`）。但 kernel 的 FSPI 節點 `spi@ff860000` 是 `disabled`，而且板上沒有 SPI flash（SPL 印 `unrecognized JEDEC id bytes: 00, 00, 00`），所以不會搶腳位。
- 實測：Config8 開機時，kernel 有建立 eMMC 控制器（`mmc0: SDHCI controller on ff870000.mmc`），但沒有認到 eMMC 晶片；重新掛載驅動也一樣。Config7 時每次都認得到。

**TRM**（來源：Rockchip RK3562 TRM V1.0 Part1.pdf, p.271～272；腳位對照 p.1322）

| 暫存器 | 位址 | 管哪些腳 | 欄位值 |
|---|---|---|---|
| `GPIO1_IOC_GPIO1A_IOMUX_SEL_L` | `0xFF060000` | A0～A3 | 每支腳 3 bit：0 = GPIO、1 = EMMC、2 = FSPI，**重置值 0** |
| `GPIO1_IOC_GPIO1A_IOMUX_SEL_H` | `0xFF060004` | A4～A7 | 0 = GPIO、1 = EMMC_D4～D7 |
| `GPIO1_IOC_GPIO1B_IOMUX_SEL_L` | `0xFF060008` | B0～B3 | B0：1 = EMMC_CMD；B1：1 = EMMC_CLK；B2：1 = EMMC_STRB；B3：1 = SDMMC0_D0 |

高 16 bit 是寫入致能（write enable）。

## 3. 改法

**改哪個檔**：TF 卡 boot 分區（GPT 的 `boot`，64 MiB）裡的 FIT，兩份 DT 都要改，而且要一致：
- `images/fdt`（位置 `0x800`，150494 bytes）：U-Boot 開機時用這一份（log：`Trying 'fdt' fdt subimage`）。
- `images/resource` 裡 RSCE 的 `rk-kernel.dtb`：U-Boot 也會讀這一份，之前改 SD 時脈時兩份都同步改過。

**改什麼**：等於在 DTS 加這幾行。

```dts
&sdhci {    /* mmc@ff870000 */
	pinctrl-names = "default";
	pinctrl-0 = <&emmc_bus8 &emmc_clk &emmc_cmd &emmc_strb>;    /* phandle 537 538 539 540 */
};
```

**空間不夠，要搬位置**
- 兩個屬性共多 48 bytes（屬性名稱字串在 DT 裡已經有，不用新增）。
- 但 FIT 裡 DT 後面的空隙只有 34 bytes，RSCE 裡也是 34 bytes，所以不能像之前加 `rockchip,default-sample-phase` 那樣原地塞進去。
- 做法是往後搬：
  - FIT 的 `kernel`、`resource` 整段往後移 512 bytes，改它們的 `data-position`。
  - RSCE 裡 `rk-kernel.dtb` 之後的項目也往後移 1 個磁區，改項目表裡的位置。
  - 重算 FIT 的 `fdt` 與 `resource` sha256、RSCE 的 dtb sha1。
- boot 分區還有約 22 MiB 空間，放得下。

**工具**：在 `fix_stage2_image.py` 加一個 `emmcpin` 子命令，用現有的映像做出新的變體 `stage2_debian11_sd_fixed_emmcpin.img`。只在電腦上的映像檔副本上改，不寫卡。

**比較省事、但不建議的替代做法**：拿掉 eMMC 節點的 `full-pwr-cycle-in-suspend` 和 `no-sdio`（省 24 bytes），淨增 24 bytes，34 bytes 的空隙內放得下，不用搬位置。缺點是 kernel 每次開機會先對 eMMC 試一次 SDIO 初始化，也改到了和這件事無關的行為。

## 4. 怎麼驗證

| 步驟 | 做法 | 會不會寫東西 |
|---|---|---|
| 0. 先證實原因 | rkb2 現在的卡（Config8）跑 `for a in 0xff060000 0xff060004 0xff060008; do io -4 -r $a; done`（和現有量測工具同一種讀法），讀三個 iomux 暫存器；預期 A0～A7、B0～B2 不是 1。rkb1（Config7）讀同樣位置，預期是 `0x1111`（A 的兩個）和 `0x1111`（B，含 B3 的 SDMMC0_D0）。兩邊一對照，就證實推論 | 只讀暫存器 |
| 1. 離線 | `review_sd_image.py` 檢查新映像的 FIT 與 RSCE 各 hash；比對 DT，除了 eMMC 節點多這兩個屬性，其他全部相同 | 只寫電腦上的映像副本 |
| 2. Config8 開機 | 用新映像做一張卡（寫卡，要你確認目標）。開機後要看到 `mmc0: new HS400 Enhanced strobe MMC card`；`rk_bootinfo` 的 eMMC 那行有 `AJNB4R`、第 64 磁區 `RKNS`；步驟 0 的暫存器變成 1；debugfs 的 `pinmux-pins` 顯示這些腳歸 `ff870000.mmc` | 寫的是 TF 卡；eMMC 只讀 |
| 3. eMMC 唯讀完整性 | 整顆 eMMC 讀兩次比對 sha256；第 64 磁區開機程式和原廠 loader 比對；分區表和原廠 `parameter.txt` 比對；kernel 沒有任何讀取錯誤 | 只讀 |
| 4. Config7 回歸 | 同一張卡切回 Config7 開機，eMMC 和 SD 都正常，重複步驟 3 | 只讀 |
| 5. 沒有被掛載 | `/proc/mounts` 沒有 `mmcblk0`；journal 裡沒有任何掛載 eMMC 分區的紀錄 | 只讀 |

## 5. 風險

1. **eMMC 會變成可讀寫**：Config8 看不到 eMMC，等於替 Android 加了一層保護，修好就沒了。
   - 所以這做成獨立的映像變體，不放進一般製卡流程。
   - 需要時開機後設 `/sys/block/mmcblk0/force_ro`。
   - 我們的工具本來就用控制器位址拒絕 `ff870000`。
2. **上拉和驅動強度改由 kernel 設定**：pinctrl 會套用 DT 裡的 pull-up 和 drv-level-2，可能和 BootROM 原本設的不同，影響 HS400（200 MHz）的訊號。
   - 這在 Config7 也會發生，因為 kernel 會重新設一次。
   - 步驟 3、4 兩種設定都要驗。真的有讀取錯誤，可以把卡上 DT 的 eMMC 降成 HS200。
3. **和 FSPI 共用腳位**：kernel 的 FSPI 已停用、板上沒有 SPI flash，風險低。如果日後板子加了 SPI flash，兩者不能同時用。
4. **改映像出錯**：最壞的情況是這張卡的 kernel 開不起來，SPL 和 U-Boot 還在、停在 U-Boot，重新製卡就恢復。eMMC 完全不受影響。
5. **原因還是推論**：步驟 0 做完才算證實。步驟 0 只讀暫存器，可以先做。

## 6. ADC 829 的跳線電阻建議

**已知**
- Config7 實測 680～681，和 100 kΩ（上拉）／200 kΩ（下拉）算出來的 682 一致。
- 電路圖的表上 Config8 標稱 796，下一格 Config9（Do Not Use）標稱 910。來源：m1003_main_v1.3_20260831_ok.pdf, p.15。
- BootROM 實際判斷的門檻沒有文件。如果取兩格標稱值的中點，Config8 的範圍是 740～853。829 離上界只剩 24 格。

公式：ADC = 1023 × R下 ／（R上 ＋ R下），量的是比例，和 1.8 V 的實際電壓無關。

**接法 A：從 `SARADC0_BOOT` 接一顆電阻 Rx 到 `VCC_1V8`**（和原本的 100 kΩ 上拉並聯；12-08 我建議的接法）

| Rx | ADC |
|---|---|
| 82 kΩ | 835 |
| **88 kΩ（從 829 反推你現在的等效值）** | **829** |
| 100 kΩ | 818 |
| 120 kΩ | 804 |
| **130 kΩ（E24）** | **798**（三顆電阻都 1% 誤差時 794～801） |
| **133 kΩ（E96）** | **796** |
| 150 kΩ | 787 |

Rx 落在 66～325 kΩ 之間，都在推定的 740～853 範圍內。**建議 130 kΩ 或 133 kΩ、1%。**

**接法 B：把原本的 200 kΩ 下拉換掉**（上拉維持 100 kΩ）

| R下 | ADC |
|---|---|
| 330 kΩ（電路圖 Config8 的值） | 785 |
| **348 kΩ（E96）** | **795**（1% 誤差時 791～798） |
| 360 kΩ（E24） | 801 |
| **427 kΩ（從 829 反推）** | **829** |

**換完的驗證**：開機後跑 `rk_bootinfo`。第一行的 ADC 應該在 796 附近，「最近的邊界還差」要在 50 以上。最後一行要是 `Config8，BootROM 從 SD 卡 讀第一階段`。
