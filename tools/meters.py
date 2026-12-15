#!/usr/bin/env python3
"""The meters of a measurement, for run_benchmarks.sh.

    meters.py session METERS...
    meters.py check METERS...

One line per side meter in METERS that records for the whole session (plugins/meter/<name>.py with
per_session = True), tab separated:  name, label, then the command that records (run as root by the caller,
with the log file in place of {log}). The meter's own settings are read from the CFG_<SETTING> environment
variables run_benchmarks.sh sets (e.g. CFG_TC66_PORT). The primary meter (the first name) never appears.

check: each meter's own check (its class method check(), as make doctor) before anything starts. One line per
problem, tab separated: state (fail or warn) and the text with what to do. A problem of the primary meter or of a
required side meter is a fail (exit 1); of another side meter only a warning (its columns stay empty).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import plugins  # noqa: E402

LOG = "{log}"


def session_meters(meters, env=None, python=sys.executable):
    """[(name, label, command)] for the per-session side meters among `meters` (the METERS words)."""
    env = os.environ if env is None else env
    cards = {c.key: c for c in plugins.catalog("meter")}
    rows = []
    for name in meters[1:]:
        card = cards.get(name)
        if card is None or card.primary or not card.per_session:
            continue
        settings = {s: env.get(f"CFG_{s}", "") for s in card.settings}
        cls = plugins.side_meter(name)
        rows.append((name, cls.session_label(settings), cls.session_command(LOG, settings, python)))
    return rows


def check(meters, env=None):
    """[(state, text)] of the problems of these meters on this machine (nothing when all is well)."""
    env = os.environ if env is None else env
    cards = {c.key: c for c in plugins.catalog("meter")}
    out = []
    for name in meters:
        card = cards.get(name)
        if card is None:
            continue                                  # bench_config already refused an unknown meter
        settings = {k[4:]: v for k, v in env.items() if k.startswith("CFG_")}
        must = card.primary or card.required
        for state, what, fix in plugins.check("meter", name, settings):
            if state == "ok":
                continue
            state = "fail" if state == "fail" and must else "warn"
            note = "" if must or state != "warn" or "stay empty" in what else "; its columns stay empty"
            out.append((state, f"{name} meter: {what}{note}" + (f" (fix: {fix})" if fix else "")))
    return out


def main(argv):
    if len(argv) >= 1 and argv[0] == "check":
        problems = check(" ".join(argv[1:]).split())
        for state, text in problems:
            print(f"{state}\t{text}")
        return 1 if any(s == "fail" for s, _ in problems) else 0
    if len(argv) < 1 or argv[0] != "session":
        print(__doc__.strip(), file=sys.stderr)
        return 2
    for name, label, command in session_meters(" ".join(argv[1:]).split()):
        print("\t".join([name, label, *command]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
