# wk_claude/scripts/rkb2_emmc2sd_loop.py
"""rkb2 自動重開 N 輪，記錄每一輪 SD 卡走到哪一步（全程唯讀，不寫卡）。
Config7（eMMC 的 SPL 去讀 SD）和 Config8（BootROM 直接從 SD 開）都能用，--config 只影響記錄的文字。

每一輪：
  1. 從目前狀態觸發重開：Android／Debian 的 shell 送 `reboot`；U-Boot `=>` 送 `reset`；
     kernel 卡住沒有 shell 時，用 Rockchip FIQ debugger（送 `fiq` 進 debug> 再 `reboot`）。
     上一輪卡掉了（E）時改送 sysrq s、sysrq b（bash 內建 echo，sync 卡住也能重開）；
     送出 reboot 後 90 秒內沒看到重開，改用 FIQ 重開。
  2. 看開機 log 分類（-cd／-resp 見下）：
     A  SPL 讀不到卡，改開 eMMC
     B  載入卡上的 U-Boot，但 U-Boot 認不到卡
     C  卡上的 kernel 起來，但 kernel 沒認到卡（等不到 rootfs）
     D  卡上的 Debian 開好（有 root shell）→ 跑唯讀檢查：CDETECT、mmc 錯誤行、ios、O_DIRECT 讀 256 MiB；
        有 mmc 錯誤行（例如 -110 後重試成功）但沒掉卡記 D-resp；
        第一次 D 時順便讀 cid／csd／scr／ocr／ssr 和 /etc/rk_bootcard_info
     E  開到卡上的 Debian，但開機中或檢查時卡掉了或不回
     M  開了 eMMC 的 Android，沒看到 SPL 的判斷
     X  其他（沒有開機輸出、逾時）
     A／B／C／E 再分：
     -cd    偵測腳有動過：-123（ENOMEDIUM）、no card present、card removed、CDETECT bit0=1
     -resp  偵測腳沒說沒卡，但卡不回或回錯：-110、-84、voltage select、I/O error、EXT4 錯誤
     （沒有後綴 = 沒有任何 mmc 錯誤行）
     -123 的依據（upstream v5.10；RK 版 kernel 未複核）：dw_mmc.c dw_mci_request() 在 get_cd()=0
     （讀 CDETECT）時直接回 -ENOMEDIUM；core.c mmc_start_request() 在卡被標成 removed 時回 -ENOMEDIUM，
     而 _mmc_detect_card_removed() 只在偵測中斷（mmc_detect_change）之後才去問卡（CMD13）、不回才標 removed。
     這張卡的 DT 沒有 cd-gpios／broken-cd／non-removable，所以 -123 一定伴隨偵測腳讀到沒卡或有偵測中斷。
  3. 每輪一行寫進 log（附第一個 mmc 錯誤行），最後分冷開機、熱重開印統計。

完全沒有開機輸出（X）時（--wait-on-silent）：
  先請 Andrew 拔插 12V、卡不動；--silent-wait（5 分鐘）內還是沒輸出（BootROM 沒輸出時重上電在串口上看不到），再請他拔出卡重插；再不行就停止。
  統計會分「重上電就好」「提示重插卡後才好」（他有沒有真的重插要問他）「重插卡也不好」。

用法：
  python rkb2_emmc2sd_loop.py --card 卡1 --rounds 30             # 板子已開著，直接熱重開 30 輪
  python rkb2_emmc2sd_loop.py --card 卡3 --rounds 30 --swap      # 換卡用（12-16 起）：
      1) 先從串口讓 rkb2 正常關機，看到 "reboot: Power down" 才印「可以換卡」
      2) 等 Andrew 拔 12V → 換卡、壓到底 → 插回 12V（最多等 --power-wait 秒）
      3) 第 1 輪就是這次冷開機（不送 reboot），第 2 輪起熱重開
  python rkb2_emmc2sd_loop.py --shutdown-only                     # 只關機，不跑
  --cold-first：不關機，直接等下一次上電當第 1 輪（板子已經關好時用）
  --cd-poll 120：第一次開到 D 時，先跑 120 秒偵測腳輪詢（cd_poll_run.py，分四段壓卡），再繼續重開
  --wait-on-silent：沒有開機輸出時不停止（見上）
  --meta k=v：寫進 log 開頭的對照資料（可重複），例如 --meta 卡FW=5a2d982b --meta 卡座=12-16下午處理後
Config8 三張卡，兩段鏡像順序（每段每張 15 輪；換卡時腳本會先關機、等 Andrew 換好上電）：
  第一段 卡1 → fx6 卡 → SanDisk，第二段 SanDisk → fx6 卡 → 卡1（SanDisk 兩段連著跑 30 輪）
  python rkb2_emmc2sd_loop.py --config 8 --card 卡1_C8_s1 --rounds 15 --swap --cd-poll 120 --wait-on-silent
卡上的 rootfs 掉了、reboot／poweroff 都 not found 時，改用 bash 內建 echo 寫 /proc/sysrq-trigger（b 重開、o 關機）。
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

from cd_poll_run import push_script, run_poll

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
ANDROID_PROMPT = re.compile(rb"console:/ [#$] ?$")
DEBIAN_PROMPT = re.compile(rb"root@gzpeite:[^\r\n]*# ?$")
UBOOT_PROMPT = re.compile(rb"=> ?$")
CARD_UBOOT = "U-Boot 2017.09 (Nov 03 2026 - 20:22:37"
CARD_KERNEL = "Linux version 5.10.209"
ANDROID_KERNEL = "Linux version 5.10.157"
HUB_COM = {"7000": "COM4", "7010": "COM99"}
HUB_BOARD = {"7000": "rkb1", "7010": "rkb2"}  # 兩塊同時跑時，每行提示前面標板名

# 一行算 mmc 錯誤行的條件（kernel、U-Boot、SPL）。
# U-Boot 正常開機也會印 "no mmc device at slot 1"、"Bad device specification"，不算。
MMC_ERR_LINE = re.compile(
    r"[^\r\n]*(?:"
    r"mmc1: [^\r\n]*(?:error|timeout|crc|removed)"
    r"|ff880000\.mmc:[^\r\n]*(?:error|timeout)"
    r"|I/O error[^\r\n]*mmcblk1|EXT4-fs error \(device mmcblk1|Remounting filesystem read-only"
    r"|no card present|voltage select|cmd index is \d+, ret is -\d+|mmc_init: -\d+"
    r"|spl: mmc init failed|Can't find dev_desc|No bootdev"
    r")[^\r\n]*", re.I)
CD_MARK = re.compile(r"-123\b|no card present|mmc1: card [0-9a-f]+ removed|CDETECT bit0=1")
DMESG_ERR = (r"mmc1: .*(error|timeout|crc|removed)|ff880000\.mmc:.*(error|timeout)"
             r"|I/O error.*mmcblk1|EXT4-fs error \(device mmcblk1|Remounting filesystem read-only")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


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


def fiq_reboot(hub: Hub) -> None:
    """沒有 shell 時用 Rockchip FIQ debugger 重開（刻意的 FIQ 救援）。"""
    hub.send("\r")
    time.sleep(0.3)
    hub.send("fiq")
    hub.read(1.0)
    hub.send("\rreboot\r")


def trigger_reboot(hub: Hub, state: str, dropped: bool) -> str:
    if state == "debian" and dropped:
        # 卡掉了或不回：sync 可能卡在 D 狀態，改用 sysrq（s = 緊急 sync，不會卡住；b = 立即重開）
        hub.send("echo s > /proc/sysrq-trigger\r")
        hub.read(2.0)
        hub.send("echo b > /proc/sysrq-trigger\r")
        return "sysrq"
    if state == "debian":
        # rootfs 掉了時 reboot 是 not found，退回 bash 內建 echo 寫 sysrq
        hub.send("sync; reboot || echo b > /proc/sysrq-trigger\r")
        return "reboot"
    if state == "android":
        hub.send("sync; reboot\r")
        return "reboot"
    if state == "uboot":
        hub.send("reset\r")
        return "reset"
    fiq_reboot(hub)
    return "fiq-reboot"


DDR_BANNER = re.compile(rb"DDR [0-9a-f]+ typ")


def wait_restart(hub: Hub, start: int, secs: float) -> bool:
    """送出重開後，等 kernel 的 Restarting system／sysrq: Resetting 或下一次 DDR 初始化。"""
    end = time.time() + secs
    while time.time() < end:
        hub.read(0.5)
        seg = hub.buf[start:]
        if (b"Restarting system" in seg or b"sysrq: Resetting" in seg or b"resetting ..." in seg
                or b"ddrconfig" in seg or DDR_BANNER.search(seg)):
            return True
    return False


def mmc_errors(t: str) -> list[str]:
    out = []
    for m in MMC_ERR_LINE.finditer(t):
        ln = ANSI.sub("", m.group(0)).strip()
        if "grep -" not in ln:  # 檢查指令本身的回顯（裡面有 I/O error 等字樣）
            out.append(ln)
    return out


def cdetect_absent(t: str) -> bool:
    m = re.search(r"CDETECT=([0-9a-fA-F]{8})", t)
    return bool(m and int(m.group(1), 16) & 1)


def sub_of(t: str) -> tuple[str, str]:
    """回傳（-cd／-resp／空字串, 第一個 mmc 錯誤行）。"""
    errs = mmc_errors(t)
    first = errs[0][:110] if errs else ""
    if cdetect_absent(t) or any(CD_MARK.search(e) for e in errs):
        return "-cd", first
    return ("-resp" if errs else ""), first


DROP_MARKS = (("error -123", r"error -123"), ("I/O error", r"I/O error, dev mmcblk1"),
              ("rootfs 改唯讀", r"Remounting filesystem read-only"),
              ("EXT4 錯誤", r"EXT4-fs error \(device mmcblk1"), ("card removed", r"mmc1: card [0-9a-f]+ removed"))


def drop_note(t: str) -> str:
    """開機 log 裡卡掉了的跡象；沒有回空字串。"""
    hits = [name for name, pat in DROP_MARKS if re.search(pat, t)]
    if not hits:
        return ""
    m = re.search(r"\[\s*([0-9.]+)\][^\r\n]*error -123", t)
    when = f"，-123 第一次在 {m.group(1)} s" if m else ""
    return "卡掉了（" + "、".join(hits) + when + "）"


def classify(log: bytes) -> tuple[str, str]:
    """只看開機 log 的基本分類（A／B／C／D／E／M／X，還沒加 -cd／-resp）。"""
    t = log.decode("utf-8", "replace")
    if CARD_KERNEL in t:
        m = re.search(r"mmc1: new ([^\r\n]*card)", t)
        dropped = drop_note(t)
        shell = "root@gzpeite:" in t or "gzpeite login" in t
        if m and dropped:  # kernel 認到卡、之後掉了：不管有沒有等到 shell 都算 E
            return "E", dropped + ("，有 shell" if shell else "，沒等到 shell")
        if shell:
            return "D", m.group(1) if m else ""
        if not m:
            return "C", "kernel 沒認到卡"
        return "X", f"kernel 認到卡（{m.group(1)}）但沒等到 shell"
    if CARD_UBOOT in t:
        return "B", "卡上的 U-Boot 認不到卡" if "no card present" in t else "卡上的 U-Boot 沒開 kernel"
    if "U-Boot SPL" in t and ("no card present" in t or "spl: mmc init failed" in t):
        return "A", "SPL 讀不到卡" + ("，改開 eMMC Android" if ANDROID_KERNEL in t else "")
    if ANDROID_KERNEL in t:
        return "M", "開了 eMMC Android，沒看到 SPL 判斷"
    if "ddrconfig" not in t:
        return "X", "沒有開機輸出"
    if "U-Boot SPL" not in t and re.search(r"(^|\n)out\r?\n", t):
        return "X", "DDR 跑完（out）但沒有 SPL 輸出"
    return "X", "未分類"


def finalize(cls: str, note: str, boot: bytes, checks: str) -> tuple[str, str]:
    """加上 -cd／-resp 和第一個 mmc 錯誤行。"""
    t = boot.decode("utf-8", "replace")
    if cls == "B":
        t = t.split(CARD_UBOOT, 1)[1]
    elif cls == "A":
        t = t.split("U-Boot SPL", 1)[1]
    elif cls in ("C", "E", "D"):
        t = t + "\n" + checks
    else:
        return cls, note
    suffix, first = sub_of(t)
    if cls == "D":  # 開好了、沒掉卡；有 mmc 錯誤行（例如初始化 -110 後重試成功）算 D-resp
        return ("D-resp", note + f"；有 mmc 錯誤行但沒掉卡：「{first}」") if first else (cls, note)
    if first:
        note += f"；第一個 mmc 錯誤：「{first}」"
    elif cls == "C":
        note += "；沒有 mmc1 錯誤行（kernel 沒去試卡）"
    return cls + suffix, note


def shutdown(hub: Hub, say) -> bool:
    """從串口讓 rkb2 正常關機；看到 reboot: Power down 才回 True。"""
    state = current_state(hub, tries=3)
    say(f"目前狀態：{state}")
    start = len(hub.buf)
    if state == "debian":
        # 卡掉了時 poweroff 是 not found，退回 sysrq o（一樣會印 reboot: Power down）
        hub.send("sync; poweroff || echo o > /proc/sysrq-trigger\r")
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


def wait_power_on(hub: Hub, timeout: float, say, hint: str = "拔 12V → 換卡、壓到底 → 插回 12V") -> int | None:
    """等下一次上電的 DDR 開機行，回傳它在 hub.buf 的位置；逾時回 None。"""
    start = len(hub.buf)
    end = time.time() + timeout
    next_note = time.time() + 120
    while time.time() < end:
        hub.read(0.5)
        m = DDR_BANNER.search(hub.buf, start)
        if m:
            say("看到上電（DDR 初始化），這一輪記為冷開機")
            return m.start()
        if time.time() > next_note:
            say(f"還在等上電：{hint}")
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
        if ANDROID_KERNEL in t and time.time() - nudged > 5:
            hub.send("\r")  # Android 開好後要按 Enter 才出提示字元
            nudged = time.time()
        if CARD_KERNEL in t and "root@gzpeite:" in t.split(CARD_KERNEL, 1)[1]:
            hub.read(2.0)
            return hub.buf[start:]
        if ANDROID_KERNEL in t and "console:/" in t.split(ANDROID_KERNEL, 1)[1]:
            return log
        # 卡上 U-Boot 正常開機也會印 No ethernet found，不能當成放棄；要看到找不到開機裝置才算
        if (CARD_UBOOT in t and "Starting kernel" not in t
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


def checks_dropped(out: str) -> str:
    """D 輪的檢查輸出（已去掉指令回顯）裡卡掉了或不回的跡象；沒有回空字串。"""
    if cdetect_absent(out):
        return "檢查時 CDETECT bit0=1（偵測腳是沒卡）"
    if "command not found" in out:
        return "檢查時指令 not found（rootfs 讀不到）"
    if re.search(r"I/O error|Input/output error", out):
        return "檢查時 I/O error"
    m = re.search(r"MMCERR_N=(\d+)", out)
    if m and int(m.group(1)) > 0 and re.search(r"-123|removed|read-only|EXT4-fs error", out):
        return f"檢查時 dmesg 有 {m.group(1)} 行 mmc 錯誤（含掉卡）"
    return ""  # 只有 -110／-84 這類、卡還能用：算 D-resp（見 finalize）


# 只用 bash 內建（read、case、echo、$(( ))、[ ]），rootfs 讀不到也能跑（12-16 09:20 在板子上用過同樣寫法）。
# mmc1／mmcblk1:／ff880000／sysrq 的行最多 30 行（開機時正常的 4～5 行也會在裡面），EXT4／I/O 的行只留前 5 行再計數。
KMSG_BUILTIN = (
    "a=0; b=0; while read -t 0.3 -r l; do case $l in "
    "*mmc1*|*mmcblk1:*|*ff880000*|*sysrq*) a=$((a+1)); [ $a -le 30 ] && echo \"K $l\";; "
    "*EXT4*|*I/O*) b=$((b+1)); [ $b -le 5 ] && echo \"K $l\";; "
    "esac; done < /dev/kmsg; echo \"KMSG_MMC=$a KMSG_IO=$b\""
)


def debian_checks(hub: Hub, read_regs: bool) -> str:
    # 快的先跑；已經看到卡掉了就不跑 ios／dd（卡不回時 dd 會卡很久）
    first = [
        # bash 內建 echo 寫 printk（等於 dmesg -n 1）：卡已經不回時不會卡 60 秒
        ("loglevel", "echo 1 > /proc/sys/kernel/printk"),
        ("CDETECT", "printf 'CDETECT='; io -4 -r 0xff880050 | awk '{print $2}'"),
        ("mmc 錯誤", f"e='{DMESG_ERR}'; dmesg | grep -iE \"$e\" | head -n 3; printf 'MMCERR_N='; dmesg | grep -ciE \"$e\""),
    ]
    rest = [
        ("ios", "sed -n '1p;7,8p;10p' /sys/kernel/debug/mmc1/ios"),
        ("讀 256 MiB", "dd if=/dev/mmcblk1 of=/dev/null bs=1M count=256 iflag=direct 2>&1 | tail -n 1"),
    ]
    if read_regs:
        # 卡的身分：rk_mkbootcard 做卡時寫的紀錄（made_at 區分卡 1／2／3 的重做時間）
        rest.append(("卡的紀錄", "grep -E '^(made_at|image|tool)' /etc/rk_bootcard_info 2>/dev/null || echo 'rk_bootcard_info=（沒有）'"))
        rest.append(("卡的暫存器", "for f in name date cid csd scr ocr ssr dsr; do printf '%s=' $f; cat /sys/bus/mmc/devices/mmc1:*/$f 2>/dev/null || echo -; done"))

    def run(label: str, c: str) -> str:
        # 去掉指令回顯（grep 那行本身有 I/O error 等字樣，不能拿去判斷）和提示字元，只留輸出
        r = ANSI.sub("", hub.run(c, DEBIAN_PROMPT, 60))
        body = [ln.strip() for ln in r.split("\n")
                if ln.strip() and c[:20] not in ln and "grep -" not in ln
                and not DEBIAN_PROMPT.search(ln.rstrip().encode() + b" ")]
        return f"[{label}]" + ("".join("\n  " + b for b in body) if body else " （沒有輸出）")

    out = [run(lb, c) for lb, c in first]
    if checks_dropped("\n".join(out)):
        out.append("（已看到卡掉了，不跑 ios／dd）")
    else:
        out += [run(lb, c) for lb, c in rest]
    if checks_dropped("\n".join(out)):
        # 卡掉了以後外部指令都 exec 不了：用 bash 內建 read 讀 /dev/kmsg，分出 -cd（removed／-123）和 -resp（-110）
        out.append(run("kernel 訊息（bash 內建讀 /dev/kmsg）", KMSG_BUILTIN))
    return "\n".join(out)


def hub_log_name(port: str) -> str:
    com = HUB_COM.get(port, "")
    logs = sorted(LOG_DIR.glob(f"*_hub_{com}_*.log")) if com else []
    return logs[-1].name if logs else "（找不到）"


def stats_text(counts: dict[str, int]) -> str:
    return "、".join(f"{k}={v}" for k, v in sorted(counts.items())) or "（沒有）"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--card", default="", help="卡的名字，只用來記錄，例如 卡1")
    ap.add_argument("--config", default="8", choices=["7", "8"], help="開機設定，只用來記錄")
    ap.add_argument("--cd-poll", type=float, default=0.0,
                    help="第一次 D 時先跑幾秒偵測腳輪詢（0 = 不跑）")
    ap.add_argument("--wait-on-silent", action="store_true",
                    help="沒有開機輸出時不停止：先請 Andrew 拔插 12V，再不行請他重插卡")
    ap.add_argument("--meta", action="append", default=[], help="寫進 log 開頭的 k=v（可重複）")
    ap.add_argument("--rounds", type=int, default=30)
    ap.add_argument("--port", default="127.0.0.1:7010")
    ap.add_argument("--boot-timeout", type=float, default=150.0)
    ap.add_argument("--restart-timeout", type=float, default=90.0,
                    help="送出 reboot 後幾秒內沒看到重開就改用 FIQ 重開")
    ap.add_argument("--swap", action="store_true", help="先關機給 Andrew 換卡，第 1 輪用換卡後的冷開機")
    ap.add_argument("--cold-first", action="store_true", help="不關機，等下一次上電當第 1 輪")
    ap.add_argument("--shutdown-only", action="store_true", help="只讓 rkb2 正常關機")
    ap.add_argument("--power-wait", type=float, default=1800.0, help="等上電最多幾秒（預設 30 分鐘）")
    ap.add_argument("--silent-wait", type=float, default=300.0,
                    help="沒輸出時請 Andrew 拔插 12V 後等幾秒；等不到開機輸出就請他重插卡")
    args = ap.parse_args()
    host, port = args.port.split(":")
    hub = Hub(host, int(port))
    if args.shutdown_only:
        ok = shutdown(hub, lambda m: print(f"[{datetime.now():%H:%M:%S}] {HUB_BOARD.get(port, port)} {m}"))
        return 0 if ok else 1
    if not args.card:
        ap.error("要給 --card（例如 --card 卡3）")
    board = HUB_BOARD.get(port, f"port{port}")
    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_emmc2sd_loop_{board}_{args.card}.txt"
    raw_path = log_path.with_suffix(".raw.log")
    counts: dict[str, int] = {}
    by_kind: dict[str, dict[str, int]] = {"冷開機": {}, "熱重開": {}}
    silent = {"重上電就好": 0, "提示重插卡後才好": 0, "重插卡也不好": 0}
    regs_done = False
    with log_path.open("w", encoding="utf-8", newline="\n") as log, raw_path.open("wb") as raw:
        def say(msg: str) -> None:
            line = f"[{datetime.now():%H:%M:%S}] {board} {msg}"
            print(line)
            log.write(line + "\n")
            log.flush()

        say(f"Config{args.config} 開機測試：{args.card}，{args.rounds} 輪（唯讀）")
        say(f"對照資料：hub {args.port}（log {hub_log_name(port)}）；"
            + ("；".join(args.meta) if args.meta else "沒給 --meta"))
        cold_start: int | None = None
        if args.swap or args.cold_first:
            if args.swap and not shutdown(hub, say):
                say("沒有確認關機，停止")
                return 1
            cold_start = wait_power_on(hub, args.power_wait, say)
            if cold_start is None:
                say(f"{args.power_wait:.0f} 秒內沒看到上電，停止")
                return 1
        polled = False
        last_dropped = False
        silent_stage = 0      # 0 正常；1 這一輪是拔插 12V 後的；2 是提示重插卡後的
        tag = ""
        for i in range(1, args.rounds + 1):
            if cold_start is not None:
                state, how, mark = "off", "冷開機", cold_start
                boot = wait_boot(hub, args.boot_timeout, start=cold_start)
                cold_start = None
            else:
                state = current_state(hub)
                how = trigger_reboot(hub, state, last_dropped)
                mark = len(hub.buf)
                if how != "fiq-reboot" and not wait_restart(hub, mark, args.restart_timeout):
                    say(f"送出 {how} 後 {args.restart_timeout:.0f} 秒沒看到重開，改用 FIQ 重開")
                    fiq_reboot(hub)
                    how += "→fiq"
                boot = wait_boot(hub, args.boot_timeout, start=mark)
            raw.write(hub.buf[mark:])
            raw.flush()
            cls, note = classify(boot)
            checks = ""
            if cls == "D" or (cls == "E" and b"root@gzpeite:" in boot):
                checks = debian_checks(hub, not regs_done)
                regs_done = regs_done or cls == "D"
                why = checks_dropped(checks)
                if cls == "D" and why:
                    cls, note = "E", f"{note}；{why}"
            cls, note = finalize(cls, note, boot, checks)
            if cls.startswith("D"):
                errs = re.search(r"MMCERR_N=(\d+)", checks)
                if errs and errs.group(1) != "0":
                    note += f"；dmesg 有 {errs.group(1)} 行 mmc 錯誤（沒掉卡）"
            kind = "冷開機" if state == "off" else "熱重開"
            counts[cls] = counts.get(cls, 0) + 1
            by_kind[kind][cls] = by_kind[kind].get(cls, 0) + 1
            last_dropped = cls.startswith("E")
            is_silent = cls == "X" and "沒有開機輸出" in note
            if silent_stage and not is_silent:
                silent["重上電就好" if silent_stage == 1 else "提示重插卡後才好"] += 1
                silent_stage = 0
            extra = ("\n" + checks) if checks else ""
            say(f"第 {i:2d} 輪（{state}→{how}{tag}）：{cls} {note}{extra}")
            tag = ""
            if cls == "D" and args.cd_poll > 0 and not polled:
                polled = True
                if push_script(hub, say):
                    say(f"開始偵測腳輪詢 {args.cd_poll:g} 秒（分四段，照每段提示動作，不要拔卡）")
                    text = run_poll(hub, args.cd_poll, say)
                    raw.write(text.encode("utf-8"))
                    raw.flush()
                else:
                    say("偵測腳輪詢沒有跑（傳檔失敗），繼續重開")
            if is_silent:
                if not args.wait_on_silent or i == args.rounds:
                    say("沒有任何開機輸出，停止（要現場看）")
                    break
                # BootROM 沒輸出時，重上電本身在串口上也看不到：等不到 DDR 初始化就當「重上電沒好」
                silent_stage, tag = 1, "，重上電後、卡沒動"
                say("沒有任何開機輸出：請 Andrew 拔 12V、再插回（卡不用動），下一次上電當冷開機繼續")
                cold_start = wait_power_on(hub, args.silent_wait, say, "拔 12V → 再插回（卡不用動）")
                if cold_start is None:
                    silent_stage, tag = 2, "，提示重插卡後"
                    say(f"{args.silent_wait:.0f} 秒內沒看到開機輸出：請 Andrew 拔 12V → 把卡拔出再插回、"
                        "壓到底 → 插回 12V（他有沒有重插要再問他）")
                    cold_start = wait_power_on(hub, args.power_wait, say, "拔 12V → 卡拔出再插回、壓到底 → 插回 12V")
                if cold_start is None:
                    silent["重插卡也不好"] += 1
                    say(f"提示重插卡後 {args.power_wait:.0f} 秒還是沒有開機輸出，停止（要現場看）")
                    break
        say("統計（全部）：" + stats_text(counts))
        for kind, c in by_kind.items():
            say(f"統計（{kind} {sum(c.values())} 輪）：" + stats_text(c))
        if any(silent.values()):
            say("沒有開機輸出：" + "、".join(f"{k} {v} 次" for k, v in silent.items()))
        say("A=SPL 讀不到卡 B=卡上 U-Boot 認不到卡 C=kernel 沒認到卡 D=開進卡上 Debian "
            "D-resp=開好但有 mmc 錯誤行 E=開進 Debian 但卡掉了／不回 M=開了 eMMC Android X=其他；"
            "-cd=偵測腳有動過（-123／no card present／removed／CDETECT=1） -resp=卡不回或回錯（-110／-84／I/O error）")
    print(f"[INFO] log -> {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
