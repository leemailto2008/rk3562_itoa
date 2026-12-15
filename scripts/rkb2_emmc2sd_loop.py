# wk_claude/scripts/rkb2_emmc2sd_loop.py
"""rkb2 在 Config7（eMMC 的 SPL 去讀 SD）下自動重開 N 輪，記錄每一輪 SD 卡走到哪一步（全程唯讀，不寫卡）。

每一輪：
  1. 從目前狀態觸發重開：Android／Debian 的 shell 送 `reboot`；U-Boot `=>` 送 `reset`；
     kernel 卡住沒有 shell 時，用 Rockchip FIQ debugger（送 `fiq` 進 debug> 再 `reboot`）。
  2. 看開機 log 分類：
     A  eMMC SPL 印 no card present → 開 eMMC Android
     B  載入卡上的 U-Boot，但 U-Boot 認不到卡（no card present／No bootdev）
     C  卡上的 kernel 起來，但 kernel 沒認到卡（等不到 rootfs）
     D  卡上的 Debian 開好（有 root shell）→ 跑唯讀檢查：ios、O_DIRECT 讀 256 MiB、mmc 錯誤數；
        第一次 D 時順便讀 cid／csd／scr／ocr／ssr
     X  其他／逾時
  3. 每輪一行寫進 log，最後印統計。

用法：
  python rkb2_emmc2sd_loop.py --card 卡1 --rounds 30             # 板子已開著，直接熱重開 30 輪
  python rkb2_emmc2sd_loop.py --card 卡3 --rounds 30 --swap      # 換卡用（12-16 起）：
      1) 先從串口讓 rkb2 正常關機，看到 "reboot: Power down" 才印「可以換卡」
      2) 等 Andrew 拔 12V → 換卡、壓到底 → 插回 12V（最多等 --power-wait 秒）
      3) 第 1 輪就是這次冷開機（不送 reboot），第 2 輪起熱重開
  python rkb2_emmc2sd_loop.py --shutdown-only                     # 只關機，不跑
  --cold-first：不關機，直接等下一次上電當第 1 輪（板子已經關好時用）
第一次 D 會記下卡上 /etc/rk_bootcard_info（made_at、image），用來確認插的是哪一張卡；
每次 D 都讀 SDMMC_CDETECT（0xFF880050 bit0，0=有卡，TRM Part1 p.1236）。
"""
from __future__ import annotations

import argparse
import re
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
ANDROID_PROMPT = re.compile(rb"console:/ [#$] ?$")
DEBIAN_PROMPT = re.compile(rb"root@gzpeite:[^\r\n]*# ?$")
UBOOT_PROMPT = re.compile(rb"=> ?$")


class Hub:
    def __init__(self, host: str, port: int) -> None:
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(0.2)
        self.buf = b""

    def read(self, secs: float) -> bytes:
        end = time.time() + secs
        got = b""
        while time.time() < end:
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            if not data:
                break
            got += data
        self.buf += got
        return got

    def send(self, text: str) -> None:
        self.sock.sendall(text.encode())

    def run(self, cmd: str, prompt: re.Pattern[bytes], timeout: float) -> str:
        start = len(self.buf)
        self.send(cmd + "\r")
        end = time.time() + timeout
        while time.time() < end:
            self.read(0.3)
            tail = self.buf[start:].rstrip(b" ")
            if prompt.search(tail) and len(tail) > len(cmd) + 2:
                break
        return self.buf[start:].decode("utf-8", "replace").replace("\r", "")


def current_state(hub: Hub, tries: int = 6) -> str:
    """送 Enter 看回來的是哪種提示字元；開機還沒完成時每 10 秒再試，最多 tries 次。"""
    for _ in range(tries):
        start = len(hub.buf)
        hub.send("\r")
        hub.read(1.5)
        reply = hub.buf[start:]
        if b"root@gzpeite:" in reply:
            return "debian"
        if b"console:/" in reply:
            return "android"
        if re.search(rb"(^|\n)=> ", reply):
            return "uboot"
        hub.read(8.5)
    return "unknown"


def trigger_reboot(hub: Hub, state: str) -> str:
    if state in ("debian", "android"):
        hub.send("sync; reboot\r")
        return "reboot"
    if state == "uboot":
        hub.send("reset\r")
        return "reset"
    # 沒有 shell（例如 kernel 等 rootfs）：FIQ debugger
    hub.send("\r")
    time.sleep(0.3)
    hub.send("fiq")
    hub.read(1.0)
    hub.send("\rreboot\r")
    return "fiq-reboot"


