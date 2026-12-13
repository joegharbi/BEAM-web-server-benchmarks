"""wrk2 (https://github.com/giltene/wrk2): kept only to repeat older runs (dropped 25 Nov 2026: unmaintained).
Shapes rate and connections. Latency corrected for late requests."""
import os
import re

from . import LoadGenerator


def _ms(value, unit):
    return float(value) * {"us": 1e-3, "ms": 1.0, "s": 1e3, "m": 6e4}[unit]


class Plugin(LoadGenerator):
    name = "wrk2"
    shapes = ("rate", "connections")
    latency_corrected = True

    def version_command(self):
        return [self.bin("wrk2"), "-v"]

    def command(self, shape, level, seconds, conns, raw):
        if shape == "connections":
            rate, conns = self.ctx.conn_rate, level
        elif shape == "rate":
            rate = level
        else:
            raise ValueError(f"wrk2: no shape {shape}")
        # one thread per CPU the tool may use, as oha, k6 and vegeta do by default (they size themselves to the CPUs)
        threads = min(len(self.ctx.tool_cpus or os.sched_getaffinity(0)), conns)
        return ([self.bin("wrk2"), f"-t{threads}", f"-c{conns}", f"-d{seconds}s", f"-R{rate}", "--latency",
                 self.ctx.url], None, raw + ".txt", None)

    def parse(self, raw):
        text = open(raw + ".txt").read()
        done = re.search(r"(\d+) requests in ([\d.]+)(\w+),", text)
        secs = float(done.group(2)) * {"ms": 1e-3, "s": 1.0, "m": 60.0}[done.group(3)]
        lat = {p: _ms(v, u) for p, v, u in re.findall(r"^\s+(50|99)\.000%\s+([\d.]+)(us|ms|s|m)\s*$", text, re.M)}
        sock = re.search(r"Socket errors: connect (\d+), read (\d+), write (\d+), timeout (\d+)", text)
        non2xx = re.search(r"Non-2xx or 3xx responses: (\d+)", text)
        failed = (sum(map(int, sock.groups())) if sock else 0) + (int(non2xx.group(1)) if non2xx else 0)
        total = int(done.group(1))
        return {"ok": total - (int(non2xx.group(1)) if non2xx else 0), "failed": failed, "seconds": secs,
                "p50_ms": lat.get("50"), "p99_ms": lat.get("99")}
