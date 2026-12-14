<!-- 快照：doc/SOP_bootcard.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
# SOP：新開的卡／映像更新 → 做開機卡 → 在 rkb2 驗證（2026-12-10 版）

每一步都有「做什麼」和「怎麼確認做對了」。確認不過就停下來，看第 8 節，或告訴 Claude。
工具細節見 `doc/rk_mkbootcard.md`（12-07 版）。那份第 3 節「MYTEK 卡一定要用 `_sd40m`」**已經過時**，以這份為準。

## 0. 先判斷是哪一種情況

| 情況 | 例子 | 要走的段落 |
|---|---|---|
| **A. 新開的卡** | cosim 在 .83 開卡或換韌體後，卡上沒有映像（通常是 exFAT） | 1 → 2 → 3 → 4（新韌體再加 5） |
| **B. 卡上有舊映像，要重做** | 卡的檔案系統壞了、想回到乾淨狀態、換成新映像 | 1 → 2 → 3 → 4 |
| **C. 映像檔本身更新了** | Claude 做了新版 `.img.gz` | 先做 6，再對每張卡做 B |
| **D. 卡開不了機，或開機中被拔、掉卡** | 停在 DDR 的 `out`、`ls` 出現輸入/輸出錯誤 | 10（`rk_mkbootcard check`，需要時 `repair`） |

**現在用的映像**：`/opt/rk_bootcard/stage2_debian11_sd_fixed.img.gz`
- 50 MHz＋0°，原廠時脈設定。
- 映像 sha256 `ee12296e…`。
- MYTEK 最終版韌體的卡和 SanDisk 都用這一份。

## 1. 角色與下指令的方法

| 板子 | 開機設定 | 這份 SOP 裡的用途 |
|---|---|---|
| rkb1 | Config7，從 SanDisk 開機，接 USB 讀卡機（Transcend） | 製卡 |
| rkb2 | Config8（直接 SD 開機） | 驗證新卡 |

**下指令的三種方法**（rkb1 的指令以下寫成 `rkb1$ …`，rkb2 寫成 `rkb2$ …`）：

| 方法 | 做法 |
|---|---|
| 請 Claude 做 | 直接說「做第 N 號卡」。Claude 先給你看目標，等你確認才寫。 |
| 電腦經 adb（只有 rkb1） | 開「命令提示字元」，先設一次：`set ADB=F:\21_prj_RockChip_RK3562\wk_claude\tmp\adb_tools\adb\adb.exe -s <rkb1-serial>`。之後用 `%ADB% shell "<指令>"`。 |
| PuTTY 直接打 | 互動埠：rkb1 `127.0.0.1:7000`、rkb2 `127.0.0.1:7010`（Raw）。這兩個埠和 Claude 共用，不要同時操作。只看 log 用 7001／7011。 |

**安全規則**
- **板上 eMMC 不寫。** 製卡工具只接受 USB 讀卡機裡的卡，也會拒絕開機中的那張卡。
- **卡要先斷電再拔。** 開著拔卡會讓卡上的檔案系統受損（12-10 發生過兩次）。
- **rkb1 讀卡機裡有開機卡時，不要重開 rkb1。** 兩張卡的分區名稱相同，會掛錯。
- **rkb2 卡槽要把卡壓到底。** 沒壓到底會偵測不到卡；Config8 下串口會完全沒輸出。

## 2. 製卡（在 rkb1，約 10 分鐘）

### 2.1 確認 rkb1 可以製卡
```
rkb1$ rk_bootinfo | tail -1
rkb1$ cat /sys/block/sda/size
```
**確認**
- 第一行結尾是 `rootfs 在 SD 卡`，表示 rkb1 是從 SanDisk 開機。
- 第二行是 `0`，表示讀卡機是空的（或指令報 `No such file`）。

