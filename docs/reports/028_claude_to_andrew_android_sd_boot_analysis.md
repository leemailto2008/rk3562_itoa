<!-- 快照：to_andrew/028_claude_to_andrew_android_sd_boot_analysis.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "028"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: null
created_at: "2026-12-17T14:00:00+08:00"
artifacts:
  - "wk_claude/tmp/android_sd/fstab_fstab.rk30board"
---

# 028 從 TF 卡開原廠 Android 13：第 1 步分析（沒動板子、沒寫卡）

Andrew 12-17 同意先做分析，卡用 SanDisk 32 GB。

## 1. 結論

- 做得到，要改三個地方：
  1. `boot.img` 和 `recovery.img` 開頭的 cmdline：`androidboot.boot_devices=ff870000.mmc`（eMMC）改成 `ff880000.mmc`（SD）。
  2. `misc` 寫空白，不用原廠的 `misc.img`。
  3. 分區表照 `parameter.txt` 做在卡上。
- U-Boot 不用改，驗證開機也不會擋改過的映像。
- 原廠映像直接放上卡**不能用**：
  - Android 會去 eMMC 找分區。
  - 第一次開機會進 recovery 做 `--wipe_all`；recovery 的設定同樣指向 eMMC。

## 2. 依據

所有檔案都在 `wk_antigravity/tmp/android_unpacked/stage2/`，是從原廠 `PET_RK3562_P04_Android.7z` 拆出來的。

### 2.1 `boot.img` 的 cmdline 寫死 eMMC

- `boot.img` 是 header v2、page 2048。
- header 的 cmdline 是：
  `console=ttyFIQ0 … androidboot.hardware=rk30board androidboot.boot_devices=ff870000.mmc androidboot.selinux=permissive buildvariant=userdebug`
- `recovery.img` 的 cmdline 也有兩次 `boot_devices=ff870000.mmc`。
- U-Boot（`uboot.img`，`Nov 03 2026 - 19:16:21`）裡**沒有** `boot_devices` 字串，只會補 `storagemedia=`。所以只改 header 就夠了。
- `storagemedia=` 的規則：U-Boot 依開機裝置決定，`mmc 1` 時是 `sd`（`boot_rkimg.c` L157–262，見 notes/boot_setting.md §6.5）。
- 改法：`ff870000` 改成 `ff880000`，長度一樣，直接改 header 的位元組即可。
  - AOSP 的 header `id` 只對 kernel、ramdisk、second、dtb 的內容和大小算雜湊，不含 cmdline，所以不用重算。這點依 AOSP mkbootimg 的規格，**還沒有實機驗證**。

### 2.2 Android 怎麼找分區

- ramdisk（gzip cpio，13 個項目）裡的 `fstab.rk30board`：
  - system、vendor、odm、product 等走 `logical`（在 `super` 裡）。
  - 其他分區都用 `/dev/block/by-name/…`。
- `by-name` 由 ueventd 依 `androidboot.boot_devices` 建立。所以這個值錯了，Android 會掛 eMMC 上的同名分區。
- `userdata` 是 f2fs，帶 `formattable`。卡上沒有有效的 f2fs 時，Android 會自己格式化。
- 加密沒開：`fileencryption` 那幾行是註解。`/metadata` 那行也是註解。

### 2.3 驗證開機（AVB）不會擋

- `vbmeta.img` 的 magic 是 `AVB0`，flags = 2，也就是 `VERIFICATION_DISABLED`。
- 卡上 U-Boot 每次開機也都印 `Not AVB images, AVB skip`。

### 2.4 `misc.img` 會在第一次開機清資料

- 0x0 和 0x4000 兩處都是 `boot-recovery` / `recovery` / `--wipe_all`。
- 照原樣放上卡，第一次開機會進 recovery 清資料。recovery 也指向 eMMC，所以**可能清到 eMMC**。
- 卡上的 `misc` 一律寫 0。

### 2.5 eMMC 會不會被 Android 看到

- Android DTB（`boot.img` header v2 的 dtb，141,125 B）裡：
  - `mmc@ff870000`（eMMC）**沒有** `pinctrl-0`。
  - `mmc@ff880000`（SD）有 `pinctrl-0 = sdmmc0-bus4, clk, cmd, det`。
- Debian 也是這樣，所以 Config8 下 Debian 看不到 eMMC：BootROM 沒有把 eMMC 腳位切過去（memory、report 025）。
- 推測 Config8 下 Android 也看不到 eMMC。**未證實**，第一次開機要先查。

