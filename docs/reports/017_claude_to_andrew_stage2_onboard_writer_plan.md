<!-- 快照：to_andrew/017_claude_to_andrew_stage2_onboard_writer_plan.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "017"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "015"
created_at: "2026-12-06T00:10:00+08:00"
artifacts:
  - "wk_claude/notes/stage2_onboard_sd_writer_plan.md"
  - "wk_claude/tools/rk_sdwrite.sh"
  - "to_antigravity/016_claude_to_agy_stage2_image_review.md"
---

# [017] Stage 2「卡不離板」寫卡方案與計畫（尚未執行任何寫入）

## 1. 先說結論
- **映像審查有 1 個 FAIL，修好前不寫卡**：Antigravity 的 Stage 2 映像結構全對，但 `boot.img` 內有兩份 kernel DTB，只改了其中一份。如果 U-Boot 用的是沒改的那份，kernel 會一直卡在等 rootfs。另外，開機腳本 `dtb_update.sh` 有一條路徑會碰到 eMMC 的 Android 分區。兩點都已請 Antigravity 修正（`to_antigravity/016`），修完我重新審查 PASS 才進入寫卡。
- **板上寫卡工具已寫好、尚未上機執行**：`wk_claude/tools/rk_sdwrite.sh`。
  - 只認 TF 卡控制器（`ff880000`）且 type=SD 的裝置，eMMC 一律拒絕。
  - 寫入時必須帶上你確認過的卡名與容量（`SD32G:62333952`）。
  - 寫完自動讀回比對 sha256。

## 2. 傳輸路徑（要把 4.5 GB 送進板子）
| 路徑 | 你要做的 | 估計時間 | 備註 |
|---|---|---|---|
| **U：U-Boot `ums`**（Type-C） | 接 Type-C `DEBUG` 口到電腦 | 5–8 分鐘 | 最快、不用開 Android；但 U-Boot 這功能還沒驗證過。寫入在電腦端做，要你確認磁碟編號（G:/H: 絕不寫） |
| **有線網路**（Android） | 插網路線到和電腦同一網段 | 6–9 分鐘 | 不需要帳密 |
| **WiFi 遠端**（Android，你提的） | 在我的視窗給 SSID 和密碼 | 8–15 分鐘 | Android 13 可用 `cmd wifi connect-network` 連線；大檔用 `nc` 傳到板上暫存、比對 sha256 後再寫卡。WiFi 速度未實測，會先傳 64 MB 測速 |
| USB `adb push`（Android） | 接 Type-C，可能要裝驅動 | 8–10 分鐘 | 手冊說 Win10/11 裝驅動可能要關閉簽章驗證 |
| 串口 | — | 約 5 天 | 排除 |

- **寫卡速度是共同瓶頸**：不管走哪條路，板上寫 TF 卡實測只有約 19 MB/s，光寫入就要約 4 分鐘。
- **我的建議**：能接 Type-C 就先試 U；不接線的話，有網路線用有線、沒有就用 WiFi。

## 3. 需要你決定或確認的事（★ = 會寫 TF 卡，一定先問你）
1. **選傳輸路徑**：U / 有線 / WiFi / adb。選 WiFi 的話，請在我的視窗直接給 SSID 和密碼（我存的 log 會把密碼遮蔽）。
2. ★ **走 Android 路線時**：要先清掉 TF 卡上目前 Stage 1 的 U-Boot（`mmc erase 0x4000 0x2000`，只動 TF 卡），板子才會開進 Android。新映像本身就含 U-Boot，這份不用保留。
3. ★ **確認寫卡目標**：我會先跑 `rk_sdwrite.sh info` 把結果給你看，你確認 `SD32G:62333952` 後才寫。
4. **走 U 路線時**：電腦端寫 raw 磁碟需要系統管理員權限，看你要自己用 Rufus 寫，還是讓我寫。

詳細步驟：`wk_claude/notes/stage2_onboard_sd_writer_plan.md`。
