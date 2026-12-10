# wk_claude/scripts/uart_run.py
"""逐條執行指令檔（每條等 shell 提示字元回來才送下一條），輸出存 wk_claude/logs/。

指令檔格式：每行一條；`#` 開頭為註解；行尾可加 `  ##timeout=N` 指定該條逾時秒數。
遇到輸出含 STOP_MARK（預設 GUARD_FAIL）立即中止後續指令。
"""
from __future__ import annotations

import argparse
import io
import re
import sys
import time
from pathlib import Path

import serial

sys.path.insert(0, str(Path(__file__).resolve().parent))
from uart_push import Console  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

TIMEOUT_RE = re.compile(r"\s+##timeout=(\d+)\s*$")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cmd_file", type=Path)
    parser.add_argument("--port", default="COM4")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--stop-mark", default="GUARD_FAIL")
    parser.add_argument("--tag", default="run")
    args = parser.parse_args()

    cmds: list[tuple[str, float]] = []
    for ln in args.cmd_file.read_text(encoding="utf-8").splitlines():
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        m = TIMEOUT_RE.search(ln)
        cmds.append((TIMEOUT_RE.sub("", ln), float(m.group(1)) if m else args.timeout))
    for c, _ in cmds:
        if "fiq" in c.lower():
            print(f"[ERR] 指令含 'fiq'，會觸發 FIQ debugger：{c}", file=sys.stderr)
            return 2

    log_path = Path(__file__).resolve().parent.parent / "logs" / f"{time.strftime('%Y%m%d_%H%M%S')}_{args.tag}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        ser = serial.serial_for_url(args.port, baudrate=args.baud, timeout=0.05)
    except serial.SerialException as exc:
        print(f"[ERR] 無法開啟 {args.port}: {exc}", file=sys.stderr)
        return 2
    rc = 0
    with ser, log_path.open("wb") as log:
        con = Console(ser, log)
        ser.write(b"\r")
        if not con.wait_prompt(5):
            print("[ERR] 板子沒有回應 shell 提示字元", file=sys.stderr)
            return 3
        for cmd, tmo in cmds:
            try:
                out = con.run(cmd, timeout=tmo)
            except TimeoutError as exc:
                print(f"[ERR] {exc}", file=sys.stderr)
                rc = 4
                break
            text = out.replace("\r", "")
            print(text.rstrip())
            # 只看指令回顯以外、整行等於 STOP_MARK 的輸出，避免回顯中的字串誤判
            if args.stop_mark and any(ln.strip() == args.stop_mark for ln in text.split("\n")[1:]):
                print(f"[STOP] 偵測到 {args.stop_mark}，中止後續指令", file=sys.stderr)
                rc = 5
                break
    print(f"[INFO] log: {log_path}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
