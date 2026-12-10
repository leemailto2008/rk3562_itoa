# wk_claude/scripts/rkb_wifi_link_echotest.py
"""rkb_wifi_link.py 的前置測試：用假字串驗證「關回顯輸入」在兩塊板子上都不會把內容漏到串口輸出。
只設定一個 shell 變數再清掉，不寫任何磁碟。"""
from __future__ import annotations

import io
import sys

from rkb_wifi_link import Console, serial_of

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DUMMY = "Zx7dummy0000"


def test(name: str, port: str, quiet_read: str) -> bool:
    c = Console(name, port, io.StringIO(), DUMMY)
    raw: list[bytes] = []
    real_read = c.s.read

    def tee(n: int) -> bytes:
        d = real_read(n)
        raw.append(d)
        return d

    c.s.read = tee  # type: ignore[method-assign]
    c.identify(serial_of(name))
    c.put_secret(quiet_read)
    out = c.run('[ "$P" = "' + DUMMY[:3] + '""' + DUMMY[3:] + '" ] && echo "MATCH_""YES"; unset P; echo "AFTER=${#P}"')
    leaked = DUMMY.encode() in b"".join(raw)
    ok = "MATCH_YES" in out and "AFTER=0" in out and not leaked
    print(f"\n[{'OK' if ok else 'FAIL'}] {name}: 內容相符={'MATCH_YES' in out} 已清除={'AFTER=0' in out} 漏到串口={leaked}")
    return ok


def main() -> int:
    a = test("rkb1", "socket://127.0.0.1:7000", "IFS= read -rs P")
    b = test("rkb2", "COM17", "stty -echo; IFS= read -r P; stty echo")
    return 0 if a and b else 1


if __name__ == "__main__":
    raise SystemExit(main())
