# wk_claude/scripts/uart_capture.py
"""擷取串口 (UART) 輸出至 wk_claude/logs/，同時存原始位元組 (.bin) 與加時間戳的文字 (.log)。"""
from __future__ import annotations

import argparse
import io
import sys
import time
from datetime import datetime
import re
from pathlib import Path

import serial

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)

DEFAULT_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


def capture(port: str, baud: int, seconds: float, tag: str, log_dir: Path, send: str | None,
            cmds: list[str], cmd_delay: float) -> int:
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    port_label = re.sub(r"[^A-Za-z0-9]+", "_", port.replace("socket://", "tcp_")).strip("_")
    base = log_dir / f"{stamp}_{tag}_{port_label}_{baud}"
    raw_path, txt_path = base.with_suffix(".bin"), base.with_suffix(".log")
    try:
        ser = serial.serial_for_url(port, baudrate=baud, bytesize=8, parity="N", stopbits=1, timeout=0.2,
                            xonxoff=False, rtscts=False, dsrdtr=False)
    except serial.SerialException as exc:
        print(f"[ERR] 無法開啟 {port}: {exc}", file=sys.stderr)
        return 2

    print(f"[INFO] {port} @ {baud} 8N1，擷取 {seconds:.0f}s -> {txt_path}")
    t0 = time.monotonic()
    total = 0
    line_buf = b""
    try:
        with ser, raw_path.open("wb") as raw, txt_path.open("w", encoding="utf-8") as txt:
            if send is not None:
                ser.write(send.encode("utf-8").decode("unicode_escape").encode("latin-1"))
            pending = list(cmds)
            next_cmd_at = time.monotonic() + 0.5
            while pending or time.monotonic() - t0 < seconds:
                if pending and time.monotonic() >= next_cmd_at:
                    ser.write((pending.pop(0) + "\r").encode("utf-8"))
                    next_cmd_at = time.monotonic() + cmd_delay
                    if not pending:
                        # 最後一條指令送出後，至少再收 cmd_delay 秒
                        seconds = max(seconds, time.monotonic() - t0 + cmd_delay)
                chunk = ser.read(4096)
                if not chunk:
                    continue
                total += len(chunk)
                raw.write(chunk)
                raw.flush()
                line_buf += chunk
                while b"\n" in line_buf:
                    line, line_buf = line_buf.split(b"\n", 1)
                    text = line.rstrip(b"\r").decode("utf-8", errors="replace")
                    stamped = f"[{time.monotonic() - t0:8.3f}] {text}"
                    print(stamped)
                    txt.write(stamped + "\n")
                    txt.flush()
            if line_buf:
                text = line_buf.decode("utf-8", errors="replace")
                stamped = f"[{time.monotonic() - t0:8.3f}] {text}"
                print(stamped)
                txt.write(stamped + "\n")
    except serial.SerialException as exc:
        print(f"[ERR] 讀取中斷: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("[INFO] 使用者中斷")
    print(f"[INFO] 結束，共收到 {total} bytes；raw={raw_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM4")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--seconds", type=float, default=120.0)
    parser.add_argument("--tag", default="capture", help="檔名標籤，例如 baseline_nocard")
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR)
    parser.add_argument("--send", default=None, help="開啟後送出的字串（支援 \\r \\n \\x03 跳脫）")
    parser.add_argument("--cmd", action="append", default=[], help="依序送出的 shell 指令（可重複）")
    parser.add_argument("--cmd-file", type=Path, default=None, help="每行一條指令的檔案（# 開頭為註解）")
    parser.add_argument("--cmd-delay", type=float, default=1.5, help="每條指令間隔秒數")
    args = parser.parse_args()
    cmds: list[str] = list(args.cmd)
    if args.cmd_file is not None:
        try:
            lines = args.cmd_file.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            print(f"[ERR] 無法讀取 {args.cmd_file}: {exc}", file=sys.stderr)
            return 2
        cmds += [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    return capture(args.port, args.baud, args.seconds, args.tag, args.log_dir, args.send,
                   cmds, args.cmd_delay)


if __name__ == "__main__":
    raise SystemExit(main())