### 2.6 分區表

- `parameter.txt` 的分區依序是：security、uboot (0x4000)、trust、misc、dtbo、vbmeta、boot、recovery、backup、cache、metadata、frp、baseparameter、gzpeite、logo_rk、super、userdata。
  - `super` 在 0x257400，大小 0x614000 sectors。
  - `userdata` 從 0x86b400 開始，`grow`（用到卡尾）。
- 有內容的檔案：uboot、dtbo、vbmeta、boot、recovery、baseparameter、gzpeite、logo_rk、super（1,765,885,296 B）。
  - misc 改成 0，其他分區空白。

### 2.7 還有一個風險：vold

- fstab 有一行 `/devices/platform/ff880000.mmc/mmc_host* auto auto defaults voldmanaged=sdcard1:auto`。
- vold 會把 SD 控制器上的卡當成可拔除的儲存裝置。從卡開機時，這張就是開機卡。
- vold 不會自己格式化，但 Android 可能跳出「SD 卡無法使用」之類的通知。**不要按「格式化」。**
- 要拿掉這行，得改 `super` 裡 vendor 分區的 `/vendor/etc/fstab.rk30board`（erofs）。第一版先不改。

## 3. 開機鏈要用哪些檔案

| 位置 | 內容 | 來源 |
|---|---|---|
| sector 64（IDB） | DDR v1.09 + SPL（`Nov 03 2026 - 20:22:37`） | 現在的 SD 映像 `stage2_debian11_sd_fixed.img`。今天 Config8 已經冷開機、熱重開幾十次 |
| 0x4000 `uboot` | Android 的 `uboot.img`（19:16:21） | 原廠 Android。和 eMMC 上的是同一份 |
| 其他分區 | 見 2.6 | 原廠 Android，boot／recovery 照 2.1 改過 |

- 為什麼 IDB 用 SD 映像的：原廠 Android 的 IDB 在 eMMC，沒在 Config8 從卡跑過；SD 映像的 IDB 已經驗證過。
- 卡上 SPL 讀 0x4000 的 FIT，Android `uboot.img` 也是 FIT，兩者同源（PLAN1 Phase 1.2）。**未實測**。

## 4. 做卡的方法

- `rk_mkbootcard` 1.8 只會做 Debian 卡：它要找 `rootfs` 分區，還會跑 e2fsck 等步驟。所以要加一個 `--android` 模式：
  - 寫入、讀回比對 sha256、`sgdisk -e`、把 `userdata` 擴到卡尾，其他步驟都不做。
- 製卡工具和映像原本放在 SanDisk 的 rootfs 上。SanDisk 要拿來當 Android 卡，所以製卡時 rkb1 改從卡 1（fx7）開機：
  - 先用 adb 把工具和 Android 映像傳到卡 1 的 `/opt/rk_bootcard_android/`。這只是在卡 1 的檔案系統裡新增檔案，不是整張卡寫入。
- 映像在電腦上先組好：IDB、GPT、各分區，大約 4.5 GB，gzip 壓縮後傳過去。

## 5. 第一次開機的順序（rkb2 Config8）

1. 卡插好再上電。
2. 串口看 U-Boot：要出現 `ANDROID:`，不能跑去開 FIT。cmdline 要有 `storagemedia=sd` 和 `boot_devices=ff880000.mmc`。
3. 一進到 `console:/ #`，先查：
   - `ls /sys/bus/mmc/devices`、`cat /proc/partitions`：看不到 eMMC（ff870000）才繼續。
   - `ls -l /dev/block/by-name`：全部指向 SD。
4. 如果看得到 eMMC：
   - 馬上用 `reboot -p` 關機，不讓 Android 繼續開。
   - 拔卡。之後再研究怎麼把 eMMC 擋掉，例如 DTB 把 `mmc@ff870000` 設成 disabled。

## 6. 還沒證實

- header 的 cmdline 改了以後，U-Boot 不會擋（依規格判斷，沒實測）。
- Config8 下 Android 看不到 eMMC（依 DT 推測）。
- Android `uboot.img` 從卡跑（同源推測）。
- SD 在 HS 50 MHz 下撐不撐得住 Android 的大量讀寫。SanDisk 在 Debian 下穩定，Android 沒試過。

## 7. 要 Andrew 決定

