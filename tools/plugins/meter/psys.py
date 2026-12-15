"""Meter: our own reader of the laptop's energy counter (RAPL psys), next to Scaphandre (design note 4.3, step 3b).

The laptop's energy over a window is the counter's difference, read every 0.5 s by tools/psys_sampler.py. A part's
share (server, load tool, docker-proxy) is its CPU time over the machine's total CPU time in the same window (all
CPUs, idle time included, from /proc/stat), times the laptop's energy (agreed 4 Oct 2026). Scaphandre divides the
same way, so both meters' shares can be compared directly. Fewer moving parts than Scaphandre: no process list, no top-50 cut-off.
"""
import os
import subprocess
import sys
import time

from plugins.meter import SideMeter

SAMPLER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "psys_sampler.py")


def read_samples(path):
    """[(time, energy in J from the first sample, all CPUs busy in s, all CPUs in all in s)], restarts undone."""
    out, wrap, hz, last, extra = [], None, 100, None, 0
    with open(path) as fh:
        for line in fh:
            f = line.split()
            if line.startswith("#"):
                wrap, hz = int(f[f.index("max_energy_range_uj") + 1]), int(f[f.index("clk_tck") + 1])
                continue
            if len(f) != 4:
                continue                                   # a line cut off when the sampler was stopped
            t, uj, ticks, total = float(f[0]), int(f[1]), int(f[2]), int(f[3])
            if last is not None and uj < last:
                extra += wrap or 0                         # the counter started again from 0
            last = uj
            out.append((t, (uj + extra) / 1e6, ticks / hz, total / hz))
    if out:
        e0 = out[0][1]
        out = [(t, e - e0, b, a) for t, e, b, a in out]
    return out


def _at(samples, t):
    """Energy, busy and total CPU seconds at time t, on the line between the two nearest samples."""
    for a, b in zip(samples, samples[1:]):
        if a[0] <= t <= b[0]:
            k = (t - a[0]) / (b[0] - a[0]) if b[0] > a[0] else 0.0
            return tuple(x + k * (y - x) for x, y in zip(a[1:], b[1:]))
    return None


class Plugin(SideMeter):
    # What `make help` says about it (read from this file, never imported for that)
    about = ("Our own reader of the laptop's whole energy counter (RAPL psys) every 0.5 s; the server's share by "
             "its CPU time; adds its own columns; if it cannot start, they stay empty and the run goes on")
    needs = ("the RAPL psys counter (most Intel laptops)", "root, through sudo")
    settings = ()
    usage = "METERS=scaphandre psys"
    columns = ("Host Energy, psys (J)", "Container Energy, psys (J)", "Energy Window Coverage, psys")
    per_session = False
    required = False
    name = "psys"

    @classmethod
    def check(cls, settings):
        import glob
        for d in glob.glob("/sys/class/powercap/intel-rapl:*"):
            try:
                with open(os.path.join(d, "name")) as fh:
                    if fh.read().strip() == "psys":
                        return [("ok", "the psys energy counter is there", "")]
            except OSError:
                pass
        return [("warn", "no psys energy counter on this machine: its columns will stay empty",
                 "METERS without psys")]

    def __init__(self, output_file, python=sys.executable):
        self.output_file = output_file
        self.python = python
        self.process = None

    def start(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.output_file)), exist_ok=True)
        self.process = subprocess.Popen(["sudo", self.python, SAMPLER, self.output_file],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        for _ in range(50):                               # wait for the first readings (at most 5 s)
            time.sleep(0.1)
            if self.process.poll() is not None:
                raise RuntimeError(f"psys sampler failed to start: {self.process.stderr.read().strip()}")
            if os.path.exists(self.output_file) and sum(1 for _ in open(self.output_file)) >= 3:
                return
        raise RuntimeError("psys sampler wrote nothing within 5 s")

    def stop(self):
        self.process.terminate()                          # sudo passes it on; the sampler ends its loop
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            subprocess.run(["sudo", "pkill", "-f", SAMPLER], capture_output=True, check=False)

    # -- as a side meter of measure_core (plugins/meter/__init__.py SideMeter)
    @classmethod
    def for_run(cls, raw_prefix, session_log=""):
        return cls(raw_prefix + ".psys.txt")

    def start_run(self):
        self.start()

    def stop_run(self):
        self.stop()

    def fields(self, t0, t1, cpu_s):
        p = self.window(t0, t1, cpu_s)
        return {"Host Energy, psys (J)": round(p["psys_host_energy_j"], 6) if "psys_host_energy_j" in p else "",
                "Container Energy, psys (J)": round(p["psys_server_energy_j"], 6)
                if p.get("psys_server_energy_j") is not None else "",
                "Energy Window Coverage, psys": p["psys_coverage"]}

    def discard_raw(self):
        os.remove(self.output_file)

    def window(self, t0, t1, cpu_s=None):
        """The laptop's energy over [t0, t1], and each part's share: cpu_s = {"server": CPU seconds, ...}."""
        samples = read_samples(self.output_file)
        a, b = _at(samples, t0), _at(samples, t1)
        if a is None or b is None or t1 <= t0:
            return {"psys_coverage": 0.0}
        host, busy, total = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        out = {"psys_host_energy_j": host, "psys_host_power_w": host / (t1 - t0), "psys_coverage": 1.0,
               "psys_samples": sum(1 for s in samples if t0 <= s[0] <= t1),
               "psys_cpu_busy_s": round(busy, 2), "psys_cpu_total_s": round(total, 2)}
        for part, s in (cpu_s or {}).items():
            out[f"psys_{part}_energy_j"] = host * s / total if total > 0 and s is not None else None
        return out
