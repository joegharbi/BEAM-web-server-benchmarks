#!/usr/bin/env python3
"""Load tools experiment (README.md): which load tool holds a fixed request rate, at what CPU and energy cost, and
where does each tool and each server break?

For every server and repeat the rates rise step by step (a ramp); at each rate every tool still in the ramp runs
once, in a shuffled order, against GET / of the server (in Docker, or natively without Docker: DEPLOY). Per run
it records:
  - the rate reached (successful responses per second) against the target, and how steady it was second by second
    (bytes arriving at the server, counted every second: the same for every tool, no load on the tool; in Docker
    the container's network, natively the loopback interface)
  - failures, latency p50/p99 as the tool reports it
  - the tool's CPU time (kernel counters of the tool process and all its threads, read when it exits) and the
    server's CPU time (its container cgroup, or natively its systemd scope)
  - energy from Scaphandre over the tool's run: the tool's (by its process ID), the server's (its container) and
    the whole laptop's; in Docker also docker-proxy's CPU time and energy (Docker's relay between localhost and the
    container, which copies every request and answer; kept on the system CPUs). Scaphandre's raw log lists every process on the laptop, so it is deleted once the numbers
    are taken (--keep-raw keeps it, locally only).
Every repeat runs all servers in a new random order. Once per server and repeat, among the first rate's runs, an
"idle" run measures the server and the laptop with no load for the same length, and the Python client runs.
A tool leaves the ramp (for this server and repeat) once it reaches less than 95 % of the target, more than 1 % of
its requests fail, or its per-second rate swings more than 5 % (CV); the ramp ends when no tool is left. With
RATE_GROWTH the ramp has no ceiling: after the listed rates every step multiplies the last one, until the tool breaks.
With LIMIT_PRECISION_PCT the tool then searches between the last rate it held and the first it missed (always the
middle) until the two are that close: its limit. Every missed step gets a verdict from the CPU time of both sides:
the server broke (its CPUs were full), the client broke (the tool's CPUs were full), both, or neither (something in
between, e.g. docker-proxy). With MAX_P99_MS a step is also missed when 1 % of the answers took longer than that
(each tool's own latency; wrk2 and oha correct it for requests sent late, k6 does not).
SHAPE chooses what a "level" is: rate (requests per second on a timetable, RATES), clients (that many clients, each
sends its next request as soon as the last is answered, CLIENTS; oha and k6) or burst (that many requests at once
every BURST_EVERY_SECONDS, BURSTS; oha sends them as fast as its connections allow, k6 within one second) or
connections (that many open connections, CONNECTION_LEVELS, all at the same total rate, the first of RATES; wrk2 and
oha; every level runs, also after a missed one, and the steadiness rule starts after OPEN_SECONDS, while the tool
is still opening its connections). Every run also records, once a second, the server (CPU, memory, threads), the
tool (CPU, memory) and the machine (how busy and how fast each CPU is, temperature, fan, throttle events, TCP
sockets, context switches, and Scaphandre's power of the server and the laptop): the series in
raw/<run>.series.json, their mean and highest as columns of runs.jsonl (class Recorder). RECORD_EVERY_SECONDS sets
the step (1) and RECORD what is read (all, none, or some of: server tool cpu frequency temperature fan throttle
sockets switches power).
With LOAD_PERCENTS (shape rate) every tool, after its ramp, also runs at those percents of the highest rate it held
on this server in this repeat: the energy against load curve. The Python
client (the framework's own) has no rate setting: it runs once per server and repeat and sends PYTHON_REQUESTS
requests as fast as it can.

All settings are in load-tools.config (servers, tools, rates, run length, connections, deploy, the CPU split, the
machine); a command-line option overrides the file for one run. Everything printed is also saved to console.log.

    ./srv/bin/python3 experiments/load-tools/run.py --short       (asks for sudo once; 2 rates, 10 s, 1 repeat)
    ./srv/bin/python3 experiments/load-tools/run.py               (as load-tools.config says)
    ./srv/bin/python3 experiments/load-tools/run.py --no-machine --no-energy --short   (no sudo: a code check only)

Machine settings as the paper's HTTP campaigns (load-tools.config: minimal profile, CPU at 1800 MHz), applied and
restored with tools/prepare_environment.py; the readiness gate (tools/readiness.py) before every run.
Results: results/<time>_load-tools/ with runs.jsonl (one line per run), raw/ (the tools' own outputs and the
per-second rates), console.log, tools.txt, bench.config, metadata.json, EXPERIMENT.txt.
"""
import argparse
import datetime
import json
import os
import random
import re
import resource
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
import glob

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import bench_config  # noqa: E402
import native_server  # noqa: E402
import scaphandre_energy  # noqa: E402

PY = sys.executable
BIN = os.path.join(HERE, "bin")
SERVERS = {"erlang-nobw": "st-erlang-pure-29-1-1-nobw", "erlang-bw": "st-erlang-pure-29-1-1",
           "java": "st-java-netty-4-2-19"}
RATES = [1000, 2000, 5000, 10000, 20000, 40000, 80000]
PORT = 8001
URL = f"http://localhost:{PORT}/"
TOOL_URL = URL             # where the load tools send: the server as the client machine reaches it (--server-host)
CLIENT, SSH_KEY = "local", None   # where the load tools run: local, or ssh:user@host (step 5)
CLIENT_ROOT = None         # set in main(): the folder the tools were copied to on an ssh client (step 5c)
LINK_KIND = "local"        # set in main(): the network between server and client (tools/network_check.py)
CONTAINER = "lt-server"
SERVER_OPEN_FILES = 100000   # the server container's open-file limit (docker run --ulimit nofile)
MIN_RATE_SHARE = 0.95      # below this share of the target, the tool leaves the ramp
MAX_FAILED_SHARE = 0.01    # above this share of failed requests, too
BURST_EVERY = 5            # set in main(): seconds from one burst to the next
CONN_RATE = 0              # set in main(): shape connections, the total rate at every number of connections
OPEN_SECONDS = 0           # set in main(): shape connections, the first seconds left out of the steadiness rule
                           # (the tool is still opening its connections: oha needs about 20 s for 25,000)
TOOL_CPUS = None           # set in main(): the CPUs the tool may use (None = all)
SYSTEM_CPUS = None         # set in main(): the CPUs of this script, Scaphandre and docker-proxy (None = all)
# The experiment's own settings in load-tools.config, with their defaults (the other keys there are the framework's
# machine settings, read by tools/bench_config.py). The CPU split fits this laptop (i7-10610U: 4 cores, 2 hardware
# threads each; core n = CPUs n and n+4): core 0 for the system, core 1 for the tool, cores 2 and 3 for the server.
SETTINGS = {"SERVERS": "erlang-nobw erlang-bw java", "TOOLS": "idle python wrk2 oha k6 k6-paced vegeta",
            "RATES": "1000 2000 5000 10000 20000 40000 80000", "SECONDS": "60", "CONNECTIONS": "100",
            "RATE_GROWTH": "0", "MAX_RATE": "1000000", "LIMIT_PRECISION_PCT": "0", "MAX_P99_MS": "0",
            "SHAPE": "rate", "CLIENTS": "1 10 50 100 200 500 1000", "BURSTS": "1000 2000 5000 10000",
            "BURST_EVERY_SECONDS": "5", "LOAD_PERCENTS": "",
            "CONNECTION_LEVELS": "100 1000 5000 10000 20000 25000", "OPEN_SECONDS": "0",
            "RECORD_EVERY_SECONDS": "1", "RECORD": "all",
            "SERVER_IMAGES": "",
            "WARMUP_SECONDS": "30", "PYTHON_REQUESTS": "60000", "DEPLOY": "docker",
            "SYSTEM_CPUS": "0,4", "TOOL_CPUS": "1,5", "SERVER_CPUS": "2,3,6,7", "TC66": "off",
            "SERVER": "local", "CLIENT": "local", "SSH_KEY": "", "SERVER_HOST": "auto", "LINK": "auto"}
MAX_RATE_CV_PCT = 5.0      # and when the per-second rate swings more than this (an overloaded tool can still hold
                           # the average: vegeta at 40k/s on Java, ±19 % per second and 2 s median latency)


def say(text):
    try:
        print(f"[{datetime.datetime.now():%H:%M:%S}] {text}", flush=True)
    except OSError:            # the terminal or the log is gone (the run was stopped): never fail over a message
        pass


