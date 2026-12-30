# wk_claude/scripts/boardreg.py
"""板子暱稱登記表（boards.json）的共用查詢。

boards.json 放在 wk_claude/ 根目錄，內含 CPU serial、MAC、eMMC CID，不進 git（.gitignore）。
格式見 boards.example.json；用 scripts/board_id.py --register <暱稱> 登記。
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "boards.json"


def load() -> list[dict]:
    """讀登記表；沒有檔案時給清楚的錯誤訊息。"""
    if not REGISTRY.exists():
        raise SystemExit(f"[ERR] 找不到 {REGISTRY}；照 boards.example.json 建一份，或用 board_id.py --register 登記")
    return json.loads(REGISTRY.read_text(encoding="utf-8"))["boards"]


def board_serial(nick: str) -> str:
    """暱稱 -> cpu serial（也是 adb serial）。"""
    for b in load():
        if b["nickname"] == nick:
            return str(b["cpu_serial"])
    raise SystemExit(f"[ERR] boards.json 沒有 {nick}")


def card_name() -> str:
    """自製卡在 /sys/block/mmcblkN/device/name 回報的名稱，放在 boards.json 的 card_name（不進 git）。"""
    load()
    name = str(json.loads(REGISTRY.read_text(encoding="utf-8")).get("card_name", ""))
    if not name:
        raise SystemExit("[ERR] boards.json 沒有 card_name（卡回報的名稱）")
    return name


def board_nick(serial: str) -> str | None:
    """cpu serial -> 暱稱；沒登記回 None。"""
    for b in load():
        if b.get("cpu_serial") == serial:
            return str(b["nickname"])
    return None
