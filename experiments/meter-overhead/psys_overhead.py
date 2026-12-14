#!/usr/bin/env python3
"""Overhead of our own psys reader (tools/psys_sampler.py, step 3b): does reading the counter raise the
laptop's power? (Run on 14 Dec 2026 with a reading every 0.1 s: no measurable cost with 4 CPUs busy, about
0.2 W at idle but unclear; the reader now reads every 0.5 s, and the idle case is to be checked with the TC66.)

Two situations: the laptop idle (the strictest case: waking up 10 times a second shows most when nothing else runs),
and 4 CPUs busy (the server's CPUs 2, 3, 6, 7, as under load). In each, --pairs pairs of --window-seconds windows:
one with the reader running, one without, in random order inside each pair. The power of every window comes from
the same counter read only twice, at the window's start and end, which costs nothing. The reader runs on the
system CPUs 0 and 4, as in run.py.

Machine as in the papers: every CPU at 1800 MHz, turbo off; battery charging off (so charging cannot change the
power). Everything is set back at the end, also after Ctrl-C or kill.

    sudo ./srv/bin/python3 experiments/meter-overhead/psys_overhead.py               (about 20 minutes)
    sudo ./srv/bin/python3 experiments/meter-overhead/psys_overhead.py --pairs 2 --window-seconds 10   (a quick try)
"""
import argparse
import csv
import multiprocessing
import os
import random
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tc66-check"))
from idle_check import REPO, psys_domain, read_int, read_text  # noqa: E402
from load_check import BATTERY, current_choice, spin  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "tools"))
from prepare_environment import INTEL_NO_TURBO, set_cpu_speed  # noqa: E402

SAMPLER = os.path.join(REPO, "tools", "psys_sampler.py")
SYSTEM_CPUS = {0, 4}
BUSY_CPUS = [2, 3, 6, 7]
T95 = {2: 12.71, 3: 4.30, 4: 3.18, 5: 2.78, 6: 2.57, 7: 2.45, 8: 2.36, 9: 2.31, 10: 2.26, 11: 2.23, 12: 2.20}


def pin_system():
    os.sched_setaffinity(0, SYSTEM_CPUS)


def window(psys, rng_uj, seconds, reader_on):
    """Mean power over one window (W), and the reader's CPU seconds in it."""
    proc, cpu_s, tmp = None, None, None
    if reader_on:
        tmp = tempfile.NamedTemporaryFile(prefix="psys-overhead-", suffix=".txt", delete=False).name
        proc = subprocess.Popen([sys.executable, SAMPLER, tmp], preexec_fn=pin_system,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)                                         # the reader started (or the same pause without it)
    t0, e0 = time.monotonic(), read_int(os.path.join(psys, "energy_uj"))
    c0 = _cpu(proc.pid) if proc else None
    time.sleep(seconds)
    t1, e1 = time.monotonic(), read_int(os.path.join(psys, "energy_uj"))
    if proc:
        cpu_s = _cpu(proc.pid) - c0
        proc.terminate()
        proc.wait(timeout=5)
        os.remove(tmp)
    de = e1 - e0 if e1 >= e0 else e1 + rng_uj - e0
    return de / 1e6 / (t1 - t0), cpu_s


