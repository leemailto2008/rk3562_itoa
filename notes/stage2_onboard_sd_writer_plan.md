# Stage 2 板上寫卡方案（卡不離板）— 做法與計畫

- 作者：Claude（rk）｜日期：2026-12-06（12-07 更新）｜狀態：**計畫，尚未執行任何寫入**
- 12-07 更新：Andrew 指示 Antigravity 的工作改由 Claude 接手。016 的修正由我完成，修正版映像改用 `wk_claude/out/stage2/stage2_debian11_sd_fixed.img`（審查全部通過，見 §0）。
- 需求（Andrew，經 dr 轉述）：「直接在目標的平台上，直接弄一個可以寫卡的工具，不用移 card 的方式」；另一種做法是「RK3562 的 WiFi 打通，用 remote 過去」。
- 鐵則：eMMC（原廠 Android）絕不寫；寫入目標一律先確認是 TF 卡；**每個寫卡步驟都先給 Andrew 本人確認**。

---

## 1. 已知數據（實測 vs 估計）

| 項目 | 數值 | 來源 |
|---|---|---|
| 要寫入的映像 | `wk_claude/out/stage2/stage2_debian11_sd_fixed.img`，4,816,109,568 B（4.49 GiB）；sha256 與 .gz 見同目錄 `*_manifest.txt` | 實測（檔案大小） |
| 映像壓縮率（rootfs 抽樣，gzip -1） | 約 0.34 → 傳輸量約 1.5 GB | 實測（12 個 8 MiB 樣本） |
| 板上 TF 卡寫入速度（Android `dd` + `conv=fsync`） | 約 19 MB/s → 4.49 GiB 寫入約 4.2 分鐘 | 實測（12-04 清零 80 MiB：4.23 s） |
| 串口（115200，base64） | 11.3 KiB/s → 4.49 GiB 約 5 天 | 實測，**排除** |
| WiFi / Ethernet / USB 吞吐量 | 見 §3，皆為估計 | **未實測** |
| 板子現況 | 停在 TF 卡上 Debian U-Boot 的 `=>`（12-04 18:52 最後確認，之後沒再碰） | 實測 |
| 板上 Android 網路 | 12-04 時只有 `lo`，沒有任何 IP | 實測 |

## 2. 板上寫卡工具：`wk_claude/tools/rk_sdwrite.sh`

POSIX sh，可在 Android root shell（mksh + toybox）與 Debian 上執行；已通過 `sh -n` 語法檢查，**尚未上機執行**。

| 子命令 | 作用 | 會寫卡？ |
|---|---|---|
| `info` | 列出所有 mmcblk：type / name / sectors / 控制器路徑；標出 SD（`ff880000`）與 eMMC（`ff870000`） | 否 |
| `write --confirm 卡名:sector數 --img F [--gz --bytes N] [--sha256 H]` | 卸載 → 重驗 → `dd bs=4M conv=fsync` → drop cache → 讀回 sha256 比對 | **是（TF 卡）** |
| `verify --bytes N --sha256 H` | 只讀回比對 | 否 |
| `sdboot-off --confirm …` | 先備份 TF 卡的 U-Boot 區（LBA `0x4000`–`0x5FFF`，4 MiB），再清零 → 下次開機 SPL 退回 eMMC（Android） | **是（TF 卡）** |
| `sdboot-on --confirm … --img 備份檔` | 還原 TF 卡的 U-Boot 區 → 下次開機由 TF 卡的 U-Boot 啟動 | **是（TF 卡）** |

**防呆設計**：
1. 目標用「控制器位址 `ff880000`」加「`type=SD`」雙重判定，不靠 `mmcblkN` 編號（Android 與 Debian 的編號不同）。解析結果若和 eMMC（`ff870000`、`type=MMC`）是同一顆，直接中止。
2. 所有寫入都必須帶 `--confirm <卡名>:<sector數>`（例如 `SD32G:62333952`），而且要和實卡完全一致。這個字串由 Andrew 確認後才填入。
3. 寫入前先卸載該卡所有掛載（Android 用 `sm unmount`，再加 `umount`）；如果還有掛載（例如正從這張卡開機），就拒絕寫入。
4. `dd` 前最後一刻再重驗一次身分。
5. 寫完先 drop cache，再讀回整段比對 sha256。
6. 大數比較交給 `awk`（mksh 只有 32 位元整數運算）。

