<!-- 快照：doc/rk_mkbootcard.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
# rk_mkbootcard 製卡工具 SOP（標準作業程序）

> **2026-12-10 更新：日常操作請照 `doc/SOP_bootcard.md`（新開的卡、映像更新、在 rkb2 驗證，每步都有確認方法）。**
> 本文第 3 節「MYTEK 卡一定要用 `_sd40m` 映像」已過時：最終版韌體的卡用 `stage2_debian11_sd_fixed.img.gz`。工具已到 1.4 版：有多個映像時要用 `--image` 指定；rkb1 的 usbmount 已關閉，卡插進讀卡機不會被自動掛載。


| 項目 | 內容 |
|---|---|
| 工具版本 | 1.2（2026-12-07） |
| 執行位置 | rkb1 的 Debian（從 TF 卡開機），root 身分 |
| 工具路徑 | rkb1：`/usr/local/sbin/rk_mkbootcard`；原始檔：`wk_claude/tools/rk_mkbootcard.sh` |
| 映像路徑 | rkb1：`/opt/rk_bootcard/stage2_debian11_sd_fixed_sd40m.img.gz` 與 `stage2_debian11_sd_fixed_sd40m_manifest.txt` |
| 映像 sha256 | `f231cfa3e175dafde0f600bbcfa2836179dbc348cbbc914fee2848b80461dce8`（解壓後的 `.img`） |
| 一次製卡時間 | 約 10 分鐘（實測 59.5G 卡：寫入 345 秒、讀回比對 258 秒、後處理 17 秒） |

## 1. 用途

在 rkb1 上，用接在 USB 主機埠 (USB host port) 的讀卡機，把 Plan 1 的 Debian 11 開機映像做成 TF 開機卡 (boot card)。做好的卡可以放進任何一塊 PET-RK3562-P04 的 TF 卡槽開機，不需要用電腦的讀卡機，也不需要改板子的 eMMC。

工具一次做完四件事：

1. 把映像寫進卡。
2. 讀回整份映像，比對 sha256。
3. 把備份分區表 (backup GPT) 移到卡尾，並擴充 rootfs 分區。
4. 檢查並擴大檔案系統，再修正兩個已知問題：
   - 停用 `evdev-rce`（沒接觸控螢幕時會不斷失敗重啟的服務）。
   - 把 `/etc/fstab` 的 `PARTLABEL=…` 改成固定指向板上卡槽的路徑 (by-path)，原因見第 6 節。

## 2. 事前準備

- **板子**：rkb1 已開進 Debian。不確定接的是哪一塊時，在電腦上跑 `python wk_claude\scripts\board_id.py`，要顯示 `rkb1`。
- **讀卡機**：USB 讀卡機插在 rkb1 的 USB 主機埠。
- **卡**：
  - 容量至少 4.6 GiB，實務上用 8 GB 以上；上限 256 GiB。
  - **卡上原有的資料會全部清除。**
  - 卡的相容性見第 3 節。
- **映像**：`/opt/rk_bootcard/` 裡有 `.img.gz` 和同名的 `_manifest.txt`。換映像的方法見第 8 節。

## 3. 卡的相容性與映像版本

板上卡槽在 kernel 下跑高速模式 (SD high-speed)。原始映像的時脈是 50 MHz，有些卡在這個時脈讀不穩。

| 卡 | 50 MHz（舊映像 `…_sd_fixed`） | 40 MHz（現行映像 `…_sd_fixed_sd40m`） |
|---|---|---|
| SanDisk 32G（卡名 `SD32G`，SDHC） | 正常 | 正常（尚未實際開機驗證，40 MHz 比 50 MHz 寬鬆） |
| MYTEK 59.5G（卡名 `MYTEK`，SDXC） | **開不了機**：`I/O error`，kernel panic 循環重開 | 正常（rkb1 實機開機驗證） |

