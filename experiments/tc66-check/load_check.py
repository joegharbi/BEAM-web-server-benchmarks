#!/usr/bin/env python3
"""TC66 load check: RAPL psys against the TC66 from idle to all CPUs busy.

Steps, each --step-seconds long (default 60): idle, 1, 2, 4 and 8 CPUs busy (simple busy loops, one per CPU,
CPUs in the order 0 1 2 3 4 5 6 7, so 1 to 4 are separate cores and 8 adds their twins), idle again.
Every 0.5 s: TC66 power, psys power and the average CPU frequency. The first --settle-seconds (default 5) of each
step are not used in the step averages (the change from one step to the next).

At the end, per step: TC66, psys, their difference and ratio, the frequency; then the straight line
psys = a x TC66 + b over the step averages, and the TC66's own energy counter (mWh) against the sum of its readings.

With --cpu-mhz (for example 1800, as in the papers) every CPU is fixed at that speed with turbo off, using the
framework's own set_cpu_speed, and the steps are idle, 1, 2, 3, 4, 6 and 8 CPUs, idle again (about 9 minutes).
The speed and turbo are set back at the end like the battery setting.

One setting changes always: battery charging is turned off (charge_behaviour = inhibit-charge), so the battery cannot
start charging under load and add to the TC66's reading. It is set back to what it was at the end, also after
Ctrl-C or kill. The CPU frequency is not fixed in this check (turbo as the laptop decides); the frequency column
shows what it did.

    sudo ./srv/bin/python3 experiments/tc66-check/load_check.py                 (about 7 minutes)
    sudo ./srv/bin/python3 experiments/tc66-check/load_check.py --step-seconds 20   (a quick try)
    sudo ./srv/bin/python3 experiments/tc66-check/load_check.py --cpu-mhz 1800      (paper conditions)
"""
import argparse
import csv
import glob
import multiprocessing
import os
import signal
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from idle_check import REPO, TC66, psys_domain, read_int, read_text  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "tools"))
from prepare_environment import INTEL_NO_TURBO, set_cpu_speed  # noqa: E402

STEP_S = 0.5
CPU_ORDER = [0, 1, 2, 3, 4, 5, 6, 7]
STEPS = [("idle", 0), ("1 CPU", 1), ("2 CPUs", 2), ("4 CPUs", 4), ("8 CPUs", 8), ("idle again", 0)]
STEPS_FIXED = [("idle", 0), ("1 CPU", 1), ("2 CPUs", 2), ("3 CPUs", 3), ("4 CPUs", 4), ("6 CPUs", 6),
               ("8 CPUs", 8), ("idle again", 0)]
BATTERY = "/sys/class/power_supply/BAT0/charge_behaviour"


def spin(cpu):
    os.sched_setaffinity(0, {cpu})
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    while True:
        pass


def current_choice(text):
    """'[auto] inhibit-charge force-discharge' -> 'auto'."""
    for word in text.split():
        if word.startswith("["):
            return word.strip("[]")
    return None


def mean_freq_mhz():
    vals = []
    for p in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        try:
            vals.append(read_int(p) / 1000)
        except (OSError, ValueError):
            pass
    return sum(vals) / len(vals) if vals else 0.0