### 2.2 插卡，取得確認碼
把卡插進 rkb1 的 USB 讀卡機，等 3 秒。
```
rkb1$ rk_mkbootcard list
```
**確認**
- 看到 `sda  59.5G usb … Transcend 000000000009`，以及 `=> 可用。確認碼： sda-124824576`。MYTEK 64 GB 卡的確認碼是這個；SanDisk 32G 不一樣。
- FSTYPE 這一欄：新開的卡是 `exfat`；舊開機卡會列出 `uboot`、`misc`、`boot`…`rootfs` 這些分區。
- 卡**不會**被自動掛載：rkb1 的 usbmount 已在 12-10 關閉，MOUNTPOINT 那欄應該是空的。
- 列出的不是讀卡機（例如沒有 `usb` 或 `Transcend`）→ **停**。

### 2.3 寫卡
**一定要帶 `--image`。** 1.4 版起，有多個映像時不指定會拒絕。
```
rkb1$ rk_mkbootcard write --dev sda --confirm sda-124824576 --image /opt/rk_bootcard/stage2_debian11_sd_fixed.img.gz
```
**確認**：進度依序出現下面這些，最後一行要是 `BOOTCARD_OK`。
```
[1/4] 寫入映像…            （約 6 分鐘）
      寫入完成，349 秒
[2/4] 讀回 4593 MiB 比對 sha256…
      VERIFY_OK（257 秒）
[3/4] 分區表：備份 GPT 移到卡尾，rootfs 擴充（half）
[4/4] rootfs：fsck、擴大檔案系統、修正已知問題
      rootfs 容量/已用/可用 = 29G 3.5G 24G
BOOTCARD_OK  /dev/sda 已完成，可以拔卡。
```
- 沒看到 `VERIFY_OK` 或 `BOOTCARD_OK`，就是失敗。完整 log 在 rkb1 的 `/var/log/rk_mkbootcard/<時間>_sda.log`，交給 Claude。
- **記下 `BOOTCARD_OK` 的時間。** 這張卡的 `made_at` 會是這個時間，之後用它認卡。

### 2.4 拔卡
看到 `BOOTCARD_OK` 就可以直接拔。工具已經把分區都卸載了。
```
rkb1$ cat /sys/block/sda/size
```
**確認**：輸出 `0`。

## 3. 第一次開機（在 rkb2，Config8）

### 3.1 rkb2 斷電
- rkb2 正在跑卡上的 Debian：請 Claude 關機，Claude 會等串口出現 `reboot: Power down` 才回你可以動。
- 自己在 7010 下 `poweroff` 也可以，一樣要等 `reboot: Power down` 出現。
- 板子停在 U-Boot、MaskROM 或 Android：可以直接拔電源。

### 3.2 換卡、上電
1. 拔出舊卡，插入新卡，**壓到底**。
2. 確認開關在 Config8。
3. 接上電源。

**確認**：在 PuTTY `rkb2-log`（7011）10 秒內看到下面這些：
```
DDR c6a47d9fb6 typ 25/12/03-16:31:05,fwver: v1.09
U-Boot SPL 2017.09 (Nov 03 2026 - 20:22:37)        ← 沒有「#lxh」，表示跑的是卡上的 SPL
Trying to boot from MMC2
Bootdev(atags): mmc 1
Starting kernel ...
…
Welcome to Debian GNU/Linux 11 (bullseye)!
```
15 秒內一個字都沒有，代表卡沒被偵測到，看第 8 節。

### 3.3 確認從哪裡開、是哪張卡
```
rkb2$ rk_bootinfo
```
**確認**
- `ADC：…→ Config8：SD 卡 → USB`
- 最後一行是 `==> 這次開機：Config8，BootROM 從 SD 卡 讀第一階段 → U-Boot 從 SD 卡 載 kernel → rootfs 在 SD 卡`
- `開機卡：made_at=` 的時間，就是 2.3 記下的 `BOOTCARD_OK` 時間。

### 3.4 沒有錯誤
```
rkb2$ dmesg | grep -cE "I/O error|error -123"
```
**確認**：輸出 `0`。

### 3.5 補卡的標籤（這張卡以後就靠它認）
```
rkb2$ echo "card_label=newfw_card<N> delay_level=0 fw=<韌體代號> labelled_at=$(date +%F_%T)" >> /etc/rk_bootcard_info; sync
rkb2$ tail -1 /etc/rk_bootcard_info
```
- `<N>`：卡號；`<韌體代號>`：cosim 給的，例如 `fix_5a2d982b`。
- **確認**：最後一行就是剛寫的標籤。