1. 照第 4 節做卡：組映像、加 `--android` 模式、把檔案傳到卡 1，大約半天。做好之後寫 SanDisk 前，會列出目標等你確認。

## 8. 結果（12-17 下午，rkb1 Config8，SanDisk 32 GB）

- 做卡：`tools/build_android_sd_image.py` 組映像（4.27 GiB，sha256 `74b3dd57…`；gz `a0cae86f…`，sgdisk -v `No problems found`），
  `rk_mkbootcard` 1.9 `--android` 在 rkb1（卡 1 開機、USB 讀卡機）寫入：寫入 300 s、VERIFY_OK 246 s、userdata 擴到 26125 MiB
  （`logs/20261217_mkcard_sandisk_android13_run.txt`）。Andrew 14:4x 確認目標 sda-62333952。
- 第一次開機（15:02）：卡上 SPL → Android U-Boot 19:16:21 → `ANDROID: Hash OK` → kernel 5.10.157，約 1 分鐘 `sys.boot_completed=1`。
  - cmdline 有 `storagemedia=sd`、`androidboot.boot_devices=ff880000.mmc`、`verifiedbootstate=orange`。
  - mmc 裝置只有 `mmc0:aaaa`（SD）和 `mmc1:0001`（WiFi）；eMMC 控制器有 host 但沒有卡，`/proc/partitions` 沒有 eMMC。**2.5 的推測證實。**
  - `by-name` 17 個全部指向 `mmcblk0pN`；`/data` 是第一次開機 make_f2fs 做的，掛 `mmcblk0p17`；system／vendor 等是 dm-linear（沒有 dm-verity）。
  - vold 看到 `disk:179,0 flags=SD`，沒有建立任何 volume（只有 emulated），所以不會有 SD 卡通知。
  - SD：HS 50 MHz、3.3 V，host caps 0x40000007（含 CMD23）。
  - 紀錄：`logs/20261217_android_sd_first_boot_check.txt`、`_dmesg.txt`。
- 熱重開 15 輪（`scripts/android_sd_loop.py`，adb reboot）：**DA 15/15**，每輪 SPL 都是卡上的、U-Boot 19:16:21、Hash OK、
  eMMC 不可見、dmesg mmc 錯誤 0；開機到 boot_completed 57–62 s（`logs/20261217_150920_android_sd_loop_rkb1_SanDisk_android13.txt`）。
- mmc 命令統計（boot_completed 之後 60 s，ftrace mmc_request_start／done）：

| 輪 | CMD18 讀 | CMD25 寫 | CMD32/33/38 抹除 | CMD23 | 錯誤 |
|---|---|---|---|---|---|
| 1 | 954 | 492 | 341 | 1446 | 0 |
| 5 | 541 | 171 | 228 | 712 | 0 |
| 10 | 272 | 141 | 223 | 413 | 0 |
| 15 | 252 | 142 | 250 | 394 | 0 |

  - 沒有單塊 CMD17／24；每筆讀寫前都有 CMD23。抹除次數和寫入同一個量級、常比寫入多（f2fs discard）。
  - 開機到 boot_completed 的 `/proc/diskstats`（mmcblk0）：讀約 7.5–8.5 k 筆（約 0.9 GB），寫約 400–560 筆（約 10 MB），
    discard 0、flush 0–2；抹除都發生在 boot_completed 之後。
  - 原始 trace：`logs/20261217_15*_android_sd_mmctrace_r{1,5,10,15}.txt`。
- 還沒做：冷開機（要 Andrew 拔插 12V）、長時間閒置／使用。

## 9. MYTEK 卡用的「nodiscard＋notrim」版（12-17 傍晚～晚上）

為什麼要改：co-sim L1／讀碼（81 #1 3922 之後）顯示 9T24 FW 每筆 CMD38 約 3 s（填滿開著的 block、不滿 32 KiB 的抹除要讀改寫），
而原廠 Android 的 f2fs 預設開 discard，開機後每分鐘送 220–340 筆小抹除（第 8 節）。

| 版本 | 改了什麼 | 映像 |
|---|---|---|
| 原版 | boot_devices→SD、misc 寫 0 | `out/android_sd/android13_sd.img`（`74b3dd57…`） |
| nodiscard | vendor `/vendor/etc/fstab.rk30board`：`/data` discard→nodiscard、`/cache` 拿掉 discard | `android13_sd_nodiscard.img`（`200a999a…`） |
| nodiscard＋notrim | 再加 userdata／cache／gzpeite／logo_rk 的 fs_mgr flags `notrim` | `android13_sd_nodiscard_notrim.img`（`9f068900…`） |

