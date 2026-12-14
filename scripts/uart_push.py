# wk_claude/scripts/uart_push.py
"""透過串口 shell（Android console）以 base64 文字傳檔到板子，傳完以 sha256 驗證。

流程：送 `base64 -d > REMOTE` → 逐行送 base64（依鮑率節流）→ Ctrl-D 結束 → `sha256sum REMOTE` 比對。
只寫入板子上的 REMOTE 檔（預設 /data/local/tmp/），不碰任何區塊裝置。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import re
import sys
import time
from pathlib import Path

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

# Android 的 console:/ # 或 Debian 的 root@gzpeite:/# 都算
PROMPT_RE = re.compile(rb"(console:|root@)[^\r\n]*# $")


class Console:
    def __init__(self, ser: serial.Serial, log: io.BufferedWriter) -> None:
        self.ser = ser
        self.log = log
        self.buf = b""

    def drain(self) -> bytes:
        n = self.ser.in_waiting
        data = self.ser.read(n) if n else b""
        if data:
            self.log.write(data)
            self.buf = (self.buf + data)[-65536:]
        return data

    def wait_prompt(self, timeout: float) -> bool:
        if PROMPT_RE.search(self.buf):
            return True
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            chunk = self.ser.read(self.ser.in_waiting or 1)
            if chunk:
                self.log.write(chunk)
                self.buf = (self.buf + chunk)[-65536:]
                if PROMPT_RE.search(self.buf):
                    return True
        return False

    def run(self, cmd: str, timeout: float = 10.0) -> str:
        self.buf = b""
        self.ser.write((cmd + "\r").encode("utf-8"))
        ok = self.wait_prompt(timeout)
        text = self.buf.decode("utf-8", errors="replace")
        if not ok:
            raise TimeoutError(f"等不到提示字元: {cmd!r}\n{text[-500:]}")
        return text


def push(con: Console, local: Path, remote: str, line_len: int, baud: int, gap: float) -> bool:
    data = local.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    # Rockchip FIQ debugger 只要在 RX 看到連續 'f','i','q' 就切進 debugger 模式，
    # 所以傳輸時把 'q' 換成 '_'（不在 base64 字母表內），板子端用 tr 還原。
    b64 = base64.b64encode(data).decode("ascii").replace("q", "_")
    lines = [b64[i:i + line_len] for i in range(0, len(b64), line_len)]
    print(f"[PUSH] {local.name} {len(data)} B -> {remote} ({len(lines)} 行 x {line_len})  sha256={digest}")

    con.run(f"rm -f {remote}")
    con.buf = b""
    if "fiq" in remote:
        raise ValueError("遠端路徑不可含 'fiq'")
    # tr 不會因 '=' 結束，一律以 Ctrl-D 送 EOF
    con.ser.write(f"tr '_' 'q' | base64 -d > {remote}\r".encode("ascii"))
    time.sleep(0.5)
    con.drain()
    t0 = time.monotonic()
    char_time = 10.0 / baud
    for idx, line in enumerate(lines, 1):
        payload = (line + "\r").encode("ascii")
        con.ser.write(payload)
        con.ser.flush()
        time.sleep(len(payload) * char_time * 0.1 + gap)
        con.drain()
        if idx % 100 == 0 or idx == len(lines):
            el = time.monotonic() - t0
            done = sum(len(x) for x in lines[:idx])
            print(f"  {idx}/{len(lines)} 行, {done / 1024:.0f} KiB b64, {el:.0f}s, {done / max(el, 1e-6) / 1024:.1f} KiB/s")
    # toybox base64 -d 遇到 '=' 填充會自行結束；只有沒填充時才需要 Ctrl-D 送 EOF
    if not con.wait_prompt(2.0):
        con.ser.write(b"\x04")
        if not con.wait_prompt(30):
            print("[ERR] Ctrl-D 後等不到提示字元", file=sys.stderr)
            return False
    out = con.run(f"sha256sum {remote}", timeout=30)
    m = re.search(r"\b([0-9a-f]{64})\b", out)
    remote_digest = m.group(1) if m else "?"
    ok = remote_digest == digest
    print(f"[{'OK' if ok else 'MISMATCH'}] remote sha256={remote_digest}")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--port", default="COM4")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--remote-dir", default="/data/local/tmp")
    parser.add_argument("--line-len", type=int, default=1024)
    parser.add_argument("--gap", type=float, default=0.005, help="每行額外間隔秒數")
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--log", type=Path,
                        default=Path(__file__).resolve().parent.parent / "logs" / f"{time.strftime('%Y%m%d_%H%M%S')}_uart_push.bin")
    args = parser.parse_args()

    args.log.parent.mkdir(parents=True, exist_ok=True)
    try:
        ser = serial.serial_for_url(args.port, baudrate=args.baud, timeout=0.05, write_timeout=30)
    except serial.SerialException as exc:
        print(f"[ERR] 無法開啟 {args.port}: {exc}", file=sys.stderr)
        return 2
    try:
        ser.set_buffer_size(rx_size=1 << 20, tx_size=1 << 16)
    except (AttributeError, serial.SerialException):
        pass

    all_ok = True
    with ser, args.log.open("wb") as log:
        con = Console(ser, log)
        ser.write(b"\r")
        if not con.wait_prompt(5):
            print("[ERR] 板子沒有回應 shell 提示字元", file=sys.stderr)
            return 3
        for f in args.files:
            remote = f"{args.remote_dir}/{f.name}"
            for attempt in range(1, args.retries + 2):
                try:
                    if push(con, f, remote, args.line_len, args.baud, args.gap):
                        break
                except (TimeoutError, serial.SerialException) as exc:
                    print(f"[ERR] 第 {attempt} 次失敗: {exc}", file=sys.stderr)
                    if b"debug>" in con.buf:
                        ser.write(b"console\r")  # 從 FIQ debugger 模式切回 console
                        time.sleep(1)
                    ser.write(b"\x03\r")
                    time.sleep(1)
                    con.drain()
                print(f"[RETRY] {f.name} 第 {attempt} 次未通過")
            else:
                all_ok = False
    print(f"[INFO] log: {args.log}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
