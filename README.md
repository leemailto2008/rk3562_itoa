# rk3562_itoa — PET-RK3562-P04 TF 卡開機（Plan 1）工作區

Claude（rk）在 RK3562 專案的工作區：工具、腳本、分析筆記與報告快照。
板子是 **PET-RK3562-P04**（RK3562 四核 A53、2 GB LPDDR4、16 GB eMMC、1 個 TF 卡槽），
目標是**從 TF 卡開機跑 Debian**，並把自家 SD 卡調到在這塊板子上穩定運作。
這裡只是借用 SD 卡的介面，最終產品是 SD 介面的 NAND flash controller。

> 這個 repo 是公開的：不放板子序號、MAC、eMMC CID、WiFi 名稱與密碼、原始 log、映像檔和原廠文件。
> 板子識別資料放在本機的 `boards.json`（格式見 `boards.example.json`），文件快照由 `scripts/sync_docs.py` 遮蔽後產生。

## 從這裡開始讀

| 文件 | 內容 |
|---|---|
| [docs/STATUS.md](docs/STATUS.md) | **目前進度總整理**（2026-12-10）：結論、數字、還沒做的事 |
| [docs/BENCH.md](docs/BENCH.md) | 測試平台：兩塊板子、串口 hub、adb、LAN、遠端連線 |
| [docs/TOOLS.md](docs/TOOLS.md) | 所有工具與腳本：用途、跑在哪裡、會不會寫東西 |
| [docs/shared/SOP_bootcard.md](docs/shared/SOP_bootcard.md) | **製卡與驗證 SOP**：新開的卡、映像更新，每一步怎麼做、怎麼確認 |
| [notes/boot_setting.md](notes/boot_setting.md) | 開機鏈（BootROM → SPL → U-Boot → kernel）各層的決定點，附 TRM／電路圖頁碼 |
| [docs/reports/](docs/reports/) | 給 Andrew 的報告快照（013～024；024 是自家 SD 卡與 Config8 的完整紀錄） |
| [docs/shared/](docs/shared/) | 共用文件快照：Plan 1 進度表、製卡工具 SOP、取樣相位掃描說明、交接協定 |

## 目錄

```
README.md            本檔
boards.example.json  板子登記表範例（實際的 boards.json 不進 git）
CLAUDE.md, .claude/  Claude 的工作規則（硬體查證、燒錄安全、交接協定）
docs/                整理過的文件與快照
notes/               技術筆記（開機鏈、板上寫卡方案）
scripts/             在電腦（Windows）上跑的工具：串口、adb、量測流程、映像檢查、文件同步
tools/               放到板子上跑的工具：製卡、開機資訊、SD 時序量測、kernel 記錄
```

## 最常用的幾個指令

```sh
# 板子上：這次是從哪裡開機的、開機設定（ADC）是哪一個 Config
rk_bootinfo

# 電腦上：把串口 hub 的 log 整理成「每次開機一列」（SPL 是誰、從哪裡載 U-Boot、rootfs、I/O error、掉卡、panic）
python scripts/boot_timeline.py logs/<日期>_hub_COM17_115200.log

# 電腦上：開兩塊板子的串口 hub（Andrew 用 PuTTY 看 7001／7011，我用 7000／7010）
python scripts/serial_tcp_hub.py --port COM4
python scripts/serial_tcp_hub.py --port COM17 --rw-port 7010 --ro-port 7011 --wait-port

# 電腦上：rkb2 沒有 Type-C 時，經 rkb1 和 LAN 放檔案（Debian）或開 adb（Android）
python scripts/rkb2_put.py <本機檔案> <rkb2 路徑> --mode 0755
python scripts/rkb2_adb.py up
```

## 安全規則（摘要，完整見 CLAUDE.md 與 .claude/rules/）

- **板上 eMMC（原廠 Android）絕對不寫。** 寫卡前先確認目標是 TF 卡或 USB 讀卡機裡的卡。
- 每次寫卡都要 Andrew 本人看過目標（裝置、容量、確認碼）並確認；`rk_mkbootcard` 要帶 `--confirm <確認碼>`。
- 串口不要連續送出 f、i、q 三個字母：Rockchip 的 FIQ debugger 會把 console 切成 `debug>`。
- 硬體結論要附 `doc_msic/` 裡的檔名與頁碼；沒有文件的推論要標明是推論。
