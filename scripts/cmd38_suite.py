#!/usr/bin/env python3
# wk_claude/scripts/cmd38_suite.py
"""卡上 Android（adb）的 CMD38（SD 抹除）實卡測試。會寫卡、會送抹除：每張卡要 Andrew 本人在我的視窗批准。

2026-12-18 Andrew 批准「1 and 2 同時做」：卡 3 fx9（rkb1）和卡 1 fx7（rkb2）各做一次，見 docs/reports/028 §12。

步驟（第 3 個參數，照順序做，例如 "bcv"）：
  a  /data runtime remount discard，寫 32 MiB、sync、刪除、sync，等 45 s
  b  同上，256 MiB，等 60 s
  c  fstrim -v /data（/data 維持 nodiscard）
  v  fstrim -v /mnt/gzpeite 和 /mnt/logo（vfat，Android 自動維護會 trim 的分區）
fstrim 用 Debian 11 rootfs 的 util-linux 2.36.1 fstrim 加它自己的 ld.so 和 .so，
先放到 /data/local/tmp/fstrim_deb/（Android toybox 沒有 fstrim）。

每一步：
  - ftrace 錄 mmc_request_start／done 和 block_rq_issue／complete，原始 trace 存 logs/。
  - 「CMD38 done → 下一個命令 start」：只有下一個是同一批的 CMD32 才算有效（否則是閒置時間）。
  - block 層 discard request 從 issue 到 complete：含 CMD32/33/38 和等卡忙完，最後一筆也量得到。
  - 有 mmc request 錯誤，或 dmesg 新增 stuck busy／-110／I/O error 行，就停在這一步。
開始前寫 128 MiB 保留檔並記 md5，最後 md5 -c；/data 一律改回 nodiscard（重開機也會回到 fstab 的 nodiscard）。

用法：
  python cmd38_suite.py rkb1 card3_fx9 bcv
"""
from __future__ import annotations

import re
import statistics
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
sys.path.insert(0, "F:/21_prj_RockChip_RK3562/wk_claude/scripts")
import android_sd_loop as L  # noqa: E402

T = "/sys/kernel/tracing"
ERR = (r"Card stuck|timed out|timeout|-110|I/O error|blk_update|F2FS-fs.*(error|Fail)|EXT4-fs error"
       r"|mmc0: .*(error|removed)")
FSTRIM_DIR = "/data/local/tmp/fstrim_deb"
FSTRIM = f"cd {FSTRIM_DIR} && ./ld-linux-aarch64.so.1 --library-path . ./fstrim -v"
RX_MMC = re.compile(r"\s(\d+\.\d+): mmc_request_(start|done): mmc0: (?:start|end) struct mmc_request\[(\w+)\]: "
                    r"cmd_opcode=(\d+)(?: cmd_arg=(0x[0-9a-f]+))?")
RX_BLK = re.compile(r"\s(\d+\.\d+): block_rq_(issue|complete): 179,0 (\w+) .*?\(\) (\d+) \+ (\d+)")
BOARD = ""
TAG = ""


