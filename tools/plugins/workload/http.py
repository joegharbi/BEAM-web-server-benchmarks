"""Workload: HTTP GET requests (static and dynamic pages).

Two ways to send them (LOAD_TOOL in the config, step 6c):
  python (default)  the framework's own client: --num_requests requests as fast as --max_workers threads can send;
  a load tool       oha, k6, k6-paced, vegeta or wrk2 (tools/plugins/loadgen, experiments/load-tools/bin) at
                    --rate requests per second for --seconds seconds over --connections connections.
"""
import glob
import logging
import os
import re
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests

import csv_columns
import load_phases
import measure_failure
import network_check
import results_index
from plugins import loadgen
from plugins.client import local as local_client
from plugins.client import ssh as ssh_client
from plugins.workload import Workload

logger = logging.getLogger()

# One HTTP session per worker thread, so "reuse" mode keeps one keep-alive
# connection per worker instead of opening a new TCP connection per request.
_thread_local = threading.local()


def _get(url, connection_mode):
    if connection_mode == "reuse":
        session = getattr(_thread_local, "session", None)
        if session is None:
            session = requests.Session()
            _thread_local.session = session
        return session.get(url, timeout=5)
    # "per-request": a fresh connection for every request, closed by the client.
    # This is how the published results were produced; with servers that keep the
    # connection open, the client's closed sockets pile up in TIME_WAIT and can
    # exhaust the ephemeral port range at high request counts.
    return requests.get(url, timeout=5)


TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
                         "experiments", "load-tools")       # the pinned load tools (install.sh) and their scripts


def uses_tool(args):
    """True when a load tool sends the requests (not the framework's own Python client)."""
    return getattr(args, "load_tool", "python") != "python"


def load_generator(name, url):
    """The load generator plugin `name`, aimed at `url`, with the pinned tools of experiments/load-tools."""
    gens = loadgen.available()
    if name not in gens or name in ("python", "idle"):
        raise SystemExit(f"unknown load tool '{name}' (known: python, "
                         + ", ".join(n for n in gens if n not in ("python", "idle")) + ")")
    return gens[name](loadgen.Context(url=url, bin_dir=os.path.join(TOOLS_DIR, "bin"), scripts_dir=TOOLS_DIR,
                                      python=sys.executable))


def remote_client():
    """The ssh client of the campaign (CLIENT=ssh:user@address, step 6d): user@address, or None (this machine).
    run_benchmarks.sh prepares it once (tools/client_setup.py) and passes it in MEASURE_CLIENT and the others."""
    client = os.environ.get("MEASURE_CLIENT", "local")
    return client[4:] if client.startswith("ssh:") else None


def tool_url(url):
    """The server's address as the load tool reaches it: localhost here, MEASURE_SERVER_HOST from an ssh client."""
    if not remote_client():
        return url
    return re.sub(r"//[^/:]+", "//" + os.environ.get("MEASURE_SERVER_HOST", "localhost"), url, count=1)


def need_rate(args):
    if not args.rate or args.rate < 1:
        raise SystemExit(f"--load_tool {args.load_tool} needs --rate (requests per second, 1 or more)")


def check_tool(name):
    """'' when the load tool starts here (its version line), else why not; for the campaign script before it starts."""
    if name == "python":
        return ""
    try:
        gen = load_generator(name, "http://localhost/")
    except SystemExit as err:
        return str(err)
    cmd = gen.version_command()
    if cmd and not os.path.exists(cmd[0]):
        return f"{name} is not installed ({cmd[0]}): run experiments/load-tools/install.sh"
    return ""


def http_max_workers_label(args):
    if uses_tool(args):
        return str(int(args.connections))        # a load tool: its connections, each one request at a time
    return "System default" if args.max_workers is None else str(int(args.max_workers))