- MYTEK 卡實測：實際時脈 45.7 MHz 以下讀取都正確，只有剛好 50 MHz 會出錯。寫入在 40 與 25 MHz 驗證過。
- 現行映像把 kernel 裝置樹 (device tree) 的 TF 卡時脈上限設成 40 MHz。板子的時脈產生器除不出剛好 40，實際是 39.6 MHz，開機 log 會印 `Bus speed (slot 0) = 39600000Hz (slot req 40000000Hz …)`。
- 循序讀取速度約 17 MB/s。
- **MYTEK 卡一定要用 `_sd40m` 映像。** 舊映像已從 rkb1 移除，避免誤用。
- 如果之後在別款卡或高溫下又出現 `I/O error`，依第 8 節把上限改成 25 MHz 重做映像。
- 完整的測試數據在 `to_andrew/023_claude_to_andrew_mytek_card_sd_clock.md`。

## 4. 操作步驟

指令要在 rkb1 的 root shell 執行，有三種下法，任選一種：

| 方式 | 做法 |
|---|---|
| 請 Claude 執行 | 說「再做一張開機卡」。Claude 會先跑 `list` 給你看目標，再執行；進度會出現在 `rkb1-log` 的 PuTTY 視窗。 |
| 電腦經 Type-C (adb) | Type-C 接 rkb1 的 J3，在電腦的命令提示字元執行：`F:\21_prj_RockChip_RK3562\wk_claude\tmp\adb_tools\adb\adb.exe -s <rkb1-serial> shell <指令>` |
| 直接在 rkb1 的 console | 用 PuTTY 連互動埠 `127.0.0.1:7000`（Raw）後輸入指令。注意這個埠和 Claude 共用，不要同時操作。 |

### 步驟 1：插上讀卡機和卡

rkb1 開機完成後再把卡放進讀卡機，插好後等 3 秒。

### 步驟 2：列出目標，取得確認碼

```
rk_mkbootcard list
```

輸出範例（空白卡）：

```
rk_mkbootcard 1.2 (2026-12-07)
------------------------------------------------------------
NAME  SIZE TRAN RM VENDOR   MODEL     SERIAL       FSTYPE PARTLABEL MOUNTPOINT
sda  59.5G usb   1 TS-RDF5A Transcend 000000000009 exfat            /media/usb0
=> 可用。確認碼： sda-124824576
------------------------------------------------------------
映像（/opt/rk_bootcard）：
-rw-rw-rw- 1 root root 1674244287 12月  7 18:31 /opt/rk_bootcard/stage2_debian11_sd_fixed_sd40m.img.gz
```

卡如果之前做過開機卡，`sda` 下面會多列出 `sda1`–`sda8` 八個分區，這是正常的。

**核對三件事**，都對了才往下做：

1. `SIZE`、`VENDOR`、`MODEL` 是你剛插上的讀卡機和卡。
2. 該裝置顯示 `=> 可用`。顯示 `=> 不可用：…` 時，原因見第 6 節。
3. 記下確認碼（例如 `sda-124824576`）。確認碼由裝置名和卡的磁區數組成：換成不同容量的卡、或裝置名變了，確認碼就會不同。
   同型號同容量的卡確認碼相同，所以連續做多張時，請自己確認讀卡機裡是要寫的那一張。

### 步驟 3：製卡

```
rk_mkbootcard write --dev sda --confirm sda-124824576
```

`--dev` 和 `--confirm` 換成步驟 2 看到的值。正常的輸出：

```
[18:46:46] rk_mkbootcard 1.2 (2026-12-07)  log=/var/log/rk_mkbootcard/20261207_184646_sda.log
[18:46:46] 目標 /dev/sda（sda-124824576）：59.5G TS-RDF5A Transcend 000000000009
[18:46:46] 映像 /opt/rk_bootcard/stage2_debian11_sd_fixed_sd40m.img.gz（4593 MiB，sha256 f231cfa3e175dafd…）  grow=half post=1
[18:46:47] [1/4] 寫入映像…
[18:47:02]       已寫 224 / 4593 MiB          ← 每 15 秒一行
[18:52:32]       寫入完成，345 秒
[18:52:32] [2/4] 讀回 4593 MiB 比對 sha256…
[18:56:50]       VERIFY_OK（258 秒）
[18:56:50] [3/4] 分區表：備份 GPT 移到卡尾，rootfs 擴充（half）
[18:56:54]       rootfs 分區 860160–62410751（30054 MiB），PARTUUID 不變
[18:56:56] [4/4] rootfs：fsck、擴大檔案系統、修正已知問題
[18:57:06]       rootfs 容量/已用/可用 = 29G 3.5G 24G
[18:57:07] BOOTCARD_OK  /dev/sda 已完成，可以拔卡。（卡留在讀卡機時不要重開這塊板子）
```