def say(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {BOARD} {msg}")


def errn() -> int:
    out = L.adb("shell", f"dmesg | grep -ciE '{ERR}'")
    m = re.search(r"(\d+)", out)
    return int(m.group(1)) if m else -1


def analyze(raw: str) -> tuple[str, int]:
    """Summarize CMD38 gaps (valid only when the next command is CMD32) and block-layer discard durations."""
    ev = [(float(m.group(1)), m.group(2), m.group(4), m.group(5), ln)
          for ln in raw.splitlines() if (m := RX_MMC.search(ln))]
    s32 = s33 = None
    rows: list[tuple[int | None, int | None, float | None, str | None]] = []
    rq_err = 0
    for i, (t, kind, op, arg, ln) in enumerate(ev):
        if kind == "done" and re.search(r"(cmd_err|data_err|sbc_err|stop_err)=-[1-9]", ln):
            rq_err += 1
        if kind == "start" and op == "32":
            s32 = int(arg, 16)
        if kind == "start" and op == "33":
            s33 = int(arg, 16)
        if kind == "done" and op == "38":
            nxt = next(((t2, op2) for (t2, k2, op2, _, _) in ev[i + 1:] if k2 == "start"), (None, None))
            rows.append((s32, s33, (nxt[0] - t) * 1000 if nxt[0] is not None else None, nxt[1]))
    total = sum((b - a + 1) for a, b, _, _ in rows if a is not None and b is not None) * 512 / 2**20
    txt = f"CMD38 {len(rows)} 筆，合計 {total:.1f} MiB，mmc request 錯誤 {rq_err}"
    valid = [g for _, _, g, nop in rows if nop == "32" and g is not None]
    if valid:
        g = sorted(valid)
        txt += (f"；done→下一筆 CMD32（有效 {len(g)}/{len(rows)}）ms：中位 {statistics.median(g):.1f}、"
                f"最大 {g[-1]:.1f}；>1s {sum(x > 1000 for x in g)}")
    issue: dict[int, float] = {}
    disc: list[tuple[float, int, int]] = []
    for ln in raw.splitlines():
        m = RX_BLK.search(ln)
        if not m or "D" not in m.group(3):
            continue
        t, kind, sec, n = float(m.group(1)), m.group(2), int(m.group(4)), int(m.group(5))
        if kind == "issue":
            issue[sec] = t
        elif sec in issue:
            disc.append(((t - issue.pop(sec)) * 1000, sec, n))
    if disc:
        d = sorted(disc, reverse=True)
        txt += (f"\n    block discard {len(d)} 筆（issue→complete）：中位 {statistics.median(x[0] for x in d):.1f} ms；"
                f"最慢：" + "；".join(f"{s}+{n}（{n * 512 / 2**20:.1f} MiB）{ms:.0f} ms" for ms, s, n in d[:5]))
    return txt, rq_err


def traced(step: str, cmd: str, wait_after: int, timeout: float) -> str:
    L.adb("shell", f"echo 0 > {T}/tracing_on; echo > {T}/trace; echo 32768 > {T}/buffer_size_kb; "
                   f"echo 1 > {T}/events/mmc/mmc_request_start/enable; echo 1 > {T}/events/mmc/mmc_request_done/enable; "
                   f"echo 1 > {T}/events/block/block_rq_issue/enable; echo 1 > {T}/events/block/block_rq_complete/enable; "
                   f"echo 1 > {T}/tracing_on")
    t0 = time.time()
    out = L.adb("shell", cmd, timeout=timeout)
    dt = time.time() - t0
    time.sleep(wait_after)
    raw = L.adb("shell", f"echo 0 > {T}/tracing_on; cat {T}/trace; echo 0 > {T}/events/mmc/enable; "
                         f"echo 0 > {T}/events/block/enable", timeout=300)
    path = L.LOG_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_cmd38_{BOARD}_{TAG}_{step}.txt"
    path.write_text(raw, encoding="utf-8", newline="\n")
    last = out.strip().replace("\n", " | ") if out.strip() else "（空）"
    say(f"  {step} 指令輸出：{last}；耗時 {dt:.1f} s；trace {path.name}")
    m = re.search(r"entries-in-buffer/entries-written: (\d+)/(\d+)", raw)
    if m and m.group(1) != m.group(2):
        say(f"  {step} 注意：trace buffer 只留下 {m.group(1)}/{m.group(2)} 筆事件")
    return raw


def main() -> None:
    global BOARD, TAG
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    BOARD, TAG, steps = sys.argv[1], sys.argv[2], sys.argv[3]
    L.SERIAL = L.board_serial(BOARD)
    base_err = errn()
    say(f"開始 {TAG}，步驟 {steps}；dmesg 錯誤行基準 {base_err}")
    say("保留檔：" + L.adb("shell", "dd if=/dev/urandom of=/data/local/tmp/keep.bin bs=1m count=128 2>/dev/null; sync; "
                                   "md5sum /data/local/tmp/keep.bin | tee /data/local/tmp/keep.md5", timeout=300).strip())
    write_del = ("mount -o remount,discard /data && dd if=/dev/urandom of=/data/local/tmp/d38.bin bs=1m count={n} "
                 "2>/dev/null; sync; rm /data/local/tmp/d38.bin; sync; echo done_{n}M")
    for step in steps:
        if step == "a":
            raw = traced("a32M", write_del.format(n=32), 45, 600)
        elif step == "b":
            raw = traced("b256M", write_del.format(n=256), 60, 900)
        elif step == "c":
            L.adb("shell", "mount -o remount,nodiscard /data")
            raw = traced("c_fstrim", f"{FSTRIM} /data", 20, 3600)
        elif step == "v":
            raw = traced("v_fstrim_vfat", f"{FSTRIM} /mnt/gzpeite; {FSTRIM} /mnt/logo", 20, 3600)
        else:
            say(f"  不認得的步驟 {step}，略過")
            continue
        L.adb("shell", "mount -o remount,nodiscard /data")
        txt, rq_err = analyze(raw)
        new_err = errn() - base_err
        say(f"  {step} 結果：{txt}\n    dmesg 新增錯誤行 {new_err}")
        if rq_err or new_err > 0:
            say(f"  {step} 出現錯誤，停止後面的步驟：\n" + L.adb("shell", f"dmesg | grep -iE '{ERR}' | tail -n 8"))
            break
    md5 = L.adb("shell", "md5sum -c /data/local/tmp/keep.md5 2>&1; "
                         "mount | grep ' /data ' | tr ',' '\\n' | grep -nE '^(no)?discard$'")
    say("保留檔 md5 比對／掛載選項：" + md5.strip().replace("\n", "；"))
    say("SUITE_DONE")


if __name__ == "__main__":
    main()
