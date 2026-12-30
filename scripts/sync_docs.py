# wk_claude/scripts/sync_docs.py
"""把專案根目錄的報告與共用文件複製進 wk_claude/docs/（git repo），並遮蔽板子識別資料；也能檢查整個 repo。

repo（http://gitlab:8081/<account>/rk3562_itoa）是公開的，所以：
  - 板子的 CPU serial、MAC、eMMC CID 換成 <rkb1-serial> 這類代稱（來源：boards.json，不進 git）；
  - 其他要遮的字（WiFi 名稱、USB 轉串口序號等）放在 private_terms.txt（不進 git），每行「字串<TAB>代稱」；
  - 對外的通稱放在 private_words.txt（不進 git），格式相同，只在複製時換字，不列入 --check；
  - SKIP_REPORTS 那幾份不公開，不複製。

用法：
  python sync_docs.py          複製並遮蔽（來源清單見 SOURCES）
  python sync_docs.py --check  掃描 git 會追蹤的所有檔案，發現敏感字串就列出並回傳 1（推送前跑）
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

WK = Path(__file__).resolve().parent.parent          # wk_claude（repo 根目錄）
PRJ = WK.parent                                      # 專案根目錄
DOCS = WK / "docs"

# （來源，相對 PRJ；目的，相對 docs/）
SOURCES: list[tuple[str, str]] = [
    ("doc/PLAN1_SD_BOOT.md", "shared/PLAN1_SD_BOOT.md"),
    ("doc/rk_mkbootcard.md", "shared/rk_mkbootcard.md"),
    ("doc/SOP_bootcard.md", "shared/SOP_bootcard.md"),
    ("doc/SOP_card_verify.md", "shared/SOP_card_verify.md"),
    ("doc/SOP_android_card.md", "shared/SOP_android_card.md"),
    ("doc/sd_phase_sweep.md", "shared/sd_phase_sweep.md"),
    ("doc/HANDOFF_PROTOCOL.md", "shared/HANDOFF_PROTOCOL.md"),
]
REPORT_GLOB = "to_andrew/*_claude_to_andrew_*.md"     # 我寫給 Andrew 的報告，收進 docs/reports/
SKIP_REPORTS = ("023_", "024_", "027_", "028_")       # 不公開的報告（Andrew 12-30）


def terms() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    reg = WK / "boards.json"
    if reg.exists():
        for b in json.loads(reg.read_text(encoding="utf-8"))["boards"]:
            nick = b["nickname"]
            for key, tag in (("cpu_serial", "serial"), ("emmc_cid", "emmc-cid"),
                             ("eth0_mac", "eth0-mac"), ("wlan0_mac", "wlan0-mac")):
                if b.get(key):
                    out.append((str(b[key]), f"<{nick}-{tag}>"))
    extra = WK / "private_terms.txt"
    if extra.exists():
        for ln in extra.read_text(encoding="utf-8").splitlines():
            if ln.strip() and not ln.startswith("#") and "\t" in ln:
                a, b = ln.split("\t", 1)
                out.append((a, b))
    # 長的先換，避免短字串先吃掉長字串的一部分
    return sorted(out, key=lambda t: -len(t[0]))


def words() -> list[tuple[str, str]]:
    """對外的通稱，長的先換。"""
    f = WK / "private_words.txt"
    if not f.exists():
        return []
    rows = [ln.split("	", 1) for ln in f.read_text(encoding="utf-8").splitlines() if "	" in ln and not ln.startswith("#")]
    return sorted(((a, b) for a, b in rows), key=lambda t: -len(t[0]))


def sanitize(text: str, tl: list[tuple[str, str]]) -> str:
    for a, b in tl:
        text = text.replace(a, b)
        text = text.replace(a.upper(), b)
    return text


def do_sync() -> int:
    tl = terms()
    if not tl:
        print("[ERR] 沒有遮蔽清單（boards.json／private_terms.txt），不複製")
        return 2
    pairs = [(PRJ / s, DOCS / d) for s, d in SOURCES]
    pairs += [(p, DOCS / "reports" / p.name) for p in sorted(PRJ.glob(REPORT_GLOB)) if not p.name.startswith(SKIP_REPORTS)]
    for src, dst in pairs:
        if not src.exists():
            print(f"[WARN] 沒有 {src}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        text = sanitize(src.read_text(encoding="utf-8"), tl)
        for a, b in words():
            text = text.replace(a, b)
        head = f"<!-- 快照：{src.relative_to(PRJ).as_posix()}（原檔在專案根目錄；板子識別資料已遮蔽） -->\n"
        dst.write_text(head + text, encoding="utf-8", newline="\n")
        print(f"  {src.relative_to(PRJ).as_posix()} -> docs/{dst.relative_to(DOCS).as_posix()}")
    return 0


def do_check() -> int:
    tl = terms()
    r = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=WK,
                       capture_output=True, text=True, encoding="utf-8", check=False)
    if r.returncode != 0:
        print(f"[ERR] git ls-files 失敗：{r.stderr.strip()}")
        return 2
    bad = 0
    for rel in r.stdout.splitlines():
        p = WK / rel
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        low = text.lower()
        for a, _b in tl:
            if a.lower() in low:
                print(f"[敏感] {rel}：含有 {_b} 的原值")
                bad += 1
    print(f"檢查 {len(r.stdout.splitlines())} 個檔案，發現 {bad} 處")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    return do_check() if a.check else do_sync()


if __name__ == "__main__":
    raise SystemExit(main())