- 工具：`tools/patch_android_vendor_fstab.py [--notrim]`（從 super 切出 vendor ext4，debugfs 原地改 fstab 資料區塊和 inode 大小，
  e2fsck -fn 乾淨）。mount_all 讀 vendor 那份（`/vendor/etc/init/hw/init.mount_all.rc`），ramdisk 那份只給 first stage，不改。
- 為什麼要 notrim：只改 nodiscard 時，`sm idle-maint run`（vold idle maintenance，閒置充電時每天跑；開機也有
  `PerformFstrimIfNeeded`）仍會 FITRIM：SanDisk 實測 `Trimmed 12382208 bytes on /mnt/gzpeite`、`133937152 bytes on /mnt/logo`，
  trace 有 CMD38。把 `/sys/block/mmcblk0/queue/discard_max_bytes` 寫 0 **擋不住**（還是 4 筆 CMD38）。加 `notrim` 後
  vold 只印 started／completed，CMD38 0。
- 卡上升級的方法（不用整張重寫）：nodiscard 版和 notrim 版的 vendor 只差 2 個 4 KiB 區塊（21485 fstab 資料、32790 inode 表），
  在卡上跑的 Android 用 dd 寫進 `/dev/block/mmcblk0p16`（super）的 vendor 位移，前後都比對 vendor 區 sha256
  （`bf5a96ca…` → `52f7bf55…`）。SanDisk、卡 1 都這樣升級過。

### 9.1 SanDisk（rkb1）
- nodiscard 版整張重寫（rk_mkbootcard 1.9 --android，VERIFY_OK）。第一次開機 85 s（Android 自己 make_f2fs，kernel log
  `make_f2fs: Info: Trim is enabled`），`/data` 是 nodiscard；boot_completed 後 60 s：CMD38 0（兩次，含一次熱重開）。
- runtime 對照：同樣「寫 32 MiB、刪掉」，discard 開著 44 筆 CMD38，remount nodiscard 後 0 筆。

### 9.2 卡 1（fx7，MYTEK）
- 做卡：在 rkb1 上從 SanDisk 開的 Android 當製卡機，卡 1 在 USB 讀卡機（`tools/rk_mkandroidcard.sh`）：寫入 284 s、
  VERIFY_OK 195 s、userdata 擴到 56638 MiB、`make_f2fs ... -t 0`（不 trim）先格式化好。Andrew 12-17 確認目標 sda-124824576
  （卡上 made_at 2026-12-17T11:54:04，唯讀掛載確認）。
- rkb1 卡槽：卡 1 冷開機兩次 BootROM 都讀不到，轉 USB（電腦出現 `VID_2207&PID_350D`）。Andrew 判斷是 rkb1 卡槽，移到 rkb2。
- rkb2：第一次開機就開進卡上的 Android（`mmc0:0002`、eMMC 不可見、`/data` nodiscard、mmc 錯誤 0）。
  **這是 MYTEK fx7 卡第一次從 TF 卡開 Android。**
- 熱重開 15 輪（串口版 `scripts/android_sd_loop_serial.py`）：**DA 15/15**，開機約 53–56 s，每輪 nodiscard、dmesg 錯誤 0；
  第 1／5／10／15 輪 60 s trace：CMD18 217–239、CMD25 117–144、**CMD38 0**、錯誤 0。
  （第一次跑時第 1 輪被判 E 是腳本誤把 console 回顯的 grep 指令當錯誤，已修，重跑。）
- notrim 升級後：重開 60 s、fstab 4 行都有 notrim、idle maintenance 不 trim、CMD38 0、錯誤 0。

## 10. 今晚的長測（12-17 19:20–22:24，兩塊同時，Andrew 不在、沒有人碰板子）

