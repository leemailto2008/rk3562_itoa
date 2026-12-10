# wk_claude/scripts/wait_card_level.py
"""等 rkb1 上的 sd_card_level.sh 跑完，把結果收回電腦並印出摘要。

經 Type-C adb 每隔一段時間看 /dev/shm/card_level.txt 的最後一行，看到 CARD_LEVEL_DONE 就收檔。
只讀板子上的檔案，不改任何設定。板子沒回應時繼續等，到時限為止。
若 adb shell 連續 3 次因 Input/output error 起不來（卡掉了、rootfs 讀不到），立刻停等，用 adb pull 收檔，exit code 5。

用法：python wait_card_level.py <輸出檔> [--label 3號卡第7級] [--every 30] [--limit 2700]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from boardreg import board_serial  # noqa: E402  (boards.json，不進 git)

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
ADB = ROOT / "tmp" / "adb_tools" / "adb" / "adb.exe"
RKB1 = board_serial("rkb1")
BOARD = {"name": "rkb1", "serial": RKB1}   # --board 會換掉


RESULT = "/dev/shm/card_level.txt"


LOST_MARK = "Input/output error"   # adb shell 的 /bin/bash exec 失敗：卡上的 rootfs 讀不到了
LAST_ERR = {"text": ""}


def adb(cmd: str, timeout: float = 40) -> str:
    try:
        r = subprocess.run([str(ADB), "-s", BOARD["serial"], "shell", cmd], capture_output=True, timeout=timeout, check=False)
        LAST_ERR["text"] = r.stderr.decode("utf-8", "replace")
        return r.stdout.decode("utf-8", "replace").replace("\r", "")
    except (OSError, subprocess.TimeoutExpired) as e:
        LAST_ERR["text"] = str(e)
        return f"[adb] {e}"


def adb_pull_text(src: str) -> str:
    """不經 shell（adb sync）把板子上的檔案拉回來；rootfs 掛掉時 /dev/shm 的檔案還拿得到。"""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        dst = Path(d) / "pulled.txt"
        try:
            subprocess.run([str(ADB), "-s", BOARD["serial"], "pull", src, str(dst)], capture_output=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"[adb pull] {e}"
        if not dst.exists():
            return ""
        return dst.read_text(encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", default="rkb1", help="boards.json 的暱稱：rkb1 或 rkb2")
    ap.add_argument("out", type=Path)
    ap.add_argument("--label", default="")
    ap.add_argument("--every", type=int, default=30)
    ap.add_argument("--limit", type=int, default=2700, help="最多等幾秒")
    ap.add_argument("--remote", default=RESULT, help="板子上的結果檔")
    ap.add_argument("--done-line", default="CARD_LEVEL_DONE", help="結果檔最後一行出現這個字串就算跑完")
    ap.add_argument("--via-url", default="", help="結果檔不在 adb 這塊板子上：在 --board 那塊板子上用 wget 抓這個 URL（例如 rkb2 經 LAN 由 rkb1 轉）")
    args = ap.parse_args()
    BOARD.update(name=args.board, serial=board_serial(args.board))
    src, pre = args.remote, ""
    if args.via_url:
        src = f"/dev/shm/via_{args.out.stem}.txt"
        pre = f"wget -q -T 15 -O {src}.new '{args.via_url}' && mv {src}.new {src}; "
    t0 = time.time()
    done = False
    lost = 0
    last_sections = -1
    while time.time() - t0 < args.limit:
        tail = adb(f"{pre}tail -n 1 {src}; grep -c '^===' {src}").strip().split("\n")
        if LOST_MARK in LAST_ERR["text"]:
            lost += 1
            if lost >= 3:
                print(f"[{datetime.now():%H:%M:%S}] [LOST] adb shell 連續 3 次 exec 失敗（{LAST_ERR['text'].strip()[:80]}）："
                      "卡上的 rootfs 讀不到了，不再等；改用 adb pull 收檔")
                break
            time.sleep(args.every)
            continue
        lost = 0
        if tail and tail[0].strip() == args.done_line:
            done = True
            break
        sections = tail[-1].strip() if tail else "?"
        if sections != last_sections:
            print(f"[{datetime.now():%H:%M:%S}] 進行中，已有 {sections} 個段落；最後一行：{tail[0][:90] if tail else ''}")
            last_sections = sections
        time.sleep(args.every)
    state = "跑完了" if done else ("卡掉了，沒跑完" if lost >= 3 else "等到時限，還沒跑完")
    print(f"[{datetime.now():%H:%M:%S}] {state}，用了 {int(time.time() - t0)} 秒")
    if lost >= 3 and not pre:
        raw = adb_pull_text(src)
        text = "".join(f"@@R {ln}\n" for ln in raw.splitlines())
    else:
        text = adb(f"{pre}sed 's/^/@@R /' {src}", 90)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"[collect] {args.out} {len(text.splitlines())} 行")
    r = subprocess.run([sys.executable, str(Path(__file__).with_name("card_char_summary.py")), str(args.out), "--label", args.label or args.out.name],
                       capture_output=True, check=False)
    print(r.stdout.decode("utf-8", "replace"))
    return 0 if done else (5 if lost >= 3 else 2)


if __name__ == "__main__":
    raise SystemExit(main())
