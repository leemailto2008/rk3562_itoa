#!/usr/bin/env python3
"""開機期間記錄「誰讀了哪些檔案、讀了多少」和每 0.5 s 的讀取量，按 boot_progress 階段統計。

只讀不寫：追蹤緩衝在 RAM（tracefs），結果用 adb exec-out 拉回電腦，不在板子上存檔。
- adb 一連上就開 android_fs_dataread_start 追蹤（trace_clock local = dmesg 時鐘 ≈ 從重置起算），
  用 trace_pipe 串流到電腦。adbd 在 SD 開機約 15 s 才起來，之前的讀取抓不到。
- 每 0.5 s 取樣 /proc/diskstats（dm-* 加總；eMMC 開機期間 rc 會關 mmcblk2 iostats）、
  /proc/pressure/io、procs_blocked。
- boot_completed 後停止追蹤，還原設定，收 logcat events/main/system 與 dmesg，產生 report.txt。

用法：
  python sd_boot_trace.py --serial <adb-serial> --label card1 --trigger none   # 等人上電
  python sd_boot_trace.py --serial <adb-serial> --label emmc --trigger reboot
"""
from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

WK = Path(__file__).resolve().parent.parent
ADB = WK / "tmp" / "adb_tools" / "adb" / "adb.exe"
TR = "/sys/kernel/tracing"
EV = f"{TR}/events/android_fs/android_fs_dataread_start/enable"
SETUP = (f"echo 0 > {TR}/tracing_on; echo > {TR}/trace; echo local > {TR}/trace_clock; "
         f"echo 4096 > {TR}/buffer_size_kb; echo 1 > {EV}; echo 1 > {TR}/tracing_on; "
         "cat /proc/uptime; echo SDBT_MARK > /dev/kmsg")
# pkill 的樣式用 [t]racing，免得比對到執行這行指令的 shell 自己（之前就是這樣把自己砍掉）
TEARDOWN = (f"echo 0 > {TR}/tracing_on; echo 0 > {EV}; echo 7 > {TR}/buffer_size_kb; echo ok; "
            "pkill -f 'cat /sys/kernel/[t]racing/trace_pipe'")
SAMPLE = ("cat /proc/uptime; grep -E ' (mmcblk[0-9]|dm-[0-9]+) ' /proc/diskstats; "
          "head -1 /proc/pressure/io; grep -E '^(cpu |procs_blocked)' /proc/stat; "
          "echo bc=$(getprop sys.boot_completed)")
TRACE_RE = re.compile(r"\s(\d+\.\d+): android_fs_dataread_start: entry_name (.*?), offset (\d+), "
                      r"bytes (\d+), cmdline (.*?), pid (\d+), i_size")
PHASES = ["boot_progress_start", "boot_progress_preload_start", "boot_progress_preload_end",
          "boot_progress_system_run", "boot_progress_pms_ready", "boot_progress_ams_ready",
          "boot_progress_enable_screen"]


