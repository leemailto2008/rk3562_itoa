# wk_claude/scripts/uboot_sd_erase_uboot.py
"""在 TF 卡的 U-Boot `=>` 清除 TF 卡上的 U-Boot 區（LBA 0x4000 起 0x2000 sectors = 4 MiB），然後 reset。

用途：讓 SPL 在 TF 卡找不到 U-Boot FIT，退回 eMMC 開原廠 Android（卡不離板）。
防呆：同一連線中先 `mmc dev 1` + `mmc info`，必須同時符合
      Device: mmc@ff880000、Name: SD32G、Capacity: 29.7 GiB，才送出 `mmc erase`。
已經過 Andrew 2026-12-07 確認（AskUserQuestion：「同意，執行」）。
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROMPT = b"=> "
EXPECT = [rb"Device: mmc@ff880000", rb"Name: SD32G", rb"Capacity: 29\.7 GiB", rb"SD version"]
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


class Port:
    def __init__(self, port: str, log: Path) -> None:
        self.s = serial.serial_for_url(port, baudrate=115200, timeout=0.1)
        self.buf = bytearray()
        self.log = log.open("wb")

    def read_for(self, seconds: float) -> bytes:
        t0, out = time.monotonic(), bytearray()
        while time.monotonic() - t0 < seconds:
            d = self.s.read(4096)
            if d:
                out += d
                self.log.write(d)
                self.log.flush()
                sys.stdout.write(d.decode("utf-8", errors="replace"))
                sys.stdout.flush()
        return bytes(out)

    def cmd(self, line: str, timeout: float = 10.0) -> bytes:
        self.s.write(line.encode() + b"\r")
        t0, out = time.monotonic(), bytearray()
        while time.monotonic() - t0 < timeout:
            out += self.read_for(0.2)
            if out.rstrip().endswith(PROMPT.rstrip()) and line.encode() in out:
                return bytes(out)
        raise TimeoutError(f"等不到 '=>'：{line}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", default="COM4")
    ap.add_argument("--boot-seconds", type=float, default=90.0)
    args = ap.parse_args()
    log = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_uboot_sd_erase_uboot_COM4.log"
    p = Port(args.port, log)
    print(f"[INFO] log -> {log}")

    p.s.write(b"\x03")
    p.read_for(0.5)
    p.cmd("")
    p.cmd("mmc dev 1")
    info = p.cmd("mmc info")
    missing = [e.decode() for e in EXPECT if not re.search(e, info)]
    if missing:
        print(f"\n[ERR] mmc 1 身分不符，不清除：缺 {missing}")
        return 1
    print("\n[OK] mmc 1 = TF 卡 SD32G 29.7 GiB (ff880000)，執行清除")
    out = p.cmd("mmc erase 0x4000 0x2000", timeout=60)
    if b"OK" not in out:
        print("\n[ERR] mmc erase 沒有回報 OK，停止（不 reset）")
        return 1
    # 讀回兩份 FIT 位置的開頭，確認 FIT magic (d00dfeed) 已不存在
    chk = p.cmd("mmc read ${scriptaddr} 0x4000 1 && md.l ${scriptaddr} 4 && mmc read ${scriptaddr} 0x5000 1 && md.l ${scriptaddr} 4")
    if chk.count(b"read: OK") != 2:
        print("\n[ERR] 讀回失敗，無法確認清除結果，停止（不 reset）")
        return 1
    if b"edfe0dd0" in chk or b"d00dfeed" in chk:
        print("\n[ERR] 讀回仍看到 FIT magic，停止（不 reset）")
        return 1
    print("\n[OK] 0x4000 / 0x5000 已無 FIT magic，reset")
    p.s.write(b"reset\r")
    p.read_for(args.boot_seconds)
    print(f"\n[INFO] 完成，log = {log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
