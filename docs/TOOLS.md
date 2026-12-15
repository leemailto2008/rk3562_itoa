# 工具與腳本清單

「寫」欄：**唯讀** = 不寫任何儲存裝置；**RAM** = 只寫板上 `/dev/shm` 或 `/tmp`；**卡** = 會寫 TF 卡（要 Andrew 確認）；**檔案** = 只在電腦或板上 rootfs 放檔案。
電腦上的腳本預設接 rkb1 的串口 hub（`socket://127.0.0.1:7000`）；rkb2 用 `--port socket://127.0.0.1:7010` 或 `--board rkb2`。
用 Git Bash 跑、參數裡有 `/usr/...` 這種板上路徑時，先 `export MSYS_NO_PATHCONV=1`，不然路徑會被改成 Windows 路徑。

## 1. 板上工具（tools/，放到板子上跑）

| 工具 | 用途 | 寫 |
|---|---|---|
| `rk_bootinfo.sh` | 顯示 ADC 開機設定（Config）、BootROM／U-Boot／rootfs 各從哪裡來、兩個儲存裝置第 64 磁區有沒有開機程式、卡的標籤。Debian 與 Android 都能跑 | 唯讀 |
| `rk_mkbootcard.sh` | 在 rkb1 上用 USB 讀卡機做開機卡：`list` 顯示確認碼 → `write --dev sdX --confirm <碼> --image …`；寫完讀回比對 sha256、擴充 rootfs、fstab 改 by-path、裝 `rk_bootinfo`、`rk_emmc`（1.7） | 卡 |
| `rk_mkbootcard.sh check／repair`（1.5） | `check`：分區表、開機區（IDB／uboot／boot）和映像比對、讀取測試、檔案系統，最後一行 `CHECK_RESULT=OK／FIX／REMAKE`。`repair --confirm <碼>`：寫回開機區、fsck；`--allow-remake` 時整張重做 | check 唯讀；repair 寫卡 |
| `rk_emmc.sh` | Config8（SD 開機）時讓 Linux 看到 eMMC：`status`／`on`（切 eMMC 腳位＋重綁 ff870000 驅動，整顆與分區設唯讀）／`off`（回到開機時的狀態）。只改執行中的狀態，重開機恢復；沒有讀寫模式。rk_mkbootcard 1.7 起裝到新卡 | 唯讀 |
| `rk_mkbootcard.sh setboot`（1.6） | 只換讀卡機裡那張卡的 boot 分區（例如 `/opt/rk_bootcard/uhs/boot_uhs_100m.bin`），寫完讀回比對；還原寫 `boot_std.bin`。`check` 把 `uhs/SHA256SUMS` 裡的 boot 當已知變體 | 卡（boot 分區） |
| `rk_mkbootcard.sh setuboot`（1.8） | 只換 uboot 分區（例如 `/opt/rk_bootcard/uboot/uboot_delay3_cdfix.img`），檢查 4 MiB、前後兩份 FIT 一樣、寫完讀回比對；還原寫 `uboot_delay3.img`。`check` 把 `uboot/SHA256SUMS` 裡的 uboot 當已知變體 | 卡（uboot 分區） |
| `sd_fx6_check.sh` | 卡槽卡的模式（ios、vccio_sd、IO_VSEL0）、O_DIRECT 讀 2 GiB ×3、讀前後 kernel 錯誤數（cosim note 3657 第 1～3 項） | 唯讀 |
| `rk_sdwrite.sh` | 早期的板上寫卡工具（Android／Debian 皆可），現在由 `rk_mkbootcard` 取代 | 卡 |
| `sd_card_level.sh` | 一張卡、一個韌體延遲級的整套量測：週期、50 MHz 轉換區細掃、讀 4 GiB、各頻率掃描（含 cosim 的停止規則） | RAM |
| `sd_phase_sweep.sh` | 掃 SD 取樣相位／延遲，每點做讀取測試 | RAM |
| `sd_hs_check.sh` | 指定時脈＋相位下做寫入讀回與長時間讀取 | 卡（測試區） |
| `sd_fail_probe.sh` | 指定時脈＋相位下讀幾種大小，列出 kernel 記下的每個命令、回應與錯誤 | 唯讀 |
| `sd_clk_check.sh` | 確認改 CRU 時脈選擇真的改到 SD 時脈（比較不同設定的讀取速度） | 唯讀 |
| `sd_recheck.sh` | 50 MHz 下對指定取樣時間重複測，看偶發失敗會不會再出現 | 唯讀 |
| `sd_reinit.py` | 不斷電重新初始化測試（凍結 fs、送 CMD0、讓 kernel 重設卡）；12-14 起不限 HS（要回到原本的 ios），`--readonly` 完全不寫卡 | RAM（`--readonly` 唯讀） |
| `sd_soak.sh`、`sd_overnight.sh` | 長時間讀（寫）壓力測試 | 卡（測試區） |
| `sd_boot_swap.sh` | 在跑著的系統上替換 TF 卡的 boot 分區（換時脈／相位設定） | 卡 |
| `fix_fstab_bypath.sh` | 把 fstab 的 `PARTLABEL=` 改成卡槽的 by-path | 檔案 |
| `kmsg_logger.py` | 開機起把 kernel 訊息記到 `/dev/shm`，卡掉了也留得住；濾掉 journald 洗版 | RAM |
| `ovn_kill.sh` | 停掉板上所有過夜測試並清理 | RAM |
| `putty_rkb*.bat` | 開 Andrew 看 log 用的 PuTTY 視窗（7001／7011） | — |

