# wk_claude/scripts/card_char_summary.py
"""把 cmds/card_characterize.txt 的輸出整理成每張卡的摘要。

輸入是 serial_run.py（或 adb）存下來的輸出檔，結果行以 @@R 開頭。
每個「=== ...」段落是一次 sd_phase_sweep.sh；這支把每個取樣點換算成相對 0° 的時間（ns），
同一個點重複幾次就列出幾次的結果，並找出失敗區（資料轉換區）的起點與終點。

換算：時間 = 度數 / 360 × 週期 + 延遲格數 × 0.05 ns（延遲格實測每格約 50 ps，見 doc/sd_phase_sweep.md）。
用法：python card_char_summary.py <輸出檔> [--label 2號卡]
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
RTW = re.compile(r"\r*\n?\[\s*\d+\.\d{6}\] RTW:[^\r\n]*\r*\n")
ROW = re.compile(r"^(\d+)\s+(\d+)\s+(0x[0-9a-f]+)\s+(PASS|FAIL)\s+(PASS|FAIL|-)\s+(YES|no)\s+(\d+)\s+(\d+)\s+(\d+)\s+(.*)$")
MHZ = re.compile(r"(\d+(?:\.\d+)?)\s*MHz")
NS_PER_ELEMENT = 0.05


@dataclass
class Point:
    deg: int
    delay: int
    results: list[bool] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class Section:
    title: str
    mhz: float | None
    points: dict[tuple[int, int], Point] = field(default_factory=dict)
    other: list[str] = field(default_factory=list)


def load(path: Path) -> list[str]:
    text = path.read_bytes().decode("utf-8", "replace")
    text = RTW.sub("", ANSI.sub("", text)).replace("\r", "")
    return [ln[3:].lstrip(" ") if ln[3:].startswith(" ") else ln[3:] for ln in text.split("\n") if ln.startswith("@@R")]


def parse(lines: list[str]) -> list[Section]:
    sections: list[Section] = []
    cur: Section | None = None
    for ln in lines:
        if ln.startswith("==="):
            m = MHZ.search(ln)
            cur = Section(ln.strip("= ").strip(), float(m.group(1)) if m else None)
            sections.append(cur)
            continue
        if cur is None:
            continue
        m = ROW.match(ln)
        if not m:
            if ln.strip() and not ln.startswith(("degree", "card=", "after:")):
                cur.other.append(ln)
            continue
        key = (int(m.group(1)), int(m.group(2)))
        pt = cur.points.setdefault(key, Point(*key))
        pt.results.append(m.group(4) == "PASS" and m.group(5) == "PASS")
        err = m.group(10).strip()
        if err and err != "-| -":
            pt.errors.append(err)
    return sections


def ns_of(pt: Point, mhz: float) -> float:
    return pt.deg / 360.0 * (1000.0 / mhz) + pt.delay * NS_PER_ELEMENT


def report(sec: Section) -> None:
    print(f"\n## {sec.title}")
    if not sec.points:
        for ln in sec.other:
            print(f"  {ln[:200]}")
        return
    mhz = sec.mhz or 50.0
    pts = sorted(sec.points.values(), key=lambda p: ns_of(p, mhz))
    for ln in sec.other:   # 腳本自己下的判定（WINDOW、FREQ、PRECHECK、LEVEL）照原樣列出
        print(f"  · {ln[:230]}")
    print(f"  {'度數':>4} {'延遲格':>4} {'時間 ns':>8}  結果（每次重複一個字，P 通過 F 失敗）  錯誤種類")
    for p in pts:
        marks = "".join("P" if r else "F" for r in p.results)
        errs = "; ".join(sorted(set(p.errors)))[:90]
        print(f"  {p.deg:>5} {p.delay:>6} {ns_of(p, mhz):>9.2f}  {marks:<8} {errs}")
    n = len(pts)
    ok = [all(p.results) for p in pts]
    solid = [p for p in pts if not any(p.results)]
    mixed = [p for p in pts if any(p.results) and not all(p.results)]
    if all(ok):
        print(f"  => 這一段 {n} 點都通過")
        return
    if not any(ok):
        print(f"  => 這一段 {n} 點全部失敗（每次都失敗 {len(solid)} 點、時過時不過 {len(mixed)} 點）")
        return
    # 取樣點在時間上是繞一圈的（一個週期之後回到 0°），所以把點排成環：
    # 最長的一段連續通過之外的部分就是失敗區，這樣失敗區繞過 0° 也找得到。
    best_len, best_start = 0, 0
    for s in range(n):
        if ok[s] and not ok[(s - 1) % n]:
            run = 0
            while run < n and ok[(s + run) % n]:
                run += 1
            if run > best_len:
                best_len, best_start = run, s
    a, b = (best_start + best_len) % n, (best_start - 1) % n   # 失敗區的第一點、最後一點
    region = [(a + k) % n for k in range((b - a) % n + 1)]
    lo, hi = ns_of(pts[a], mhz), ns_of(pts[b], mhz)
    period = 1000.0 / mhz
    wrap = f"（繞過 0°，終點也可寫成 {hi:.2f} ns，起點是 {lo - period:.2f} ns）" if hi < lo else ""
    nfail = sum(1 for i in region if not ok[i])
    print(f"  => 失敗區：{lo:.2f} 到 {hi:.2f} ns{wrap}（失敗 {nfail} 點，全部 {n} 點中每次都失敗 {len(solid)} 點、時過時不過 {len(mixed)} 點）")
    print(f"     失敗區之前最後一個通過的點：{ns_of(pts[(a - 1) % n], mhz):.2f} ns；之後第一個通過的點：{ns_of(pts[(b + 1) % n], mhz):.2f} ns")
    inside = [i for i in region if ok[i]]
    if inside:
        where = "、".join(f"{ns_of(pts[i], mhz):.2f}" for i in inside)
        print(f"     注意：失敗區中間有通過的點（{where} ns），失敗的點不連續")
    if a == 0 or b == n - 1:
        print("     注意：失敗區碰到這次掃描範圍的頭或尾。範圍沒有涵蓋整個週期時，上面的「之前／之後」要對照實際掃的範圍看")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("path", type=Path)
    ap.add_argument("--label", default="", help="這張卡的代號，印在開頭")
    args = ap.parse_args()
    try:
        lines = load(args.path)
    except OSError as e:
        print(f"[ERR] 讀不到 {args.path}: {e}", file=sys.stderr)
        return 1
    sections = parse(lines)
    if not sections:
        print("[ERR] 檔案裡沒有 @@R === 開頭的段落", file=sys.stderr)
        return 1
    print(f"# {args.label or args.path.name}")
    for sec in sections:
        report(sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