## 3. 傳輸路徑評估（把 4.49 GiB 送進板子）

| 路徑 | 需要 Andrew 做的 | 板上系統 | 估計總時間（傳輸＋寫入＋驗證） | 優點 | 風險 / 未知 |
|---|---|---|---|---|---|
| **U. U-Boot `ums 0 mmc 1`**（Type-C） | 接 Type-C `J3 (DEBUG)` 到 PC（USB3.0 口要空著） | 不需要（現在就停在 U-Boot） | 約 5–8 分鐘（USB2 + 卡速 bound） | 不用先開 Android、不用改卡、PC 看到的就是 TF 卡本身 | ① U-Boot USB gadget 未驗證（`usb start` 的 "No working controllers" 是 host 端，不代表 gadget）② 寫卡發生在 PC 端：要列磁碟、由 Andrew 確認磁碟編號；**G:、H: 絕不寫**；Windows 寫 raw disk 需要系統管理員權限 |
| **A-ETH. Android + 有線網路** | 插網路線到和 PC 同一個網段 | Android | 約 6–9 分鐘 | 不需要帳密，比 WiFi 快且穩 | Android 乙太網路未驗證 |
| **A-WiFi. Android + WiFi**（Andrew 提案） | 在我的視窗給 SSID 和密碼 | Android | 約 8–15 分鐘（WiFi 3–10 MB/s 為估計；gz 約 1.5 GB） | 不用接任何線 | ① WiFi 驅動 / 介面未驗證 ② 帳密處理（見 §5）③ adb 授權（見 §5） |
| **A-USB. Android + `adb push`**（Type-C） | 接 Type-C；PC 可能要裝 ADB 驅動 | Android | 約 8–10 分鐘 | adb 有進度顯示 | 手冊 p.7：Win10/11 安裝 Rockchip 驅動可能要關閉驅動簽章驗證 |
| 串口 | 無 | 任一 | 約 5 天 | — | **排除** |

**建議順序**：
1. 能接 Type-C → 先試 **U**（一條指令就知道行不行，行的話最快，也不用動 Android）。
2. 不接線、但有網路線 → **A-ETH**。
3. 都不行或 Andrew 偏好 → **A-WiFi**。
4. A-USB 作為最後備案。

## 4. 執行步驟（★ = 需要 Andrew 本人確認後才做）

### 0. 前置（不碰板子）
- ✅（12-07，Claude）016 的修正已完成：
  - boot：`fix_stage2_image.py boot` 修補 resource `rk-kernel.dtb`（修完與 FIT fdt 逐位元相同），更新 RSCE SHA1 與 FIT sha256。
  - rootfs：`wsl_patch_rootfs.sh` 停用 `dtb_update.sh`，新增 udev 同名覆蓋，讓 eMMC 不建 by-name 連結；`e2fsck -fn` 無錯誤。
  - `review_sd_image.py` 全部通過（`logs/review_stage2_debian11_sd_fixed.txt`）。
- ✅ `fix_stage2_image.py package` 產生 `.img.gz` 與 manifest（原始 bytes 與 sha256）。

### 路徑 U（ums）
1. 我在 COM4 的 U-Boot `=>` 執行 `mmc dev 1`、`mmc info`（確認 `SD32G` 29.7 GiB）→ `ums 0 mmc 1`（ums 本身不寫卡，只是把 TF 卡分享給 PC，PC 上會出現一顆 USB 磁碟）。
2. PC 端唯讀列出磁碟（`Get-Disk`）→ ★ Andrew 確認磁碟編號（應為約 29.7 GiB 的 USB 磁碟，**不是 G:/H:**）。
3. ★ 寫入（Andrew 用 Rufus / Win32DiskImager 寫，或授權我以系統管理員權限的工具寫）→ 讀回比對 sha256。
4. U-Boot 按 Ctrl+C 結束 ums → `reset` → 抓 Stage 2 開機 Log。

