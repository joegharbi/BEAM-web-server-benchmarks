"""wrk2 (https://github.com/giltene/wrk2): kept only to repeat older runs (dropped 25 Nov 2026: unmaintained).
Shapes rate and connections. Latency corrected for late requests."""
import os
import re

from . import LoadGenerator


def _ms(value, unit):
    return float(value) * {"us": 1e-3, "ms": 1.0, "s": 1e3, "m": 6e4}[unit]


class Plugin(LoadGenerator):
    # What `make help` says about it (read from this file, never imported for that)
    about = "A fixed rate, latency corrected; unmaintained, kept to repeat older runs"
    needs = ("wrk2 (experiments/load-tools/install.sh); OpenSSL on a client machine",)
    settings = ("HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS")
    usage = "LOAD_TOOL=wrk2"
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
        # p95 is not in wrk2's short list; its detailed table (value in ms, then the percentile) has a 0.950000 row
        p95 = next((float(v) for v, p in re.findall(r"^\s+([\d.]+)\s+(0\.\d+|1\.0+)\s+\d+", text, re.M)
                    if float(p) >= 0.95), None)
        sock = re.search(r"Socket errors: connect (\d+), read (\d+), write (\d+), timeout (\d+)", text)
        non2xx = re.search(r"Non-2xx or 3xx responses: (\d+)", text)
        failed = (sum(map(int, sock.groups())) if sock else 0) + (int(non2xx.group(1)) if non2xx else 0)
        total = int(done.group(1))
        return {"ok": total - (int(non2xx.group(1)) if non2xx else 0), "failed": failed, "seconds": secs,
                "p50_ms": lat.get("50"), "p95_ms": p95, "p99_ms": lat.get("99")}
