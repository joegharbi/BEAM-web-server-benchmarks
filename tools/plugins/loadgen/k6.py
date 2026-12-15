"""k6 (https://k6.io): scriptable load generator, the default for WebSocket (design note section 8).
Shapes rate (constant-arrival-rate), clients, burst. Latency not corrected for late requests."""
import json
import os

from . import LoadGenerator


class Plugin(LoadGenerator):
    # What `make help` says about it (read from this file, never imported for that)
    about = "A fixed rate; latency counted from when each request went"
    needs = ("k6 (experiments/load-tools/install.sh)",)
    settings = ("HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS")
    usage = "LOAD_TOOL=k6"
    name = "k6"
    shapes = ("rate", "clients", "burst")
    latency_corrected = False
    script = "k6_http.js"           # shape rate; the other shapes have their own scenario

    def version_command(self):
        return [self.bin("k6"), "version"]

    def _k6(self, rate, seconds, conns, raw, script):
        env = dict(os.environ, RATE=str(rate), DURATION=f"{seconds}s", CONNECTIONS=str(conns), URL=self.ctx.url,
                   SUMMARY=raw + ".json", K6_NO_USAGE_REPORT="true")
        return ([self.bin("k6"), "run", "-q", "--no-color", os.path.join(self.ctx.scripts_dir, script)], env,
                raw + ".txt", None)

    def command(self, shape, level, seconds, conns, raw):
        if shape == "rate":
            return self._k6(level, seconds, conns, raw, self.script)
        if shape == "clients" and "clients" in self.shapes:
            cmd, env, out, _ = self._k6(0, seconds, conns, raw, "k6_clients.js")
            return cmd, dict(env, CLIENTS=str(level)), out, None
        if shape == "burst" and "burst" in self.shapes:
            cmd, env, out, _ = self._k6(0, seconds, conns, raw, "k6_burst.js")
            return cmd, dict(env, BURST=str(level), EVERY=str(self.ctx.burst_every), SECONDS=str(seconds)), out, None
        raise ValueError(f"{self.name}: no shape {shape}")

    def parse(self, raw):
        d = json.load(open(raw + ".json"))
        m = d["metrics"]
        total = int(m["http_reqs"]["values"]["count"])
        failed = int(m["http_req_failed"]["values"]["passes"])
        return {"ok": total - failed, "failed": failed, "seconds": d["state"]["testRunDurationMs"] / 1e3,
                "p50_ms": m["http_req_duration"]["values"]["p(50)"],
                "p95_ms": m["http_req_duration"]["values"].get("p(95)"),  # None in outputs from before 13 Dec 2026
                "p99_ms": m["http_req_duration"]["values"]["p(99)"],
                "dropped": int(m.get("dropped_iterations", {}).get("values", {}).get("count", 0))}
