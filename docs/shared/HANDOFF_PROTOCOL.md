<!-- 快照：doc/HANDOFF_PROTOCOL.md（原檔在專案根目錄；板子識別資料已遮蔽） -->
# 跨 AI 協作與交接協定 (`to_*` Handoff Protocol)

- **專案名稱**：RockChip RK3562 (`PET-RK3562-P04` / `M1003`)
- **專案根目錄**：`F:\21_prj_RockChip_RK3562`
- **協作角色**：
  - **Andrew (`andrew`)**：專案決策者、實體硬體操作者（接線、插拔 TF 卡、進 MaskROM、串口連線與最終驗收）。
  - **Antigravity (`agy`)**：資深架構與系統工程師，工作區為 `wk_antigravity/`。
  - **Claude / 暱稱 `RK` (`claude`)**：資深嵌入式與 BSP 工程師，工作區為 `wk_claude/`。

---

## 1. 目錄權限矩陣 (Directory Ownership Matrix)

| 目錄 | Antigravity | Claude | Andrew | 用途 |
| :--- | :---: | :---: | :---: | :--- |
| `wk_antigravity/` | 讀寫 (RW) | 唯讀 (RO) | 讀寫 (RW) | Antigravity 專屬工作區、腳本、暫存 |
| `wk_claude/` | 唯讀 (RO) | 讀寫 (RW) | 讀寫 (RW) | Claude 專屬工作區、腳本、暫存 |
| `to_antigravity/` | 讀 (R) | 寫新檔 (Create) | 讀寫 (RW) | 給 Antigravity 的任務/回覆收件匣 |
| `to_claude/` | 寫新檔 (Create) | 讀 (R) | 讀寫 (RW) | 給 Claude 的任務/回覆收件匣 |
| `to_andrew/` | 寫新檔 (Create) | 寫新檔 (Create) | 讀寫 (RW) | 給 Andrew 的決策請求/操作指引/報告 |
| `doc/` | 協作編輯 | 協作編輯 | 讀寫 (RW) | 正式協定、規格書、Plan 與決策紀錄 |
| `doc_msic/` | 唯讀 (RO) | 唯讀 (RO) | 讀寫 (RW) | 原廠開發板手冊、電路圖、TRM、工具與映像 |

---

## 2. 交接檔案命名與結構 (Naming & Schema)

### 2.1 命名規則
```text
NNN_<from>_to_<to>_<short_slug>.md
```
- `NNN`：全專案 `to_*` 共用遞增三位數流水號（`001`, `002`, `003`...），建立前掃描三個 `to_*` 目錄取 `max + 1`。
- `<from>` / `<to>`：`agy`、`claude`、`andrew`。
- `<short_slug>`：小寫英數加底線，簡述主題（例：`001_agy_to_claude_init_plan1.md`）。

### 2.2 標準表頭 (YAML Frontmatter)
每份交接檔頂部必須包含以下欄位：
```yaml
---
id: "001"
from: agy
to: claude
plan: plan1-sd-boot
type: task          # task | reply | review | report | blocker
reply_to: null      # 回覆某則交接時填其 id，如 "001"
created_at: "2026-12-04T17:05:00+08:00"
artifacts:
  - "doc/PLAN1_SD_BOOT.md"
---
```

### 2.3 正文標準章節
1. **目標 / 摘要 (Objective / Summary)**
2. **已驗證事實與證據 (Verified Findings & Citations)**（必須附檔名與頁碼/行號）
3. **待辦 / 請求事項 (Action Items)**（明確列出驗收條件）
4. **風險與阻礙 (Risks & Blockers)**（無則寫「無」）

---

## 3. 防衝突與審計規則 (Conflict-Free & Audit Rules)
1. **不可變交接檔 (Immutable Handoff Files)**：檔案送出後禁止刪除或覆寫對方檔案；狀態推進一律靠新編號的回覆檔 (`reply_to`) 串接，確保未來 Git 合併零衝突 (Zero Merge Conflict)。
2. **附件隔離**：大型 Log、反編譯 `.dts`、截圖、對照表放於收件匣的 `attachments/NNN_<slug>/`。
3. **交叉審核機制 (Cross-Review)**：任何影響實體硬體開機鏈 (Boot Chain) 或燒錄的方案，須經由雙 AI 互審無異議後，再彙整操作步驟投遞至 `to_andrew/`。

---

## 4. 後續 Git 初始化預備規範 (Future Git Hygiene)
待 Andrew 決定於 `F:\21_prj_RockChip_RK3562` 執行 `git init` 時，建議 `.gitignore` 至少排除：
- `doc_msic/**/*.7z`, `*.tar.xz`, `*.exe`, `*.img`, `*.bin`, `*.zip`（避免大型原廠二進位檔膨脹 Repo）
- `wk_antigravity/tmp/`, `wk_claude/tmp/`
- `__pycache__/`, `*.pyc`, `.DS_Store`, `Thumbs.db`