def _cpu(pid):
    f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pairs", type=int, default=8)
    ap.add_argument("--window-seconds", type=float, default=30)
    ap.add_argument("--cpu-mhz", type=int, default=1800)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run with sudo (the counter, the CPU speed and the battery setting need root)")
    seed = args.seed if args.seed is not None else random.randrange(10 ** 6)
    rng = random.Random(seed)
    psys = psys_domain()
    rng_uj = read_int(os.path.join(psys, "max_energy_range_uj"))
    os.sched_setaffinity(0, SYSTEM_CPUS)

    original = current_choice(read_text(BATTERY))
    speed_saved, workers = {}, []
    turbo_saved = read_text(INTEL_NO_TURBO) if os.path.exists(INTEL_NO_TURBO) else None

    def restore():
        for w in workers:
            if w.is_alive():
                w.kill()
        workers.clear()
        if speed_saved:
            for path in sorted(speed_saved, key=lambda q: not q.endswith("scaling_max_freq")):
                with open(path, "w") as f:
                    f.write(str(speed_saved[path]))
            speed_saved.clear()
            print("CPU speed limits set back")
        if turbo_saved is not None and read_text(INTEL_NO_TURBO) != turbo_saved:
            with open(INTEL_NO_TURBO, "w") as f:
                f.write(turbo_saved)
            print(f"turbo setting set back (no_turbo = {turbo_saved})")
        if original and current_choice(read_text(BATTERY)) != original:
            with open(BATTERY, "w") as f:
                f.write(original)
            print(f"battery charging set back to '{original}'")

    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))
    rows = []
    try:
        with open(BATTERY, "w") as f:
            f.write("inhibit-charge")
        if turbo_saved is not None:
            with open(INTEL_NO_TURBO, "w") as f:
                f.write("1")
        set_cpu_speed(args.cpu_mhz, speed_saved)
        total_min = 2 * args.pairs * 2 * (args.window_seconds + 2) / 60
        print(f"seed {seed}; 2 situations x {args.pairs} pairs x 2 windows of {args.window_seconds:.0f} s "
              f"(about {total_min:.0f} min); please leave the laptop alone\n")
        print(f"{'situation':<12} {'pair':>4}  {'reader':<6} {'power W':>8} {'reader CPU s':>12}")
        for situation, cpus in (("idle", []), ("4 CPUs busy", BUSY_CPUS)):
            for cpu in cpus:
                p = multiprocessing.Process(target=spin, args=(cpu,), daemon=True)
                p.start()
                workers.append(p)
            time.sleep(5)                                 # settle into the situation
            for pair in range(1, args.pairs + 1):
                for on in rng.sample([True, False], 2):
                    w, cpu_s = window(psys, rng_uj, args.window_seconds, on)
                    rows.append((situation, pair, "on" if on else "off", round(w, 4),
                                 round(cpu_s, 3) if cpu_s is not None else ""))
                    print(f"{situation:<12} {pair:>4}  {'on' if on else 'off':<6} {w:8.3f} "
                          f"{cpu_s if cpu_s is not None else '':>12}")
            for w in workers:
                w.kill()
            workers.clear()
    except KeyboardInterrupt:
        restore()
        sys.exit("stopped with Ctrl-C: everything set back, nothing saved")
    finally:
        restore()

    out_dir = os.path.join(REPO, "results", datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_psys-overhead")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "windows.csv"), "w", newline="") as f:
        csv.writer(f).writerows([("situation", "pair", "reader", "power_w", "reader_cpu_s")] + rows)
    lines = [f"seed {seed}, {args.pairs} pairs of {args.window_seconds:.0f} s windows, CPUs at {args.cpu_mhz} MHz, "
             f"turbo off, battery charging off", ""]
    for situation in ("idle", "4 CPUs busy"):
        on = {r[1]: r[3] for r in rows if r[0] == situation and r[2] == "on"}
        off = {r[1]: r[3] for r in rows if r[0] == situation and r[2] == "off"}
        diff = [on[k] - off[k] for k in on if k in off]
        if len(diff) < 2:
            continue
        m, sd = statistics.mean(diff), statistics.stdev(diff)
        half = T95.get(len(diff), 2.0) * sd / len(diff) ** 0.5
        base = statistics.mean(off.values())
        cpu = [r[4] for r in rows if r[0] == situation and r[2] == "on" and r[4] != ""]
        lines.append(f"{situation}: reader off {base:.3f} W; on minus off {m * 1000:+.0f} mW "
                     f"(95 % range {(m - half) * 1000:+.0f} to {(m + half) * 1000:+.0f} mW), "
                     f"{100 * m / base:+.2f} % of the laptop's power; "
                     f"the reader's own CPU {statistics.mean(cpu) / args.window_seconds * 100:.2f} % of one CPU")
    with open(os.path.join(out_dir, "summary.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    uid, gid = int(os.environ.get("SUDO_UID", 0)), int(os.environ.get("SUDO_GID", 0))
    for name in (out_dir, os.path.join(out_dir, "windows.csv"), os.path.join(out_dir, "summary.txt")):
        os.chown(name, uid, gid)
    print("\n" + "\n".join(lines))
    print(f"\nsaved in {os.path.relpath(out_dir, REPO)}")


if __name__ == "__main__":
    main()