### 路徑 A-*（Android 系列）
1. ★ **讓板子開進 Android**（卡留在板上）：
   - 在 TF 卡的 U-Boot `=>` 執行 `mmc dev 1` → `mmc info`（必須顯示 `SD32G` 29.7 GiB）→ `mmc erase 0x4000 0x2000`（清掉 TF 卡上 Stage 1 的 U-Boot；新映像本身就含 U-Boot，所以這份不用留）→ `reset`；
   - SPL 在 TF 卡上找不到 FIT，會退回 eMMC → Android。
2. 開通傳輸通道（ETH / WiFi / USB，見 §5）。
3. 把 `rk_sdwrite.sh` 和 `.img.gz` 傳到 `/data/local/tmp/`（`userdata` 約有 10 GB 可用）→ 比對 `.gz` 的 sha256。
4. 執行 `rk_sdwrite.sh info` → 把輸出交給 Andrew → ★ Andrew 確認 `--confirm SD32G:62333952`。
5. ★ `rk_sdwrite.sh write --confirm SD32G:62333952 --img /data/local/tmp/stage2.img.gz --gz --bytes 4816109568 --sha256 <H>` → 看到 `VERIFY_OK`。
6. `reboot` → SPL 載入新卡的 U-Boot（`bootdelay=3`）→ Debian → 用 COM4 驗收 Stage 2。
7. 之後要回 Android 重寫：在 Debian 內執行 `rk_sdwrite.sh sdboot-off`（只動 U-Boot 區），或在 U-Boot `=>` 執行 `mmc erase 0x4000 0x2000`，然後 reboot。

## 5. WiFi 路徑細節（Andrew 提案）
- **開 WiFi**（Android 13 userdebug，root console）：`cmd wifi set-wifi-enabled enabled` → `cmd wifi connect-network "<SSID>" wpa2 "<密碼>"` → `cmd wifi status`、`ip addr show wlan0` 取得 IP。最好和 PC 同一個 WiFi 網段（PC WiFi 目前是 `192.168.50.3`）。
- **帳密處理**：
  - 只接受 Andrew 本人在我的視窗提供（dr 不經手）；
  - 經串口送出時會被 echo 回來，我會在存檔的 log 裡把密碼遮蔽；
  - 或者由 Andrew 自己在 PuTTY 輸入（我先放出 COM4）。
  - 密碼若剛好含連續的 `fiq`，會觸發 FIQ debugger，那種情況改由 Andrew 手動輸入。
- **遠端連入方式**：
  - **大檔傳輸**：`nc`（toybox）。板子執行 `nc -l -p 5000 > /data/local/tmp/stage2.img.gz`，PC 用 Python socket 送出，傳完比對 sha256。不需要 adb 授權，傳完連線就結束，不留後門。
  - **互動控制**：可沿用串口；要更快可用 adb over TCP（`setprop service.adb.tcp.port 5555; stop adbd; start adbd`，PC 執行 `adb connect <IP>:5555`）。若 `ro.adb.secure=1`，要先透過串口把 PC 的 `adbkey.pub` 寫進 `/data/misc/adb/adb_keys`。**用完立即關閉**（`setprop service.adb.tcp.port -1`），因為等於在區網開放 root shell。
  - **ssh**：Android 預設沒有 sshd。Debian（Stage 2 開起來之後）再當作 Stage 3 的遠端除錯通道。
- **預估時間**（未實測）：SDIO 1T1R WiFi 3–10 MB/s → gz 約 1.5 GB 需 2.5–8.5 分鐘；加上寫卡約 4.2 分鐘、驗證約 2–4 分鐘 → 總計約 8–15 分鐘。開始前先傳 64 MiB 測速再定。

## 6. 風險
- 路徑 A 系列的第 1 步會清掉 TF 卡上 Stage 1 的 U-Boot，這是寫卡動作，需要 ★。完成後板子會開進 Android（原廠狀態），不影響 eMMC。
- 路徑 U 的寫入發生在 PC 端，選錯磁碟的後果最嚴重：一定要先唯讀列磁碟，由 Andrew 確認編號，排除 G:/H:。
- 只寫修正版 `stage2_debian11_sd_fixed.img`。Antigravity 原版 `stage2_debian11_sd_debug.img` 有 016 的問題（kernel 可能卡在等 rootfs、開機腳本可能碰 eMMC），**不要寫**。

