"""Meter: the TC66 USB-C power meter, the power going into the laptop, measured outside it (design note 4.3, step 4).

One log for the whole session (tools/tc66.py, a reading every 0.5 s, battery charging off meanwhile); each run's
energy is cut out of it by time: the power readings added up over the run's window. It sees the laptop as a whole,
so it gives no share per part (server, load tool). Our ground truth for psys (experiments/tc66-check).
"""
import os
import subprocess
import sys
import time

from plugins.meter import SideMeter

HELPER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tc66.py")


def read_samples(path):
    """[(time, watts)] from the log; lines cut off at the end are skipped."""
    out = []
    with open(path) as fh:
        for line in fh:
            f = line.split()
            if line.startswith("#") or len(f) != 5:
                continue
            out.append((float(f[0]), float(f[3])))
    return out


def energy(samples, t0, t1):
    """Joules over [t0, t1]: the power as straight lines between readings, cut at t0 and t1. None when the readings
    do not reach both ends, or a gap is longer than 2 s (the meter missed readings)."""
    inside = [s for s in samples if t0 < s[0] < t1]
    before = [s for s in samples if s[0] <= t0][-1:]
    after = [s for s in samples if s[0] >= t1][:1]
    if not before or not after:
        return None, 0
    pts = before + inside + after
    if max(b[0] - a[0] for a, b in zip(pts, pts[1:])) > 2.0:
        return None, len(inside)

    def at(t):
        for (ta, wa), (tb, wb) in zip(pts, pts[1:]):
            if ta <= t <= tb:
                return wa + (wb - wa) * (t - ta) / (tb - ta) if tb > ta else wa
    edges = [(t0, at(t0))] + inside + [(t1, at(t1))]
    return sum((tb - ta) * (wa + wb) / 2 for (ta, wa), (tb, wb) in zip(edges, edges[1:])), len(inside)


class Plugin(SideMeter):
    # What `make help` says about it (read from this file, never imported for that)
    about = ("The TC66 USB-C meter between charger and laptop: the power going into the machine, measured outside "
             "it; adds its own columns; no readings from it stop the measurement")
    needs = ("a TC66 meter on TC66_PORT, the charger plugged in through it",
             "battery charging off while measuring (done for you)")
    settings = ("TC66_PORT",)
    usage = "METERS=scaphandre tc66"
    columns = ("Host Energy, TC66 (J)", "Energy Window Coverage, TC66")
    per_session = True
    required = True
    name = "tc66"

    @classmethod
    def check(cls, settings):
        port = settings.get("TC66_PORT") or "/dev/ttyACM0"
        out = []
        if os.path.exists(port):
            out.append(("ok", f"a device on {port}", ""))
        else:
            out.append(("fail", f"nothing on {port}: the TC66 is not plugged in, or on another port",
                        "plug it in; ls /dev/ttyACM* /dev/ttyUSB* shows the port; TC66_PORT=<port>"))
        try:
            import serial  # noqa: F401
            out.append(("ok", "pyserial is installed", ""))
        except ImportError:
            out.append(("fail", "pyserial is missing", "make install"))
        return out

    def __init__(self, log_file, port="/dev/ttyACM0", python=sys.executable):
        self.log_file, self.port, self.python = log_file, port, python
        self.process = None

    def start(self):
        """Once per session: the helper opens the TC66, turns battery charging off and starts logging."""
        os.makedirs(os.path.dirname(os.path.abspath(self.log_file)), exist_ok=True)
        self.process = subprocess.Popen(["sudo", self.python, HELPER, self.log_file, self.port],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        for _ in range(100):                              # wait for the first readings (at most 10 s)
            time.sleep(0.1)
            if self.process.poll() is not None:
                raise RuntimeError(f"TC66 failed to start: {self.process.stderr.read().strip()}")
            if os.path.exists(self.log_file) and len(read_samples(self.log_file)) >= 2:
                return
        raise RuntimeError("the TC66 gave no readings within 10 s")

    def stop(self):
        """At the end: the helper ends and sets battery charging back."""
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                subprocess.run(["sudo", "pkill", "-f", HELPER], capture_output=True, check=False)

    # -- as a side meter (plugins/meter/__init__.py SideMeter): one helper for the whole measurement
    @classmethod
    def for_run(cls, raw_prefix, session_log=""):
        return cls(session_log) if session_log else None

    def fields(self, t0, t1, cpu_s):
        t = self.window(t0, t1)
        return {"Host Energy, TC66 (J)": round(t["tc66_host_energy_j"], 6) if "tc66_host_energy_j" in t else "",
                "Energy Window Coverage, TC66": t["tc66_coverage"]}

    @classmethod
    def session_command(cls, log_file, settings, python):
        return [python, HELPER, log_file, settings.get("TC66_PORT") or "/dev/ttyACM0"]

    @classmethod
    def session_label(cls, settings):
        return f"TC66 on {settings.get('TC66_PORT') or '/dev/ttyACM0'}, battery charging off"

    def window(self, t0, t1):
        """The laptop's energy over [t0, t1] as the TC66 saw it."""
        e, n = energy(read_samples(self.log_file), t0, t1)
        if e is None:
            return {"tc66_coverage": 0.0, "tc66_samples": n}
        return {"tc66_host_energy_j": e, "tc66_host_power_w": e / (t1 - t0), "tc66_samples": n, "tc66_coverage": 1.0}
