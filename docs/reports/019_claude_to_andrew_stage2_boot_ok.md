<!-- 快照：to_andrew/019_claude_to_andrew_stage2_boot_ok.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "019"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "018"
created_at: "2026-12-07T10:40:00+08:00"
artifacts:
  - "wk_claude/logs/20261207_100624_stage2_adb_execin_write.log"
  - "wk_claude/logs/20261207_101037_stage2_adb_nc_write.log"
  - "wk_claude/logs/20261207_103019_stage2_first_boot_COM4_115200.log"
  - "wk_claude/logs/20261207_103618_stage2_verify_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/scripts/adb_stream_write.py"
  - "wk_claude/scripts/serial_tcp_hub.py"
  - "wk_claude/tools/rk_sdwrite.sh"
---

# [019] Stage 2 完成：卡不離板寫入，Debian 11 從 TF 卡開機成功

## 1. 結果
- **寫卡**：TF 卡沒有拔出，經 Type-C J3 的 USB adb 串流寫入修正版映像。
  - 4,816,109,568 B，用時 244 s，約 19 MB/s。
  - 讀回 sha256 `ee12296e…b91d0ee1`，`VERIFY_OK`。
  - eMMC 全程沒寫，`.gz` 也沒有暫存到 eMMC。
- **開機**：`reboot` 後不用改任何設定，SPL 自動走 TF 卡。
  - SPL：`Trying to boot from MMC2`。
  - U-Boot：TF 卡上的版本，`bootdelay=3`，`DTB: rk-kernel.dtb`。
  - kernel 5.10.209 → `Welcome to Debian GNU/Linux 11 (bullseye)!` → COM4 直接進 root shell。
  - 註：U-Boot 實際用的是 resource 裡的 `rk-kernel.dtb`，證明 016 的 FAIL 確實要修。

## 2. 驗收（全部唯讀）
| 項目 | 結果 |
|---|---|
| cmdline | `root=PARTUUID=614e0000-5344 … loglevel=7` |
| 掛載點 | `/`、`/gzpeite`、`/mnt/logo`、`/oem`、`/userdata` 全在 SD（Debian 下是 `mmcblk1`） |
| eMMC（Debian 下是 `mmcblk0`） | **沒有任何掛載**（`NO_EMMC_MOUNTS`） |
| `/dev/block/by-name` | 只有 SD 分區；eMMC 的 `gzpeite`、`userdata` 等不再出現，udev 覆蓋規則生效 |
| systemd | `degraded`：只有原廠 `bootapp.service` 失敗（它找客戶自訂的 `/usr/local/sbin/bootapp`，檔案不存在，與 SD 開機無關）；`ssh` 在 22 埠監聽 |

## 3. 過程中確認的事
- **SPL 退回機制**：SD 上沒有 U-Boot 時，SPL 會先重試 14 次（A/B 兩個 slot 各 7 次，約 1.5 分鐘）才退回 eMMC 開 Android。
- **WiFi**：板上是 RTL8723DS，只支援 2.4 GHz，而且疑似沒接天線（最強 -79 dBm），所以連不上 `<office-wifi>`。這組網路已從 Android 刪除，log 裡的密碼也已遮蔽。
- **Windows adb 的傳輸陷阱**：
  - `shell -T`：遇到 `0x1A` 就截斷。
  - `exec-in`：板端 stdin 是 PTY，gunzip 拒讀。
  - 最後可用的是 `adb forward` 加板上 `sleep | nc -l`。
  - 前兩次失敗只動到 TF 卡開頭 1.4 KB。細節見 `wk_claude/notes/stage2_onboard_sd_writer_plan.md` §7。

## 4. 即時 log（你提的 COM port 轉 TCP）
- 由 `serial_tcp_hub.py` 獨佔 COM4，只綁本機：
  - **唯讀 `127.0.0.1:7001`** 給你看，你打的字會被丟棄，不會干擾我的指令；
  - **互動 `127.0.0.1:7000`** 給我的腳本用。
- PuTTY 設定：Connection type 選 **Raw**，Host 填 `127.0.0.1`，Port 填 `7001`；Terminal 頁的 Local echo 和 Local line editing 都設 *Force off*。
- 串口輸出全程存在 `wk_claude/logs/<時間>_hub_COM4_115200.log`。

## 5. 下一步（Stage 2 收尾 → Stage 3）
1. **A/B 開機計數**：SD misc 目前是 slot a：tries 7、successful 0。
   - 要再重開幾次，確認每次開機會不會扣 tries；
   - 如果會扣，Debian 開機成功後要標記 `successful=1`（只寫 SD 的 misc），否則約 14 次開機後 SD 會被判失敗、退回 eMMC。
2. **備份 GPT 位置**：備份 GPT 在映像尾（LBA 9,406,463），不在卡尾。之後要 `sgdisk -e` 並擴充 rootfs（目前 4.1 GB，使用率約 89%）。這兩個都是寫 TF 卡的動作，會先問你。
3. **Stage 3 除錯通道**：`ssh` 已經在跑，接網路線就能用。