## 7. 2026-12-07 實際執行紀錄
- **清 TF 卡 Stage 1 U-Boot（Andrew 確認）**：`uboot_sd_erase_uboot.py`。同一連線先驗 `mmc info`（ff880000 / SD32G / 29.7 GiB），再 `mmc erase 0x4000 0x2000`；讀回 0x4000、0x5000 全零，然後 `reset`。
  - log：`logs/20261207_094707_uboot_sd_erase_uboot_COM4.log`
- **SPL 退回 eMMC 的實際行為（重要）**：SD 上找不到 FIT 時，SPL **不會立刻換 eMMC**，而是走 A/B 重試：
  - 每次 `A/B: slot boot fail, do reset`；
  - `_a` tries 7→1、`_b` tries 7→1，共 **14 次重開（約 1.5 分鐘）**，才 `Trying to boot from MMC1` 進 Android。
  - A/B metadata 寫在 SD 的 misc。
  - **Stage 2 的含意**：Debian 每次開機都會扣 tries。開機成功後必須標記 `successful=1`（或清 misc），否則約 14 次開機後 SD 會被判失敗，退回 eMMC。
- **WiFi 路徑不可行**：
  - 板上模組是 Realtek RTL8723DS（`/sys/class/net/wlan0/device/driver` = `rtl8723ds`，SDIO `024C:D723`），只支援 2.4 GHz；
  - 掃描只有 2.4G，最佳 -79 dBm，`My_2G_Guest1` 是 -87 dBm。手冊 p.6：WiFi/BT 用 IPEX 1 代天線座，目前疑似沒接天線；
  - `辦公室 WiFi` 已從 Android 刪除（`cmd wifi forget-network 1`），log 中的密碼已遮蔽。
- **改走 USB adb（Andrew 選擇）**：
  - Type-C 接 J3；Windows 11 自動綁定 ADB Interface（`VID_2207&PID_0017`），不需另裝驅動或關驅動簽章；
  - `adb` 取自 `doc_msic/.../开发工具/adb_工具.7z`，解壓到 `wk_claude/tmp/adb_tools/`（Google 簽章，34.0.4）；
  - `ro.adb.secure=0`、adbd 已是 root；工具放 tmpfs `/dev/rk/`。
- **寫卡方式**：`adb_stream_write.py`，用 `adb shell -T` 把 `.gz` 串流進 `rk_sdwrite.sh write --img - --gz`，**不在 eMMC 落地**。Android 上 SD = `mmcblk0`，eMMC = `mmcblk2`（編號與 Debian 不同，工具以控制器位址判定）。
- **adb 串流的三個坑（實測，`scripts/adb_pipe_test*.py`）**：
  1. `adb shell -T` 的 stdin：Windows adb 以文字模式讀，遇到 `0x1A`（Ctrl-Z）就當 EOF。第一次寫卡只送出 1,466 bytes 就結束，`VERIFY_FAIL`，TF 卡只被蓋到開頭 1.4 KB。
  2. `adb exec-in`：二進位資料本身安全，但板端 stdin 是 `/dev/pts/0`（PTY）。`gunzip` 會報 `need -f to read TTY`；加 `-f` 則收尾時 EIO。第二次寫入 0 bytes。
  3. `adb forward` + `nc -l </dev/null`：stdin EOF 讓 toybox nc 提早結束，收到空資料。
  - ✔ **可用**：`adb forward tcp:5000 tcp:5000` + 板上 `sleep 86399 | nc -l -p 5000 | rk_sdwrite.sh write --img - --gz`（nc 的 stdin 要保持開著），PC 用 socket 送。實測 64 MiB 二進位正確、約 36 MiB/s(gz)；正式寫入時 SD 約 14–19 MB/s 是瓶頸。
  - `rk_sdwrite.sh` 內 `sm` 一律 `</dev/null`，避免吃掉 stdin 串流。
