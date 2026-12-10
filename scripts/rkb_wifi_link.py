# wk_claude/scripts/rkb_wifi_link.py
"""rkb1 開 WiFi 熱點、rkb2 連上去，兩塊板子不經路由器直接互連（Andrew 2026-12-07 同意）。

  rkb1（Debian，TF 卡）：NetworkManager 建 AP 連線 `rkb-link`（WPA2-AES，10.42.0.1/24，內建 dnsmasq 發 IP）。
                         連線檔存在 TF 卡的 /etc/NetworkManager/system-connections/，重開機自動啟用。
  rkb2（原廠 Android） ：`svc wifi enable` + `cmd wifi connect-network`，寫入的是 Android 的使用者 WiFi 設定；
                         另外開網路版 adb（`service.adb.tcp.port`，只在記憶體，重開機失效）。

密碼只從環境變數 RKB_LINK_PSK 讀，不寫檔、不印出。送進板子時先關回顯（bash `read -s` / Android `stty -echo`），
所以不會出現在串口輸出、hub log 或唯讀埠上；本腳本自己的 log 另外再遮一次。
每塊板子動手前先比對 CPU serial（boards.json），不符就停。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import serial

from board_id import QUERY, parse

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


class Console:
    """一條串口 shell；所有輸入輸出寫 log，密碼字串一律遮成 ***。"""

    def __init__(self, name: str, port: str, log, secret: str) -> None:
        self.name, self.log, self.secret, self.n = name, log, secret, 0
        self.s = serial.serial_for_url(port, baudrate=115200, timeout=0.2)

    def _emit(self, text: str) -> None:
        text = ANSI.sub("", text).replace(self.secret, "***")
        self.log.write(text)
        self.log.flush()
        sys.stdout.write(text)
        sys.stdout.flush()

    def read_until(self, pattern: str, timeout: float) -> str:
        buf, t0, rx = "", time.monotonic(), re.compile(pattern)
        while time.monotonic() - t0 < timeout:
            d = self.s.read(4096).decode("utf-8", errors="replace")
            if d:
                buf += d
                self._emit(d)
                if rx.search(buf):
                    return buf
        raise TimeoutError(f"[{self.name}] 等不到 /{pattern}/")

    def run(self, cmd: str, timeout: float = 15.0) -> str:
        """送一條指令，等到它印出結束標記；回傳這段輸出。"""
        if "fiq" in cmd.lower():
            raise ValueError("指令含有 FIQ debugger 觸發字串")
        self.n += 1
        # 標記用字串相接，讓「指令回顯」和「指令輸出」長得不一樣
        body = cmd.rstrip().rstrip(";")
        sep = " " if body.endswith("&") else "; "   # 「&;」是語法錯誤，整行都不會執行
        self.s.write(f'{body}{sep}echo "__D""{self.n}__"\r'.encode())
        return self.read_until(rf"__D{self.n}__\r?\n", timeout)

    def put_secret(self, quiet_read: str) -> None:
        """板端先關回顯等一行輸入，再送密碼；用長度核對有沒有收對。"""
        self.s.write(f"{quiet_read}\r".encode())
        self.read_until(r"read", 5)          # 等指令回顯出現，確定 shell 已經在執行 read
        time.sleep(1.0)
        self.s.reset_input_buffer()
        self.s.write(self.secret.encode() + b"\r")
        time.sleep(0.5)
        out = self.run('echo "PLEN=${#P}"')
        if f"PLEN={len(self.secret)}" not in out:
            self.run("unset P; stty echo 2>/dev/null")
            raise RuntimeError(f"[{self.name}] 板端收到的密碼長度不對，中止")

    def identify(self, expect_serial: str) -> None:
        self.s.write(b"\r")
        time.sleep(0.3)
        self.s.reset_input_buffer()
        got = parse(self.run(QUERY))
        if not got or got["cpu_serial"] != expect_serial:
            raise RuntimeError(f"[{self.name}] 板子身分不符（預期 {expect_serial}，讀到 {got}）")
        print(f"\n[OK] {self.name} 身分相符 cpu_serial={expect_serial}")


def serial_of(nick: str) -> str:
    reg = json.loads((ROOT / "boards.json").read_text(encoding="utf-8"))
    return next(b["cpu_serial"] for b in reg["boards"] if b["nickname"] == nick)


def setup_ap(c: Console, ssid: str) -> None:
    c.identify(serial_of("rkb1"))
    c.put_secret("IFS= read -rs P")
    c.run(f"nmcli -t -f NAME con show | grep -qx {ssid} && nmcli con delete {ssid}", 20)
    out = c.run(
        f"nmcli con add type wifi ifname wlan0 con-name {ssid} autoconnect yes ssid {ssid}"
        " connection.autoconnect-priority 10 802-11-wireless.mode ap 802-11-wireless.band bg"
        " 802-11-wireless.channel 6 ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled"
        " wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp"
        ' wifi-sec.psk "$P" && echo "ADD_""OK"; unset P', 30)
    if "ADD_OK" not in out:
        raise RuntimeError("[rkb1] nmcli con add 失敗")
    out = c.run(f'nmcli con up {ssid}; echo "UP_RC""=$?"', 60)
    if "UP_RC=0" not in out:
        raise RuntimeError("[rkb1] 熱點啟動失敗")
    c.run("nmcli -t -f GENERAL.STATE,IP4.ADDRESS dev show wlan0; iw dev wlan0 info | grep -E 'type|ssid|channel'")


def setup_sta(c: Console, ssid: str) -> str:
    c.identify(serial_of("rkb2"))
    c.run("svc wifi enable; sleep 8; cmd wifi status | head -3", 30)
    c.put_secret("stty -echo; IFS= read -r P; stty echo")
    c.run(f'cmd wifi connect-network {ssid} wpa2 "$P"; unset P', 30)
    ip = ""
    for _ in range(12):
        out = c.run("sleep 4; ip -br addr show wlan0; cmd wifi status | grep -E 'Wifi is|SSID|RSSI' | head -4", 30)
        m = re.search(r"wlan0\s+UP\s+(10\.42\.0\.\d+)/", out)
        if m:
            ip = m.group(1)
            break
    if not ip:
        raise RuntimeError("[rkb2] 60 秒內沒拿到 10.42.0.x 的 IP")
    c.run("setprop service.adb.tcp.port 5555; stop adbd; start adbd; sleep 2; getprop service.adb.tcp.port")
    return ip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ap-port", default="socket://127.0.0.1:7000", help="rkb1 的串口（預設走 hub）")
    ap.add_argument("--sta-port", default="COM17", help="rkb2 的串口")
    ap.add_argument("--ssid", default="rkb-link")
    args = ap.parse_args()

    psk = os.environ.get("RKB_LINK_PSK", "")
    if not (8 <= len(psk) <= 63) or not psk.isascii() or not psk.isprintable():
        print("[ERR] RKB_LINK_PSK 要 8–63 個可列印 ASCII 字元（WPA2 規定）")
        return 2
    if "fiq" in psk.lower() or psk != psk.strip():
        print("[ERR] 密碼不可含連續的 f-i-q（FIQ debugger 陷阱），頭尾也不可有空白")
        return 2

    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_rkb_wifi_link.log"
    with log_path.open("w", encoding="utf-8") as log:
        print(f"[INFO] log -> {log_path}")
        try:
            a = Console("rkb1", args.ap_port, log, psk)
            setup_ap(a, args.ssid)
            b = Console("rkb2", args.sta_port, log, psk)
            ip = setup_sta(b, args.ssid)
            out = a.run(f"ping -c 3 -W 2 {ip} | tail -3", 20)
        except (TimeoutError, RuntimeError, ValueError, serial.SerialException) as e:
            print(f"\n[ERR] {e}")
            return 1
    ok = " 0% packet loss" in out
    print(f"\n[{'OK' if ok else 'WARN'}] rkb1 10.42.0.1 <-> rkb2 {ip}：ping {'通' if ok else '有掉包或不通'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
