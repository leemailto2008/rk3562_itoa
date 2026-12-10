# wk_claude/scripts/sweep_show.py
"""從 serial_run.py 的輸出檔裡取出帶前綴的結果行。

串口 console 上，kernel 訊息（主要是 WiFi 驅動的 RTW: 行）會插進指令輸出的行中間。
這支先把終端機控制碼和 RTW 行拿掉，再印出指定前綴（預設 @@R）開頭的行，以及 serial_run 自己的 [INFO]/[ERR] 行。

用法：python sweep_show.py <serial_run 的輸出檔> [前綴]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
RTW = re.compile(r"\r*\n?\[\s*\d+\.\d{6}\] RTW:[^\r\n]*\r*\n")


def main() -> int:
    path = Path(sys.argv[1])
    prefix = sys.argv[2] if len(sys.argv) > 2 else "@@R"
    text = path.read_bytes().decode("utf-8", "replace")
    text = RTW.sub("", ANSI.sub("", text)).replace("\r", "")
    for ln in text.split("\n"):
        if ln.startswith(prefix):
            print(ln[len(prefix):].lstrip(" ") if ln[len(prefix):].startswith(" ") else ln[len(prefix):])
        elif "[ERR]" in ln or "板端 exit code" in ln or "Traceback" in ln:
            print(ln[:200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