def adb(serial: str, *args: str, timeout: float = 20) -> str:
    try:
        r = subprocess.run([str(ADB), "-s", serial, *args], capture_output=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return r.stdout
    except subprocess.TimeoutExpired:
        return ""


def wait_adb(serial: str, limit: float) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if adb(serial, "shell", "echo up", timeout=3).strip() == "up":
            return True
        time.sleep(0.2)
    return False


def offset_s(dmesg: str, props: str, setup: str = "") -> float | None:
    """kernel 計時起點（boot_progress、/proc/uptime、trace local 時鐘的 0）在 dmesg 時鐘上的位置。

    優先用開追蹤時寫進 kmsg 的 SDBT_MARK（緊接在 cat /proc/uptime 之後），否則用 ueventd 推算（約大 0.05 s）。
    """
    mk = re.search(r"\[\s*(\d+\.\d+)\][^\n]*SDBT_MARK", dmesg)
    if mk and setup.split():
        return float(mk.group(1)) - float(setup.split()[0])
    m = re.search(r"\[\s*(\d+\.\d+)\][^\n]*ueventd: Coldboot took (\d+\.\d+) seconds", dmesg)
    p = re.search(r"\[ro\.boottime\.ueventd\]: \[(\d+)\]", props)
    if not (m and p):
        return None
    return float(m.group(1)) - float(m.group(2)) - int(p.group(1)) / 1e9


def parse_samples(text: str) -> list[tuple[float, float, float, int]]:
    """回傳 (uptime s, dm 讀取 MiB 累計, io some avg10, procs_blocked)。"""
    out = []
    for blk in text.split("=== ")[1:]:
        lines = blk.splitlines()
        try:
            up = float(lines[1].split()[0])
        except (IndexError, ValueError):
            continue
        sect = sum(int(f[5]) for f in (ln.split() for ln in lines) if len(f) > 5 and f[2].startswith("dm-"))
        psi = re.search(r"avg10=(\d+\.\d+)", blk)
        pb = re.search(r"procs_blocked (\d+)", blk)
        out.append((up, sect * 512 / 2**20, float(psi.group(1)) if psi else -1.0, int(pb.group(1)) if pb else -1))
    return out


def report(d: Path) -> str:
    dm = (d / "dmesg.txt").read_text(encoding="utf-8", errors="replace")
    props = (d / "props.txt").read_text(encoding="utf-8", errors="replace")
    ev = (d / "logcat_events.txt").read_text(encoding="utf-8", errors="replace")
    setup_f = d / "setup.txt"
    off = offset_s(dm, props, setup_f.read_text(encoding="utf-8") if setup_f.exists() else "")
    if off is None:
        return "找不到 ueventd 時間，無法換算"
    marks: list[tuple[str, float]] = []
    for name in PHASES:
        m = re.search(rf"I {name}: (\d+)", ev)
        if m:
            marks.append((name.replace("boot_progress_", ""), int(m.group(1)) / 1000 + off))
    bc = re.search(r"\[\s*(\d+\.\d+)\][^\n]*processing action \(sys\.boot_completed=1\)", dm)
    smp = parse_samples((d / "samples.txt").read_text(encoding="utf-8", errors="replace"))
    if not bc:  # dmesg 偶爾漏掉 init 的這行：用取樣看到 bc=1 的時刻
        raw = (d / "samples.txt").read_text(encoding="utf-8", errors="replace").split("=== ")[1:]
        for blk in raw:
            if "bc=1" in blk:
                bc_t = float(blk.splitlines()[1].split()[0]) + off
                break
        else:
            bc_t = None
    else:
        bc_t = float(bc.group(1))
    if bc_t:
        marks.append(("boot_completed", bc_t))
    trace = [(float(m.group(1)) + off, m.group(2), int(m.group(4)), m.group(5))  # trace local 時鐘 = uptime 基準
             for m in TRACE_RE.finditer((d / "trace.txt").read_text(encoding="utf-8", errors="replace"))]
    rep = [f"# sd_boot_trace report  {d.name}", f"kernel 計時起點 = dmesg {off:.3f} s（以下時間都是 dmesg 時鐘 ≈ 從重置起算）",
           f"追蹤事件 {len(trace)} 筆，第一筆 {trace[0][0]:.2f} s" if trace else "沒有追蹤事件",
           f"取樣 {len(smp)} 次，第一次 {smp[0][0] + off:.2f} s" if smp else "沒有取樣", ""]
    rep.append("== 階段")
    t_first = trace[0][0] if trace else 0.0
    bounds = [("追蹤開始", t_first)] + [(n, t) for n, t in marks if t > t_first]
    rep.append("（追蹤開始前的階段：" + ", ".join(f"{n} {t:.2f}" for n, t in marks if t <= t_first) + "）")
    for (n0, t0), (n1, t1) in zip(bounds, bounds[1:]):
        seg = [x for x in trace if t0 <= x[0] < t1]
        mib = sum(x[2] for x in seg) / 2**20
        ss = [s for s in smp if t0 <= s[0] + off < t1]
        dev = ""
        if len(ss) >= 2:
            dt_s = ss[-1][0] - ss[0][0]
            dmib = ss[-1][1] - ss[0][1]
            dev = (f"  裝置讀 {dmib:6.1f} MiB / {dt_s:4.1f} s = {dmib / dt_s if dt_s else 0:5.1f} MiB/s"
                   f"  io壓力avg10 {sum(s[2] for s in ss) / len(ss):5.1f}%  blocked {sum(s[3] for s in ss) / len(ss):4.1f}")
        rep.append(f"{n0:>14} → {n1:<14} {t0:6.2f}–{t1:6.2f} s ({t1 - t0:5.2f} s)  檔案讀 {mib:6.1f} MiB{dev}")
        by_file = collections.Counter()
        by_cmd = collections.Counter()
        for _, f, b, c in seg:
            by_file[f] += b
            by_cmd[c] += b
        rep += [f"      {b / 2**20:6.1f} MiB  {f}" for f, b in by_file.most_common(8)]
        rep.append("      程序: " + ", ".join(f"{c} {b / 2**20:.1f}" for c, b in by_cmd.most_common(6)))
    rep += ["", "== 每秒裝置讀取（dm 加總）"]
    last = None
    for up, mib, psi, pb in smp:
        if last is None or up - last[0] >= 0.95:
            if last is not None:
                rep.append(f"  {last[0] + off:6.2f}–{up + off:6.2f} s  {(mib - last[1]) / (up - last[0]):5.1f} MiB/s"
                           f"  io壓力 {psi:5.1f}%  blocked {pb}")
            last = (up, mib)
    return "\n".join(rep)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--trigger", choices=["reboot", "none"], default="none")
    ap.add_argument("--limit", type=float, default=1800, help="等 adb 的秒數")
    ap.add_argument("--report-only", type=Path, help="只對既有資料夾重算 report")
    a = ap.parse_args()
    if a.report_only:
        txt = report(a.report_only)
        (a.report_only / "report.txt").write_text(txt + "\n", encoding="utf-8")
        print(txt)
        return 0

    d = WK / "logs" / f"{datetime.now():%Y%m%d_%H%M%S}_sd_boot_trace_{a.label}"
    d.mkdir(parents=True)
    if a.trigger == "reboot":
        adb(a.serial, "reboot")
        time.sleep(3)
    print(f"[{time.strftime('%H:%M:%S')}] 等 adb …", flush=True)
    if not wait_adb(a.serial, a.limit):
        print("等不到 adb")
        return 1
    setup_out = adb(a.serial, "shell", SETUP).strip()
    (d / "setup.txt").write_text(setup_out + "\n", encoding="utf-8")
    print(f"[{time.strftime('%H:%M:%S')}] adb 上線，開追蹤: uptime {setup_out}", flush=True)
    with (d / "trace.txt").open("wb") as tf, (d / "samples.txt").open("w", encoding="utf-8") as sf:
        pipe = subprocess.Popen([str(ADB), "-s", a.serial, "exec-out", f"cat {TR}/trace_pipe"], stdout=tf)
        done_at = None
        try:
            while True:
                s = adb(a.serial, "shell", SAMPLE, timeout=5)
                sf.write(f"=== {time.time():.3f}\n{s}")
                sf.flush()
                if "bc=1" in s and done_at is None:
                    done_at = time.monotonic()
                    print(f"[{time.strftime('%H:%M:%S')}] boot_completed=1", flush=True)
                if done_at and time.monotonic() - done_at > 3:
                    break
                time.sleep(0.5)
        finally:
            print("teardown:", adb(a.serial, "shell", TEARDOWN).strip(), flush=True)
            time.sleep(1)
            pipe.terminate()
    (d / "dmesg.txt").write_text(adb(a.serial, "shell", "dmesg", timeout=60), encoding="utf-8")
    (d / "props.txt").write_text(adb(a.serial, "shell", "getprop"), encoding="utf-8")
    (d / "logcat_events.txt").write_text(adb(a.serial, "logcat", "-d", "-b", "events", timeout=60), encoding="utf-8")
    (d / "logcat_main.txt").write_text(adb(a.serial, "logcat", "-d", "-b", "main,system", timeout=60), encoding="utf-8")
    txt = report(d)
    (d / "report.txt").write_text(txt + "\n", encoding="utf-8")
    print(txt)
    print(f"\n已存：{d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
