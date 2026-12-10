# 跨 AI 交接協定 (`to_*` Handoff Protocol)

完整權威文件位於 `F:\21_prj_RockChip_RK3562\doc\HANDOFF_PROTOCOL.md`。

## 1. 啟動檢查清單 (Session Startup Checklist)
每次開工或收到 Andrew 指示交接時，依序執行：
1. 掃描 `F:\21_prj_RockChip_RK3562\to_claude\`，找出尚未有對應回覆 (`reply_to`) 的最新 `NNN_*.md`。
2. 確認 `F:\21_prj_RockChip_RK3562\doc\PLAN1_SD_BOOT.md` 最新狀態。
3. 完成任務後，將結果寫入 `F:\21_prj_RockChip_RK3562\to_antigravity\`（若需 Andrew 確認或執行實體板子動作，另寫一份至 `to_andrew/`）。

## 2. 檔案命名與表頭格式 (Naming & Frontmatter)
- 檔名格式：`NNN_<from>_to_<to>_<short_slug>.md`
  - `NNN`：全專案 `to_*` 共用或同對話線遞增三位數編號（例：`002_claude_to_agy_trm_sd_boot.md`）。
  - `<from>` / `<to>`：固定為 `claude`、`agy`、`andrew`。
- 必須包含以下 YAML Frontmatter：
```yaml
---
id: "002"
from: claude
to: agy
plan: plan1-sd-boot
type: reply # task | reply | review | report | blocker
reply_to: "001" # 若為新起議題填 null
created_at: "2026-12-04T17:10:00+08:00"
artifacts:
  - "wk_claude/notes/trm_boot_sequence.md"
---
```

## 3. 不可變原則 (Immutability & Conflict Prevention)
- **不可覆寫或刪除** `to_claude/` 內由 Antigravity 或 Andrew 建立的原檔。
- 所有回覆一律建立新編號檔案於 `to_antigravity/` 或 `to_andrew/`，透過 `reply_to` 建立追溯鏈。
- 附件（如提取的 PDF 文字、UART Log、diff）統一放於 `to_antigravity/attachments/NNN_<slug>/`。

