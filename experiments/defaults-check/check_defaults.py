#!/usr/bin/env python3
"""Do the default load length (60 s) and warm-up (20 s) hold up? Answered from runs already measured, using the
per-second recorder series of run.py (raw/<run>.series.json: server power, laptop power, server CPU, request
bytes per second). No new measurement.

1. Length. For every held run of the energy-against-load curve: the mean server power and laptop power over the
   first 10, 15, 30 and 45 s against the whole steady part (seconds 1 to 58; the first and the last two
   seconds of a series are partial: the load starts and ends inside them), and how much the repeats of the same server, deploy and load level
   disagree (coefficient of variation) with each length. If 30 s gives the same mean and the same spread as 60 s,
   60 s is on the safe side; if the numbers still move between 45 and 60 s, it is too short.
2. Warm-up. The first loaded run after each server start (it came right after the 20 s warm-up) against all later
   runs of the same server: the server's CPU time per request byte in seconds 1 to 10 compared with seconds 11 to
   58. If the server were still warming up, the first run's first seconds would cost clearly more than the rest,
   and more than in later runs.

    ./srv/bin/python3 experiments/defaults-check/check_defaults.py results/<load-tools folder> [more folders]
"""
import glob
import json
import os
import re
import statistics as st
import sys
from collections import defaultdict

JAVA = ("java", "netty", "spring")
WINDOWS = (10, 15, 30, 45, 58)
FULL = 58   # entries 1..58: entry 0 is the start second, 59 and 60 hold the end of the load (partial)


def family(server):
    return "Java" if server.startswith(JAVA) else "Erlang"


def series(folder, run):
    m = re.search(r"/raw/([^/\s]+)\.json", run["command"])   # the tool's output file (the folder may hold spaces)
    if not m:
        return None
    path = os.path.join(folder, "raw", m.group(1) + ".series.json")
    if not os.path.exists(path):
        return None
    s = json.load(open(path))
    return s if len(s) >= 55 else None


def series_for(folder, run):
    """The series file of a run: raw/<server>_<deploy>_<repeat>_<level>_<tool>.series.json."""
    base = f"{run['server']}_{run['deploy']}_{run['repeat']}_{run['level']}_{run['tool']}"
    for cand in (base, f"{base}_{run['phase']}"):
        path = os.path.join(folder, "raw", cand + ".series.json")
        if os.path.exists(path):
            s = json.load(open(path))
            return s if len(s) >= 55 else None
    found = series(folder, run)
    if found:
        return found
    if run.get("phase") == "curve":   # tools without an output file (wrk2): <base>_curve<percent>.series.json
        hits = glob.glob(os.path.join(folder, "raw", glob.escape(base) + "_curve*.series.json"))
        if len(hits) == 1:
            s = json.load(open(hits[0]))
            return s if len(s) >= 55 else None
    return None


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def cv(xs):
    return st.stdev(xs) / st.mean(xs) * 100 if len(xs) >= 2 and st.mean(xs) else None


def check_length(runs_by_folder):
    print("1. LENGTH: mean power over the first N seconds against the whole steady part (s 1-58) of 60 s runs\n"
          "   (energy-against-load curve, held runs)\n")
    for key in ("server_w", "laptop_w"):
        shift = {w: [] for w in WINDOWS}
        groups = defaultdict(lambda: {w: [] for w in WINDOWS})
        n = 0
        for folder, runs in runs_by_folder:
            for r in runs:
                if r.get("phase") != "curve" or not r.get("held") or r.get("tool") == "idle":
                    continue
                s = series_for(folder, r)
                if not s:
                    continue
                full = mean(x.get(key) for x in s[1:FULL + 1])
                if not full:
                    continue
                n += 1
                for w in WINDOWS:
                    part = mean(x.get(key) for x in s[1:w + 1])
                    shift[w].append(abs(part / full - 1) * 100)
                    groups[(folder, r["server"], r["deploy"], r["level"])][w].append(part)
        label = "server power" if key == "server_w" else "laptop power"
        print(f"  {label} ({n} runs)")
        print(f"    {'first N s':>10} {'differs from the s 1-58 mean (median, 90th pct)':>50} {'spread of repeats (median CV)':>31}")
        for w in WINDOWS:
            d = sorted(shift[w])
            cvs = [c for g in groups.values() if len(g[w]) >= 2 for c in [cv(g[w])] if c is not None]
            p90 = d[int(0.9 * (len(d) - 1))] if d else float("nan")
            print(f"    {w:>10} {st.median(d):>36.2f} % {p90:>9.2f} % {st.median(cvs):>29.2f} %")
        print()


def check_warmup(runs_by_folder):
    print("2. WARM-UP: server CPU per request byte, seconds 1-10 against 11-58 (+ = the start costs more)\n")
    rows = defaultdict(lambda: {"first": [], "later": []})
    for folder, runs in runs_by_folder:
        seen = set()
        for r in sorted(runs, key=lambda x: x["start_epoch"]):
            if r.get("tool") == "idle" or not r.get("held"):
                continue
            k = (folder, r["server"], r["deploy"], r["repeat"])
            which = "later" if k in seen else "first"
            seen.add(k)
            s = series_for(folder, r)
            if not s:
                continue

            def cost(part):
                v = [x["server_cpus_used"] / x["requests_bytes_per_s"] for x in part
                     if x.get("server_cpus_used") is not None and x.get("requests_bytes_per_s")]
                return mean(v)
            a, b = cost(s[1:11]), cost(s[11:FULL + 1])
            if a and b:
                rows[family(r["server"])][which].append((a / b - 1) * 100)
    print(f"  {'servers':<8} {'run':<28} {'runs':>5} {'median':>8} {'10th pct':>9} {'90th pct':>9}")
    for fam in sorted(rows):
        for which, label in (("first", "first run after the warm-up"), ("later", "all later runs")):
            d = sorted(rows[fam][which])
            if d:
                print(f"  {fam:<8} {label:<28} {len(d):>5} {st.median(d):>7.1f}% {d[int(0.1 * (len(d) - 1))]:>8.1f}%"
                      f" {d[int(0.9 * (len(d) - 1))]:>8.1f}%")
    print()


def main():
    folders = sys.argv[1:]
    if not folders:
        sys.exit(__doc__)
    runs_by_folder = []
    for f in folders:
        with open(os.path.join(f, "runs.jsonl")) as fh:
            runs_by_folder.append((f, [json.loads(line) for line in fh if line.strip()]))
    print("folders: " + ", ".join(os.path.basename(f.rstrip("/")) for f in folders) + "\n")
    check_length(runs_by_folder)
    check_warmup(runs_by_folder)


if __name__ == "__main__":
    main()