# ---- load generators: plugins in tools/plugins/loadgen (one file each) ---------------------------------------------

from plugins import loadgen  # noqa: E402
import system_limits  # noqa: E402
import network_check  # noqa: E402
from plugins import client as client_location  # noqa: E402
CLIENTS = client_location.available()
from plugins.client import ssh as ssh_client  # noqa: E402
from plugins.meter import scaphandre as scaphandre_meter  # noqa: E402
from plugins.meter import psys as psys_meter  # noqa: E402
from plugins.meter import tc66 as tc66_meter  # noqa: E402
METERS = {"scaphandre": scaphandre_meter.Plugin, "psys": psys_meter.Plugin, "tc66": tc66_meter.Plugin}
TC66_METER = None          # the TC66, when switched on: one log for the whole session (step 4)

LOADGENS = loadgen.available()          # name -> plugin class
TOOLS = list(LOADGENS)                  # every load generator this script knows
# The other shapes (SHAPE): the load generators that have them
SHAPES = {shape: [n for n, c in LOADGENS.items() if c.fixed_rate and shape in c.shapes]
          for shape in ("clients", "burst", "connections")}


def load_generator(name):
    """The load generator `name`, with the settings of this run (read when called: main() sets them)."""
    return LOADGENS[name](loadgen.Context(url=TOOL_URL, bin_dir=BIN, scripts_dir=HERE, python=PY, tool_cpus=TOOL_CPUS,
                                          burst_every=BURST_EVERY, conn_rate=CONN_RATE))


# Kept for experiments/erlang-variants/wakeups.py: the old function names, now through the plugins
def oha_cmd(rate, seconds, conns, raw):
    return load_generator("oha").command("rate", rate, seconds, conns, raw)[:3]


def oha_parse(raw):
    return load_generator("oha").parse(raw)


UNIT = {"rate": "/s", "clients": " clients", "burst": " per burst", "connections": " connections"}


# ---- server ---------------------------------------------------------------------------------------------------------