### 3.6 重開一次
新卡第一次開機時，廠商的開機腳本會把根目錄用 `sync` 掛載，寫入很慢，而且整個第一次開機都不改回來。重開一次就恢復。
```
rkb2$ reboot
```
**確認**：開機完成後跑 `findmnt -no OPTIONS /`，結果是 `rw,relatime`，裡面沒有 `sync`。

## 4. 基本驗證（rkb2，約 2 分鐘）

### 4.1 寫入讀回 3 次
```
rkb2$ for i in 1 2 3; do dd if=/dev/urandom of=/root/v.bin bs=1M count=64 conv=fsync 2>/dev/null; a=$(sha256sum /root/v.bin | cut -c1-16); echo 3 > /proc/sys/vm/drop_caches; b=$(sha256sum /root/v.bin | cut -c1-16); echo "VERIFY$i $a $b"; done; rm -f /root/v.bin; sync
```
**確認**：3 行的前後兩個值都相同。

### 4.2 還是沒有錯誤
```
rkb2$ dmesg | grep -cE "I/O error|error -123"
```
**確認**：輸出 `0`。

### 4.3（Claude）整理這幾次開機
```
python wk_claude/scripts/boot_timeline.py wk_claude/logs/<rkb2 的 hub log> --last 3
```
**確認**：每一列的 SPL 是「卡上的 SPL」、rootfs「掛上」，I/O err 和掉卡兩欄都是空的。

到這裡，**卡可以用了**。

## 5. 整套驗收（新韌體才需要，約 25 分鐘，請 Claude 做）

量的項目和 2、3 號卡第 0 級、1 號卡修正版相同。Claude 的步驟：
```
python rkb2_lan.py push
python rkb2_put.py ../tools/kmsg_logger.py /dev/shm/kmsg_logger.py --mode 0755    （然後在 rkb2 啟動它）
python rkb2_lan.py start --card <N> --level 0 --made-at <made_at 前綴> --high "0x4006:71.4 0x0007:74.25 0x4005:83.3 0x0006:84.9 0x0005:99.0"
python wait_card_level.py ../logs/<日期>_rkb2_card<N>_level_run.txt --board rkb1 --via-url http://192.168.62.10:8001/card_level.txt
python rkb2_lan.py reinit --made-at <made_at 前綴>
python wait_card_level.py ../logs/<日期>_rkb2_card<N>_reinit_run.txt --board rkb1 --via-url http://192.168.62.10:8001/reinit.txt --done-line REINIT_DONE
```

**通過準則**（cosim）

| 代號 | 準則 |
|---|---|
| A | 49.5～99 MHz 沒有任何一個頻率 8 點全錯 |
| B | 50 MHz 轉換區起點 ≥ 4.0 ns |
| C | 50 MHz 轉換區終點 ≤ 13.0 ns |
| D | 50 MHz＋0° 寫 32 MiB 讀回相同、讀 4 GiB 零錯誤 |

不斷電重新初始化要 3/3 通過。結果貼到 GitLab issue #1 給 cosim 判。

## 6. 映像檔更新（情況 C，Claude 做，你確認）

1. 在電腦上產生新映像和清單（`wk_claude/scripts/fix_stage2_image.py …`，再用 `package` 子命令），得到 `<名稱>.img.gz` 和 `<名稱>_manifest.txt`。
2. 放到 rkb1：
   ```
   %ADB% push <名稱>.img.gz /opt/rk_bootcard/
   %ADB% push <名稱>_manifest.txt /opt/rk_bootcard/
   ```
3. 確認 rkb1 上那份 `.img.gz` 完整：
   ```
   rkb1$ sha256sum /opt/rk_bootcard/<名稱>.img.gz
   rkb1$ grep gz_sha256 /opt/rk_bootcard/<名稱>_manifest.txt
   ```
   **確認**：兩個值相同。製卡時，工具還會用清單裡的 `image_sha256` 再比對一次寫進卡的內容。
