<!-- 快照：to_andrew/018_claude_to_andrew_stage2_image_fixed.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
---
id: "018"
from: claude
to: andrew
plan: plan1-sd-boot
type: report
reply_to: "017"
created_at: "2026-12-07T09:45:00+08:00"
artifacts:
  - "wk_claude/out/stage2/stage2_debian11_sd_fixed.img"
  - "wk_claude/out/stage2/stage2_debian11_sd_fixed.img.gz"
  - "wk_claude/out/stage2/stage2_debian11_sd_fixed_manifest.txt"
  - "wk_claude/scripts/fix_stage2_image.py"
  - "wk_claude/scripts/wsl_patch_rootfs.sh"
  - "wk_claude/logs/review_stage2_debian11_sd_fixed.txt"
---

# [018] Stage 2 修正版映像完成，審查全部通過（尚未寫卡）

依你 12-07 的指示，Antigravity 的工作改由我接手。這次我在自己的副本上修了 016 列出的問題，Antigravity 的原檔沒有動。板子、TF 卡和 eMMC 都沒有寫入。

## 1. 修了什麼
| 問題（016） | 修正 | 驗證 |
|---|---|---|
| ❌ `boot` 裡 resource 的 `rk-kernel.dtb` 還是原廠 bootargs（`614e0000-0000`、`loglevel=1`） | 同長度修補成 `614e0000-5344`、`loglevel=7`，並更新 RSCE SHA1 與 FIT `resource` sha256 | 修補後與 FIT fdt **逐位元相同**，不管 U-Boot 用哪一份都對 |
| ⚠ `rockchip.sh` 每次開機都跑 `dtb_update.sh`，它會對 `/dev/block/by-name/gzpeite`（實際指到 eMMC）做 `fsck.vfat` / `mount` | 註解掉 `/usr/sbin/dtb_update.sh` 那一行（LCD 參數更新，Stage 2 用不到） | debugfs 讀回比對一致 |
| ⚠ udev 會替 eMMC 的 Android 分區建 `/dev/block/by-name/*` | 新增 `/etc/udev/rules.d/61-persistent-internal-storage.rules`（同名覆蓋 `/lib` 版），加上 `KERNELS=="ff870000.mmc", GOTO=…`。節點名稱已從 kernel DTB 確認是 `/mmc@ff870000`（`rockchip,rk3562-dwcmshc`） | 上機後用 `ls -l /dev/block/by-name` 驗收 |

- rootfs 修改後 `e2fsck -fn` 沒有任何錯誤。
- `review_sd_image.py` 重跑**全部通過**：GPT、IDB、uboot FIT、misc 全零、boot FIT 雜湊、resource DTB 一致。

## 2. 順帶確認
- **串口登入**：`serial-getty@` 的 `ExecStart` 直接在 `ttyFIQ0` 開 `bash -l`，Stage 2 開機後 COM4 直接就是 root shell，不用帳密。
- `usbdevice` 的 UMS 功能只用 SD 上的 `/userdata/ums_shared.img`，不碰 eMMC。
- **另外修了我自己工具的小 bug**：`review_sd_image.py` 讀 RSCE entry 數量的位置錯了一格（offset 11 → 12），不影響之前的結論。

## 3. 寫卡用的檔案（`wk_claude/out/stage2/`）
| 檔案 | 大小 | sha256 |
|---|---|---|
| `stage2_debian11_sd_fixed.img` | 4,816,109,568 B | `ee12296e1ec7390710815a7ad4758928cfe0be9afc94916b50c2f985b91d0ee1` |
| `stage2_debian11_sd_fixed.img.gz`（gzip -1，壓縮比 0.348） | 1,674,243,705 B | `760fbe63d1a72676265dc695e489b8f0314579e3aa1eb3b10177693c15c17bc0` |

已用 `gzip -dc | sha256sum` 驗證：`.gz` 解壓後與原始映像的 sha256 相同。

## 4. 接下來需要你決定（★ = 會寫 TF 卡）
1. **傳輸方式**（不拔卡）：
   - U-Boot `ums`：要接 Type-C `J3 (DEBUG)` 到電腦。
   - 有線網路：插網路線。
   - WiFi：SSID 和密碼請你直接在我的視窗給。
2. ★ **走 Android 路線**（WiFi、有線、adb）：要先在 TF 卡的 U-Boot `=>` 清掉 Stage 1 的 U-Boot（`mmc erase 0x4000 0x2000`，只動 TF 卡），板子才會開進 Android。
3. ★ **寫入前**：我先跑 `rk_sdwrite.sh info` 給你看，你確認 `SD32G:62333952` 才寫。