| 項目 | 卡 1 fx7（rkb2，nodiscard＋notrim） | SanDisk（rkb1，nodiscard＋notrim） |
|---|---|---|
| 熱重開 100 輪 | **DA 100/100**，dmesg mmc 錯誤 0，每輪 nodiscard | DA 100/100，錯誤 0 |
| 開機到 boot_completed | 53–54 s（串口輪詢，秒級） | 58–64 s（中位 61 s） |
| 每 25 輪的 60 s trace | CMD18 252–268、CMD25 131–168、**CMD38 0**、錯誤 0 | CMD18 239–632、CMD25 102–334、CMD38 0、錯誤 0 |
| 寫入壓力 10 分鐘（16 MiB 檔、4 KiB 隨機覆寫＋fsync） | 25,076 筆，平均 23 ms，最大 **60 ms**，>100 ms **0** | 25,043 筆，平均 23 ms，最大 300 ms，>100 ms 30 |
| 寫入壓力 60 分鐘（128 MiB 檔） | **148,839 筆**，平均 23 ms，最大 **60 ms**，>100 ms **0**，>1 s 0 | 138,215 筆，平均 25 ms，最大 960 ms，>100 ms 757，>1 s 0 |
| 60 分鐘 trace（ring buffer 留下約 2/3） | CMD25 299,944、**CMD38 0**、錯誤 0 | CMD25 278,911、CMD38 0、錯誤 0 |

- log：`logs/20261217_192023_android_sd_{serial_rkb2_卡1…_100,loop_rkb1_SanDisk…_100}.txt`、
  `logs/20261217_211958_android_sd_serial_{rkb2,rkb1}_…_stress60.txt`；60 分鐘的結果是 adb 讀板子上
  `/data/local/tmp/stress_result.txt`（串口讀逾時）。原始 trace 留在兩塊板子 `/data/local/tmp/mmctrace_*.txt`。
- 判讀：關掉 discard／trim 之後，MYTEK fx7 卡在 Android 的開機、重開和小筆 fsync 寫入都和 SanDisk 一樣穩，延遲的尾巴還更短。
  還沒測：冷開機（要人拔插 12V）、discard 開著的情況（等 co-sim 的 CMD38 改法燒進卡，81 #1 3927）、更長時間的使用。
- 22:25 起兩塊閒置，每 30 分鐘用 adb 查一次（`logs/20261217_android_sd_idle_watch.txt`）。

## 11. 12-18 白天

- **卡 1 fx7（rkb2）Android 冷開機 10 輪**（Andrew 每輪拔插 12V）：**DA 10/10**，開機 59–64 s（中位 61），每輪 eMMC 不可見、
  dmesg mmc 錯誤 0；第 1／5／10 輪 60 s trace：CMD38 0、錯誤 0（第 1 輪讀取 1,390 筆，冷開機快取空）。
  `logs/20261218_083121_android_sd_loop_rkb2_卡1fx7_android13_nodiscard_notrim_cold.txt`。
- 閒置 22:30–08:00（每 30 分鐘 adb 查）：卡 1、SanDisk 各 20 次都正常，連續開機 10 小時 43／51 分，沒有意外重開。
- **卡 3 改開 fx9 FW**（Andrew），在 rkb1 上以 SanDisk 開的 Android 當製卡機寫入 nodiscard＋notrim 版：寫入 278 s、VERIFY_OK 198 s、
  userdata 56638 MiB、`make_f2fs -t 0`。第一次寫入前被 vold 自動掛載剛開好的整張 exFAT 擋下（腳本安全檢查），`sm unmount` 後重寫。
  `rk_mkandroidcard.sh` 之後在 list／write 自動讓讀卡機重新授權、只卸載目標卡上的 vold volume（Andrew：「你又忘了 reset/remount 一下 reader」）。
- **rkb1 卡槽 12-18 早上又換新**（Andrew）。卡 3 fx9 在 rkb1 新卡槽：第一次開機 83 s（`make_f2fs` 0 次，沒有重新格式化）；
  熱重開 **DA 15/15**，開機 58–61 s，mmc 錯誤 0，60 s trace CMD38 0、錯誤 0。
  `logs/20261218_143142_android_sd_loop_rkb1_卡3fx9_rkb1新卡槽_r2.txt`。（第一次跑時第 2 輪 adb 檢查回空白被誤判 M、
  第 3 輪 adb reboot 沒送到，已加重試，重跑。）
- U-Boot 的 `mmc_init: -95` 確認是試 eMMC：同一段有 `mmc@ff870000: 0` 和 `** Bad device mmc 0 **`，Config8 下 eMMC 腳位沒切，不影響開機。
- 10:05 客戶來看展示（Andrew：「有 show 給他看可以 sd boot 到 android」），兩塊板子 USB 一度全部斷線。
- 還沒做：MYTEK 實卡的 CMD38 實測（目前刻意關掉；等 Andrew 決定、或 co-sim 的 CMD38 修正燒進卡）；客戶面板（下午試 scrcpy 鏡像，
  `wk_claude/tmp/scrcpy/`，官方 v5.1，SHA-256 已核對）。