## 2. 電腦上的工具（scripts/）

### 串口與板子操作
| 腳本 | 用途 |
|---|---|
| `serial_tcp_hub.py` | 把 COM 口分享成 TCP：互動埠給我、唯讀埠給 Andrew；全程記 log；USB 串口斷電消失會自動重開；`--wait-port` 先等 COM 口出現 |
| `serial_run.py` | 在板子的 shell 跑一條指令，等結束並回傳 exit code；先比對板子身分 |
| `console_builtin.py` | 只用 bash 內建指令（卡掉了、外部程式都 EIO 時也能查板子、讀檔、重開） |
| `uart_capture.py`、`uart_run.py`、`uart_push.py`、`hub_capture.py` | 早期的串口擷取、逐條執行、base64 傳檔（`uart_push.py` 12-14 起也認 Debian 提示字元，沒有 adb 時用它傳檔）、從 hub 擷取 |
| `bin_patch.py make／apply` | 同大小二進位檔的差異檔（只傳差異；板上 Python 3.9 可跑）。12-14 用來在 rkb1 上從映像重建 UHS boot 檔 |
| `wait_hub_line.py` | 盯 hub log，等某個字串出現就結束（不送字到板子）；例：等讀卡機插卡 `sda: sda1`、等開機 `DDR … typ` |
| `uboot_probe.py` | 重開並停在 U-Boot，逐條執行 U-Boot 指令 |
| `uboot_sd_erase_uboot.py` | 在卡上 U-Boot 清掉卡上的 U-Boot 區（測 SPL 退回 eMMC 的路徑）；會寫卡 |
| `board_id.py`、`boardreg.py` | 認出目前是哪塊板子；暱稱 ↔ CPU serial（讀 `boards.json`） |
| `boot_timeline.py` | 把 hub log 整理成「每次開機一列」：SPL 是誰、找 U-Boot 的過程、Bootdev、系統、SD 卡、eMMC、rootfs、I/O error、掉卡、panic |
| `boot_log_segments.py` | 把 hub log 從 DDR 開機行切成一次一次的開機，列出 DDR／SPL（eMMC 的 `#lxh v1.07` 或卡上的 `20:22:37`）／U-Boot／kernel 走到哪、卡片偵測和 mmc 訊息；hub 停過好幾天時用 `--start-line` 指定日期起點 |
| `rkb2_emmc2sd_loop.py` | rkb2 Config7 自動重開 N 輪並分類（A SPL 沒偵測到卡／B 卡上 U-Boot 認不到卡／C kernel 沒認到卡／D 開進卡上 Debian／X 其他），全程唯讀。`--swap`：先串口關機、看到 `reboot: Power down` 才叫人換卡，第 1 輪用換卡後的冷開機；`--shutdown-only`、`--cold-first` |

