# wk_claude/scripts/adb_stream_write.py
"""經 USB adb 把 .img.gz 串流給板上 rk_sdwrite.sh（--img - --gz），直接寫入 TF 卡，不在板上落地。

傳輸方式（2026-12-07 實測，見 adb_pipe_test*.py）：
  - `adb shell -T` stdin：Windows adb 以文字模式讀，遇 0x1A 截斷 → 不可用
  - `adb exec-in`：板端 stdin 是 /dev/pts（PTY），gunzip 拒讀 TTY，且收尾時 EIO → 不可用
  - `adb forward` + 板上 `sleep | nc -l -p PORT`（nc 的 stdin 要一直開著）→ 二進位安全，約 36 MiB/s(gz) ✔
板端：nohup sh -c 'sleep 86399 | nc -l -p PORT | sh rk_sdwrite.sh write ... --img - --gz > /dev/rk/write.log 2>&1'
主機端：socket 連 127.0.0.1:PORT 送出 gz（顯示進度），送完 shutdown，之後輪詢 write.log 直到 RC=。
寫卡目標的防呆（控制器 ff880000、type=SD、--confirm 字串）全部在 rk_sdwrite.sh 內檢查。
"""
from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TextIO

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
REMOTE_LOG = "/dev/rk/write.log"
SLEEP_TAG = "sleep 86399"


def parse_manifest(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def emit(lf: TextIO, msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    lf.write(line + "\n")
    lf.flush()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--adb", type=Path, required=True)
    ap.add_argument("--serial", required=True)
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--confirm", required=True, help="例如 SD32G:62333952（經 Andrew 確認）")
    ap.add_argument("--remote-tool", default="/dev/rk/rk_sdwrite.sh")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--sd-block", default="mmcblk0", help="只用來顯示寫入進度（/sys/block/<x>/stat）")
    ap.add_argument("--finish-timeout", type=float, default=1800.0)
    args = ap.parse_args()

    def adb(*a: str) -> str:
        r = subprocess.run([str(args.adb), "-s", args.serial, *a], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        return r.stdout

    man = parse_manifest(args.manifest)
    gz = args.manifest.parent / man["gz"]
    gz_bytes = int(man["gz_bytes"])
    img_bytes = int(man["image_bytes"])
    if gz.stat().st_size != gz_bytes:
        print(f"[ERR] {gz} 大小 {gz.stat().st_size} 與 manifest {gz_bytes} 不符")
        return 1
    inner = (f"{SLEEP_TAG} | nc -l -p {args.port} 2>/dev/rk/nc.err | sh {args.remote_tool} write "
             f"--confirm {args.confirm} --img - --gz --bytes {img_bytes} --sha256 {man['image_sha256']} "
             f"> {REMOTE_LOG} 2>&1; echo RC=$? >> {REMOTE_LOG}")
    remote = f"nohup sh -c '{inner}' >/dev/null 2>&1 </dev/null &"
    log = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_stage2_adb_nc_write.log"

    def sectors_written() -> int:
        f = adb("shell", f"cat /sys/block/{args.sd_block}/stat").split()
        return int(f[6]) if len(f) > 6 else -1

    ok = False
    with log.open("w", encoding="utf-8") as lf:
        emit(lf, f"log -> {log}")
        emit(lf, f"remote: {remote}")
        adb("shell", f"rm -f {REMOTE_LOG} /dev/rk/nc.err /dev/rk/t4_*")
        adb("forward", f"tcp:{args.port}", f"tcp:{args.port}")
        w0 = sectors_written()
        adb("shell", "-T", remote)
        time.sleep(3)
        emit(lf, "板端 log（開頭）: " + adb("shell", f"cat {REMOTE_LOG} 2>/dev/null").strip().replace("\n", " / "))
        t0 = time.monotonic()
        sent, next_pct = 0, 5
        try:
            with socket.create_connection(("127.0.0.1", args.port), timeout=120) as s, gz.open("rb") as src:
                while chunk := src.read(1 << 20):
                    s.sendall(chunk)
                    sent += len(chunk)
                    pct = sent * 100 // gz_bytes
                    if pct >= next_pct:
                        dt = time.monotonic() - t0
                        w = sectors_written()
                        emit(lf, f"已送出 gz {pct:3d}%  {sent >> 20} MiB  {sent / dt / 2**20:.1f} MiB/s  "
                                 f"SD 已寫 {((w - w0) * 512) >> 20} MiB  {dt:.0f}s")
                        next_pct = pct + 5
                s.shutdown(socket.SHUT_WR)
                while s.recv(65536):
                    pass
        except (OSError, TimeoutError) as e:
            emit(lf, f"[ERR] 傳送中斷：{e}（已送 {sent} B / {gz_bytes} B）")
        emit(lf, f"傳送結束，送出 {sent} B，{time.monotonic() - t0:.0f}s；等待板端寫完與驗證")

        last = ""
        t1 = time.monotonic()
        while time.monotonic() - t1 < args.finish_timeout:
            text = adb("shell", f"cat {REMOTE_LOG} 2>/dev/null")
            if text != last:
                for line in text[len(last):].splitlines():
                    if line.strip():
                        emit(lf, f"board| {line}")
                last = text
            if "RC=" in text:
                break
            if "WRITE_DONE" in text or "[ERR]" in text:
                # pipeline 會一直等 sleep 結束才寫 RC=：工具已結束就收掉 sleep
                adb("shell", f"pkill -f '{SLEEP_TAG}'")
                time.sleep(2)
                continue
            w = sectors_written()
            emit(lf, f"SD 已寫入 {((w - w0) * 512) >> 20} MiB / {img_bytes >> 20} MiB")
            time.sleep(15)
        ok = "WRITE_DONE" in last and "RC=0" in last
        emit(lf, "nc.err: " + adb("shell", "cat /dev/rk/nc.err 2>/dev/null").strip())
        adb("shell", f"pkill -f '{SLEEP_TAG}'")
        adb("forward", "--remove", f"tcp:{args.port}")
        emit(lf, "結果：" + ("WRITE_DONE + VERIFY_OK" if ok else "未成功，請看 board| 行"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
