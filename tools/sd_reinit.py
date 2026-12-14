#!/usr/bin/env python3
# wk_claude/tools/sd_reinit.py
"""不斷電重新初始化測試（GitLab issue #1，cosim note 3287 第 3 節、note 3303、3307）。

情境：卡已經在 High-Speed 50 MHz 正常讀寫，host 不斷電送 CMD0，讓卡回到 idle，
接著 kernel 自己的錯誤復原（mmc_blk_reset -> mmc_hw_reset -> mmc_sd_hw_reset）重新初始化卡：
400 kHz、CMD0、CMD8、ACMD41、……、切回 High-Speed。這塊板子卡槽電源 vcc3v3_sd 在裝置樹是常開，
所以 kernel 的「power cycle」實際上不會斷電，產品現場遇到資料錯誤時走的就是這一條路。

為什麼不照 cosim 的建議把 host 解除綁定再綁回去：量測時 rootfs 就在這張卡上，解除綁定等於把 rootfs 拔掉。
改用 MMC_IOC_CMD 送 CMD0（卡在 tran 狀態，資料都已經寫回），下一筆讀取就會觸發 kernel 的重新初始化，
rootfs 的區塊裝置不會消失。

每一輪：
  1. CMD13 確認卡在 tran 狀態（同時驗證 ioctl 結構正確）。
  2. 在卡上未分配區寫 4 MiB 亂數、讀回比對（O_DIRECT）。
  3. 送 CMD0（不斷電）。
  4. 讀同一段 4 MiB：這一筆會失敗、觸發 kernel 重新初始化、重試後成功；比對資料。
  5. 看 ios 是否回到 50 MHz sd high-speed；再寫另一段 4 MiB 讀回比對；讀 rootfs 區 64 MiB。
  kernel log 數：400 kHz（重新初始化次數）、50 MHz、card never left busy state、tried to HW reset、I/O error。
卡如果停在初始化不起來（出現 card never left busy state），照 cosim 的要求不重試：記錄、結束，請 Andrew 斷電一次。

測試期間 rootfs 和卡上其他分區先 fsfreeze（髒資料先寫回，期間不寫檔案系統），結束後解凍。
寫入只落在卡上未分配區（最後一個分區結尾再往後 1 GiB），和 sd_hs_check.sh 同一個位置；不碰 eMMC。
結果寫到 /dev/shm/reinit.txt（最後一行 REINIT_DONE），kernel 訊息另存 /dev/shm/reinit_kmsg.txt；
重點行同時寫進 /dev/kmsg，卡當掉、adb 進不去時也能從串口看到。

2026-12-14 起：
  - 不限 50 MHz High-Speed：開始時記下 ios（時脈／timing，例如 UHS SDR104），重新初始化後要回到同一個 ios 才算 OK。
    用途：fx6 卡在 1.8 V（UHS）下 CMD0 重新初始化。這塊板子 vmmc（vcc3v3_sd）是常開，kernel 的 power cycle 不會真的斷電，
    卡會停在 1.8 V；kernel 要靠「卡仍回報 UHS 模式 → host 切回 1.8 V」的路徑才回得去（fx6 修的就是這一點）。
  - --readonly：完全不寫卡（cosim note 3657 要求）。參考資料改成讀 rootfs 區（500 MiB、600 MiB 處各 4 MiB，
    測試期間 fsfreeze，內容不變），CMD0 前後各讀一次比對。

用法（先複製到 /dev/shm 再跑，整支程式在記憶體裡）：
  cp /root/sdtest/sd_reinit.py /dev/shm/ && nohup setsid python3 /dev/shm/sd_reinit.py [輪數，預設 3] [--readonly] > /dev/null 2>&1 < /dev/null &
"""
from __future__ import annotations

import fcntl
import mmap
import os
import struct
import subprocess
import sys
import threading
import time

OUT = "/dev/shm/reinit.txt"
KLOG = "/dev/shm/reinit_kmsg.txt"
DEV = "/dev/mmcblk1"
IOS = "/sys/kernel/debug/mmc1/ios"
DYNDBG = "/sys/kernel/debug/dynamic_debug/control"
MMC_IOC_CMD = 0xC048B300            # _IOWR(MMC_BLOCK_MAJOR=179, 0, struct mmc_ioc_cmd)，struct 72 bytes
IOC_FMT = "<iiII4I8IQ"              # write_flag is_acmd opcode arg response[4] flags blksz blocks
                                    # postsleep_min postsleep_max data_timeout_ns cmd_timeout_ms __pad data_ptr