製卡期間不要拔讀卡機，也不要重開 rkb1。

### 步驟 4：確認完成，拔卡

- **看到 `BOOTCARD_OK` 才算完成**，這時才可以拔卡。
- 沒有 `BOOTCARD_OK`，或出現 `[ERR]`：這張卡不可使用，依第 6 節處理。

### 步驟 5：放進目標板開機

1. 目標板斷電。
2. **先把卡插到位，再上電。** 上電那一刻卡沒插好，SPL 會印 `MMC: no card present`，然後直接改開 eMMC 的 Android。
3. 上電後串口依序會看到：
   - `Trying to boot from MMC2`：eMMC 裡的 SPL 先試 TF 卡。
   - `Bus speed (slot 0) = 39600000Hz`、`mmcblk1: mmc1:… <卡名>`：kernel 以 39.6 MHz 認到卡。
   - `Welcome to Debian GNU/Linux 11`，最後是 `root@gzpeite:/#`。
4. 第一次開機會跑原廠的首次開機設定，比平常慢，而且這一輪 rootfs 是同步 (sync) 掛載。重開一次就恢復正常。
5. 要回到原廠 Android：斷電、拔卡、再上電。

## 5. 選項

| 選項 | 說明 | 預設 |
|---|---|---|
| `--dev sdX` | 目標裝置，整顆裝置名，不含 `/dev/` 和分區號。 | 必填 |
| `--confirm <確認碼>` | `list` 顯示的確認碼。 | 必填 |
| `--image <檔案>` | 指定映像（`.img.gz`）。 | `/opt/rk_bootcard/` 裡最新的一個 |
| `--grow half` | rootfs 擴到卡的一半，後半張卡留空。 | ✔ |
| `--grow full` | rootfs 擴到整張卡。 | |
| `--grow none` | 不擴充，維持映像原本的 4.07 GiB（使用率約 89%）。 | |
| `--keep-evdev` | 保留 `evdev-rce`。目標板有接觸控螢幕時使用。 | 停用 |
| `--no-post` | 只寫入並比對，不動分區表和檔案系統，也不做任何修正。 | |

已停用 `evdev-rce` 的卡，之後接上觸控螢幕時，在那塊板子上執行 `systemctl enable --now evdev-rce.service` 就能開回來。

## 6. 錯誤訊息與處理

### 製卡時

| 訊息 | 原因 | 處理 |
|---|---|---|
| `不能當目標：名稱要是 sdX…` | `--dev` 給了 `mmcblk0`、`sda8` 這類名稱。 | 用 `list` 顯示的整顆裝置名，例如 `sda`。 |
| `不能當目標：在板載 mmc 控制器上` | 指到 eMMC 或板上的 TF 卡槽。 | 工具不寫這兩個裝置，請改用 USB 讀卡機。 |
| `不能當目標：不是 USB 裝置` / `不是可卸除媒體` | 目標不是讀卡機，可能是 USB 硬碟。 | 確認插的是讀卡機。 |
| `不能當目標：沒有媒體` | 讀卡機裡沒有卡，或卡沒插好。 | 重插卡，再跑 `list`。 |
| `確認碼不符` | 換成不同容量的卡、裝置名變了，或確認碼打錯。 | 重跑 `list`，用新的確認碼。 |
| `卡太小` | 卡的容量小於映像。 | 換一張大一點的卡。 |
| `找不到映像` / `找不到清單` | `/opt/rk_bootcard/` 少了檔案。 | 依第 8 節重新放入映像和清單。 |
| `寫入失敗（gunzip=… dd=…）` | 映像檔損壞，或卡、讀卡機寫入錯誤。 | 重做一次；仍失敗就換卡或讀卡機。 |
| `讀回 sha256 不符…這張卡不可使用` | 寫進去的內容和映像不一致。 | 同上。這張卡不要拿去開機。 |
| `e2fsck 失敗` / `resize2fs 失敗` | 後處理時檔案系統有問題。 | 重做一次；仍失敗就換卡。 |
| `分區節點拿不掉…先不要拔卡` | 卡上還有分區被掛載。 | 先不要拔卡，執行 `lsblk /dev/sda` 看哪個分區有掛載點，`umount` 後再跑一次。 |

