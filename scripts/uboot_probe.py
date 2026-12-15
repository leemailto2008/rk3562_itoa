# wk_claude/scripts/uboot_probe.py
"""重開機並在 U-Boot 停下（偵測 U-Boot banner 後連送 Ctrl+C），再逐條執行 U-Boot 指令檔。

- 觸發方式：--trigger 送一段文字（例如 Android shell 的 `reboot`）；或 --no-trigger 等待手動上電。
- 指令檔：每行一條；`#` 註解；行尾 `  ##timeout=N` 指定逾時。只建議放唯讀指令。
- 全程原始輸出存 wk_claude/logs/<時間>_<tag>.log
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

UBOOT_BANNER = re.compile(rb"\nU-Boot 20\d\d\.\d\d")
UBOOT_PROMPT = re.compile(rb"=> $")
TIMEOUT_RE = re.compile(r"\s+##timeout=(\d+)\s*$")


class Port:
    def __init__(self, ser: serial.Serial, log) -> None:
        self.ser = ser
        self.log = log
        self.buf = b""
        self.t0 = time.monotonic()

    def pump(self, echo: bool = True) -> bytes:
        data = self.ser.read(self.ser.in_waiting or 1)
        if data:
            self.log.write(data)
            self.log.flush()
            self.buf += data
            if echo:
                sys.stdout.write(data.decode("utf-8", errors="replace").replace("\r", ""))
        return data

    def wait(self, pattern: re.Pattern[bytes], timeout: float, since: int = 0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pattern.search(self.buf, since):
                return True
            self.pump()
        return bool(pattern.search(self.buf, since))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cmd_file", type=Path, nargs="?")
    parser.add_argument("--port", default="COM4")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--trigger", default="reboot", help="送出以觸發重開機的文字（空字串=不送）")
    parser.add_argument("--banner-timeout", type=float, default=120.0)
    parser.add_argument("--break-window", type=float, default=15.0, help="看到 banner 後連送 Ctrl+C 的最長秒數")
    parser.add_argument("--no-break", action="store_true", help="不攔截，純看自動開機流程")
    parser.add_argument("--tail", type=float, default=60.0, help="不攔截或指令結束後再收多久")
    parser.add_argument("--tag", default="uboot_probe")
    args = parser.parse_args()

    cmds: list[tuple[str, float]] = []
    if args.cmd_file:
        for ln in args.cmd_file.read_text(encoding="utf-8").splitlines():
            if ln.strip() and not ln.lstrip().startswith("#"):
                m = TIMEOUT_RE.search(ln)
                cmds.append((TIMEOUT_RE.sub("", ln), float(m.group(1)) if m else 15.0))

    log_path = Path(__file__).resolve().parent.parent / "logs" / f"{time.strftime('%Y%m%d_%H%M%S')}_{args.tag}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        ser = serial.serial_for_url(args.port, baudrate=args.baud, timeout=0.02)
    except serial.SerialException as exc:
        print(f"[ERR] 無法開啟 {args.port}: {exc}", file=sys.stderr)
        return 2

    rc = 0
    with ser, log_path.open("wb") as log:
        p = Port(ser, log)
        if args.trigger:
            ser.write(b"\r")
            time.sleep(0.3)
            ser.write(args.trigger.encode("utf-8") + b"\r")
        print(f"[INFO] 等待 U-Boot banner（{args.banner_timeout:.0f}s）... log={log_path}")
        if not p.wait(UBOOT_BANNER, args.banner_timeout):
            print("\n[ERR] 等不到 U-Boot banner", file=sys.stderr)
            return 3
        if args.no_break:
            end = time.monotonic() + args.tail
            while time.monotonic() < end:
                p.pump()
            print(f"\n[INFO] log: {log_path}")
            return 0

        mark = len(p.buf)
        end = time.monotonic() + args.break_window
        while time.monotonic() < end:
            ser.write(b"\x03")
            time.sleep(0.01)
            p.pump()
            if UBOOT_PROMPT.search(p.buf, mark) or b"=> " in p.buf[mark:]:
                break
        ser.write(b"\r")
        if not p.wait(UBOOT_PROMPT, 3.0, mark):
            print("\n[ERR] 沒有攔到 U-Boot 提示字元 =>", file=sys.stderr)
            end = time.monotonic() + args.tail
            while time.monotonic() < end:
                p.pump()
            print(f"\n[INFO] log: {log_path}")
            return 4
        time.sleep(0.3)
        p.pump()
        print("\n[INFO] 已停在 U-Boot =>")
        # 連送 Ctrl+C 之後，第一個指令的第一個字常被吃掉（12-15 實測 "md.l" 變成 "d.l"）：先送一次空行、等提示字元
        start = len(p.buf)
        ser.write(b"\r")
        p.wait(UBOOT_PROMPT, 2.0, start)
        time.sleep(0.2)
        p.pump()
        for cmd, tmo in cmds:
            start = len(p.buf)
            ser.write(cmd.encode("utf-8") + b"\r")
            if not p.wait(UBOOT_PROMPT, tmo, start + len(cmd)):
                print(f"\n[ERR] 指令逾時: {cmd}", file=sys.stderr)
                rc = 5
                break
    print(f"\n[INFO] log: {log_path}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