def classify(log: bytes) -> tuple[str, str]:
    t = log.decode("utf-8", "replace")
    card_uboot = "U-Boot 2017.09 (Nov 03 2026 - 20:22:37" in t
    card_kernel = "Linux version 5.10.209" in t
    if card_kernel:
        m = re.search(r"mmc1: new ([^\r\n]*card)", t)
        if "root@gzpeite:" in t or "gzpeite login" in t:
            return "D", m.group(1) if m else ""
        if not m:
            return "C", "kernel 沒認到卡"
        return "X", f"kernel 認到卡（{m.group(1)}）但沒等到 shell"
    if card_uboot:
        return "B", "卡上的 U-Boot 認不到卡" if "no card present" in t else "卡上的 U-Boot 停住"
    if "#lxh" in t and "no card present" in t:
        return "A", "eMMC SPL：no card present"
    if "Linux version 5.10.157" in t:
        return "X", "開了 Android，但沒看到 SPL 判斷"
    if "ddrconfig" not in t:
        return "X", "沒有開機輸出"
    if "U-Boot SPL" not in t and re.search(r"(^|\n)out\r?\n", t):
        return "X", "DDR 跑完（out）但沒有 SPL 輸出"
    return "X", "未分類"


DDR_BANNER = re.compile(rb"DDR [0-9a-f]+ typ")


def shutdown(hub: Hub, say) -> bool:
    """從串口讓 rkb2 正常關機；看到 reboot: Power down 才回 True。"""
    state = current_state(hub, tries=3)
    say(f"目前狀態：{state}")
    start = len(hub.buf)
    if state == "debian":
        hub.send("sync; poweroff\r")
    elif state == "android":
        hub.send("sync; reboot -p\r")
    elif state == "uboot":
        say("停在 U-Boot：沒有在讀寫卡，可以直接拔 12V 換卡")
        return True
    else:
        say("認不出目前狀態，不送關機指令；請先看串口")
        return False
    end = time.time() + 90
    while time.time() < end:
        hub.read(0.5)
        if b"reboot: Power down" in hub.buf[start:]:
            say("看到 reboot: Power down，可以拔 12V、換卡了")
            return True
    say("90 秒內沒看到 reboot: Power down，先不要拔電，請看串口")
    return False


def wait_power_on(hub: Hub, timeout: float, say) -> int | None:
    """等下一次上電的 DDR 開機行，回傳它在 hub.buf 的位置；逾時回 None。"""
    start = len(hub.buf)
    end = time.time() + timeout
    next_note = time.time() + 120
    while time.time() < end:
        hub.read(0.5)
        m = DDR_BANNER.search(hub.buf, start)
        if m:
            say("看到上電（DDR 初始化），開始記錄第 1 輪（冷開機）")
            return m.start()
        if time.time() > next_note:
            say("還在等上電：拔 12V → 換卡、壓到底 → 插回 12V")
            next_note = time.time() + 120
    return None


def wait_boot(hub: Hub, timeout: float, start: int | None = None) -> bytes:
    """收開機 log，直到出現終點：Android／Debian shell、卡上 U-Boot 放棄、kernel 等不到 rootfs。"""
    if start is None:
        start = len(hub.buf)
    end = time.time() + timeout
    nudged = 0.0
    while time.time() < end:
        hub.read(0.5)
        log = hub.buf[start:]
        t = log.decode("utf-8", "replace")
        if "Linux version 5.10.157" in t and time.time() - nudged > 5:
            hub.send("\r")  # Android 開好後要按 Enter 才出提示字元
            nudged = time.time()
        if "Linux version 5.10.209" in t and "root@gzpeite:" in t.split("Linux version 5.10.209", 1)[1]:
            hub.read(2.0)
            return hub.buf[start:]
        if "Linux version 5.10.157" in t and "console:/" in t.split("Linux version 5.10.157", 1)[1]:
            return log
        # 卡上 U-Boot 正常開機也會印 No ethernet found，不能當成放棄；要看到找不到開機裝置才算
        if ("U-Boot 2017.09 (Nov 03 2026 - 20:22:37" in t and "Starting kernel" not in t
                and ("No bootdev" in t or "Can't find dev_desc" in t)):
            hub.read(20.0)  # 給它機會自己找到開機裝置
            if "Starting kernel" not in hub.buf[start:].decode("utf-8", "replace"):
                hub.send("\x03\x03\x03\r")
                hub.read(2.0)
                return hub.buf[start:]
        if "Waiting for root device" in t or "VFS: Unable to mount root" in t:
            hub.read(5.0)
            return hub.buf[start:]
        if "gzpeite login" in t:
            return log
    return hub.buf[start:]


