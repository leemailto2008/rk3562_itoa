# wk_claude/scripts/cd_poll_run.py
"""經串口 hub 把 tools/sd_cd_poll.py 放到板子的 /dev/shm，跑偵測腳輪詢（全程唯讀，不寫卡）。

板子要停在卡上 Debian 的 root shell。傳檔用 base64（'q' 換成 '_'，避免串口出現連續 f-i-q），
放在 /dev/shm（RAM），傳完比對 sha256。輪詢程式啟動後全部在記憶體裡跑，卡掉了也會繼續印。

輪詢分四段（0～30 s 不碰、30～60 s 壓中間 5 下、60～90 s 推邊緣 5 下、90～120 s 不碰），
板子每段開始印 SEG（Andrew 在 PuTTY 看得到），這裡同時 say() 中文提示。
單獨用（例：rkb2，輪詢 120 秒）：
  python cd_poll_run.py --port 127.0.0.1:7010 --duration 120 --tag 卡1
rkb2_emmc2sd_loop.py 的 --cd-poll 也是呼叫這裡的 push_script()、run_poll()。
"""
from __future__ import annotations

import argparse
import hashlib
import base64
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Protocol

ROOT = Path(__file__).resolve().parent.parent
BOARD_SCRIPT = ROOT / "tools" / "sd_cd_poll.py"
REMOTE = "/dev/shm/sd_cd_poll.py"
LOG_DIR = ROOT / "logs"
PROMPT = re.compile(rb"root@gzpeite:[^\r\n]*# ?$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # bash 的 bracketed paste 等控制碼


def _text(hub: "HubLike", start: int) -> str:
    return ANSI.sub("", hub.buf[start:].decode("utf-8", "replace").replace("\r", ""))


class HubLike(Protocol):
    buf: bytes

    def send(self, text: str) -> None: ...

    def read(self, secs: float) -> bytes: ...


def _send(hub: HubLike, text: str) -> None:
    if "fiq" in text.lower():
        raise ValueError("要送的字串含有連續 f-i-q，不送")
    hub.send(text)


def _wait_prompt(hub: HubLike, start: int, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        hub.read(0.3)
        if PROMPT.search(hub.buf[start:].rstrip(b" ")):
            return True
    return False


def at_debian_prompt(hub: HubLike) -> bool:
    start = len(hub.buf)
    hub.send("\r")
    return _wait_prompt(hub, start, 3.0)


def push_script(hub: HubLike, say: Callable[[str], None], local: Path = BOARD_SCRIPT,
                remote: str = REMOTE) -> bool:
    data = local.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    b64 = base64.b64encode(data).decode("ascii").replace("q", "_")
    lines = [b64[i:i + 76] for i in range(0, len(b64), 76)]
    if not at_debian_prompt(hub):
        say("板子不在卡上 Debian 的 root shell，不傳")
        return False
    start = len(hub.buf)
    # stty -echo：base64 不回顯，串口畫面比較乾淨；tr 用 Ctrl-D 結束
    _send(hub, f"rm -f {remote}; stty -echo; tr '_' 'q' | base64 -d > {remote}; stty echo\r")
    hub.read(0.5)
    for ln in lines:
        _send(hub, ln + "\r")
        time.sleep(0.02)
    hub.send("\x04")
    if not _wait_prompt(hub, start, 15.0):
        say("傳檔後等不到提示字元")
        return False
    start = len(hub.buf)
    _send(hub, f"sha256sum {remote}\r")
    _wait_prompt(hub, start, 10.0)
    got = re.search(rb"\b([0-9a-f]{64})\b", hub.buf[start:])
    if not got or got.group(1).decode() != sha:
        say(f"sha256 不符：本機 {sha[:16]}，板子 {got.group(1).decode()[:16] if got else '（沒讀到）'}")
        return False
    say(f"已放到板子 {remote}（{len(data)} B，sha256 {sha[:16]}…）")
    return True


SEG_SAY = {  # 板子印的分段（ASCII）→ 給 Andrew 的中文
    "HANDS OFF": "不要碰卡",
    "PRESS CENTER x5": "壓卡的中間 5 下",
    "PUSH EDGE x5": "推卡的邊緣 5 下（不要拔）",
}
SEG_LINE = re.compile(r"SEG  (\d+)/(\d+) @([0-9.]+)s ([^\r\n]+)")


def run_poll(hub: HubLike, duration: float, say: Callable[[str], None], remote: str = REMOTE) -> str:
    """跑輪詢，等到 CDPOLL_END 和提示字元；每段開始時 say() 一行；回傳這段輸出（去掉 \\r）。"""
    start = len(hub.buf)
    _send(hub, f"python3 {remote} --duration {duration:g}\r")
    end = time.time() + duration + 30
    said = 0
    while time.time() < end:
        hub.read(0.5)
        segs = SEG_LINE.findall(_text(hub, start))
        for n, total, at, label in segs[said:]:
            label = label.strip()
            say(f"輪詢第 {n}/{total} 段（{at} s 起）：{SEG_SAY.get(label, label)}")
        said = len(segs)
        if b"CDPOLL_END" in hub.buf[start:]:
            break
    _wait_prompt(hub, start, 5.0)
    text = _text(hub, start)
    if "CDPOLL_END" not in text:
        say(f"{duration + 30:.0f} 秒內沒看到 CDPOLL_END，送 Ctrl-C")
        hub.send("\x03")
        hub.read(2.0)
        text = _text(hub, start)
    lines = text.splitlines()
    start_ln = [ln for ln in lines if "CDPOLL_START" in ln or "WARN raw" in ln]
    if start_ln:
        say("輪詢開始：" + " / ".join(ln.split(" ", 3)[-1] for ln in start_ln))
    for ln in lines:
        if "CDPOLL_SEG " in ln:
            say("輪詢分段：" + ln.split("CDPOLL_SEG ", 1)[1].strip())
    summary = [ln for ln in lines if "CDPOLL_SUMMARY" in ln or "CDPOLL_ERROR" in ln]
    say("輪詢結果：" + (summary[-1].split("CDPOLL_SUMMARY", 1)[-1].strip() if summary else "（沒有 SUMMARY）"))
    return text


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    from rkb2_emmc2sd_loop import Hub  # 放這裡避免和 rkb2_emmc2sd_loop 互相 import

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="127.0.0.1:7010", help="hub 互動埠（rkb1 是 7000，rkb2 是 7010）")
    ap.add_argument("--duration", type=float, default=120.0)
    ap.add_argument("--tag", default="", help="卡的名字，只用在 log 檔名")
    args = ap.parse_args()
    host, port = args.port.split(":")
    hub = Hub(host, int(port))
    log_path = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_cd_poll_{args.tag or 'card'}.txt"
    with log_path.open("w", encoding="utf-8", newline="\n") as log:
        def say(msg: str) -> None:
            line = f"[{datetime.now():%H:%M:%S}] {msg}"
            print(line)
            log.write(line + "\n")
            log.flush()

        if not push_script(hub, say):
            return 1
        say(f"開始輪詢 {args.duration:g} 秒：照每段開始時的提示動作（串口時間是板子時間）")
        text = run_poll(hub, args.duration, say)
        log.write(text + "\n")
    print(f"[INFO] log -> {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