4. 之後每張卡照情況 B 做，2.3 的 `--image` 改成新檔名。舊映像要不要刪，你決定。

## 7. 一張卡從頭到尾的檢查表

| 步驟 | 確認 | ✓ |
|---|---|---|
| 2.1 | rkb1 從 SanDisk 開機、讀卡機是空的 | |
| 2.2 | 確認碼 `sda-124824576`、讀卡機是 Transcend | |
| 2.3 | `VERIFY_OK`、`BOOTCARD_OK`，記下時間 | |
| 2.4 | `/sys/block/sda/size` = 0 | |
| 3.1 | rkb2 已斷電（看到 `Power down` 或確定不在跑 Debian） | |
| 3.2 | 串口出現卡上的 SPL → `Bootdev(atags): mmc 1` → Debian | |
| 3.3 | `rk_bootinfo` 是 Config8、從 SD 卡開、made_at 對得上 | |
| 3.4 | 錯誤數 0 | |
| 3.5 | 標籤寫入 | |
| 3.6 | 重開後根目錄不是 `sync` 掛載 | |
| 4.1 | 寫入讀回 3 次都相同 | |
| 4.2 | 錯誤數 0 | |
| 5 | （新韌體）A～D 全過、重新初始化 3/3 | |

## 8. 出問題時

| 現象 | 原因 | 怎麼辦 |
|---|---|---|
| `list` 顯示沒有卡，或 `/sys/block/sda/size` 是 0 | 卡沒插好，或讀卡機沒接 | 重插卡或讀卡機，再 `list` |
| `確認碼不符` | 換了卡或讀卡機 | 重新 `list`，用新的確認碼 |
| `有 N 個映像，請用 --image 指定` | 沒帶 `--image` | 照 2.3 帶上 `--image` |
| 寫卡沒有出現 `BOOTCARD_OK` | 寫入或比對失敗 | 不要拿這張卡開機。log 在 `/var/log/rk_mkbootcard/`，交給 Claude |
| rkb2 上電後串口完全沒輸出（Config8） | 卡沒被偵測到，BootROM 進了 USB 燒錄模式（MaskROM） | 斷電，卡拔出重插並壓到底，再上電。還是沒有就切 Config7 試：會印 `MMC: no card present` 就是卡沒插好 |
| Config7 印 `MMC: no card present` | 同上 | 同上 |
| SPL 那行有 `#lxh … v1.07` | 現在是 Config7，不是 Config8 | 斷電切 Config8 |
| kernel 一直重開，`I/O error … sector 860160 op 0x1:(WRITE)`、`Unable to mount root fs` | 卡寫不進去（12-10 09:57 修正版前一次燒錄就是這樣） | 拔電源，告訴 Claude 和 cosim；這張卡先別再開機 |
| 用到一半出現 `error -123`、`card 0002 removed` | 卡鬆了或被碰到 | 斷電，重插壓到底；之後在 rkb1 讀卡機做唯讀檢查（`e2fsck -fn`） |
| 第一次開機寫入很慢 | 第一次開機根目錄用 `sync` 掛載 | 照 3.6 重開一次 |
| 不小心在開機中拔了卡 | 卡上的檔案系統可能受損 | 插到 rkb1 讀卡機，請 Claude 做唯讀檢查，再決定修復或重做 |
| Config8 串口印完 DDR 的 `out` 就停，沒有 `U-Boot SPL` | BootROM 讀到了 DDR 初始化程式，但讀不到 SPL（12-10 卡 1 在執行中被斷電之後） | 斷電，重插壓到底再試。還是一樣就照第 10 節 |

## 9. 版本紀錄
- 2026-12-10：第一版。製卡工具 1.4（有多個映像時要指定 `--image`；新卡帶 `rk_bootinfo`）；rkb1 自動掛載已關閉；rkb2 平常放 Config8。
- 2026-12-10 晚：加第 10 節（卡開不了機時，用好卡開機、接讀卡機檢查與修復）。製卡工具 1.5 加 `check`（唯讀）和 `repair`（自動修開機區、檔案系統，必要時整張重做），第 10.0 節。

## 10. 卡開不了機：用好卡開機，接讀卡機檢查與修復

