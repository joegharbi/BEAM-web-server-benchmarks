#!/usr/bin/env python3
"""Compare two measurements of the same campaign, server by server (step 6f: the paper campaign again on new code).

    compare_campaigns.py OLD_RESULTS NEW_RESULTS [--tolerance 5] [--out FILE]

For every (kind, server, level) measured in both: the new median next to the old median and the old range (min to
max of its repeats), for container energy, laptop energy and requests per second. A value is "same" when the new
median lies inside the old range, or within --tolerance percent of the old median; otherwise "DIFFERENT".
Also: the software of both (framework, kernel, Docker, Scaphandre, BIOS, microcode, firewall, docker-proxy) and the servers whose image changed in between,
from each folder's metadata.json. Writes markdown (to --out, else to the screen). Only the standard library and
csv_columns (old column names read under their current names).
"""
import argparse
import csv
import glob
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import csv_columns  # noqa: E402

METRICS = ["Container Energy (J)", "Host Energy (J)", "Requests/s"]
KINDS = ("static", "dynamic")
VERSIONS = ("framework_version", "kernel", "docker_version", "scaphandre_version", "python_version", "bios_version",
            "cpu_microcode", "firewall", "docker_userland_proxy")      # the last four recorded from 15 Dec 2026


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def rows(folder):
    """{(kind, server, level): {metric: [values of the repeats]}}, from every per-server CSV of the folder."""
    out = {}
    for kind in KINDS:
        for path in sorted(glob.glob(os.path.join(folder, kind, "*.csv"))):
            if path.endswith("summary.csv"):
                continue
            with open(path, newline="", encoding="utf-8") as fh:
                for raw in csv.DictReader(fh):
                    r = {csv_columns.canonical(k): v for k, v in raw.items()}
                    level = r.get("Target Rate (req/s)") or r.get("Total Requests")
                    key = (kind, r["Container Name"], f"{level}/s" if r.get("Target Rate (req/s)") else level)
                    cell = out.setdefault(key, {m: [] for m in METRICS + ["Failed Requests"]})
                    for m in cell:
                        v = number(r.get(m))
                        if v is not None:
                            cell[m].append(v)
    return out


def metadata(folder):
    try:
        with open(os.path.join(folder, "metadata.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def verdict(old, new, tolerance):
    """("same"|"DIFFERENT", new median, old median, old min, old max, percent difference) or None."""
    if not old or not new:
        return None
    o, n = statistics.median(old), statistics.median(new)
    pct = (n - o) / o * 100 if o else 0.0
    same = min(old) <= n <= max(old) or abs(pct) <= tolerance
    return ("same" if same else "DIFFERENT"), n, o, min(old), max(old), pct


def compare(old_dir, new_dir, tolerance=5.0):
    old, new = rows(old_dir), rows(new_dir)
    m_old, m_new = metadata(old_dir), metadata(new_dir)
    lines = [f"# {os.path.basename(new_dir.rstrip('/'))} against {os.path.basename(old_dir.rstrip('/'))}", "",
             f"Same = the new median inside the old range (min to max of its repeats) or within {tolerance:g} % of the "
             "old median.", "", "## Software", "", "| | old | new |", "|---|---|---|"]
    s_old, s_new = m_old.get("software_and_machine", {}), m_new.get("software_and_machine", {})
    for k in VERSIONS:
        mark = "" if s_old.get(k) == s_new.get(k) else " (changed)"
        lines.append(f"| {k} | {s_old.get(k, '?')} | {s_new.get(k, '?')}{mark} |")
    i_old, i_new = m_old.get("images", {}), m_new.get("images", {})
    rebuilt = sorted(s for s in i_new if s in i_old and i_old[s] != i_new[s])
    lines += ["", "Servers whose image changed since the old measurement: " + (", ".join(rebuilt) or "none"), ""]

    both = sorted(set(old) & set(new))
    counts = {m: [0, 0] for m in METRICS}
    table = ["## Every server and level", "", "| kind | server | level | " +
             " | ".join(f"{m}: new (old median, old range) %" for m in METRICS) + " |",
             "|---|---|---|" + "---|" * len(METRICS)]
    different = []
    for key in both:
        cells = []
        for m in METRICS:
            v = verdict(old[key][m], new[key][m], tolerance)
            if v is None:
                cells.append("–")
                continue
            word, n, o, lo, hi, pct = v
            counts[m][0 if word == "same" else 1] += 1
            cells.append(f"{'**DIFFERENT** ' if word != 'same' else ''}{n:.1f} ({o:.1f}, {lo:.1f}–{hi:.1f}) {pct:+.1f}")
            if word != "same":
                different.append((key, m, pct))
        failed = sum(new[key]["Failed Requests"])
        table.append(f"| {key[0]} | {key[1]}{' (image changed)' if key[1] in rebuilt else ''}"
                     f"{f' ({failed:.0f} failed now)' if failed else ''} | {key[2]} | " + " | ".join(cells) + " |")
    lines += ["## Summary", "", f"{len(both)} server and level pairs measured in both "
              f"({len(set(new) - set(old))} only new, {len(set(old) - set(new))} only old).", ""]
    lines += [f"- {m}: {s} same, {d} different" for m, (s, d) in counts.items()]
    if different:
        lines += ["", "Different (largest first):", ""]
        lines += [f"- {k[1]} {k[2]} {m}: {pct:+.1f} %" for k, m, pct in sorted(different, key=lambda x: -abs(x[2]))]
    return "\n".join(lines + [""] + table) + "\n", counts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--tolerance", type=float, default=5.0, help="percent (default 5)")
    ap.add_argument("--out", help="write the markdown here")
    a = ap.parse_args()
    text, _ = compare(a.old, a.new, a.tolerance)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(text.split("## Every server")[0].rstrip())
        print(f"\nFull table: {a.out}")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
