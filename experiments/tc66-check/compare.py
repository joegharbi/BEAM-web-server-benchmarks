#!/usr/bin/env python3
"""Compare the whole-laptop energy of each framework run: psys (the framework's Host Energy) against the TC66.

For every run in the results folder it takes the load window (raw/*.window.json: load start and end, Unix time)
and sums the TC66 log over exactly that window. Then, per variant (busy-waiting as built = on, -nobw = off):
medians, and how much the laptop saves with busy-waiting off, by each meter.

    ./srv/bin/python3 experiments/tc66-check/compare.py results/<framework run folder> results/<time>_tc66-log/tc66.csv
"""
import csv
import glob
import json
import os
import statistics as st
import sys


def tc66_energy(log, t0, t1):
    """Joules between t0 and t1: the readings in the window as a step function (each holds until the next)."""
    pts = [(t, w) for t, w in log if t0 - 1.0 <= t <= t1 + 1.0]
    if len(pts) < 4:
        return None, 0
    energy, n = 0.0, 0
    for (ta, wa), (tb, _) in zip(pts, pts[1:]):
        lo, hi = max(ta, t0), min(tb, t1)
        if hi > lo:
            energy += wa * (hi - lo)
        if t0 <= ta <= t1:
            n += 1
    return energy, n


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    folder, log_path = sys.argv[1], sys.argv[2]
    with open(log_path) as f:
        log = [(float(r["epoch_s"]), float(r["tc66_watt"])) for r in csv.DictReader(f)]
    runs = []
    for p in sorted(glob.glob(os.path.join(folder, "raw", "*.window.json"))):
        w = json.load(open(p))
        t0, t1 = w["load_start_epoch"], w["load_end_epoch"]
        e, n = tc66_energy(log, t0, t1)
        if e is None:
            print(f"no TC66 readings for {os.path.basename(p)}: was the logger running?")
            continue
        variant = "off" if "nobw" in w["container_name"] else "on"
        runs.append((variant, t1 - t0, w["host_energy_j"], e, n, w["energy_j"]))

    print(f"{'busy-wait':>9} {'seconds':>8} {'psys J':>8} {'TC66 J':>8} {'psys/TC66':>9} {'readings':>8} {'server J':>8}")
    for v, d, ps, tc, n, sv in runs:
        print(f"{v:>9} {d:8.1f} {ps:8.1f} {tc:8.1f} {ps / tc:9.3f} {n:8d} {sv:8.2f}")

    med = {}
    for v in ("on", "off"):
        sel = [r for r in runs if r[0] == v]
        if sel:
            med[v] = (st.median(r[2] for r in sel), st.median(r[3] for r in sel), st.median(r[5] for r in sel), len(sel))
    print()
    for v, (ps, tc, sv, n) in med.items():
        print(f"busy-wait {v:>3}: {n} runs, median psys {ps:.1f} J, TC66 {tc:.1f} J, server (Scaphandre) {sv:.2f} J")
    if "on" in med and "off" in med:
        for name, i in (("psys", 0), ("TC66", 1)):
            on, off = med["on"][i], med["off"][i]
            print(f"whole laptop saves with busy-waiting off, by {name}: {100 * (on - off) / on:.1f} %")
        print(f"server energy on / off (Scaphandre): {med['on'][2] / med['off'][2]:.1f} x")


if __name__ == "__main__":
    main()