### rkb2（沒有 Type-C）
| 腳本 | 用途 |
|---|---|
| `rkb2_put.py` | 電腦 → rkb1（adb）→ LAN HTTP → rkb2（wget），比對 sha256 後安裝；rkb2 跑 Debian 時用 |
| `rkb2_adb.py up/down/status` | 電腦 adb 經 rkb1（adb forward + ssh -L）連到 rkb2 Android 的 TCP adb |
| `rkb2_lan.py` | 串口下指令＋LAN 傳檔，在 rkb2 上跑卡的量測 |
| `rkb_wifi_link.py`、`rkb_wifi_link_echotest.py` | 兩塊板子 WiFi 直連（沒天線，連不上，留著備用）；密碼只從環境變數讀、不存 |

### 卡的量測流程
| 腳本 | 用途 |
|---|---|
| `start_card_level.py` | 檢查板子與卡、推工具、補卡的標籤，啟動 `sd_card_level.sh` |
| `wait_card_level.py` | 等量測結束並取回結果；adb shell 因 EIO 起不來時改用 adb pull |
| `start_reinit.py` | 啟動 `sd_reinit.py` |
| `card_char_summary.py`、`sweep_show.py` | 整理量測輸出 |
| `wait_rkb1_card.py`、`overnight_watch.py` | 等板子用指定的卡開機；看過夜測試 |

### 映像與文件
| 腳本 | 用途 |
|---|---|
| `fix_stage2_image.py` | 產生 Stage 2 修正版映像、改 SD 時脈／相位、打包；`sduhs` 產生開 UHS（sd-uhs-sdr104、LDO5 1.8 V）的 64 MiB boot 分區檔給 `sd_boot_swap.sh`；`sdnonrm` 產生 kernel 不看偵測腳（`non-removable`）的 boot 檔 |
| `make_uboot_cdfix.py` | 產生卡上 U-Boot 不看偵測腳的 uboot.img：FIT 內 U-Boot dtb 的 `/mmc@ff880000` 加 `cd-gpios = <GPIO0 30 0>`（GPIO0_D6 沒有實體腳、讀值固定 0）；最小改動，自動驗證其他 image 不變、sha256 重算、前後兩份一樣；`--check` 只檢查 |
| `fdt_lite.py` | 只用標準庫的 dtb 讀寫與 dts 風格輸出（本機沒有 dtc 時用） |
| `review_sd_image.py`、`inspect_sd_image.py` | 唯讀審查 SD 映像（GPT、IDB、FIT、DTB、bootargs） |
| `boot_setting_probe.py` | 唯讀解析 Rockchip 映像裡和開機裝置有關的設定（`boot_setting.md` 的依據） |
| `dt_plan_diff.py`、`build_plan_images.sh`、`build_stage1_payload.py` | DT 比較、產生各方案映像、Stage 1 載荷 |
| `wsl_*.sh` | 在 WSL 用 debugfs 唯讀檢查或修改映像裡的 rootfs |
| `pdf_grep.py`、`pdf_render.py`、`trm_find.py` | 在 TRM／電路圖 PDF 搜尋與截圖（唯讀） |
| `sync_docs.py` | 把報告與共用文件複製進 `docs/` 並遮蔽板子識別資料；`--check` 推送前掃整個 repo |
| `adb_pipe_test*.py`、`adb_stream_write.py` | 早期 adb 傳輸方式的實驗 |

### 指令檔（scripts/cmds/）
`serial_run.py`／`uart_run.py` 用的指令清單，一行一條，記錄每次在板子上做過什麼。