MMC_RSP_R1 = 0x15                   # PRESENT | CRC | OPCODE
MMC_CMD_AC = 0x00
MMC_CMD_BC = 0x40
CHUNK = 4 << 20
HUNG_LINES = 2                      # 「card never left busy state」出現幾次就判定卡停住
TRIGGER_TIMEOUT = 90.0
READONLY = "--readonly" in sys.argv[1:]
RO_OFF = 500 << 20                  # 唯讀模式的參考區（rootfs 裡，fsfreeze 期間不變）
RO_OFF2 = 600 << 20

out = open(OUT, "w", encoding="utf-8", buffering=1)
klog = open(KLOG, "w", encoding="utf-8", buffering=1)


def say(msg: str, to_console: bool = False) -> None:
    out.write(msg + "\n")
    if to_console:
        try:
            with open("/dev/kmsg", "w") as k:
                k.write("<4>" + msg[:900] + "\n")
        except OSError:
            pass


class Kmsg:
    """從現在起讀 /dev/kmsg（非阻塞），只留 mmc 相關與自己的標記。"""

    def __init__(self) -> None:
        self.fd = os.open("/dev/kmsg", os.O_RDONLY | os.O_NONBLOCK)
        os.lseek(self.fd, 0, os.SEEK_END)
        self.lines: list[str] = []

    def drain(self) -> list[str]:
        new: list[str] = []
        while True:
            try:
                rec = os.read(self.fd, 8192)
            except BlockingIOError:
                break
            except BrokenPipeError:      # 緩衝區被覆蓋，跳過
                continue
            if not rec:
                break
            head, _, msg = rec.decode("utf-8", "replace").partition(";")
            ts = head.split(",")[2] if head.count(",") >= 2 else "?"
            line = f"[{int(ts) / 1e6:12.6f}] {msg.splitlines()[0] if msg else ''}"
            klog.write(line + "\n")
            new.append(line)
        self.lines.extend(new)
        return new


def ioc(fd: int, opcode: int, arg: int, flags: int) -> tuple[int, list[int]]:
    buf = bytearray(struct.pack(IOC_FMT, 0, 0, opcode, arg, 0, 0, 0, 0, flags, 0, 0, 0, 0, 0, 0, 0, 0))
    fcntl.ioctl(fd, MMC_IOC_CMD, buf, True)
    v = struct.unpack(IOC_FMT, bytes(buf))
    return 0, list(v[4:8])


def ios() -> str:
    try:
        with open(IOS) as f:
            d = dict(l.split(":", 1) for l in f.read().splitlines() if ":" in l)
    except OSError as e:
        return f"ios-unreadable({e})"
    return f"{d.get('clock', '?').strip()} / {d.get('timing spec', '?').strip()}"


def scratch_offset() -> int:
    total = int(open("/sys/block/mmcblk1/size").read())
    last = 0
    for p in os.listdir("/sys/block/mmcblk1"):
        if p.startswith("mmcblk1p"):
            s = int(open(f"/sys/block/mmcblk1/{p}/start").read())
            n = int(open(f"/sys/block/mmcblk1/{p}/size").read())
            last = max(last, s + n)
    woff_mib = last // 2048 + 1024
    if (woff_mib + 64) * 2048 >= total:
        raise RuntimeError("卡上沒有足夠的未分配區")
    return woff_mib << 20


def frozen_mounts() -> list[str]:
    ms: list[str] = []
    for l in open("/proc/mounts"):
        dev, mnt = l.split()[:2]
        if "mmcblk1" in dev or dev == "/dev/root":
            ms.append(mnt)
    return sorted(set(ms), reverse=True)


