"""oha (https://github.com/hatoo/oha): the default HTTP load generator (design note 4.5).
Shapes rate, clients, burst, connections. Latency corrected for late requests (--latency-correction)."""
import json

from . import LoadGenerator


class Plugin(LoadGenerator):
    # What `make help` says about it (read from this file, never imported for that)
    about = ("A fixed rate; latency counted from when each request should have gone (no coordinated omission); "
             "recommended")
    needs = ("oha (experiments/load-tools/install.sh)",)
    settings = ("HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS")
    usage = "LOAD_TOOL=oha"
    name = "oha"
    shapes = ("rate", "clients", "burst", "connections")
    latency_corrected = True

    def version_command(self):
        return [self.bin("oha"), "--version"]

    def command(self, shape, level, seconds, conns, raw):
        out = ["--no-tui", "--output-format", "json", "-o", raw + ".json", self.ctx.url]
        if shape == "rate":
            return self._rate(level, seconds, conns, out)
        if shape == "connections":
            return self._rate(self.ctx.conn_rate, seconds, level, out)
        if shape == "clients":
            return [self.bin("oha"), "-z", f"{seconds}s", "-c", str(level)] + out, None, None, None
        if shape == "burst":
            # oha waits burst_every before its first burst; one more second lets the last burst (at `seconds`) finish
            return [self.bin("oha"), "-z", f"{seconds + 1}s", "-c", str(conns), "--burst-delay",
                    f"{self.ctx.burst_every}s", "--burst-rate", str(level)] + out, None, None, None
        raise ValueError(f"oha: no shape {shape}")

    def _rate(self, rate, seconds, conns, out):
        return ([self.bin("oha"), "-z", f"{seconds}s", "-c", str(conns), "-q", str(rate), "--latency-correction"]
                + out, None, None, None)

    def parse(self, raw):
        d = json.load(open(raw + ".json"))
        ok = int(d["statusCodeDistribution"].get("200", 0))
        other = sum(int(v) for k, v in d["statusCodeDistribution"].items() if k != "200")
        # oha stops at the deadline and counts the requests still open then as "aborted due to deadline": not failures
        errors = sum(int(v) for k, v in d["errorDistribution"].items() if "deadline" not in k)
        lat = d["latencyPercentiles"]

        def ms(p):                                        # None when no request was answered (oha writes null)
            return lat[p] * 1e3 if lat.get(p) is not None else None
        return {"ok": ok, "failed": other + errors, "seconds": d["summary"]["total"], "errors": d["errorDistribution"],
                "p50_ms": ms("p50"), "p95_ms": ms("p95"), "p99_ms": ms("p99"),
                "aborted_at_end": sum(int(v) for k, v in d["errorDistribution"].items() if "deadline" in k)}