def line_fit(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    b = my - a * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a * x + b)) ** 2 for x, y in zip(xs, ys))
    return a, b, 1 - ss_res / ss_tot if ss_tot else 1.0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--step-seconds", type=float, default=60)
    ap.add_argument("--settle-seconds", type=float, default=5)
    ap.add_argument("--port", default="/dev/ttyACM0")
    ap.add_argument("--cpu-mhz", type=int, default=None, help="fix every CPU at this speed, turbo off")
    args = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run with sudo (psys and the battery setting need root)")
    steps = STEPS_FIXED if args.cpu_mhz else STEPS

    psys = psys_domain()
    psys_range = read_int(os.path.join(psys, "max_energy_range_uj"))
    meter = TC66(args.port)
    first = meter.read()
    if first is None:
        sys.exit("the TC66 did not answer properly: check the micro-USB cable and the port")

    original = current_choice(read_text(BATTERY))
    workers = []
    speed_saved = {}
    turbo_saved = read_text(INTEL_NO_TURBO) if os.path.exists(INTEL_NO_TURBO) else None

    def restore():
        for w in workers:
            if w.is_alive():
                w.kill()
        workers.clear()
        if speed_saved:
            # back to the old limits: highest first, then lowest, so each write stays valid
            for path in sorted(speed_saved, key=lambda q: not q.endswith("scaling_max_freq")):
                with open(path, "w") as f:
                    f.write(str(speed_saved[path]))
            speed_saved.clear()
            print("CPU speed limits set back")
        if args.cpu_mhz and turbo_saved is not None and read_text(INTEL_NO_TURBO) != turbo_saved:
            with open(INTEL_NO_TURBO, "w") as f:
                f.write(turbo_saved)
            print(f"turbo setting set back (no_turbo = {turbo_saved})")
        if original and current_choice(read_text(BATTERY)) != original:
            with open(BATTERY, "w") as f:
                f.write(original)
            print(f"battery charging set back to '{original}'")

    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))
    rows, mwh_start, mwh_end = [], first[4], None
    out_dir = os.path.join(REPO, "results", datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_tc66-load-check")
    try:
        with open(BATTERY, "w") as f:
            f.write("inhibit-charge")
        if args.cpu_mhz:
            if turbo_saved is not None:
                with open(INTEL_NO_TURBO, "w") as f:
                    f.write("1")
            set_cpu_speed(args.cpu_mhz, speed_saved)
        print(f"battery: {read_text('/sys/class/power_supply/BAT0/status')}, "
              f"{read_text('/sys/class/power_supply/BAT0/capacity')} %, charging off for the test "
              f"(was '{original}')")
        print(f"TC66 firmware {first[3]}; {len(steps)} steps of {args.step_seconds:.0f} s; "
              f"please leave the laptop alone\n")
        print(f"{'step':<11} {'time s':>7} {'TC66 W':>8} {'psys W':>8} {'MHz':>6}")
        t0 = time.monotonic()
        last_t, last_e = t0, read_int(os.path.join(psys, "energy_uj"))
        next_t = t0
        for name, n in steps:
            for w in workers:
                w.kill()
            workers.clear()
            for cpu in CPU_ORDER[:n]:
                p = multiprocessing.Process(target=spin, args=(cpu,), daemon=True)
                p.start()
                workers.append(p)
            step_start = time.monotonic()
            while time.monotonic() - step_start < args.step_seconds:
                next_t += STEP_S
                time.sleep(max(0.0, next_t - time.monotonic()))
                r = meter.read()
                now, e = time.monotonic(), read_int(os.path.join(psys, "energy_uj"))
                de = e - last_e if e >= last_e else e + psys_range - last_e
                psys_w = de / 1e6 / (now - last_t)
                last_t, last_e = now, e
                if r is None:
                    continue
                settled = now - step_start >= args.settle_seconds
                mwh_end = r[4]
                freq = mean_freq_mhz()
                rows.append((name, round(now - t0, 3), r[0], r[1], r[2], round(psys_w, 4), round(freq), settled))
                if len(rows) % 4 == 0:
                    print(f"{name:<11} {now - t0:7.1f} {r[2]:8.3f} {psys_w:8.3f} {freq:6.0f}")
    except KeyboardInterrupt:
        restore()
        sys.exit("stopped with Ctrl-C: everything set back, nothing saved")
    finally:
        restore()

    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "readings.csv")
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows([("step", "time_s", "tc66_volt", "tc66_amp", "tc66_watt", "psys_watt",
                                  "cpu_mhz", "settled")] + rows)
    uid, gid = int(os.environ.get("SUDO_UID", 0)), int(os.environ.get("SUDO_GID", 0))
    if uid:
        for p in (out_dir, path):
            os.chown(p, uid, gid)

    print(f"\n{'step':<11} {'TC66 W':>8} {'psys W':>8} {'diff W':>7} {'psys/TC66':>9} {'MHz':>6}")
    xs, ys = [], []
    for name, _ in steps:
        s = [r for r in rows if r[0] == name and r[7]]
        if not s:
            continue
        tc = sum(r[4] for r in s) / len(s)
        ps = sum(r[5] for r in s) / len(s)
        fq = sum(r[6] for r in s) / len(s)
        xs.append(tc)
        ys.append(ps)
        print(f"{name:<11} {tc:8.2f} {ps:8.2f} {tc - ps:7.2f} {ps / tc:9.2f} {fq:6.0f}")
    if len(xs) >= 2:
        a, b, r2 = line_fit(xs, ys)
        print(f"\nstraight line over the steps: psys = {a:.3f} x TC66 {b:+.3f} W   (R^2 = {r2:.4f})")
    if mwh_end is not None:
        summed = sum(r[4] for r in rows) * STEP_S / 3.6  # W x s -> mWh
        print(f"TC66 energy counter: {mwh_end - mwh_start} mWh; sum of its readings: {summed:.0f} mWh "
              f"(the counter counts in whole mWh)")
    print(f"saved: {path}")


if __name__ == "__main__":
    main()