def run(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
        return f"rc={r.returncode}"
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"err={e}"


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cycles = int(args[0]) if args else 3
    if os.geteuid() != 0:
        say("[ERR] 要 root")
        return 1
    if "ff880000" not in os.path.realpath("/sys/block/mmcblk1/device"):
        say("[ERR] mmcblk1 不在 TF 卡槽")
        return 1
    name = open("/sys/block/mmcblk1/device/name").read().strip()
    rca = int(os.path.basename(os.path.realpath("/sys/block/mmcblk1/device")).split(":")[1], 16)
    start_ios = ios()
    woff = RO_OFF if READONLY else scratch_offset()
    say(f"=== REINIT card={name} rca=0x{rca:04x} cycles={cycles} ios_before={start_ios} scratch@{woff >> 20}MiB "
        f"info={open('/etc/rk_bootcard_info').read().replace(chr(10), ';')[:300] if os.path.exists('/etc/rk_bootcard_info') else '-'} "
        f"time={time.strftime('%F_%T')}")
    start_clk = start_ios.split(" ", 1)[0]
    if not start_clk.isdigit() or int(start_clk) < 25_000_000:
        say(f"[ERR] 卡不在高速模式（{start_ios}），沒有做測試")
        say("REINIT_DONE")
        return 1
    say(f"mode={'READONLY（不寫卡）' if READONLY else 'write-scratch'} must_return_to={start_ios}")

    for t in (["fsfreeze", "--version"], ["sync"]):   # 先把要用的程式讀進記憶體
        run(t)
    mounts = frozen_mounts()
    fd = os.open(DEV, os.O_RDWR | os.O_DIRECT | os.O_SYNC)
    pat = mmap.mmap(-1, CHUNK)
    got = mmap.mmap(-1, CHUNK)
    km = Kmsg()

    def dyndbg(on: bool) -> None:
        # 只開 mmc_core 裡印命令與回應的幾個函式（"file core.c" 會連其他子系統的 core.c 一起打開），加上 dw_mmc
        for q in ("module mmc_core func mmc_mrq_pr_debug", "module mmc_core func mmc_request_done",
                  "module mmc_core func mmc_set_ios", "module mmc_core func mmc_wait_for_req_done", "file dw_mmc.c"):
            try:
                with open(DYNDBG, "w") as f:
                    f.write(f"{q} {'+' if on else '-'}p\n")
            except OSError:
                pass

    result = "PASS"
    os.sync()
    for m in mounts:
        run(["fsfreeze", "-f", m])
    say(f"froze {' '.join(mounts)}")
    try:
        for c in range(1, cycles + 1):
            # 1. CMD13
            _, r = ioc(fd, 13, rca << 16, MMC_RSP_R1 | MMC_CMD_AC)
            state = (r[0] >> 9) & 0xF
            say(f"--- cycle {c}: CMD13 resp=0x{r[0]:08x} state={state} ios={ios()}")
            if state != 4:
                say("[ERR] 卡不在 tran 狀態，停止")
                result = "ABORT"
                break
            # 2. 參考資料：寫 4 MiB 讀回；唯讀模式改成同一段讀兩次
            if READONLY:
                os.preadv(fd, [pat], woff)
                os.preadv(fd, [got], woff)
            else:
                pat.seek(0)
                pat.write(os.urandom(CHUNK))
                os.pwritev(fd, [pat], woff)
                os.preadv(fd, [got], woff)
            if got[:] != pat[:]:
                say("[ERR] CMD0 之前的讀回就不對，停止")
                result = "ABORT"
                break
            km.drain()
            mark = f"REINIT_MARK cycle {c} {os.getpid()}"
            say(mark, to_console=True)
            dyndbg(True)
            # 3. CMD0
            t0 = time.monotonic()
            try:
                ioc(fd, 0, 0, MMC_CMD_BC)
                cmd0 = "ok"
            except OSError as e:
                cmd0 = f"errno={e.errno}"
            t_cmd0 = time.monotonic() - t0
            # 4. 觸發讀取（另一條執行緒，卡停住時主程式還能寫結果）
            got.seek(0)
            got.write(bytes(CHUNK))
            res: dict[str, object] = {}

            def trigger() -> None:
                t = time.monotonic()
                try:
                    os.preadv(fd, [got], woff)
                    res["rc"] = "ok"
                except OSError as e:
                    res["rc"] = f"errno={e.errno}"
                res["ms"] = int((time.monotonic() - t) * 1000)

            th = threading.Thread(target=trigger, daemon=True)
            th.start()
            hung = 0
            t1 = time.monotonic()
            while th.is_alive() and time.monotonic() - t1 < TRIGGER_TIMEOUT:
                th.join(0.2)
                hung += sum("never left busy state" in l for l in km.drain())
                if hung >= HUNG_LINES:
                    break
            time.sleep(1.0)
            km.drain()
            dyndbg(False)
            seg = km.lines[next((i for i, l in enumerate(km.lines) if l.endswith(mark)), 0):]
            n400 = sum("Bus speed (slot 0) = 400000Hz" in l for l in seg)
            n50 = sum(f"slot req {start_clk}Hz" in l for l in seg)   # 回到原本的時脈（dw_mmc 的 Bus speed 行）
            nbusy = sum("never left busy state" in l for l in seg)
            nhw = sum("tried to HW reset card" in l for l in seg)
            nio = sum("I/O error, dev mmcblk1" in l for l in seg)
            nrec = sum("recovery failed" in l for l in seg)
            acmd41 = [l for l in seg if "mmc1: req done (CMD41)" in l]
            if th.is_alive() or nbusy > 0 or (res.get("rc") != "ok" and n50 == 0):
                say(f"REINIT cycle={c} cmd0={cmd0} trigger_read={'STILL_BLOCKED' if th.is_alive() else res.get('rc')} "
                    f"after_s={time.monotonic() - t1:.1f} resets_400k={n400} back_clk={n50} never_busy={nbusy} hw_reset_err={nhw} "
                    f"io_err={nio} recovery_failed={nrec} acmd41_replies={len(acmd41)} ios={ios()}", to_console=True)
                if acmd41:
                    say(f"  first ACMD41 reply: {acmd41[0]}")
                    say(f"  last  ACMD41 reply: {acmd41[-1]}")
                say("REINIT RESULT CARD_STUCK：卡在不斷電重新初始化後沒有回來。照 cosim note 3307 不重試；請 Andrew 斷電再上電一次。", to_console=True)
                result = "CARD_STUCK"
                break
            if res.get("rc") != "ok":
                say(f"REINIT cycle={c} cmd0={cmd0} trigger_read={res.get('rc')} trigger_ms={res.get('ms')} resets_400k={n400} "
                    f"back_clk={n50} hw_reset_err={nhw} io_err={nio} recovery_failed={nrec} ios={ios()}：卡回到 50 MHz，"
                    "但觸發的那筆讀取回報錯誤；停止，不再做下一輪", to_console=True)
                result = "CHECK"
                break
            data_ok = got[:] == pat[:]
            # 5. 回來之後再寫讀一次、讀 rootfs 區
            got2 = mmap.mmap(-1, CHUNK)
            if READONLY:
                os.preadv(fd, [pat], RO_OFF2)
                os.preadv(fd, [got2], RO_OFF2)
            else:
                pat.seek(0)
                pat.write(os.urandom(CHUNK))
                os.pwritev(fd, [pat], woff + (8 << 20))
                os.preadv(fd, [got2], woff + (8 << 20))
            data2_ok = got2[:] == pat[:]
            same_mode = ios() == start_ios
            t = time.monotonic()
            big = mmap.mmap(-1, 64 << 20)
            os.preadv(fd, [big], 500 << 20)
            ms_big = int((time.monotonic() - t) * 1000)
            ok = data_ok and data2_ok and same_mode and n400 >= 1 and n50 >= 1 and nbusy == 0 and nhw == 0 and nio == 0
            say(f"REINIT cycle={c} cmd0={cmd0} cmd0_ms={t_cmd0 * 1000:.1f} trigger_read={res['rc']} trigger_ms={res['ms']} "
                f"data_after_reinit={'match' if data_ok else 'DIFFER'} resets_400k={n400} back_clk={n50} never_busy={nbusy} "
                f"hw_reset_err={nhw} io_err={nio} acmd41_replies={len(acmd41)} ios_after={ios()} same_mode={same_mode} "
                f"write_readback_after={'match' if data2_ok else 'DIFFER'} read_64MiB_ms={ms_big} "
                f"{'OK' if ok else 'CHECK'}", to_console=True)
            if acmd41:
                say(f"  last ACMD41 reply: {acmd41[-1]}")
            if not ok:
                result = "CHECK"
                if n400 == 0:
                    say("  沒有看到重新初始化（400 kHz），CMD0 可能沒有讓卡離開 tran 狀態；這一輪不算數")
            time.sleep(2)
    finally:
        if result != "CARD_STUCK":
            for m in reversed(mounts):
                run(["fsfreeze", "-u", m])
            say(f"thawed {' '.join(mounts)}")
    say(f"REINIT RESULT {result} card={name} ios_end={ios()} time={time.strftime('%F_%T')}", to_console=True)
    say("REINIT_DONE")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception as e:  # noqa: BLE001 — 板子上要把任何錯誤寫進結果檔
        say(f"[ERR] {type(e).__name__}: {e}")
        say("REINIT_DONE")
        rc = 1
    os._exit(rc)