例子：12-10 卡 1 在 rkb2 的 Config8 下，印完 DDR 的 `out` 就停了。換卡 3 可以開，所以是卡 1 的問題。

### 10.0 自動做（建議）：rkb1 + `rk_mkbootcard check / repair`（工具 1.5 版起）
rkb1 從 SanDisk 開機，上面有製卡工具和映像，自動掛載也已經永久關掉，最適合當檢查、修復用的主機。

1. rkb1 讀卡機先清空，上電開機。開好後把要檢查的卡插進讀卡機。
2. 列出卡和確認碼：`rkb1$ rk_mkbootcard list`
3. 唯讀檢查：`rkb1$ rk_mkbootcard check --dev sda`
   - 會做四項：分區表、開機區（IDB、uboot、boot）和映像比對、映像範圍整段讀取（約 4 分鐘；加 `--quick` 可以跳過）、每個檔案系統的唯讀檢查。
   - 參考映像會自動用卡上紀錄的那一份。
   - 最後一行是結果，下一步要打的指令也會一起印出來：

| 最後一行 | 表示 | 下一步 |
|---|---|---|
| `CHECK_RESULT=OK` | 卡上資料正常 | 不用修。開不了機的話，檢查卡有沒有壓到底 |
| `CHECK_RESULT=FIX` | 開機區被改到，或檔案系統沒正常卸載、有錯誤 | 照印出來的 `repair` 指令做：開機區從映像寫回，檔案系統用 fsck 修，修完會再檢查一次 |
| `CHECK_RESULT=REMAKE` | 分區表不對（例如新開的卡、GPT 壞了），或讀取有錯誤 | 照印出來的 `repair … --allow-remake` 做，等於整張重做（`write`），卡上資料會全部清掉 |

4. `repair` 會寫卡，所以要帶確認碼。請 Claude 做時，Claude 會先給你看目標和確認碼，等你確認才寫。
5. 成功時會印 `REPAIR_OK`（整張重做則是 `BOOTCARD_OK`）。log 在 rkb1 的 `/var/log/rk_mkbootcard/`。

以下 10.1–10.6 是手動做法，在**沒有 1.5 版工具的板子**上用（例如 rkb2 從一般的卡開機時）。指令從 UART 輸入。

### 10.1 用好卡開機
1. rkb2 斷電。卡槽放好卡（例如卡 3），壓到底。
2. 讀卡機**先不要**接到 rkb2，或接著但裡面不放卡。兩張卡用的是同一份映像，PARTUUID 一樣；開機時讀卡機裡有卡，kernel 可能把 rootfs 掛到讀卡機那張卡上。
3. 上電，等 UART 進到 shell。

確認根目錄來自卡槽那張卡：
```
rkb2$ findmnt -no SOURCE /
```
應該顯示 `/dev/mmcblk?p8`，不能是 `/dev/sda8`。

4. 先讓 console 安靜，否則 WiFi 的 `RTW:` 訊息會插進指令輸出：
```
rkb2$ cat /proc/sys/kernel/printk
rkb2$ dmesg -n 1
```
記下第一個數字，10.6 還原時要用。

### 10.2 關掉自動掛載（只到下次重開）
用映像做出來的卡會自動掛載插進來的卡（usbmount）。一掛載就會先動到壞卡上的資料，所以要先關掉：
```
rkb2$ systemctl mask --runtime usbmount@.service
rkb2$ ls -l /run/systemd/system/usbmount@.service
```
確認：第二行顯示 `-> /dev/null`。

### 10.3 接上讀卡機，裡面放壞卡
```
rkb2$ cat /sys/block/sda/size
rkb2$ findmnt -rn | grep sda
```
確認：
- size 是 `124824576`（MYTEK 59.5G 卡）。如果是 `0`，表示讀卡機裡沒讀到卡。
- `findmnt` 沒有任何輸出，表示沒有被掛載。有輸出就先停下來，告訴 Claude。

