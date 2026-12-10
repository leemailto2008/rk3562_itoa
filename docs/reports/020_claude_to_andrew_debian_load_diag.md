<!-- 快照：to_andrew/020_claude_to_andrew_debian_load_diag.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "020"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "019"
created_at: "2026-12-07T14:05:00+08:00"
artifacts:
  - "wk_claude/logs/20261207_135351_debian_load_diag_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/logs/20261207_135504_debian_evdev_diag_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/logs/20261207_135720_debian_sync_origin_tcp_127_0_0_1_7000_115200.log"
  - "wk_claude/scripts/serial_tcp_hub.py"
  - "wk_claude/scripts/cmds/debian_load_diag.txt"
  - "wk_claude/scripts/cmds/debian_evdev_diag.txt"
---

# [020] Debian 閒置時 load ≈ 5 的原因、evdev-rce 重啟迴圈、rootfs 以 sync 掛載

以下全部用唯讀指令查證，沒有寫 TF 卡，也沒有碰 eMMC。

## 1. load average ≈ 5：只是帳面數字，CPU 其實是閒的
- 5 個 D 狀態（不可中斷睡眠 (uninterruptible sleep)）的執行緒都屬於 Realtek WiFi 驅動：`RTW_XMIT_THREAD`、`RTW_RECV_THREAD`、`RTW_CMD_THREAD` 和兩個 `RTWHALXT`。它們的 wchan 都是 `down_killable`，也就是在 semaphore 上等工作。
- Linux 的 load average 會把 D 狀態算進去，所以就算 CPU 完全沒在跑，load 也會停在大約 5。
- `vmstat` 顯示 CPU idle 97–99%，`r=0`、`b=0`。
- 結論：不影響效能，不需要處理。

## 2. evdev-rce.service 每 3 秒失敗一次（真正的問題）
- 這是原廠的「觸控長按模擬右鍵 (Touchscreen long-press right-click emulation)」服務。
- 目前板子沒接觸控螢幕，所以它印出 `No touchscreen is found` 後以 exit 1 結束。
- 它設成 `Restart=always`、`RestartSec=3`，開機 3 小時 13 分已經重啟了 **3774 次**。
- 每次重啟都寫 log：`syslog` 2.3 MB、`daemon.log` 1.6 MB、journal 24 MB。

## 3. rootfs 以 `sync` 模式掛載，寫卡量被放大
- `/proc/mounts` 顯示 `/dev/root / ext4 rw,sync`，所以每一筆寫入都立刻寫進 TF 卡，不會先合併。
- 實測 `mmcblk1p8` 在 20 秒內寫了 4256 sectors，約 **106 KB/s**。照這個速度一天約 9 GB，對 TF 卡的壽命不利。
- `sync` 的來源是 `/etc/init.d/rockchip.sh` 第 124 行的 `mount -o remount,sync /`。這一行**只在首次開機 (first boot) 執行**。
  - 原廠接在後面的 `shutdown -r now` 被註解掉了，所以第一次開機的這一輪會一直維持 sync。
  - `/usr/local/first_boot_flag` 已在 10:32:08 建立，**下次重開機就不會再 remount sync**。
- rootfs 目前用了 95%，只剩 211 MB 可用。

## 4. 建議（會寫 TF 卡，需要你確認）
1. `systemctl disable --now evdev-rce.service`
   - 只刪除 `multi-user.target.wants` 裡的一個 symlink。
   - 隨時可以用 `systemctl enable` 還原。之後接上觸控螢幕再開回來。
2. 接著 `reboot`，一次確認三件事：
   - `sync` 掛載已經消失；
   - 寫卡量回到正常；
   - 順便看 SD misc 的 A/B tries 有沒有被扣（019 §5 的第 1 項）。

## 4a. 執行結果（Andrew 14:03 確認「停用並 reboot」）
| 項目 | reboot 前 | reboot 後 |
|---|---|---|
| evdev-rce | enabled，已重啟 3924 次 | `disabled` / `inactive` |
| rootfs 掛載 | `rw,sync` | `rw,relatime`（sync 已解除） |
| `mmcblk1p8` 寫入量 | 4256 sectors / 20 s ≈ 106 KB/s | 312 sectors / 20 s ≈ 7.8 KB/s（剛開機 2 分鐘時量的） |
| SD misc +2048 A/B | `0f 07 00 00` / `0e 07 00 00`，CRC `79f1e5bf` | **逐位元組相同**，CRC 也沒變 |

- **A/B 計數不會被扣（019 §5 第 1 項結案）**：
  - SPL 印出 `A/B-slot: _a, successful: 0, tries-remain: 7`，misc 在 reboot 前後完全一樣，表示這次開機沒有程式寫回 misc。
  - 推測原因：扣 tries 的步驟在 U-Boot 的 Android 開機流程裡，而這張卡走的是 `Android boot failed` 之後的 FIT 開機，所以沒被扣到。
  - 因此不需要標記 `successful=1`，也沒有「約 14 次開機後退回 eMMC」的風險。
- 開機流程跟第一次一樣：SPL MMC2 → TF 卡 U-Boot → 先試 Android（失敗屬正常）→ FIT → Debian 11。
- systemd 仍是 `degraded`，原因同樣只有原廠的 `bootapp.service`。
- log：`wk_claude/logs/20261207_140335_stage2_disable_evdev_reboot_*.log`、`20261207_140600_debian_post_reboot_check_*.log`。

## 5. 附帶：串口 hub 改版
- 唯讀埠 `7001` 的新連線，會先回放最近 16 KiB 的串口輸出再接即時輸出，板子閒置時連上也不會是一片空白。
- 互動埠 `7000` 不回放，以免腳本把舊的提示字元（例如 U-Boot 的 `=>`）當成新的回應。
- hub 重開過兩次，PuTTY 要按 **Restart Session** 重新連線。
