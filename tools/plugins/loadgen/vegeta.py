"""vegeta (https://github.com/tsenart/vegeta): fixed-rate HTTP load generator. Shape rate only.
Its targets come on standard input; its binary results are turned into a JSON report after the run."""
import json
import os
import subprocess

from . import LoadGenerator


class Plugin(LoadGenerator):
    # What `make help` says about it (read from this file, never imported for that)
    about = "A fixed rate; latency counted from when each request went"
    needs = ("vegeta (experiments/load-tools/install.sh)",)
    settings = ("HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS")
    usage = "LOAD_TOOL=vegeta"
    name = "vegeta"
    shapes = ("rate",)
    # Not corrected: vegeta's clock starts when a request is actually sent (lib/attack.go). It adds senders
    # without limit, so a slow server does not delay the sending; only vegeta's own overload can (checked on the
    # November results: then its rate swings and run.py marks the run as not held).
    latency_corrected = False

    def version_command(self):
        return [self.bin("vegeta"), "-version"]

    def command(self, shape, level, seconds, conns, raw):
        if shape != "rate":
            raise ValueError(f"vegeta: no shape {shape}")
        return ([self.bin("vegeta"), "attack", f"-rate={level}/s", f"-duration={seconds}s",
                 f"-max-connections={conns}", "-output", raw + ".bin"], None, None, f"GET {self.ctx.url}\n")

    def parse(self, raw):
        out = subprocess.run([self.bin("vegeta"), "report", "-type=json", raw + ".bin"],
                             capture_output=True, text=True, check=True).stdout
        open(raw + ".json", "w").write(out)
        os.remove(raw + ".bin")
        return from_report(json.loads(out))


def from_report(d):
    """The common fields from vegeta's JSON report."""
    ok = int(d["status_codes"].get("200", 0))
    return {"ok": ok, "failed": int(d["requests"]) - ok, "seconds": d["duration"] / 1e9,
            "p50_ms": d["latencies"]["50th"] / 1e6, "p95_ms": d["latencies"]["95th"] / 1e6, "p99_ms": d["latencies"]["99th"] / 1e6}