結束代碼 (exit code)：`0` 成功，`1` 發生錯誤，`2` 用法錯誤。

### 拿卡去開機時

| 串口看到的現象 | 原因 | 處理 |
|---|---|---|
| `MMC: no card present`，接著開進 Android | 上電時卡沒插到位。 | 斷電，把卡插好，再上電。 |
| `Trying to boot from MMC2` 之後重試很多次才開進 Android | 卡上沒有可用的開機程式（不是開機卡，或製卡沒完成）。 | 重新製卡。 |
| `blk_update_request: I/O error, dev mmcblk1`，接著 `Kernel panic`，一直重開 | 卡在目前的時脈下讀不穩。 | 確認用的是 `_sd40m` 映像；已經是的話，依第 8 節降到 25 MHz。 |
| `Waiting for root device PARTUUID=…` 停住不動 | kernel 連卡的分區表都讀不到，原因同上。 | 同上。 |
| `mounting fs with errors` | 這張卡之前在讀取錯誤的狀態下開過機，檔案系統被標了錯誤。 | 重新製卡。 |

## 7. 注意事項

- **讀卡機裡留著開機卡時，盡量不要開 rkb1。**
  - 每張開機卡的分區名稱和 PARTUUID 都一樣。開機時 kernel 靠 PARTUUID 找 rootfs，讀卡機裡有另一張開機卡時，有機會找錯。
  - 2026-12-07 實際發生過兩次：rootfs 沒錯，但 `/oem`、`/userdata`、`/gzpeite`、`/mnt/logo` 掛到了讀卡機那張卡上。
  - 已做的防護：rkb1 自己的 `/etc/fstab` 和 1.2 版做出來的卡，這四個分區都改成固定指向板上卡槽（`/dev/disk/by-path/platform-ff880000.mmc-partN`），不會再掛錯。rootfs 本身不受這個修正保護。
  - 萬一開機時讀卡機裡有卡，用 `grep /dev/sd /proc/mounts` 檢查；有輸出就表示掛到了讀卡機的卡。
- **不會動到 eMMC。** 工具寫入前會檢查目標的控制器位址，eMMC（ff870000）和板上的 TF 卡槽（ff880000）一律拒絕。
- **每張卡都是用原始映像做的。** 卡上沒有 rkb1 後來加的設定（對另一塊板子發 IP 的 `rkb-eth`、ssh 公鑰）。這是刻意的：兩塊板子同時發 IP 會衝突。
- **自動掛載。** rkb1 有自動掛載服務 `usbmount`。工具在製卡期間會暫時擋住它（只寫 `/run`），結束時不論成敗都會還原。
- **紀錄。**
  - 每次製卡的完整輸出存在 rkb1 的 `/var/log/rk_mkbootcard/<時間>_<裝置>.log`。
  - 做好的卡裡有 `/etc/rk_bootcard_info`，記錄工具版本、製卡時間、製卡的板子序號、映像名稱與 sha256、rootfs 擴充方式、兩項修正的結果。

## 8. 更換映像／調整 TF 卡時脈

以下在電腦上執行（Python），工作目錄是 `F:\21_prj_RockChip_RK3562\wk_claude\scripts`。

1. （需要時）改 TF 卡時脈上限。例如改成 25 MHz：
   ```
   python fix_stage2_image.py sdclk --src ..\out\stage2\stage2_debian11_sd_fixed.img --dst ..\out\stage2\<新名稱>.img --hz 25000000
   ```
   - 它會複製一份映像，修改 kernel 裝置樹 `/mmc@ff880000` 的 `max-frequency`，並同步更新 FIT 與 resource 裡的各個 hash。
   - 現行映像是用 `--hz 40000000` 做的。