def debian_checks(hub: Hub, read_regs: bool) -> str:
    cmds = [
        "dmesg -n 1",
        "sed -n '1p;7,8p;10p' /sys/kernel/debug/mmc1/ios",
        "dd if=/dev/mmcblk1 of=/dev/null bs=1M count=256 iflag=direct 2>&1 | tail -n 1",
        "dmesg | grep -ciE 'mmc1.*(error|timeout|crc)'",
        "printf 'CDETECT='; io -4 -r 0xff880050 | awk '{print $2}'",
    ]
    if read_regs:
        # 卡的身分：rk_mkbootcard 做卡時寫的紀錄（made_at 區分卡 1／2／3 的重做時間）
        cmds.append("grep -E '^(made_at|image|tool)' /etc/rk_bootcard_info 2>/dev/null || echo 'rk_bootcard_info=（沒有）'")
        cmds.append("for f in name date cid csd scr ocr ssr dsr; do printf '%s=' $f; cat /sys/bus/mmc/devices/mmc1:*/$f 2>/dev/null || echo -; done")
    out = []
    for c in cmds:
        r = hub.run(c, DEBIAN_PROMPT, 60)
        out.append(r.strip())
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--card", default="", help="卡的名字，只用來記錄，例如 卡1")
    ap.add_argument("--rounds", type=int, default=30)
    ap.add_argument("--port", default="127.0.0.1:7010")
    ap.add_argument("--boot-timeout", type=float, default=150.0)
    ap.add_argument("--swap", action="store_true", help="先關機給 Andrew 換卡，第 1 輪用換卡後的冷開機")
    ap.add_argument("--cold-first", action="store_true", help="不關機，等下一次上電當第 1 輪")
    ap.add_argument("--shutdown-only", action="store_true", help="只讓 rkb2 正常關機")
    ap.add_argument("--power-wait", type=float, default=1800.0, help="等上電最多幾秒（預設 30 分鐘）")
    args = ap.parse_args()
    host, port = args.port.split(":")
    hub = Hub(host, int(port))
    if args.shutdown_only:
        ok = shutdown(hub, lambda m: print(f"[{datetime.now():%H:%M:%S}] {m}"))
        return 0 if ok else 1
    if not args.card:
        ap.error("要給 --card（例如 --card 卡3）")
    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_emmc2sd_loop_{args.card}.txt"
    raw_path = log_path.with_suffix(".raw.log")
    counts: dict[str, int] = {}
    regs_done = False
    with log_path.open("w", encoding="utf-8", newline="\n") as log, raw_path.open("wb") as raw:
        def say(msg: str) -> None:
            line = f"[{datetime.now():%H:%M:%S}] {msg}"
            print(line)
            log.write(line + "\n")
            log.flush()

        say(f"rkb2 Config7 eMMC→SD 測試：{args.card}，{args.rounds} 輪（唯讀）")
        cold_start: int | None = None
        if args.swap or args.cold_first:
            if args.swap and not shutdown(hub, say):
                say("沒有確認關機，停止")
                return 1
            cold_start = wait_power_on(hub, args.power_wait, say)
            if cold_start is None:
                say(f"{args.power_wait:.0f} 秒內沒看到上電，停止")
                return 1
        for i in range(1, args.rounds + 1):
            if i == 1 and cold_start is not None:
                state, how, mark = "off", "冷開機", cold_start
                boot = wait_boot(hub, args.boot_timeout, start=cold_start)
            else:
                state = current_state(hub)
                how = trigger_reboot(hub, state)
                mark = len(hub.buf)
                boot = wait_boot(hub, args.boot_timeout)
            raw.write(hub.buf[mark:])
            raw.flush()
            cls, note = classify(boot)
            counts[cls] = counts.get(cls, 0) + 1
            extra = ""
            if cls == "D":
                extra = "\n" + debian_checks(hub, not regs_done)
                regs_done = True
            say(f"第 {i:2d} 輪（{state}→{how}）：{cls} {note}{extra}")
            if cls == "X" and "沒有開機輸出" in note:
                say("沒有任何開機輸出，停止（要現場看）")
                break
        say("統計：" + "、".join(f"{k}={v}" for k, v in sorted(counts.items())))
        say("A=SPL 沒偵測到卡 B=卡上 U-Boot 認不到卡 C=kernel 沒認到卡 D=開進卡上 Debian X=其他")
    print(f"[INFO] log -> {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
