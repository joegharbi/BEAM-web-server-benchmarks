"""oha (https://github.com/hatoo/oha): the default HTTP load generator (design note 4.5).
Shapes rate, clients, burst, connections. Latency corrected for late requests (--latency-correction)."""
import json

from . import LoadGenerator


class Plugin(LoadGenerator):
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
        return {"ok": ok, "failed": other + errors, "seconds": d["summary"]["total"], "errors": d["errorDistribution"],
                "p50_ms": d["latencyPercentiles"]["p50"] * 1e3, "p95_ms": d["latencyPercentiles"]["p95"] * 1e3,
                "p99_ms": d["latencyPercentiles"]["p99"] * 1e3,
                "aborted_at_end": sum(int(v) for k, v in d["errorDistribution"].items() if "deadline" in k)}
