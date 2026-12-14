#!/usr/bin/env python3
"""Root helper of the psys meter (tools/plugins/meter/psys.py): every 0.5 s, one line with the time, the laptop's
energy counter (RAPL psys, the counter Scaphandre reads too) and the CPU time of all CPUs so far (busy, and in all).

    sudo python3 tools/psys_sampler.py OUTPUT_FILE

Only the standard library, nothing else: the counter can only be read as root (energy_uj is root-only since 2020).
Lines: "<unix time> <psys energy, microjoules> <all CPUs busy, clock ticks> <all CPUs in all, idle too, clock ticks>"; the first line, starting with "#",
gives the counter's range (it starts again from 0 after that) and the clock ticks per second.
Same reading as experiments/meter-overhead/psys_sampler.py, which was checked against Scaphandre and the TC66.
"""
import glob
import os
import signal
import sys
import time

STEP_S = 0.5     # as Scaphandre; 0.1 s woke the idle laptop 10 times a second (meter-overhead/psys_overhead.py)


def psys_domain():
    for d in glob.glob("/sys/class/powercap/intel-rapl:*"):
        try:
            if open(os.path.join(d, "name")).read().strip() == "psys":
                return d
        except OSError:
            pass
    sys.exit("no RAPL psys domain on this machine")


def cpu_ticks():
    """All CPUs together: (busy = user + nice + system + irq + softirq + steal, all = busy + idle + iowait)."""
    with open("/proc/stat") as fh:
        f = [int(x) for x in fh.readline().split()[1:]]
    busy = f[0] + f[1] + f[2] + f[5] + f[6] + (f[7] if len(f) > 7 else 0)
    return busy, busy + f[3] + f[4]


def main():
    domain = psys_domain()
    energy_path = os.path.join(domain, "energy_uj")
    max_range = int(open(os.path.join(domain, "max_energy_range_uj")).read())
    running = [True]
    signal.signal(signal.SIGTERM, lambda *_: running.__setitem__(0, False))
    signal.signal(signal.SIGINT, lambda *_: running.__setitem__(0, False))
    with open(sys.argv[1], "w", buffering=1) as out:
        out.write(f"# max_energy_range_uj {max_range} clk_tck {os.sysconf('SC_CLK_TCK')}\n")
        nxt = time.time()
        while running[0]:
            now = time.time()
            energy = int(open(energy_path).read())
            busy, total = cpu_ticks()
            out.write(f"{now:.4f} {energy} {busy} {total}\n")
            nxt += STEP_S
            time.sleep(max(0.0, nxt - time.time()))


if __name__ == "__main__":
    main()
