#!/usr/bin/env python3
"""The per-session side meters of a measurement, for run_benchmarks.sh.

    meters.py session METERS...

One line per side meter in METERS that records for the whole session (plugins/meter/<name>.py with
per_session = True), tab separated:  name, label, then the command that records (run as root by the caller,
with the log file in place of {log}). The meter's own settings are read from the CFG_<SETTING> environment
variables run_benchmarks.sh sets (e.g. CFG_TC66_PORT). The primary meter (the first name) never appears.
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


def main(argv):
    if len(argv) < 1 or argv[0] != "session":
        print(__doc__.strip(), file=sys.stderr)
        return 2
    for name, label, command in session_meters(" ".join(argv[1:]).split()):
        print("\t".join([name, label, *command]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