## 12. 12-18 下午：MYTEK 實卡 CMD38 實測（卡 3 fx9 vs 卡 1 fx7）

- 批准：Andrew 說「應該就是ｒｋｂ１的卡３　ｆｉｒｍｗａｒｅ　ｆｘ９」（fx9 含 co-sim 的 CMD38 改法：9bdbda2＋F48b，bin md5 `cb783b15…`，co-sim 確認），
  先做了小測試 (a)；之後 Andrew「１　ａｎｄ　２　同時做」批准 (b)、(c) 和卡 1 對照。
- 方法：`/data` runtime `mount -o remount,discard`，寫檔、sync、刪除、sync，再改回 nodiscard（重開機也會回到 fstab 的 nodiscard）；
  fstrim 用 Debian 11 rootfs 的 util-linux 2.36.1 `fstrim` 加它自己的 ld.so（Android toybox 沒有 fstrim）。
  ftrace 錄 mmc_request_start／done；每筆抹除的忙碌時間取「CMD38 done → 下一筆 CMD32 start」，一批的最後一筆量不到（後面是閒置）。
  測前寫 128 MiB 保留檔記 md5，測完和重開機後各比對一次。腳本 `scripts/cmd38_suite.py`（之後加了 block_rq_issue／complete，最後一筆也量得到）。
- 卡收到的是 CMD38 arg 0x0（ERASE，不是 DISCARD）。卡 3 的 SSR：AU 4 MiB，ERASE_SIZE／TIMEOUT／OFFSET 全 0，
  所以 Linux 的逾時是 250 ms × 跨過的 AU 數、至少 1 s（upstream v5.10 `mmc_sd_erase_timeout()`；RK 版原始碼未複核）。

| | 卡 3 fx9（rkb1，有修正） | 卡 1 fx7（rkb2，沒修正） |
|---|---|---|
| (a) 32 MiB 刪檔 | 8 筆：31 MiB 835 ms，其他 2–7 ms | 45 s 內 f2fs 沒送 CMD38 |
| (b) 256 MiB 刪檔：小筆（<1 MiB）中位 | 6.6 ms | 153 ms |
| (b) 兩筆約 128 MiB | 395 ms、51 ms | 817 ms、55 ms |
| (c) `fstrim /data` | 0 B（0 筆 CMD38） | 0 B |
| vfat `fstrim`：gzpeite 11.8 MiB | 17 ms | 530 ms |
| vfat `fstrim`：logo 127.7 MiB | ≤ 0.2 s（整個指令時間推上限） | ≤ 0.3 s |
| mmc request 錯誤／stuck busy／-110 | 0／0／0 | 0／0／0 |
| 保留檔 md5（測完、熱重開後） | OK／OK | OK／OK |
| 測完熱重開 3 次 | DA 3/3，58–59 s | DA 3/3，59–61 s |

- 判讀：
  - fx9 的小筆抹除比 fx7 快 20 倍以上。co-sim：fx7 每筆抹除都會把開著的 block 補滿，fx9 拿掉這一步，這正是 CMD38 改法的目的。
  - 大筆一快一慢：慢的那筆資料還在開著的 block 裡、要寫 0；快的只清 L2P（co-sim 的說明，和它的 L1 重播一致：L1 350 ms／13 ms）。
    最壞的一筆（835 ms）只用掉逾時（2 s）的四成二。
  - `/data` 在 nodiscard 下 fstrim 是 0 B（推測 f2fs 不記錄可 trim 的範圍，未查原始碼證實）：nodiscard＋notrim 版平常幾乎不送 CMD38，
    只有 vfat 分區被 trim、或刻意開 discard 時才會。
- trace：`logs/20261218_151321_cmd38_test_rkb1_card3_fx9.txt`、`logs/20261218_15{3231,3300,3322,3352,3414,3543,3545}_cmd38_*.txt`；
  熱重開：`logs/20261218_15380{7,8}_android_sd_loop_rkb{1,2}_*_after_cmd38_test.txt`。
- 還沒做：冷開機 3 次（要 Andrew 拔插 12V）。