### 10.4 唯讀檢查（不寫卡）
```
rkb2$ SYS=/dev/$(lsblk -no PKNAME $(findmnt -no SOURCE /)); echo $SYS
rkb2$ for d in $SYS /dev/sda; do dd if=$d bs=512 skip=64 count=16320 2>/dev/null | sha256sum; done
rkb2$ sha256sum ${SYS}p1 /dev/sda1 ${SYS}p3 /dev/sda3
rkb2$ dd if=/dev/sda of=/dev/null bs=4M count=1149 iflag=direct status=progress
rkb2$ dmesg | grep -ci "i/o error"
rkb2$ e2fsck -fn /dev/sda8
rkb2$ debugfs -R "cat /etc/rk_bootcard_info" /dev/sda8
```
每一行在做什麼：
1. 找出卡槽那張卡的磁碟名稱，存到 `$SYS`。
2. 比對開機程式區（IDB），好卡和壞卡各算一次 hash。
3. 比對 uboot（p1）和 boot（p3）分區。
4. 把映像範圍（前 4.5 GB）整段讀一次，約 4 分鐘。
5. 算開機以來的 I/O 錯誤數。
6. 只讀檢查 rootfs，`-n` 表示什麼都不改。
7. 看這張卡是用哪一份映像做的。沒有這個檔也沒關係。

標準值：用 `stage2_debian11_sd_fixed.img.gz` 做的卡，這三項都一樣。

| 區域 | sha256 前 16 碼 |
|---|---|
| 開機程式 IDB（第 64–16383 磁區） | `0fdcfd3ecafea3e9` |
| uboot（p1） | `ec82a94fbb182328` |
| boot（p3） | `22a55556e05656d5` |

| 結果 | 表示 | 下一步 |
|---|---|---|
| 全部和標準一樣，I/O 錯誤 0，e2fsck 沒報錯 | 卡上資料沒壞，問題在接觸，或卡本身在開機時的行為 | 10.5-A |
| 只有 IDB、p1、p3 其中幾項不一樣 | 開機區壞了 | 10.5-B |
| 只有 e2fsck 報錯 | rootfs 受損 | 10.5-C |
| 讀取時有 I/O 錯誤，或好幾項都壞 | 卡本身可能有問題 | 10.5-D |

### 10.5 修復
B、C 會寫到壞卡，請先把 10.4 的結果給 Claude 看，確認後再做。

**A. 不用修**
1. 斷電，把壞卡放回 rkb2 卡槽，壓到底。
2. 開機 2～3 次。
3. 還是停在 `out`：告訴 Claude 和 cosim。這種情況是卡在 BootROM 讀取時的行為有問題，資料本身沒壞。

**B. 從好卡複製開機區**
前提：好卡的 IDB hash 和標準值一樣，兩張卡也是用同一份映像做的。

先確認目標是讀卡機裡那張卡：
```
rkb2$ [ "$(cat /sys/block/sda/size)" = 124824576 ] && echo TARGET_OK
```
有印出 `TARGET_OK` 才往下做。下面三行只做 hash 不一樣的那幾項：
```
rkb2$ dd if=$SYS of=/dev/sda bs=512 skip=64 seek=64 count=16320 conv=fsync
rkb2$ dd if=${SYS}p1 of=/dev/sda1 bs=1M conv=fsync
rkb2$ dd if=${SYS}p3 of=/dev/sda3 bs=1M conv=fsync
```
做完重跑 10.4 的第 2、3 行，hash 要和標準值一樣。

**C. 修 rootfs**
```
rkb2$ e2fsck -fy /dev/sda8
rkb2$ e2fsck -fn /dev/sda8
```
第二次檢查要沒有報錯。

**D. 整張重做**
- 照第 2 節，把讀卡機移回 rkb1 做。
- 好卡上沒有製卡工具，也沒有映像。如果要在 rkb2 上做，請 Claude 從電腦經 rkb2 的 Type-C adb 先裝上去（映像 1.6 GB）。

### 10.6 收尾
1. 輸入 `rkb2$ sync`。讀卡機裡的卡沒有掛載，`sync` 後可以直接拔。
2. `rkb2$ dmesg -n <10.1 記下的數字>`，把 console 等級改回來。
3. 讀卡機裡有卡的時候，不要重開 rkb2。重開後自動掛載會恢復。