2. 檢查映像，結論要是「全部通過」：
   ```
   python review_sd_image.py ..\out\stage2\<新名稱>.img
   ```
3. 產生壓縮檔和清單：
   ```
   python fix_stage2_image.py package --img ..\out\stage2\<新名稱>.img
   ```
   會得到 `<新名稱>.img.gz` 和 `<新名稱>_manifest.txt`。清單裡必須有 `image_bytes=` 和 `image_sha256=` 兩行。
4. Type-C 接 rkb1 的 J3，把兩個檔案放進 rkb1：
   ```
   adb.exe -s <rkb1-serial> push <新名稱>.img.gz /opt/rk_bootcard/
   adb.exe -s <rkb1-serial> push <新名稱>_manifest.txt /opt/rk_bootcard/
   ```
   1.67 GB 的映像大約要 2.5 分鐘。
5. 在 rkb1 上核對壓縮檔的 sha256，要和清單裡的 `gz_sha256=` 相同：
   ```
   sha256sum /opt/rk_bootcard/<新名稱>.img.gz
   ```
6. 把不再使用的舊映像和它的清單從 `/opt/rk_bootcard/` 刪掉，避免誤用。工具預設使用這個資料夾裡最新的 `.img.gz`；要指定別的就加 `--image`。

限制：映像大小必須是 1 MiB 的整數倍，而且裡面要有一個名為 `rootfs` 的最後一個分區，`--grow` 才能擴充。

## 9. 把工具裝到另一塊板子

目標板要先能從 TF 卡開進 Debian。

```
adb.exe -s <板子的 adb 序號> push wk_claude\tools\rk_mkbootcard.sh /usr/local/sbin/rk_mkbootcard
adb.exe -s <板子的 adb 序號> shell chmod 755 /usr/local/sbin/rk_mkbootcard
```

再依第 8 節放入映像。

- 工具用到的指令 Debian 映像裡都已內建：`gunzip`、`dd`、`sha256sum`、`sgdisk`、`partprobe`、`partx`、`e2fsck`、`resize2fs`、`lsblk`、`blockdev`、`udevadm`。
- 如果那塊板子自己的開機卡是 1.1 版以前做的，或不是用這個工具做的，把 `wk_claude/tools/fix_fstab_bypath.sh` 也放進板子並執行一次，讓它自己的 `/etc/fstab` 改成固定指向卡槽。原檔會備份成 `/etc/fstab.bak_<日期>`。
  ```
  adb.exe -s <板子的 adb 序號> push wk_claude\tools\fix_fstab_bypath.sh /usr/local/sbin/fix_fstab_bypath
  adb.exe -s <板子的 adb 序號> shell "chmod 755 /usr/local/sbin/fix_fstab_bypath && fix_fstab_bypath"
  ```
  rkb1 已經做過這一步。

## 10. 版本紀錄

| 版本 | 日期 | 變更 |
|---|---|---|
| 1.0 | 2026-12-07 | 初版。第一張卡（59.5G）製作成功，`VERIFY_OK`。 |
| 1.1 | 2026-12-07 | 製卡期間暫時遮蔽 `usbmount`；收尾時確認卡上的分區節點都已移除才回報完成。 |
| 1.2 | 2026-12-07 | 做出來的卡 `/etc/fstab` 改用卡槽的 by-path；`/etc/rk_bootcard_info` 多記一行 `fstab_by_path=`。 |

映像紀錄：

| 映像 | 日期 | 說明 |
|---|---|---|
| `stage2_debian11_sd_fixed` | 2026-12-07 | TF 卡時脈 50 MHz。SanDisk 32G 可用；MYTEK 59.5G 開不了機。已從 rkb1 移除。 |
| `stage2_debian11_sd_fixed_sd40m` | 2026-12-07 | TF 卡時脈上限 40 MHz（實際 39.6）。現行映像。 |
