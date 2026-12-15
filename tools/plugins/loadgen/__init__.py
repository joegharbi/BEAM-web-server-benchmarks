"""Load generator plugins: what sends the load (design note docs/DESIGN_PLUGINS.md, section 4.1).

Each module has a class `Plugin(LoadGenerator)`. A load generator says which shapes it supports, builds its
command for one level, and reads what it wrote into the same few fields (answered, failed, seconds, p50, p95, p99).
Everything it needs comes in a `Context`; it reads no global settings. A new load generator is one new file here.

Shapes: rate (requests per second on a timetable), clients (that many clients, each sends its next request when the
last is answered), burst (that many requests at once every `burst_every` seconds), connections (that many open
connections at one total rate, `conn_rate`).
"""
import importlib
import os
import pkgutil
from dataclasses import dataclass, field


@dataclass
class Context:
    """What every load generator may use; filled by the caller for each run."""
    url: str                                   # where the load goes
    bin_dir: str                               # the pinned binaries (experiments/load-tools/bin, install.sh)
    scripts_dir: str                           # helper scripts (k6 scenarios, the Python client)
    python: str = "python3"                    # the interpreter for the Python client
    tool_cpus: set = field(default=None)       # the CPUs the tool may use (None = all)
    burst_every: int = 5                       # shape burst: seconds from one burst to the next
    conn_rate: int = 0                         # shape connections: the total rate at every number of connections


class LoadGenerator:
    name = ""                 # as written in configs and in each run's line: "oha", "k6-paced"
    shapes = ()               # the shapes it supports
    fixed_rate = True         # False: it runs at its own pace (the Python client) or sends nothing (idle)
    latency_corrected = None  # True: latency counted from when a request should have been sent (no coordinated
    #                           omission); False: from when it was sent; None: no latency (idle). Written in every run's line.

    def __init__(self, ctx):
        self.ctx = ctx

    def bin(self, name):
        return os.path.join(self.ctx.bin_dir, name)

    @classmethod
    def check(cls, settings):
        """make doctor: its version command runs (plugins/__init__.py)."""
        import subprocess
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        tools = os.path.join(root, "experiments", "load-tools")
        cmd = cls(Context(url="http://127.0.0.1/", bin_dir=os.path.join(tools, "bin"), scripts_dir=tools)) \
            .version_command()
        if not cmd:
            return []
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            r = None
        if r is None or r.returncode != 0:
            return [("fail", f"{cls.name} is not installed ({cmd[0]})", "experiments/load-tools/install.sh")]
        first = (r.stdout or r.stderr).strip().splitlines()
        return [("ok", first[0] if first else f"{cls.name} found", "")]

    def version_command(self):
        """The command that prints its version (first line kept), or None."""
        return None

    def command(self, shape, level, seconds, conns, raw):
        """(argv, environment or None, file for its standard output or None, text for its standard input or None)
        for one level. `raw`: the path prefix of its output files."""
        raise NotImplementedError

    def parse(self, raw):
        """After the run: dict with ok, failed, seconds, p50_ms, p95_ms, p99_ms (and its own extras). None: no requests."""
        raise NotImplementedError


def available():
    """name -> Plugin class, for every module in this folder."""
    found = {}
    folder = os.path.dirname(os.path.abspath(__file__))
    for m in sorted(pkgutil.iter_modules([folder]), key=lambda m: m.name):
        if m.name.startswith("_"):
            continue
        cls = importlib.import_module(f"{__name__}.{m.name}").Plugin
        found[cls.name] = cls
    return found