class Server:
    """The server, in Docker or natively (the image's own program in a systemd user scope, tools/native_server.py),
    on its CPUs; it answers on localhost:PORT either way."""

    def __init__(self, image, deploy, cpus=None):
        self.image, self.deploy, self.cpus = image, deploy, cpus
        if deploy == "docker":
            subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
            pin = ["--cpuset-cpus", ",".join(map(str, sorted(cpus)))] if cpus else []
            subprocess.run(["docker", "run", "-d", "--rm", *pin, "--ulimit", f"nofile={SERVER_OPEN_FILES}:{SERVER_OPEN_FILES}", "--name",
                            CONTAINER, "-e", f"PORT={PORT}", "-p", f"{PORT}:{PORT}", image], check=True,
                           capture_output=True)
        else:
            mine = os.sched_getaffinity(0)
            if cpus:                       # the server's processes inherit this from the start command
                os.sched_setaffinity(0, cpus)
            try:
                self.unit = native_server.start(image, CONTAINER, str(PORT))
            finally:
                os.sched_setaffinity(0, mine)
        for _ in range(60):
            try:
                if urllib.request.urlopen(URL, timeout=2).status == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)
        else:
            self.stop()
            raise SystemExit(f"{image} ({deploy}): no HTTP 200 within 30 s")
        if deploy == "docker":
            info = json.loads(subprocess.run(["docker", "inspect", CONTAINER], capture_output=True, text=True,
                                             check=True).stdout)[0]
            self.id = info["Id"]
            self.cpu_stat = f"/sys/fs/cgroup/system.slice/docker-{self.id}.scope/cpu.stat"
            self.memory_file = f"/sys/fs/cgroup/system.slice/docker-{self.id}.scope/memory.current"
            self.net_dev, self.iface = f"/proc/{info['State']['Pid']}/net/dev", "eth0"
            self.proxies = [int(p) for p in subprocess.run(["pgrep", "-f", f"docker-proxy .*-host-port {PORT} "],
                                                           capture_output=True, text=True).stdout.split()]
            if SYSTEM_CPUS:                # docker-proxy runs as root: moving it needs sudo
                cpus_txt = ",".join(map(str, sorted(SYSTEM_CPUS)))
                for pid in self.proxies:
                    subprocess.run(["sudo", "-n", "taskset", "-apc", cpus_txt, str(pid)], capture_output=True)
        else:
            self.id = self.unit            # Scaphandre's processes are matched by this name in their cgroup
            self.cpu_stat = native_server.cgroup_dir(self.unit) + "/cpu.stat"
            self.memory_file = native_server.cgroup_dir(self.unit) + "/memory.current"
            self.net_dev, self.iface = "/proc/net/dev", "lo"
            self.proxies = []

    def cpu_s(self):
        for line in open(self.cpu_stat):
            if line.startswith("usage_usec"):
                return int(line.split()[1]) / 1e6

    def memory_mb(self):
        """Memory of the server's cgroup now (all its processes), or None where the kernel does not count it."""
        try:
            return int(open(self.memory_file).read()) / 1e6
        except (OSError, ValueError):
            return None

    def rx_bytes(self):
        for line in open(self.net_dev):
            name, _, rest = line.partition(":")
            if name.strip() == self.iface:
                return int(rest.split()[0])

    def proxy_cpu_s(self):
        total = 0.0
        for pid in self.proxies:
            try:
                fields = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
                total += (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
            except OSError:
                pass
        return total

    def stop(self):
        if self.deploy == "docker":
            subprocess.run(["docker", "stop", CONTAINER], capture_output=True)
        else:
            native_server.stop(self.unit)


def _number(path, scale=1.0):
    try:
        return int(open(path).read().split()[0]) / scale
    except (OSError, ValueError, IndexError):
        return None


def _hwmon(name, entry):
    """The file `entry` of the hardware sensor called `name` (/sys/class/hwmon), or None when this machine has none."""
    for folder in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            if open(folder + "/name").read().strip() == name and os.path.exists(f"{folder}/{entry}"):
                return f"{folder}/{entry}"
        except OSError:
            pass
    return None


class Recorder(threading.Thread):
    """Everything that can be read about the server, the tool and the machine, once a second while a tool runs.
    The series go to raw/<run>.series.json; summary() gives the columns of runs.jsonl. `samples` (time, bytes that
    arrived at the server) is what steadiness() reads. A sensor this machine does not have gives None."""
    TEMP = _hwmon("coretemp", "temp1_input")           # CPU package, millidegrees
    FAN = _hwmon("thinkpad", "fan1_input")             # rpm
    THROTTLE = "/sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count"
    TICK = os.sysconf("SC_CLK_TCK")
    PAGE_MB = os.sysconf("SC_PAGE_SIZE") / 1e6
    ALL = ("server", "tool", "cpu", "frequency", "temperature", "fan", "throttle", "sockets", "switches", "power")
    EVERY = 1                  # set in main() from RECORD_EVERY_SECONDS: seconds from one reading to the next
    WHAT = set(ALL)            # set in main() from RECORD: what is read (the bytes for the steadiness rule always are,
                               # every second)

    def __init__(self, server):
        super().__init__(daemon=True)
        self.server, self.samples, self.rows, self.done, self.tool_pid = server, [], [], threading.Event(), None
        self.cpus = sorted(int(c[3:]) for c in os.listdir("/sys/devices/system/cpu") if re.fullmatch(r"cpu\d+", c))
        self.cgroup = os.path.dirname(server.cpu_stat)

    def machine(self):
        """Per CPU the jiffies (busy, total) so far, and the context switches so far."""
        per_cpu, switches = {}, None
        for line in open("/proc/stat"):
            f = line.split()
            if re.fullmatch(r"cpu\d+", f[0]):
                v = [int(x) for x in f[1:9]]
                per_cpu[int(f[0][3:])] = (sum(v) - v[3] - v[4], sum(v))    # all but idle and iowait
            elif f[0] == "ctxt":
                switches = int(f[1])
        return per_cpu, switches

    def tool(self):
        """CPU seconds (all its threads) and memory (MB) of the tool process, once it has started."""
        try:
            f = open(f"/proc/{self.tool_pid}/stat").read().rsplit(")", 1)[1].split()
            return (int(f[11]) + int(f[12])) / self.TICK, int(f[21]) * self.PAGE_MB
        except (OSError, IndexError, ValueError):
            return None, None

    def sockets(self):
        """TCP sockets in use on the whole machine, IPv4 and IPv6 (Java's server sockets are IPv6)."""
        total = None
        for path, tag in (("/proc/net/sockstat", "TCP:"), ("/proc/net/sockstat6", "TCP6:")):
            try:
                for line in open(path):
                    if line.startswith(tag):
                        total = (total or 0) + int(line.split()[2])
            except (OSError, ValueError, IndexError):
                pass
        return total

    def read(self):
        w, row = self.WHAT, {"t": time.time(), "rx_bytes": self.server.rx_bytes()}
        if "server" in w:
            row.update(server_cpu_s=self.server.cpu_s(), server_memory_mb=self.server.memory_mb(),
                       server_threads=_number(self.cgroup + "/pids.current"))
        if "tool" in w:
            row["tool_cpu_s"], row["tool_memory_mb"] = self.tool()
        if "cpu" in w or "switches" in w:
            row["cpu_jiffies"], row["context_switches"] = self.machine()
        if "frequency" in w:
            row["cpu_mhz"] = [_number(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_cur_freq", 1000) for c in self.cpus]
        if "temperature" in w:
            row["temp_c"] = _number(self.TEMP, 1000) if self.TEMP else None
        if "fan" in w:
            row["fan_rpm"] = _number(self.FAN) if self.FAN else None
        if "throttle" in w:
            row["throttle_events"] = _number(self.THROTTLE)
        if "sockets" in w:
            row["tcp_sockets"] = self.sockets()
        return row

    def run(self):
        nxt, tick = time.monotonic(), 0
        while True:
            last = self.done.is_set()
            if tick % self.EVERY == 0 or last:         # a full reading, also at the very end
                row = self.read()
                self.rows.append(row)
                self.samples.append((row["t"], row["rx_bytes"]))
            else:                                      # in between only the bytes, for the steadiness rule
                self.samples.append((time.time(), self.server.rx_bytes()))
            if last:
                break
            tick += 1
            nxt += 1.0
            self.done.wait(max(0.0, nxt - time.monotonic()))

    def series(self, power=None):
        """One entry per reading (the change since the reading before it where a counter is read)."""
        out, w = [], self.WHAT
        for a, b in zip(self.rows, self.rows[1:]):
            dt = b["t"] - a["t"]
            def rate(key):
                return round((b[key] - a[key]) / dt, 3) if a.get(key) is not None and b.get(key) is not None and dt > 0 else None
            def mb(key):
                return b[key] and round(b[key], 1)
            e = {"t": round(b["t"], 3), "requests_bytes_per_s": rate("rx_bytes")}
            if "server" in w:
                e.update(server_cpus_used=rate("server_cpu_s"), server_memory_mb=mb("server_memory_mb"),
                         server_threads=b["server_threads"])
            if "tool" in w:
                e.update(tool_cpus_used=rate("tool_cpu_s"), tool_memory_mb=mb("tool_memory_mb"))
            if "cpu" in w:
                e["cpu_busy_pct"] = [round(100 * (b["cpu_jiffies"][c][0] - a["cpu_jiffies"][c][0]) /
                                           max(1, b["cpu_jiffies"][c][1] - a["cpu_jiffies"][c][1]), 1) for c in self.cpus]
            if "switches" in w:
                e["context_switches_per_s"] = rate("context_switches")
            for group, key in (("frequency", "cpu_mhz"), ("temperature", "temp_c"), ("fan", "fan_rpm"),
                               ("throttle", "throttle_events"), ("sockets", "tcp_sockets")):
                if group in w:
                    e[key] = b[key]
            if power and "power" in w:             # Scaphandre's power over this step: the server's and the laptop's
                sj, hj, _, cover = scaphandre_energy.integrate_window(power, a["t"], b["t"])
                if cover > 0.5 and dt > 0:
                    e["server_w"], e["laptop_w"] = round(sj / dt / cover, 3), round(hj / dt / cover, 3)
            out.append(e)
        return out

    def summary(self, series, groups):
        """Columns for runs.jsonl: the mean and the highest of each series; per group of CPUs (system, tool,
        server) how busy the kernel saw them (all work on those CPUs, also the kernel's own) and their speed."""
        def col(key):
            return [e[key] for e in series if e.get(key) is not None]
        out = {"record_every_s": self.EVERY, "recorded": sorted(self.WHAT)}
        for key, name in [("server_memory_mb", "server_memory"), ("tool_memory_mb", "tool_memory"), ("temp_c", "temp"),
                          ("fan_rpm", "fan"), ("server_threads", "server_threads"), ("tcp_sockets", "tcp_sockets"),
                          ("context_switches_per_s", "context_switches_per_s")]:
            v, unit = col(key), {"server_memory_mb": "_mb", "tool_memory_mb": "_mb", "temp_c": "_c", "fan_rpm": "_rpm"}.get(key, "")
            if v:
                out[f"{name}_mean{unit}"], out[f"{name}_max{unit}"] = round(statistics.mean(v), 1), round(max(v), 1)
        if "server_memory_max_mb" in out:
            out["server_memory_median_mb"] = round(statistics.median(col("server_memory_mb")), 1)
        throttle = col("throttle_events")
        if throttle:
            out["throttle_events_in_run"] = throttle[-1] - throttle[0]
        for name, cpus in groups.items():
            index = [self.cpus.index(c) for c in sorted(cpus or []) if c in self.cpus]
            if index and series and "cpu_busy_pct" in series[0]:
                out[f"{name}_cpus_busy_seen_pct"] = round(statistics.mean(e["cpu_busy_pct"][i] for e in series for i in index), 1)
            if index and series and "cpu_mhz" in series[0]:
                mhz = [e["cpu_mhz"][i] for e in series for i in index if e["cpu_mhz"][i] is not None]
                if mhz:
                    out[f"{name}_cpus_mhz_mean"], out[f"{name}_cpus_mhz_max"] = round(statistics.mean(mhz)), round(max(mhz))
        return out


def steadiness(samples, ok, t0, t1):
    """Per-second request rate from the byte counter: bytes in each whole second inside the run (the first and last
    second left out), divided by the bytes per successful request of the whole run. Returns the series and its
    coefficient of variation (population stdev / mean, %)."""
    total = samples[-1][1] - samples[0][1]
    if not ok or total <= 0:
        return [], None
    per_req = total / ok
    rates = [(b1 - b0) / (s1 - s0) / per_req for (s0, b0), (s1, b1) in zip(samples, samples[1:])
             if s0 >= t0 + 1 and s1 <= t1 - 1]
    if len(rates) < 2 or statistics.mean(rates) <= 0:
        return rates, None
    return rates, 100 * statistics.pstdev(rates) / statistics.mean(rates)


# ---- machine and meter (as experiments/meter-overhead/run.py) ---------------------------------------------------------

def keep_sudo(stop):
    while not stop.wait(60):
        subprocess.run(["sudo", "-n", "-v"], capture_output=True)


CLIENT_BOX = "wseb-client-box"   # the pretend client machine (client-box/box.sh): kept running when it is the client


def env_args(cfg):
    keep = ",".join(x for x in (cfg["ENV_KEEP_CONTAINERS"], CLIENT_BOX if CLIENT.startswith("ssh:") else "") if x)
    args = ["--governor", cfg["ENV_GOVERNOR"], "--turbo", cfg["ENV_TURBO"], "--cpu-speed", cfg["ENV_CPU_SPEED"] or "unchanged",
            "--power-profile", cfg["ENV_POWER_PROFILE"] or "unchanged", "--pause-timers", cfg["ENV_PAUSE_TIMERS"] or "none",
            "--pause-services", cfg["ENV_PAUSE_SERVICES"], "--keep", keep,
            "--screen-brightness", cfg["ENV_SCREEN_BRIGHTNESS"], "--keyboard-light", cfg["ENV_KEYBOARD_LIGHT"],
            "--wifi", cfg["ENV_WIFI"], "--bluetooth", cfg["ENV_BLUETOOTH"], "--tcp-tw-reuse", cfg["ENV_TCP_TW_REUSE"],
            "--battery-charging", cfg["ENV_BATTERY_CHARGING"], "--min-battery", cfg["ENV_MIN_BATTERY_PERCENT"]]
    return args + ([] if cfg["ENV_STOP_CONTAINERS"] == "1" else ["--no-stop-containers"])


def ready(cfg, out, temp_ref, cpu_ref):
    """Readiness gate before a run, as in run_benchmarks.sh; returns how long it waited and the check's verdict."""
    result = os.path.join(out, ".ready.json")
    rc = subprocess.run([PY, "tools/readiness.py", "wait", "--result", result, "--temp-reference", temp_ref,
                         "--temp-margin", cfg["READY_TEMP_MARGIN_C"], "--cpu-reference", cpu_ref,
                         "--cpu-margin", cfg["READY_CPU_BUSY_MARGIN_PERCENT"], "--no-throttling", cfg["READY_NO_THROTTLING"],
                         "--cpu-speed", cfg["ENV_CPU_SPEED"] or cfg["READY_CPU_SPEED"],
                         "--check-every", cfg["READY_CHECK_EVERY_SECONDS"], "--consecutive", cfg["READY_CONSECUTIVE_CHECKS"],
                         "--min-wait", cfg["READY_MIN_WAIT_SECONDS"], "--max-wait", cfg["READY_MAX_WAIT_SECONDS"],
                         "--on-timeout", cfg["READY_ON_TIMEOUT"], "--on-battery", cfg["ON_BATTERY"]], cwd=ROOT).returncode
    if rc != 0:
        raise SystemExit("machine not ready; stopping")
    d = json.load(open(result))
    os.remove(result)
    return {"waited_s": d["waited_s"], "ready_check": d["ready_check"]}


def start_meter(log):
    """Scaphandre over one run (tools/plugins/meter/scaphandre.py, step 500 ms), as the campaigns start it."""
    meter = METERS["scaphandre"](log)
    meter.prepare()
    meter.start()
    return meter


def energies(meter, server, tool_pid, t0, t1):
    s = meter.window(CONTAINER, t0, t1, container_id=server.id)
    t = meter.window("load-tool", t0, t1, pids=[tool_pid]) if tool_pid else {"energy_j": None}   # None: elsewhere
    e = {"server_energy_j": s["energy_j"], "tool_energy_j": t["energy_j"], "host_energy_j": s["host_energy_j"],
         "host_power_w": s["host_avg_power_w"], "meter_samples": s["samples"], "meter_coverage": round(s["coverage"], 3)}
    if server.proxies:
        p = meter.window("docker-proxy", t0, t1, pids=server.proxies)
        e["proxy_energy_j"] = p["energy_j"]
    return e


# ---- one run ----------------------------------------------------------------------------------------------------------

def one_run(tool, target, seconds, conns, raw, server, energy, keep_raw, shape="rate"):
    gen = load_generator(tool)
    fixed_rate = gen.fixed_rate
    cmd, env, stdout_file, stdin_text = gen.command(shape if fixed_rate else "rate", target, seconds, conns, raw)
    parse = gen.parse if gen.name != "idle" else None
    meter = start_meter(raw + ".scaphandre.json") if energy else None
    psys = METERS["psys"](raw + ".psys.txt") if energy else None     # our own reader of the same counter (step 3b)
    if psys:
        psys.start()
    out = open(stdout_file, "w") if stdout_file else subprocess.DEVNULL
    err = open(raw + ".err", "w")
    counter = Recorder(server)
    counter.start()
    server0, proxy0, t0, m0 = server.cpu_s(), server.proxy_cpu_s(), time.time(), time.monotonic()
    proc = client(os.path.dirname(raw))               # where the tool runs (tools/plugins/client)
    proc.start(cmd, env, out, err, stdin_text)
    counter.tool_pid = proc.pid
    returncode, tool_cpu_s = proc.wait()
    wall, t1, server1, proxy1 = time.monotonic() - m0, time.time(), server.cpu_s(), server.proxy_cpu_s()
    counter.done.set()
    counter.join()
    if meter:
        time.sleep(1.0)        # two more Scaphandre readings, so that its samples cover the run up to its end
        meter.stop()
    if psys:
        psys.stop()
    err.close()
    if out is not subprocess.DEVNULL:
        out.close()
    row = {"tool": tool, "latency_corrected": gen.latency_corrected, "shape": shape if fixed_rate else None, "level": target if fixed_rate else None,
           "target_rate": (target if shape == "rate" else CONN_RATE if shape == "connections" else None) if fixed_rate else None,
           "target_seconds": seconds,
           "connections": (target if shape in ("clients", "connections") else conns) if fixed_rate else None, "command": " ".join(cmd), "exit": returncode, "client": CLIENT, "link": LINK_KIND,
           "deploy": server.deploy, "tool_cpus": sorted(TOOL_CPUS) if TOOL_CPUS else "all",
           "server_cpus": sorted(server.cpus) if server.cpus else "all", "wall_s": round(wall, 3),
           "start_epoch": t0, "end_epoch": t1, "tool_cpu_s": round(tool_cpu_s, 3) if tool_cpu_s is not None else None,
           "server_cpu_s": round(server1 - server0, 3)}
    if server.proxies:
        row["proxy_cpu_s"] = round(proxy1 - proxy0, 3)
    power = None
    if meter:
        row.update(energies(meter, server, proc.pid, t0, t1))
    if TC66_METER:
        row.update(TC66_METER.window(t0, t1))
    if psys:
        parts = {"server": server1 - server0, "tool": tool_cpu_s}
        if server.proxies:
            parts["proxy"] = proxy1 - proxy0
        row.update(psys.window(t0, t1, parts))
        if not keep_raw:
            os.remove(psys.output_file)
        try:
            power = meter.power_series(CONTAINER, server.id)
        except Exception as err:                       # the series are an extra: never lose a run over them
            say(f"   no power series for this run: {err}")
    opening = OPEN_SECONDS if shape == "connections" and fixed_rate else 0
    if opening and t1 - t0 > opening + 10:
        # The steady part only: after the tool has opened its connections and sent what it could not send meanwhile.
        # Energy, CPU and requests of [t0 + opening, t1]; the whole run's figures stay as they are.
        ts = t0 + opening
        if meter:
            e = energies(meter, server, proc.pid, ts, t1) if os.path.exists(meter.output_json) else None
            if e:
                row.update({f"steady_{k}": v for k, v in e.items()
                            if k in ("server_energy_j", "tool_energy_j", "host_energy_j", "host_power_w", "meter_coverage")})
        inside = [(t, b) for t, b in counter.samples if t >= ts]
        total = counter.samples[-1][1] - counter.samples[0][1]
        if len(inside) >= 2 and total > 0:
            row["steady_seconds"] = round(inside[-1][0] - inside[0][0], 3)
            row["steady_bytes"] = inside[-1][1] - inside[0][1]
            row["bytes_total"] = total
    if meter and not keep_raw and os.path.exists(meter.output_json):
        os.remove(meter.output_json)
    try:
        series = counter.series(power)
        with open(raw + ".series.json", "w") as fh:      # every second of the run; describes the machine: local only
            json.dump(series, fh)
        row.update(counter.summary(series, {"system": SYSTEM_CPUS, "tool": TOOL_CPUS, "server": server.cpus}))
        if opening and series and series[0].get("server_cpus_used") is not None:
            steps = list(zip([t0] + [e["t"] for e in series], series))
            row["steady_server_cpu_s"] = round(sum(e["server_cpus_used"] * (e["t"] - a) for a, e in steps
                                                   if a >= t0 + opening and e["server_cpus_used"] is not None), 3)
    except Exception as err:
        say(f"   no per-second series for this run: {err}")
    if returncode != 0:
        row["error"] = open(raw + ".err").read().strip()[-500:]
        return row
    if parse is None:                                  # idle: no requests
        os.remove(raw + ".err")
        return row
    row.update(parse(raw))
    row["rate"] = row["ok"] / row["seconds"] if row["seconds"] else 0.0
    if fixed_rate and shape == "burst":
        row["bursts"] = seconds // BURST_EVERY
        row["expected_requests"] = row["bursts"] * target
    if row["target_rate"]:
        row["rate_vs_target_pct"] = 100.0 * (row["rate"] - row["target_rate"]) / row["target_rate"]
    if "steady_bytes" in row and row.get("ok"):
        # Requests answered in the steady part. The tool sends on a timetable (CONN_RATE a second, as the total of the
        # run shows), so after it has caught up that is the rate times the seconds. From the bytes it would be about
        # 2 % low: opening 25,000 connections adds bytes that are not requests. Kept as a cross-check.
        row["steady_requests"] = round(CONN_RATE * row["steady_seconds"])
        row["steady_requests_from_bytes"] = round(row["steady_bytes"] * row["ok"] / row["bytes_total"])
        if "steady_server_energy_j" in row and row["steady_requests"]:
            row["steady_server_j_per_1000"] = 1000 * row["steady_server_energy_j"] / row["steady_requests"]
    opening = OPEN_SECONDS if shape == "connections" else 0
    if opening:
        row["open_seconds"] = opening
    per_s, cv = steadiness(counter.samples, row["ok"], t0 + opening, t1)
    with open(raw + ".persecond.json", "w") as fh:
        json.dump([round(r, 1) for r in per_s], fh)
    row["rate_cv_pct"] = cv
    row["rate_min_s"] = round(min(per_s), 1) if per_s else None
    row["rate_max_s"] = round(max(per_s), 1) if per_s else None
    row["tool_cpu_per_1000_req_ms"] = 1e6 * row["tool_cpu_s"] / row["ok"] if row["ok"] and row["tool_cpu_s"] is not None else None
    if row.get("tool_energy_j") is not None and row["ok"]:
        row["tool_energy_per_1000_req_j"] = 1000 * row["tool_energy_j"] / row["ok"]
    return row


def client(run_dir):
    """Where the load tool runs: a new client location plugin for one run (local, or ssh:user@host)."""
    if CLIENT.startswith("ssh:"):
        return CLIENTS["ssh"](CLIENT[4:], run_dir, key=SSH_KEY, remote_root=CLIENT_ROOT)
    return CLIENTS["local"](TOOL_CPUS)


def pin_tool():
    """In the tool's process before it starts: only the tool's CPUs (its threads and children inherit it)."""
    if TOOL_CPUS:
        os.sched_setaffinity(0, TOOL_CPUS)


def cpu_set(text):
    return None if text in ("none", "all", "") else {int(c) for c in text.split(",")}


def load_config(path):
    """load-tools.config: the experiment's own keys (SETTINGS) and the framework's machine settings (the rest)."""
    exp, rest = dict(SETTINGS), []
    for line in open(path, encoding="utf-8"):
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() in SETTINGS:
            exp[key.strip()] = value.split("#")[0].strip().strip('"')
        else:
            rest.append(line)
    tmp = os.path.join(os.path.dirname(path), ".machine-settings.config")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(rest)
    try:
        cfg, _ = bench_config.load(tmp)
    finally:
        os.remove(tmp)
    return exp, cfg


def save_console(path):
    """Everything this script and the programs it starts print also goes to `path` (as `tee`)."""
    # in its own session: Ctrl+C in the terminal must not end the log before the clean-up has written to it
    tee = subprocess.Popen(["tee", "-a", path], stdin=subprocess.PIPE, start_new_session=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os.dup2(tee.stdin.fileno(), 1)
    os.dup2(tee.stdin.fileno(), 2)
    return tee


def version_names(tools):
    """The tools whose versions are recorded (k6-paced is k6)."""
    return [n for n in ("wrk2", "oha", "k6", "vegeta", "python") if n in tools or (n == "k6" and "k6-paced" in tools)]


def client_tools(tools, out):
    """Step 5d: every chosen tool must start on the ssh client as it does here (the same exit code, a version line).
    Returns lines for tools.txt; stops with the reason when a tool does not start there."""
    probe, lines, broken = client(out), [], []
    for name in version_names(tools):
        cmd = load_generator(name).version_command()
        here = subprocess.run(cmd, capture_output=True, text=True)
        there = subprocess.run(probe.ssh + [probe.target, shlex.join(probe._map(c) for c in cmd)],
                               capture_output=True, text=True)
        first = lambda r: ((r.stdout or r.stderr).strip().splitlines() or [""])[0]
        if there.returncode != here.returncode or not first(there):
            why = (there.stderr or there.stdout).strip().splitlines()
            broken.append(f"{name}: {why[-1] if why else f'exit {there.returncode}'}")
            continue
        same = "" if first(there) == first(here) else f" (this machine: {first(here)})"
        lines.append(f"{name} on the client: {first(there)}{same}")
    if broken:
        raise SystemExit(f"tools that do not start on the client {probe.target}:\n  " + "\n  ".join(broken) +
                         ("\n  (python needs python3-requests there; wrk2 needs OpenSSL)"))
    return lines


def warm_up(tool, rate, seconds, conns, out):
    """Unmeasured load right after the server starts, so that no tool gets a cold server: the run's own load
    generator at the rate of the first level (docs/DESIGN_PLUGINS.md 4.5; experiments/defaults-check). The old
    warm-up (k6 at no more than 5,000 req/s for 20 s) left Java's first measured run 7.1 % more CPU per request."""
    if seconds <= 0:
        return
    say(f"   warm-up: {tool} at {rate}/s for {seconds} s (not measured)")
    raw = os.path.join(out, ".warmup")
    cmd, env, stdout_file, stdin_text = load_generator(tool).command("rate", rate, seconds, conns, raw)
    with open(stdout_file or os.devnull, "w") as so:
        p = client(out)
        p.start(cmd, env, so, subprocess.DEVNULL, stdin_text)
        p.wait()
    for leftover in glob.glob(raw + "*"):
        os.remove(leftover)


def warmup_tool(tools):
    """The run's first fixed-rate load generator (idle and Python have no rate); oha when there is none."""
    return next((t for t in tools if LOADGENS[t].fixed_rate), "oha")


def held(row, max_p99_ms=0):
    """Did the tool hold this level? Few failures and, if asked, p99 within max_p99_ms; at a fixed rate also the
    rate reached and its steadiness (clients and bursts have no rate to hold, and bursts are unsteady on purpose)."""
    if row["exit"] != 0 or not row.get("ok"):
        return False
    if row["failed"] > MAX_FAILED_SHARE * (row["ok"] + row["failed"]) or (max_p99_ms and row["p99_ms"] > max_p99_ms):
        return False
    if row.get("shape") == "connections" and row["failed"] > MAX_FAILED_SHARE * row["level"]:
        return False                                   # connections that never opened (each is a single failure)
    if row.get("expected_requests") and row["ok"] < MIN_RATE_SHARE * row["expected_requests"]:
        return False                                   # bursts not answered in full
    if not row.get("target_rate"):
        return True
    steady = row.get("rate_cv_pct") is None or row["rate_cv_pct"] <= MAX_RATE_CV_PCT
    return row["rate"] >= MIN_RATE_SHARE * row["target_rate"] and steady


FULL = 0.80    # CPUs at least this busy count as full (two hardware threads of one core rarely reach 100 % together)


def busy(row, side):
    """Share of the CPUs a side may use that it kept busy over the run (from its CPU time and the CPU split)."""
    def count(key, before):            # runs before the field existed had the server on 4 CPUs
        value = row.get(key, before)
        return len(value) if isinstance(value, list) else os.cpu_count()
    cpus = count(f"{side}_cpus", [2, 3, 6, 7] if side == "server" else "all")
    if row.get(f"{side}_cpu_s") is None:  # a tool on another machine that did not report its CPU time
        return 0.0
    return row[f"{side}_cpu_s"] / row["wall_s"] / cpus


def who_broke(server_busy, tool_busy):
    return ("the server" if server_busy >= FULL > tool_busy else "the client" if tool_busy >= FULL > server_busy
            else "both" if server_busy >= FULL and tool_busy >= FULL else "neither: something in between")


class Ramp:
    """One tool's rates on one server: the listed rates, then (growth) each step = the last one x growth up to
    max_rate, until a step is missed; then (precision_pct) the middle between the highest rate held and the lowest
    missed, until they are within precision_pct of each other."""

    def __init__(self, rates, growth, max_rate, precision_pct, every_level=False):
        self.rates, self.growth, self.max_rate, self.precision = rates, growth, max_rate, precision_pct
        self.every_level = every_level                  # run all listed levels, also after a missed one
        self.held, self.missed, self.step = None, None, 0
        self.server_busy, self.tool_busy = 0.0, 0.0     # the fullest each side's CPUs were at any missed step

    def next(self):
        if self.every_level:
            return self.rates[self.step] if self.step < len(self.rates) else None
        if self.missed is None:
            if self.step < len(self.rates):
                return self.rates[self.step]
            rate = int(self.held * self.growth) if self.growth > 1 and self.held else None
            return rate if rate and rate <= self.max_rate else None
        if not self.precision or self.held is None or self.missed - self.held <= self.precision / 100 * self.held:
            return None
        middle = int(round((self.held + self.missed) / 2, -2))
        return middle if self.held < middle < self.missed else None

    def record(self, rate, ok, server_busy=0.0, tool_busy=0.0):
        if ok:
            self.held = max(self.held or 0, rate)
            self.step += 1
        else:
            self.missed = min(self.missed or rate, rate)
            self.step += self.every_level
            self.server_busy, self.tool_busy = max(self.server_busy, server_busy), max(self.tool_busy, tool_busy)

    @property
    def who(self):
        """Over all missed steps: right next to the limit a side is not yet full, further above it is."""
        return who_broke(self.server_busy, self.tool_busy)

    def summary(self):
        if self.missed is None:
            return f"held every step up to {self.held}/s (no break found)"
        if self.held is None:
            return f"missed its first step, {self.missed}/s ({self.who} broke)"
        return f"limit between {self.held}/s (held) and {self.missed}/s (missed): {self.who} broke"


def show(n, row):
    where = "" if row["deploy"] == "docker" else f" ({row['deploy']})"
    head = f"{n} {row['server']}{where} #{row['repeat']} {row['tool']:8} " + \
           (f"{row['level']:>6}{UNIT[row['shape']]}" if row.get("level") else "own pace" if row["tool"] == "python" else "") + \
           (f" ({row['load_pct']:g} % of {row['limit_rate']}/s)" if "load_pct" in row else "")
    if row["exit"] != 0:
        return say(f"{head}: FAILED (exit {row['exit']}) {row.get('error', '')}")
    if row["tool"] == "idle":
        en = (f", energy server {row['server_energy_j']:.1f} J laptop {row['host_energy_j']:.0f} J "
              f"({row['host_power_w']:.1f} W)") if "server_energy_j" in row else ""
        if row.get("psys_host_energy_j") is not None:
            en += f", psys laptop {row['psys_host_energy_j']:.0f} J"
        if row.get("tc66_host_energy_j") is not None:
            en += f", TC66 laptop {row['tc66_host_energy_j']:.0f} J"
        return say(f"{head}: no load, CPU server {row['server_cpu_s']:.2f} s{en}")
    vs = f" ({row['rate_vs_target_pct']:+.1f} %)" if "rate_vs_target_pct" in row else ""
    cv = f", steady ±{row['rate_cv_pct']:.1f} %" if row.get("rate_cv_pct") is not None else ""
    tool_en = f"tool {row['tool_energy_j']:.1f} J " if row.get("tool_energy_j") is not None else ""   # elsewhere: not here
    en = (f", energy {tool_en}server {row['server_energy_j']:.1f} J "
          f"laptop {row['host_energy_j']:.0f} J") if "tool_energy_j" in row else ""
    if row.get("psys_host_energy_j") is not None:
        en += f" (psys: server {row.get('psys_server_energy_j') or 0:.1f} J laptop {row['psys_host_energy_j']:.0f} J)"
    if row.get("tc66_host_energy_j") is not None:
        en += f" (TC66 laptop {row['tc66_host_energy_j']:.0f} J)"
    if "proxy_cpu_s" in row:
        en += f", docker-proxy CPU {row['proxy_cpu_s']:.2f} s" + \
              (f" {row['proxy_energy_j']:.1f} J" if "proxy_energy_j" in row else "")
    mem = f", server memory {row['server_memory_max_mb']:.0f} MB" if "server_memory_max_mb" in row else ""
    if "expected_requests" in row:
        vs, cv = f" ({row['ok']} of {row['expected_requests']} requests in {row['bursts']} bursts)", ""
    def ms(key):                         # no latency when nothing was answered
        return f"{row[key]:.2f} ms" if row.get(key) is not None else "-"
    say(f"{head}: {row['rate']:8.1f} req/s{vs}{cv}, {row['failed']} failed, p50 {ms('p50_ms')}, "
        f"p95 {ms('p95_ms')}, p99 {ms('p99_ms')}, CPU tool {row['tool_cpu_s'] or 0:.2f} s server {row['server_cpu_s']:.2f} s{mem}{en}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.join(HERE, "load-tools.config"))
    ap.add_argument("--servers", nargs="+", help="names from SERVERS in this file or SERVER_IMAGES in the config")
    ap.add_argument("--tools", nargs="+", choices=list(TOOLS))
    ap.add_argument("--rates", nargs="+", type=int, help="the ramp (sorted rising)")
    ap.add_argument("--shape", choices=["rate", "clients", "burst", "connections"])
    ap.add_argument("--connection-levels", nargs="+", type=int,
                    help="shape connections: the numbers of open connections, all at the first rate of RATES")
    ap.add_argument("--clients", nargs="+", type=int, help="shape clients: the numbers of clients")
    ap.add_argument("--bursts", nargs="+", type=int, help="shape burst: the requests per burst")
    ap.add_argument("--burst-every-seconds", type=int)
    ap.add_argument("--max-p99-ms", type=float, help="a step is missed when p99 is above this (0 = no latency rule)")
    ap.add_argument("--load-percents", nargs="*", type=float,
                    help="shape rate: after the ramp, also run at these percents of the highest rate held")
    ap.add_argument("--rate-growth", type=float, help="after the listed rates: next = last x this (0 = stop there)")
    ap.add_argument("--max-rate", type=int, help="ceiling of the growing ramp")
    ap.add_argument("--limit-precision-pct", type=float,
                    help="search between the last rate held and the first missed until this close (0 = no search)")
    ap.add_argument("--seconds", type=int)
    ap.add_argument("--connections", type=int)
    ap.add_argument("--repeats", type=int)
    ap.add_argument("--python-requests", type=int)
    ap.add_argument("--warmup-seconds", type=int, help="unmeasured load after each server start (the first fixed-rate tool, at the first rate)")
    ap.add_argument("--deploy", nargs="+", choices=["docker", "native"])
    for side in ("system", "tool", "server"):
        ap.add_argument(f"--{side}-cpus", help=f"CPUs for the {side}, e.g. 1,5, or all")
    ap.add_argument("--short", action="store_true", help="2 rates (1000 5000), 10 s, 1 repeat, 10000 Python requests")
    ap.add_argument("--no-machine", action="store_true", help="no machine settings and no readiness gate (no sudo)")
    ap.add_argument("--no-energy", action="store_true", help="no Scaphandre (no sudo)")
    ap.add_argument("--keep-raw", action="store_true", help="keep Scaphandre's raw logs (they list every process)")
    ap.add_argument("--server", help="the server's machine: local (default; ssh:user@host not supported yet)")
    ap.add_argument("--client", help="where the load tools run: local (default) or ssh:user@host (step 5)")
    ap.add_argument("--ssh-key", help="the SSH key for --client ssh:... (default: SSH's own)")
    ap.add_argument("--server-host", help="the server's address as the client reaches it (default: auto = found)")
    ap.add_argument("--link", help="the network between server and client: auto (default, found) or what you "
                    "expect (ethernet, thunderbolt, wifi, routed, container), checked against what is found")
    ap.add_argument("--tc66", metavar="PORT", help="the TC66 USB-C meter on this port (e.g. /dev/ttyACM0) as a third "
                    "meter; battery charging is off meanwhile (default: off)")
    a = ap.parse_args()
    os.chdir(ROOT)                       # native_server keeps its copies in .cache/native of the repository
    exp, cfg = load_config(a.config)
    for pair in exp["SERVER_IMAGES"].split():      # more servers than the built-in three: name=image
        name, _, image = pair.partition("=")
        SERVERS[name] = image
    pick = {"servers": exp["SERVERS"].split(), "tools": exp["TOOLS"].split(),
            "rates": [int(x) for x in exp["RATES"].split()], "seconds": int(exp["SECONDS"]),
            "rate_growth": float(exp["RATE_GROWTH"]), "max_rate": int(exp["MAX_RATE"]),
            "limit_precision_pct": float(exp["LIMIT_PRECISION_PCT"]), "max_p99_ms": float(exp["MAX_P99_MS"]),
            "shape": exp["SHAPE"], "clients": [int(x) for x in exp["CLIENTS"].split()],
            "bursts": [int(x) for x in exp["BURSTS"].split()], "burst_every_seconds": int(exp["BURST_EVERY_SECONDS"]),
            "load_percents": [float(x) for x in exp["LOAD_PERCENTS"].split()],
            "connection_levels": [int(x) for x in exp["CONNECTION_LEVELS"].split()],
            "connections": int(exp["CONNECTIONS"]), "repeats": int(cfg["REPEATS"]),
            "python_requests": int(exp["PYTHON_REQUESTS"]), "warmup_seconds": int(exp["WARMUP_SECONDS"]),
            "deploy": exp["DEPLOY"].split(), "system_cpus": exp["SYSTEM_CPUS"], "tool_cpus": exp["TOOL_CPUS"],
            "server_cpus": exp["SERVER_CPUS"], "tc66": exp["TC66"],
            "server": exp["SERVER"], "client": exp["CLIENT"], "ssh_key": exp["SSH_KEY"],
            "server_host": exp["SERVER_HOST"], "link": exp["LINK"]}
    for key, value in pick.items():      # the file's value unless the command line gives one
        if getattr(a, key) is None:
            setattr(a, key, value)
    if a.short:
        a.rates, a.seconds, a.repeats, a.python_requests = [1000, 5000], 10, 1, 10000
    if a.shape not in ("rate", "clients", "burst", "connections"):
        raise SystemExit(f"unknown SHAPE in {a.config}: {a.shape}")
    levels = sorted({"rate": a.rates, "clients": a.clients, "burst": a.bursts, "connections": a.connection_levels}[a.shape])
    a.rates = sorted(a.rates)
    if a.shape != "rate":                # these shapes exist for oha and k6; Python has its own pace
        skipped = [t for t in a.tools if t not in SHAPES[a.shape] and t != "idle"]
        a.tools = [t for t in a.tools if t not in skipped]
        a.load_percents = []
    unknown = [x for x in a.servers if x not in SERVERS] + [x for x in a.tools if x not in TOOLS] + \
              [x for x in a.deploy if x not in ("docker", "native")]
    if unknown:
        raise SystemExit(f"unknown in {a.config}: {', '.join(unknown)}")
    global CLIENT, SSH_KEY, TOOL_URL
    CLIENT, SSH_KEY = a.client, a.ssh_key or None
    if a.server != "local":              # the meters (sudo, RAPL) run on the server: a remote one needs a third
        raise SystemExit(f"SERVER={a.server} is not supported yet: the server is the machine run.py runs on "
                         "(SERVER=local)")   # machine to drive the runs, a later step
    if CLIENT != "local" and not (CLIENT.startswith("ssh:") and "@" in CLIENT):
        raise SystemExit(f"CLIENT must be local or ssh:user@host, not {CLIENT}")
    if CLIENT == "local":
        a.server_host = "localhost" if a.server_host == "auto" else a.server_host
        if a.link not in ("auto", "local"):
            say(f"WARNING: LINK={a.link}, but the client is this machine: no network between them")
    TOOL_URL = f"http://{a.server_host}:{PORT}/"     # with an ssh client and auto: set by the network check
    global TOOL_CPUS, SYSTEM_CPUS, BURST_EVERY, CONN_RATE, OPEN_SECONDS
    BURST_EVERY, CONN_RATE, OPEN_SECONDS = a.burst_every_seconds, a.rates[0], int(exp["OPEN_SECONDS"])
    TOOL_CPUS, SYSTEM_CPUS, server_cpus = cpu_set(a.tool_cpus), cpu_set(a.system_cpus), cpu_set(a.server_cpus)
    # Every open connection is an open file. A terminal gives a program 1,024 (the soft limit) though it may raise it
    # up to the hard limit: raise it here, so that the tool and the servers (they inherit it) can hold every level,
    # whatever terminal started this script.
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    # The machine's limits (open files, local ports) must allow the most connections this run opens at once, so that
    # no run fails because of the setup instead of the server (docs/DESIGN_PLUGINS.md 4.4). Saved in metadata.json.
    most = max(levels) if a.shape in ("clients", "connections") else a.connections
    too_low = system_limits.problems(system_limits.read(), most,
                                     SERVER_OPEN_FILES if "docker" in a.deploy else None)
    if too_low:
        raise SystemExit("this machine cannot hold the run's connections:\n  " + "\n  ".join(too_low))
    Recorder.EVERY = max(1, int(exp["RECORD_EVERY_SECONDS"]))
    Recorder.WHAT = set(Recorder.ALL) if exp["RECORD"].strip() in ("all", "") else set(exp["RECORD"].replace(",", " ").split())
    if Recorder.WHAT - set(Recorder.ALL) - {"none"}:
        raise SystemExit(f"unknown in RECORD: {', '.join(sorted(Recorder.WHAT - set(Recorder.ALL)))} (known: {', '.join(Recorder.ALL)}, all, none)")
    if SYSTEM_CPUS:                      # this script, and so Scaphandre, the readiness gate and the byte counter
        os.sched_setaffinity(0, SYSTEM_CPUS)

    out = os.path.join(ROOT, "results", datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_load-tools")
    os.makedirs(os.path.join(out, "raw"))
    tee = save_console(os.path.join(out, "console.log"))
    shutil.copy(a.config, os.path.join(out, "bench.config"))
    seed = random.randrange(10 ** 9)
    with open(os.path.join(out, "EXPERIMENT.txt"), "w") as fh:
        fh.write("load tools experiment (experiments/load-tools/README.md), not a campaign\n"
                 f"{json.dumps(vars(a))}\nshuffle seed {seed}\n"
                 f"open files per program: {hard} (the terminal gave {soft})\n")
    rng = random.Random(seed)
    once = [t for t in ("idle", "python") if t in a.tools]       # run once per server and repeat, not per rate
    rate_tools = [t for t in a.tools if t not in once]
    most = len(a.servers) * len(a.deploy) * a.repeats * ((len(levels) + len(a.load_percents)) * len(rate_tools) + len(once))
    with open(os.path.join(out, "tools.txt"), "w") as fh:          # exact versions; each run's command is in runs.jsonl
        for name in version_names(a.tools):
            v = subprocess.run(load_generator(name).version_command(), capture_output=True, text=True)
            fh.write(f"{name}: {(v.stdout or v.stderr).strip().splitlines()[0]}\n")
        pins = re.findall(r"^(OHA|K6|VEGETA|WRK2|LUAJIT)=(\S+)", open(os.path.join(HERE, "install.sh")).read(), re.M)
        fh.write("install.sh pins: " + ", ".join(f"{k}={v}" for k, v in pins) + "\n")
    if a.shape != "rate" and skipped:
        say(f"shape {a.shape}: no {', '.join(skipped)} (only {', '.join(SHAPES[a.shape])} have this shape)")
    count = (f"shape {a.shape}, open ramp (x{a.rate_growth:g} after {levels[-1]}{UNIT[a.shape]}, up to {a.max_rate}): the number of runs depends "
             "on where the tools break" if a.rate_growth > 1 else f"shape {a.shape}, at most {most} runs (fewer once tools leave the ramp)")
    say(f"{count}, {a.seconds} s each -> {os.path.relpath(out, ROOT)}")

    machine = not a.no_machine
    stop_sudo, state = threading.Event(), os.path.join(out, ".environment_state.json")
    tc66_on = a.tc66 not in (None, "", "off")
    if machine or not a.no_energy or tc66_on:
        subprocess.run(["sudo", "-v"], check=True)
        threading.Thread(target=keep_sudo, args=(stop_sudo,), daemon=True).start()
    n, server = 0, None

    def stopped(signum, frame):          # a kill ends the run like Ctrl+C does: through the clean-up below
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stopped)
    # Block sleep and lid-close suspend until the end, as run_benchmarks.sh (this laptop suspends after 2 h idle)
    inhibit = subprocess.Popen(["systemd-inhibit", "--what=sleep:handle-lid-switch", "--mode=block",
                                "--who=load tools experiment", "--why=measuring", "sleep", "infinity"],
                               start_new_session=True) if shutil.which("systemd-inhibit") else None
    if inhibit is None:
        say("WARNING: systemd-inhibit not found; make sure the machine does not go to sleep")
    try:
        if machine:
            subprocess.run(["sudo", PY, "tools/prepare_environment.py", "apply", *env_args(cfg), "--state", state],
                           cwd=ROOT, check=True)
            subprocess.run([PY, "tools/prepare_environment.py", "verify", *env_args(cfg)], cwd=ROOT, check=True)
        if CLIENT.startswith("ssh:"):  # the client machine and the network, before anything is measured
            global LINK_KIND, CLIENT_ROOT
            try:
                net = network_check.check(CLIENT[4:], SSH_KEY)
            except RuntimeError as e:
                raise SystemExit(f"the client {CLIENT[4:]} does not answer over SSH: {e}")
            try:                       # this machine's pinned tools, copied when they changed (step 5c)
                CLIENT_ROOT, done = ssh_client.sync(CLIENT[4:], SSH_KEY)
            except RuntimeError as e:
                raise SystemExit(f"the client {CLIENT[4:]}: {e}")
            say(f"client tools in {CLIENT_ROOT}: {done}")
            found = client_tools(a.tools, out)         # each chosen tool starts there (step 5d)
            with open(os.path.join(out, "tools.txt"), "a") as fh:
                fh.write("".join(line + "\n" for line in found))
            differ = [line for line in found if "(this machine:" in line]
            say(f"client tools start: {', '.join(version_names(a.tools))}" +
                (f"; different there: {'; '.join(differ)}" if differ else " (the same versions as here)"))
            if a.server_host == "auto":
                a.server_host = net["server_host"]
                TOOL_URL = f"http://{a.server_host}:{PORT}/"
            net["tool_url"], LINK_KIND = TOOL_URL, net["link"]["kind"]
            with open(os.path.join(out, "network.json"), "w") as fh:
                json.dump(net, fh, indent=2)
            say(network_check.summary(net) + f"; the tools send to {TOOL_URL}")
            if a.link not in ("auto", LINK_KIND):
                say(f"WARNING: LINK={a.link}, but the network check found {LINK_KIND}")
        if tc66_on:                  # before the settling, so the laptop settles with battery charging off
            global TC66_METER
            TC66_METER = METERS["tc66"](os.path.join(out, "tc66.txt"), a.tc66)
            TC66_METER.start()
            say(f"TC66 on {a.tc66}: logging every 0.5 s to tc66.txt, battery charging off until the end")
        # the machine's state is recorded as measured: after the settings are applied, before they are restored
        subprocess.run([PY, "tools/run_metadata.py", "start", out, "--set", "experiment=load tools",
                        "--set", f"shuffle_seed={seed}", "--set", f"machine={'minimal' if machine else 'untouched'}"],
                       cwd=ROOT, check=False, capture_output=True)
        subprocess.run([PY, "tools/run_metadata.py", "images", out, *[SERVERS[s] for s in a.servers]], cwd=ROOT,
                       check=False, capture_output=True)
        if machine:
            say(f"letting the machine settle for {cfg['SETTLE_SECONDS']} s ...")
            time.sleep(int(cfg["SETTLE_SECONDS"]))
            temp_ref, cpu_ref = subprocess.run([PY, "tools/readiness.py", "baseline", "--seconds",
                                                cfg["RESTING_MEASURE_SECONDS"]], cwd=ROOT, capture_output=True,
                                               text=True, check=True).stdout.split()[:2]
            say(f"resting state: {temp_ref} C, CPU {cpu_ref}%")
        boxes = [(name, deploy) for name in a.servers for deploy in a.deploy]
        reached = set()                                       # deploys the client has reached the port of
        for rep in range(1, a.repeats + 1):                   # every repeat has all servers, in a new random order,
            for server_name, deploy in rng.sample(boxes, len(boxes)):   # so a slow drift of the laptop is not a server effect
                say(f"{server_name} ({deploy}) repeat {rep}: starting {SERVERS[server_name]}")
                server = Server(SERVERS[server_name], deploy, server_cpus)
                if CLIENT.startswith("ssh:") and deploy not in reached:   # the client must reach the server's port
                    why = network_check.reach(CLIENT[4:], SSH_KEY, a.server_host, PORT)
                    if why:
                        hint = (f"\n  a firewall on this machine may block it; e.g. allow the client with: sudo ufw "
                                f"allow from {CLIENT[4:].rpartition('@')[2]} to any port {PORT}") if deploy == "native" else ""
                        raise SystemExit(f"the client cannot reach {a.server_host}:{PORT} ({deploy} server): {why}{hint}")
                    reached.add(deploy)
                warm_up(warmup_tool(a.tools), a.rates[0], a.warmup_seconds, a.connections, out)
                def measure(tool, target, label="", **extra):
                    nonlocal n
                    n += 1
                    gate = ready(cfg, out, temp_ref, cpu_ref) if machine else {}
                    raw = os.path.join(out, "raw", f"{server_name}_{deploy}_{rep}_{target or 'own'}_{tool}{label}")
                    row = dict(server=server_name, image=SERVERS[server_name], repeat=rep, **gate, **extra,
                               **one_run(tool, target or a.python_requests, a.seconds, a.connections, raw,
                                         server, not a.no_energy, a.keep_raw, a.shape))
                    if tool not in once:
                        row["held"] = held(row, a.max_p99_ms)
                        if not row["held"]:
                            row["server_cpus_busy"] = round(busy(row, "server"), 3)
                            row["tool_cpus_busy"] = round(busy(row, "tool"), 3)
                            row["who_broke"] = who_broke(row["server_cpus_busy"], row["tool_cpus_busy"])
                    with open(os.path.join(out, "runs.jsonl"), "a") as fh:
                        fh.write(json.dumps(row) + "\n")
                    show(n, row)
                    if tool not in once and not row["held"]:
                        proxy = (f", docker-proxy {row['proxy_cpu_s'] / row['wall_s']:.2f} CPUs"
                                 if "proxy_cpu_s" in row else "")
                        slow = (f" (p99 {row['p99_ms']:.0f} ms, above {a.max_p99_ms:g} ms)"
                                if a.max_p99_ms and (row.get("p99_ms") or 0) > a.max_p99_ms else "")
                        say(f"   {tool} missed {target}{UNIT[a.shape]}{slow}: server CPUs "
                            f"{row['server_cpus_busy'] * 100:.0f} % busy, tool CPUs {row['tool_cpus_busy'] * 100:.0f} % "
                            f"busy{proxy} -> at this step: {row['who_broke']}")
                    return row

                first = True
                ramps = {t: Ramp(levels, a.rate_growth, a.max_rate, a.limit_precision_pct, a.shape == "connections")
                         for t in rate_tools}
                while True:                                 # one round = every tool's next level, in a shuffled order
                    plan = [(t, ramps[t].next()) for t in rng.sample(rate_tools, len(rate_tools))]
                    plan = [(t, level) for t, level in plan if level]
                    if first:                               # idle and Python run once, among the first round's tools
                        for t in once:
                            plan.insert(rng.randrange(len(plan) + 1), (t, None))
                        first = False
                    if not plan:
                        break
                    for tool, target in plan:
                        row = measure(tool, target, phase="ramp")
                        if tool not in once:
                            ramps[tool].record(target, row["held"], row.get("server_cpus_busy", 0.0),
                                               row.get("tool_cpus_busy", 0.0))
                for tool in rate_tools:
                    say(f"   {server_name} ({deploy}) #{rep} {tool}: {ramps[tool].summary()}".replace("/s", UNIT[a.shape]))
                # The energy against load curve: each tool at percents of the highest rate it held here, shuffled
                curve = [(t, pct) for t in rate_tools if ramps[t].held for pct in a.load_percents]
                for tool, pct in rng.sample(curve, len(curve)):
                    limit = ramps[tool].held
                    measure(tool, max(1, int(round(limit * pct / 100))), f"_curve{pct:g}", phase="curve",
                            load_pct=pct, limit_rate=limit)
                server.stop()
                server = None
        say("all runs done")
    finally:
        # Stopping (Ctrl+C, also pressed again, or a kill) must not interrupt the clean-up: the machine settings
        # are restored before this script ends.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        say("ending: stopping the server and the meter, then restoring the machine settings")
        subprocess.run(["sudo", "-n", "pkill", "-9", "scaphandre"], capture_output=True)
        if TC66_METER is not None:
            TC66_METER.stop()             # and battery charging back on
        if server is not None:
            server.stop()
        subprocess.run([PY, "tools/run_metadata.py", "end", out], cwd=ROOT, check=False, capture_output=True)
        if os.path.exists(state):
            say("restoring machine settings ...")
            subprocess.run(["sudo", PY, "tools/prepare_environment.py", "restore", "--state", state], cwd=ROOT)
        stop_sudo.set()
        if inhibit is not None:
            os.killpg(inhibit.pid, 15)
    say(f"results: {os.path.relpath(out, ROOT)}/runs.jsonl (terminal output: console.log)")
    sys.stdout.flush()
    sys.stderr.flush()
    os.close(1)                          # end of input for tee, so the log is complete before the prompt returns
    os.close(2)
    tee.stdin.close()
    tee.wait()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:              # stopped by the user; main() has already cleaned up
        say("stopped before the end (the machine settings are restored)")
        sys.exit(130)
