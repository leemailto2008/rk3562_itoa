# wk_claude/scripts/rkb2_lan.py
"""rkb2 沒接 Type-C 時，用「串口下指令 + LAN 經 rkb1 傳檔」在 rkb2 上跑卡的量測。

接線：rkb2 的 UART 在電腦（hub 7010），rkb2 的 eth0 直接接 rkb1 的 eth0，rkb1 的 Type-C（adb）在電腦。
IP 只在記憶體裡設（nmcli 暫時不管 eth0、ip addr replace），不寫任何設定檔：rkb1 = 192.168.62.1、rkb2 = 192.168.62.2。

子命令：
  net     兩邊設好 IP，從 rkb2 ping rkb1。
  push    工具先 adb push 到 rkb1 的 /dev/shm/rkb2_tools（不碰 rkb1 的卡），rkb1 臨時開 HTTP 8000，
          rkb2 用 wget 抓到 /root/sdtest、比對 sha256，然後關掉 rkb1 的 HTTP。
  start   檢查 rkb2 卡槽的卡、made_at，補 card_label 那一行，在 rkb2 開 HTTP 8001（只給 /dev/shm），
          背景啟動 sd_card_level.sh。結果用：
          wait_card_level.py <out> --board rkb1 --via-url http://192.168.62.2:8001/card_level.txt
  reinit  在 rkb2 啟動 sd_reinit.py（從 /dev/shm 執行）。結果：--via-url http://192.168.62.2:8001/reinit.txt --done-line REINIT_DONE

用法：python rkb2_lan.py net | push | start --card 1 --level 0r --made-at 2026-12-09T14:0 --high "..." | reinit --made-at ...
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from datetime import datetime
from pathlib import Path

import serial

from rkb_wifi_link import Console, serial_of
from boardreg import card_name
from start_card_level import BOARD, ROOT, run, sh

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

IP1, IP2 = "192.168.62.1", "192.168.62.2"
TOOLS = ("sd_card_level.sh", "sd_phase_sweep.sh", "sd_hs_check.sh", "sd_fail_probe.sh", "sd_reinit.py")
LOG_DIR = ROOT / "logs"


def console(tag: str) -> tuple[Console, object]:
    log = (LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_rkb2lan_{tag}.log").open("w", encoding="utf-8")
    c = Console("rkb2", "socket://127.0.0.1:7010", log, secret="\x00no-secret\x00")
    c.identify(serial_of("rkb2"))
    use_dhcp_ip(c)
    return c, log


def use_dhcp_ip(c: Console) -> None:
    """rkb1 的 SanDisk 卡有 rkb-eth（192.168.62.1，發 DHCP）時，rkb2 會拿到 DHCP 位址（通常 .10）：
    有 192.168.62.x 就沿用它，不必再跑 net（net 會讓 rkb1 的 eth0 脫離 NetworkManager，DHCP 也就停了）。"""
    global IP2
    d = kv(c.run("echo \"@@K ip=$(ip -4 -o addr show eth0 | grep -o '192\\.168\\.62\\.[0-9]*' | head -n 1)\"", 20))
    if d.get("ip"):
        IP2 = d["ip"]
        print(f"rkb2 eth0 = {IP2}")


def kv(out: str) -> dict[str, str]:
    """收集 @@K 開頭的行裡的 key=value（串口上會夾雜 kernel 訊息，只認這種行）。"""
    d: dict[str, str] = {}
    for line in out.splitlines():
        if line.startswith("@@K "):
            for m in re.finditer(r"(\w+)=(\S*)", line[4:]):
                d[m.group(1)] = m.group(2)
    return d


def rkb1_net() -> str:
    return sh(f"nmcli dev set eth0 managed no 2>/dev/null; ip link set eth0 up; ip addr replace {IP1}/24 dev eth0; "
              "sleep 2; echo carrier=$(cat /sys/class/net/eth0/carrier) addr=$(ip -br addr show eth0 | tr -s ' ' | cut -d' ' -f3)")


def cmd_net() -> int:
    print("rkb1:", rkb1_net())
    c, _ = console("net")
    out = c.run(f"nmcli dev set eth0 managed no 2>/dev/null; ip link set eth0 up; ip addr replace {IP2}/24 dev eth0; sleep 3; "
                f"echo \"@@K carrier=$(cat /sys/class/net/eth0/carrier) ping=$(ping -c 2 -W 2 {IP1} >/dev/null 2>&1 && echo ok || echo fail)\"", 30)
    d = kv(out)
    print(f"rkb2: carrier={d.get('carrier')} ping rkb1={d.get('ping')}")
    return 0 if d.get("ping") == "ok" else 1


def cmd_push() -> int:
    sh("mkdir -p /dev/shm/rkb2_tools")
    want: dict[str, str] = {}
    for t in TOOLS:
        src = ROOT / "tools" / t
        want[t] = hashlib.sha256(src.read_bytes()).hexdigest()
        run(["push", str(src), f"/dev/shm/rkb2_tools/{t}"])
    sh(f"cd /dev/shm/rkb2_tools && nohup setsid python3 -m http.server 8000 --bind {IP1} > /dev/null 2>&1 < /dev/null &", 20)
    c, _ = console("push")
    names = " ".join(TOOLS)
    out = c.run(f"mkdir -p /root/sdtest && cd /root/sdtest && sleep 2 && for n in {names}; do wget -q -T 10 -O $n.new http://{IP1}:8000/$n && mv $n.new $n; done; "
                f"for n in {names}; do echo \"@@K $(echo $n | tr . _)=$(sha256sum $n | cut -c1-64)\"; done; "
                "echo \"@@K io=$(command -v io)\"", 90)
    sh("pkill -f '[h]ttp.server 8000'")
    got = kv(out)
    bad = [t for t in TOOLS if got.get(t.replace(".", "_")) != want[t]]
    for t in TOOLS:
        print(f"  {t} {want[t][:16]} {'OK' if t not in bad else 'MISMATCH ' + got.get(t.replace('.', '_'), '-')[:16]}")
    print(f"  rkb2 io = {got.get('io') or '（沒有 io，量測工具需要它）'}")
    return 1 if bad or not got.get("io") else 0


def check(c: Console, made_at: str) -> dict[str, str] | None:
    d = kv(c.run("echo \"@@K name=$(cat /sys/block/mmcblk1/device/name) root=$(findmnt -no SOURCE /) "
                 "made=$(sed -n 's/^made_at=//p' /etc/rk_bootcard_info | head -n 1) "
                 "busy=$(pgrep -f '[s]d_card_level.sh|[s]d_reinit' | head -n 1) "
                 "clk=$(grep '^clock' /sys/kernel/debug/mmc1/ios | tr -dc 0-9) "
                 "adc=$(cat /sys/bus/iio/devices/iio:device0/in_voltage0_raw) up=$(cut -d. -f1 /proc/uptime)\"", 20))
    print(f"rkb2 卡槽：{d}")
    if d.get("name") != card_name() or not d.get("root", "").startswith("/dev/mmcblk1"):
        print("[ERR] rkb2 不是從卡槽裡的自製卡開機")
        return None
    if made_at and not any(d.get("made", "").startswith(x) for x in made_at.split(",") if x):
        print(f"[ERR] made_at 對不上（要以 {made_at} 開頭）")
        return None
    if d.get("busy"):
        print(f"[ERR] rkb2 上已經有量測在跑（pid {d['busy']}）")
        return None
    return d


def http8001(c: Console) -> None:
    c.run(f"pgrep -f '[h]ttp.server 8001' >/dev/null || (cd /dev/shm && echo warm > /dev/shm/warm.txt && "
          f"nohup setsid python3 -m http.server 8001 --bind {IP2} > /dev/null 2>&1 < /dev/null &)", 20)
    print("rkb1 讀 rkb2 的 /dev/shm/warm.txt：" + sh(f"sleep 2; wget -q -T 10 -O - http://{IP2}:8001/warm.txt"))


def cmd_start(a: argparse.Namespace) -> int:
    c, _ = console("start")
    if not check(c, a.made_at):
        return 1
    label = f"card_label=newfw_card{a.card} delay_level={a.level}"
    c.run(f"grep -q -F '{label}' /etc/rk_bootcard_info || echo \"{label} labelled_at=$(date +%F_%T)\" >> /etc/rk_bootcard_info; sync", 20)
    http8001(c)
    env = f"HIGH='{a.high}' " if a.high else ""
    tag = f"card{a.card}_L{a.level}_rkb2"
    c.run(f"cd /root/sdtest && {env}nohup setsid bash sd_card_level.sh {tag} {a.gib} {a.steps} > /dev/null 2>&1 < /dev/null &", 20)
    print(f"已啟動：{tag}，66 MHz 以上加掃：{a.high or '無'}")
    print("  " + sh(f"sleep 4; wget -q -T 10 -O - http://{IP2}:8001/card_level.txt | head -c 300"))
    return 0


def cmd_reinit(a: argparse.Namespace) -> int:
    c, _ = console("reinit")
    d = check(c, a.made_at)
    if not d:
        return 1
    if d.get("clk") != "50000000":
        print("[ERR] 卡不在 50 MHz")
        return 1
    http8001(c)
    c.run(f"rm -f /dev/shm/reinit.txt; cp /root/sdtest/sd_reinit.py /dev/shm/ && nohup setsid python3 /dev/shm/sd_reinit.py {a.cycles} > /dev/null 2>&1 < /dev/null &", 20)
    print("已啟動 sd_reinit.py")
    print("  " + sh(f"sleep 4; wget -q -T 10 -O - http://{IP2}:8001/reinit.txt | head -c 400"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("net")
    sub.add_parser("push")
    s = sub.add_parser("start")
    s.add_argument("--card", required=True)
    s.add_argument("--level", required=True)
    s.add_argument("--made-at", default="")
    s.add_argument("--gib", type=int, default=4)
    s.add_argument("--steps", default="period,fine,read,period2,freq")
    s.add_argument("--high", default="")
    r = sub.add_parser("reinit")
    r.add_argument("--made-at", default="")
    r.add_argument("--cycles", type=int, default=3)
    a = ap.parse_args()
    serial_1 = sh("cat /proc/cpuinfo | grep -i '^Serial' | tr -d ' \\t' | cut -d: -f2")
    if serial_1 != BOARD["serial"]:
        print(f"[ERR] adb 連到的不是 rkb1（讀到 {serial_1!r}）")
        return 1
    try:
        if a.cmd == "net":
            return cmd_net()
        if a.cmd == "push":
            return cmd_push()
        if a.cmd == "start":
            return cmd_start(a)
        return cmd_reinit(a)
    except (TimeoutError, RuntimeError, ValueError, serial.SerialException) as e:
        print(f"[ERR] {e}")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
