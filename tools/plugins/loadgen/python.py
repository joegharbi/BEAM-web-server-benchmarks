"""The framework's own Python client: kept only to repeat older runs (dropped 25 Nov 2026: about 800 req/s at most).
It has no rate setting: it sends `level` requests as fast as it can."""
import json
import os

from . import LoadGenerator


class Plugin(LoadGenerator):
    # What `make help` says about it (read from this file, never imported for that)
    about = ("The framework's own client: HTTP_REQUESTS requests per level, as fast as it can (at most about 800 "
             "per second); kept to repeat the published results")
    needs = ("nothing extra (Python of the srv environment)",)
    settings = ("HTTP_REQUESTS", "HTTP_MAX_WORKERS", "HTTP_CONNECTION")
    usage = "LOAD_TOOL=python"
    name = "python"
    shapes = ("rate",)
    fixed_rate = False
    latency_corrected = False

    def version_command(self):
        return [self.ctx.python, "-c",
                "import sys, requests; print('Python', sys.version.split()[0], 'requests', requests.__version__)"]

    def command(self, shape, level, seconds, conns, raw):
        return ([self.ctx.python, os.path.join(self.ctx.scripts_dir, "python_client.py"), self.ctx.url, str(level),
                 str(conns)], None, raw + ".json", None)

    def parse(self, raw):
        d = json.loads(open(raw + ".json").read().strip().splitlines()[-1])
        return {k: d.get(k) for k in ("ok", "failed", "seconds", "p50_ms", "p95_ms", "p99_ms")}  # no p95 before 13 Dec 2026
