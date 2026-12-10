# wk_claude/scripts/serial_tcp_hub.py
"""COM 埠 ↔ TCP hub：獨佔板子的 debug UART（COM4），分享給多個 TCP client。

  - 互動埠（預設 127.0.0.1:7000）：client 送出的位元組轉給串口；串口輸出廣播給所有 client。
    Claude 的腳本以 `--port socket://127.0.0.1:7000` 連這個埠（pyserial serial_for_url）。
  - 唯讀埠（預設 127.0.0.1:7001）：只收串口輸出，client 送來的資料一律丟棄。
    給 Andrew 即時看 log（PuTTY：Connection type = Raw，127.0.0.1，port 7001），不會干擾 Claude 的指令。
  - 串口輸出全程存 logs/<時間>_hub_<port>.bin（原始）與 .log（每行加時間戳）。
  - 只綁 127.0.0.1：板子 console 是 root shell，不開放到區網。
  - 唯讀埠的新 client 連上時先回放最近 --history 位元組的串口輸出（預設 16 KiB），之後接即時輸出；
    板子閒置時連上也看得到上下文，不會是一片空白。
    互動埠不回放：腳本靠比對提示字元（例如 U-Boot 的 `=>`）判斷指令完成，舊輸出會造成誤判。
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


class Hub:
    def __init__(self, port: str, baud: int, log_base: Path, history: int, wait_port: bool = False) -> None:
        self.port, self.baud = port, baud
        if wait_port:
            # 板子斷電時 USB 串口轉接器也不在；先等它出現，才錄得到上電第一行
            print(f"[hub] 等待 {port} 出現（板子上電後才會有）...", flush=True)
            while True:
                try:
                    self.ser = self.open_port()
                    break
                except (serial.SerialException, OSError):
                    time.sleep(0.2)
        else:
            self.ser = self.open_port()
        self.wlock = threading.Lock()
        self.clients: dict[socket.socket, str] = {}
        self.clock = threading.Lock()
        self.raw = log_base.with_suffix(".bin").open("ab")
        self.txt = log_base.with_suffix(".log").open("a", encoding="utf-8")
        self.partial = b""
        self.history = bytearray()
        self.history_max = history

    def note(self, msg: str) -> None:
        line = f"[{datetime.now():%H:%M:%S}] [hub] {msg}"
        print(line, flush=True)
        self.txt.write(line + "\n")
        self.txt.flush()

    def log_bytes(self, data: bytes) -> None:
        self.raw.write(data)
        self.raw.flush()
        buf = self.partial + data
        *lines, self.partial = buf.split(b"\n")
        stamp = f"{datetime.now():%H:%M:%S.%f}"[:-3]
        for ln in lines:
            text = ln.rstrip(b"\r").decode("utf-8", errors="replace")
            self.txt.write(f"[{stamp}] {text}\n")
        self.txt.flush()

    def broadcast(self, data: bytes) -> None:
        # 寫入回放緩衝與取 client 快照在同一把鎖內，和 attach() 互斥，回放與即時輸出不會重複或漏接
        with self.clock:
            self.history += data
            if len(self.history) > self.history_max:
                del self.history[: len(self.history) - self.history_max]
            targets = list(self.clients.items())
        for c, name in targets:
            try:
                c.sendall(data)
            except OSError:
                self.drop(c, name)

    def drop(self, c: socket.socket, name: str) -> None:
        with self.clock:
            if c not in self.clients:
                return
            del self.clients[c]
        try:
            c.close()
        except OSError:
            pass
        self.note(f"client 離線 {name}")

    def open_port(self) -> serial.Serial:
        return serial.Serial(self.port, self.baud, bytesize=8, parity="N", stopbits=1, timeout=0.1,
                             xonxoff=False, rtscts=False, dsrdtr=False)

    def reopen(self) -> None:
        """USB 串口裝置消失後（例如板子斷電時轉接器跟著斷開），等它回來再重新開啟。TCP client 不受影響。"""
        try:
            self.ser.close()
        except (serial.SerialException, OSError):
            pass
        while True:
            time.sleep(1)
            try:
                ser = self.open_port()
            except (serial.SerialException, OSError):
                continue
            with self.wlock:
                self.ser = ser
            self.note(f"{self.port} 已重新開啟")
            self.broadcast(f"\r\n--- serial hub: {self.port} reconnected ---\r\n".encode())
            return

    def serial_loop(self) -> None:
        while True:
            try:
                data = self.ser.read(4096)
            except (serial.SerialException, OSError) as e:
                self.note(f"串口錯誤：{e}；等 {self.port} 回來後自動重新開啟")
                self.broadcast(f"\r\n--- serial hub: {self.port} lost, waiting to reconnect ---\r\n".encode())
                self.reopen()
                continue
            if data:
                self.log_bytes(data)
                self.broadcast(data)

    def client_loop(self, c: socket.socket, name: str, interactive: bool) -> None:
        while True:
            try:
                data = c.recv(4096)
            except OSError:
                data = b""
            if not data:
                self.drop(c, name)
                return
            if interactive:
                with self.wlock:
                    try:
                        self.ser.write(data)
                    except (serial.SerialException, OSError):
                        pass  # 串口暫時不在；serial_loop 會負責重新開啟

    def attach(self, c: socket.socket, name: str, replay: bool) -> bool:
        """（唯讀埠）先送回放再登記為 client；整段持鎖，避免即時輸出插到回放前面。"""
        with self.clock:
            if not replay:
                self.clients[c] = name
                return True
            snap = bytes(self.history)
            head = f"\r\n--- serial hub: replay of last {len(snap)} bytes ---\r\n".encode()
            tail = b"\r\n--- serial hub: live ---\r\n"
            try:
                c.sendall(head + snap + tail)
            except OSError as e:
                print(f"[hub] 回放失敗 {name}: {e}", flush=True)
                c.close()
                return False
            self.clients[c] = name
        return True

    def listen(self, host: str, port: int, interactive: bool) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, port))
        srv.listen(8)
        kind = "互動" if interactive else "唯讀"
        self.note(f"{kind}埠 listening {host}:{port}")
        while True:
            c, addr = srv.accept()
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            name = f"{kind}:{addr[0]}:{addr[1]}"
            if not self.attach(c, name, replay=not interactive):
                continue
            self.note(f"client 連線 {name}")
            threading.Thread(target=self.client_loop, args=(c, name, interactive), daemon=True).start()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="COM4")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--rw-port", type=int, default=7000)
    ap.add_argument("--ro-port", type=int, default=7001)
    ap.add_argument("--history", type=int, default=16384, help="新連線回放的位元組數")
    ap.add_argument("--wait-port", action="store_true", help="串口不存在時先等它出現（板子未上電）")
    args = ap.parse_args()
    if args.host not in ("127.0.0.1", "localhost"):
        print("[ERR] 只允許綁定本機（board console 是 root shell）")
        return 2
    base = LOG_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_hub_{args.port}_{args.baud}"
    try:
        hub = Hub(args.port, args.baud, base, args.history, args.wait_port)
    except serial.SerialException as e:
        print(f"[ERR] 無法開啟 {args.port}: {e}")
        return 2
    hub.note(f"{args.port} @ {args.baud} 已開啟；log -> {base}.log")
    threading.Thread(target=hub.serial_loop, daemon=True).start()
    threading.Thread(target=hub.listen, args=(args.host, args.ro_port, False), daemon=True).start()
    hub.listen(args.host, args.rw_port, True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