class Plugin(Workload):
    # What `make help` says about it (read from this file, never imported for that)
    about = "HTTP GET requests to static and dynamic pages"
    needs = ("a server that answers GET / with 200",)
    settings = ("HTTP_REQUESTS", "LOAD_TOOL", "HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS")
    usage = "MEASURE=static dynamic"
    name = "HTTP"
    columns = csv_columns.HTTP_COLUMNS
    rate_unit = "req/s"
    idle_note = "no requests"

    def __init__(self):
        self.results = Counter()
        self.lock = threading.Lock()
        self.tool = {}          # a load tool's run: what parse() read, its CPU time, its exit code
        self.load_t0 = None
        self.reached = False    # the ssh client has reached the server's port in this run
        self.window = None      # the tool's own start and end (load_window)

    def add_arguments(self, parser):
        parser.add_argument('--num_requests', type=int, default=500, help="Number of requests to send (default: 500)")
        parser.add_argument('--max_workers', type=int, default=None,
                            help="Max workers for ThreadPoolExecutor (default: None; CSV records System default when unset)")
        parser.add_argument('--measurement_type', type=str, default=None, help="Type of measurement (static, dynamic, etc.)")
        parser.add_argument('--connection', choices=['reuse', 'per-request'], default='reuse',
                            help="HTTP connection handling: 'reuse' keeps one keep-alive connection per worker (default); "
                                 "'per-request' opens a new connection for every request, as in the published results")
        parser.add_argument('--warmup_s', type=float, default=load_phases.default_warmup_s(),
                            help="Seconds of unmeasured requests after boot, before the measurement (default: 0, or WARMUP_SECONDS of the config)")
        parser.add_argument('--idle_s', type=float, default=load_phases.default_idle_s(),
                            help="Seconds the idle server is measured right before the load (default: 0, or IDLE_SECONDS of the config)")
        parser.add_argument('--load_tool', default="python",
                            help="What sends the requests: python (the framework's own client, default) or a load tool "
                                 "of tools/plugins/loadgen (oha, k6, k6-paced, vegeta, wrk2) with --rate and --seconds")
        parser.add_argument('--rate', type=int, default=None, help="A load tool's requests per second")
        parser.add_argument('--seconds', type=int, default=60, help="How long a load tool sends (default: 60)")
        parser.add_argument('--connections', type=int, default=100, help="A load tool's connections (default: 100)")

    def url(self, args):
        return "http://localhost:80/" if args.network == "host" else f"http://localhost:{args.port_mapping.split(':')[0]}/"

    def probe(self, url):
        try:
            return requests.get(url, timeout=10).status_code == 200
        except requests.exceptions.RequestException:
            return False

    def health_failure(self):
        return "health check failed: no HTTP 200 from the container within the wait time"

    def warm_up(self, args, url):
        """Unmeasured requests for args.warmup_s seconds, with the same client settings as the load."""
        if uses_tool(args):
            self._tool_run(args, url, int(round(args.warmup_s)), warm_up=True)
            return
        deadline = time.time() + args.warmup_s

        def worker(_):
            while time.time() < deadline:
                try:
                    _get(url, args.connection)
                except requests.exceptions.RequestException:
                    pass
        workers = args.max_workers or min(32, (os.cpu_count() or 1) + 4)
        with ThreadPoolExecutor(max_workers=workers) as executor:
            list(executor.map(worker, range(workers)))

    def describe(self, args, url):
        if uses_tool(args):
            need_rate(args)
            if remote_client() and not self.reached:      # here, before the measured window opens
                self._reach(args, remote_client(), os.environ.get("MEASURE_SSH_KEY") or None, tool_url(url))
            via = f" from {remote_client()}" if remote_client() else ""
            return (f"{args.load_tool} {args.rate}/s for {args.seconds} s, {args.connections} connections{via} → "
                    f"{tool_url(url)}")
        return f"{args.num_requests} GET → {url}"

    def send_request(self, url, verbose=False, connection_mode="reuse"):
        try:
            response = _get(url, connection_mode)
            if verbose:
                logger.debug(f'{url} "GET / HTTP/1.1" {response.status_code} {len(response.content)}')
            with self.lock:
                self.results['success' if 200 <= response.status_code < 300 else 'failure'] += 1
        except requests.exceptions.RequestException:
            with self.lock:
                self.results['failure'] += 1
        finally:
            with self.lock:
                self.results['total'] += 1

    def _tool_run(self, args, url, seconds, warm_up=False):
        """One run of the load tool on this machine (the client plugin local); its output files are deleted after
        reading unless RAW_DATA=keep puts them in the raw folder."""
        need_rate(args)
        target, key = remote_client(), os.environ.get("MEASURE_SSH_KEY") or None
        if target and not self.reached:
            self._reach(args, target, key, tool_url(url))
        gen = load_generator(args.load_tool, tool_url(url))
        keep = not warm_up and os.environ.get("MEASURE_RAW_DIR") and os.environ.get("MEASURE_RAW_DATA") != "delete"
        folder = os.environ["MEASURE_RAW_DIR"] if keep else tempfile.mkdtemp(prefix="wseb-load-")
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        raw = os.path.join(folder, f"{getattr(args, 'server_image', 'server')}_{args.load_tool}_{args.rate}_{stamp}")
        cmd, env, stdout_file, stdin_text = gen.command("rate", args.rate, seconds, args.connections, raw)
        client = (ssh_client.Plugin(target, folder, key=key, remote_root=os.environ.get("MEASURE_CLIENT_ROOT") or None)
                  if target else local_client.Plugin())
        with open(stdout_file or os.devnull, "w") as out, open(raw + ".err", "w") as err:
            t0 = time.time()
            client.start(cmd, env, out, err, stdin_text)
            code, cpu_s = client.wait()
            t1 = time.time()
        if not warm_up:
            self.window = (t0, t1)
            if target and getattr(client, "window", None):  # the client's clock, moved onto ours (network.json)
                offset = float(os.environ.get("MEASURE_CLIENT_CLOCK_MS") or 0) / 1000
                self.window = tuple(t - offset for t in client.window)
        if warm_up:
            parsed = None
        else:
            try:
                parsed = gen.parse(raw)
            except (OSError, ValueError, KeyError, IndexError) as e:
                tail = open(raw + ".err").read().strip().splitlines()[-3:]
                logger.error("%s wrote nothing readable (exit %s): %s %s", args.load_tool, code, e, " | ".join(tail))
                parsed = None
        if not keep:
            for f in glob.glob(raw + "*"):
                os.remove(f)
            if folder.startswith(tempfile.gettempdir()):
                os.rmdir(folder)
        if not warm_up:
            self.tool = {"parsed": parsed or {}, "cpu_s": cpu_s, "exit": code}
            if code != 0:
                logger.warning("%s ended with exit code %s", args.load_tool, code)

    def _reach(self, args, target, key, url):
        """The client must open a connection to the server's port before any load goes there."""
        host, port = re.match(r"https?://([^/:]+):?(\d*)", url).groups()
        why = network_check.reach(target, key, host, int(port or 80))
        if why:
            hint = (f"; a firewall on this machine may block it (sudo ufw allow from {target.rpartition('@')[2]} to "
                    f"any port {port or 80})") if getattr(args, "deploy", "") == "native" else ""
            measure_failure.fail(f"the client {target} cannot reach {host}:{port or 80}: {why}{hint}")
        self.reached = True

    def run(self, args, url):
        if remote_client() and not uses_tool(args):
            measure_failure.fail("CLIENT=ssh needs a load tool (LOAD_TOOL): the python client runs inside this program")
        if uses_tool(args):
            self.load_t0 = time.time()
            self._tool_run(args, url, args.seconds)
            return
        with ThreadPoolExecutor(max_workers=args.max_workers) as executor:
            executor.map(lambda i: self.send_request(url, args.verbose, args.connection), range(args.num_requests))

    def progress(self, args):
        if uses_tool(args):
            return f"{args.load_tool} {args.rate}/s, {int(time.time() - (self.load_t0 or time.time()))}/{args.seconds}s"
        with self.lock:
            return f"HTTP requests {self.results['total']}/{args.num_requests}"

    def load_window(self):
        return self.window

    def planned(self, args):
        """A load tool's planned requests (rate x seconds): the run's Total Requests, the same in every repeat."""
        return int(args.rate) * int(args.seconds)

    def counts(self):
        if self.tool:
            p = self.tool["parsed"]
            ok, failed = int(p.get("ok") or 0), int(p.get("failed") or 0)
            return ok, ok + failed if p else 0
        return self.results['success'], self.results['total']

    def tool_values(self, args):
        """The load tool columns (csv_columns.LOAD_TOOL); for the Python client only its name."""
        where = {"Load Client": "ssh" if remote_client() else "local",
                 "Link": os.environ.get("MEASURE_LINK", "local") if remote_client() else "local"}
        if not uses_tool(args):
            return {"Load Tool": "python", **where}
        p = self.tool.get("parsed", {})

        def ms(key):
            return round(p[key], 3) if p.get(key) is not None else ""
        cpu = self.tool.get("cpu_s")
        return {"Load Tool": args.load_tool, "Target Rate (req/s)": int(args.rate),
                "Latency Corrected": load_generator(args.load_tool, "").latency_corrected,
                "Latency p50 (ms)": ms("p50_ms"), "Latency p95 (ms)": ms("p95_ms"), "Latency p99 (ms)": ms("p99_ms"),
                "Tool CPU (s)": round(cpu, 3) if cpu is not None else "", **where}

    def values(self, args, runtime):
        if uses_tool(args):
            ok, total = self.counts()
            failed = total - ok if self.tool.get("parsed") else self.planned(args)
            return {"Type": args.measurement_type or "unknown", "Total Requests": self.planned(args),
                    "HTTP Max Workers": http_max_workers_label(args), "HTTP Connection Mode": "reuse",
                    "Successful Requests": ok, "Failed Requests": int(failed),
                    "Requests/s": float(total / runtime if runtime > 0 else 0), **self.tool_values(args)}
        total = self.results['total']
        return {
            "Type": args.measurement_type or "unknown", "Total Requests": int(total),
            "HTTP Max Workers": http_max_workers_label(args), "HTTP Connection Mode": args.connection,
            "Successful Requests": int(self.results['success']), "Failed Requests": int(self.results['failure']),
            "Requests/s": float(total / runtime if runtime > 0 else 0), **self.tool_values(args),
        }

    def index(self, args):
        if uses_tool(args):
            w = results_index.http_workload(args.measurement_type or "unknown", self.planned(args),
                                            http_max_workers_label(args), "reuse")
            w.update({"load_tool": args.load_tool, "rate_per_s": int(args.rate), "seconds": int(args.seconds)})
            return w
        return results_index.http_workload(args.measurement_type or "unknown", int(args.num_requests),
                                           http_max_workers_label(args), args.connection)

    def measurement(self, args):
        if uses_tool(args):
            return f"{args.measurement_type or 'unknown'} {args.load_tool} {args.rate}/s for {args.seconds} s"
        return f"{args.measurement_type or 'unknown'} {args.num_requests} requests"

    def repeat_args(self, args):
        if uses_tool(args):
            out = ["--load_tool", args.load_tool, "--rate", str(args.rate), "--seconds", str(args.seconds),
                   "--connections", str(args.connections)]
            return out + (["--measurement_type", args.measurement_type] if args.measurement_type else [])
        out = ["--num_requests", str(args.num_requests), "--connection", args.connection]
        if args.max_workers is not None:
            out += ["--max_workers", str(args.max_workers)]
        if args.measurement_type:
            out += ["--measurement_type", args.measurement_type]
        return out

    def summary(self, args, runtime):
        if uses_tool(args):
            v = self.tool_values(args)
            return [f"Load tool: {args.load_tool} at {args.rate}/s, p50/p95/p99 {v['Latency p50 (ms)']}/"
                    f"{v['Latency p95 (ms)']}/{v['Latency p99 (ms)']} ms, tool CPU {v['Tool CPU (s)']} s"]
        return [f"HTTP max workers: {http_max_workers_label(args)}"]
