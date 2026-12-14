# Results and Visualization

## Structure

Results use **container names only**—no benchmark paths in output or graphs.

```
results/
└── <timestamp>/              # e.g. 2024-01-15_143022
    ├── static/
    ├── dynamic/
    └── websocket/
```

**File names:** One CSV per server as measured: `static/st-erlang-cowboy-29-1-1.csv`, its variant `static/st-erlang-cowboy-29-1-1-nobw.csv`, natively `static/st-erlang-cowboy-29-1-1-native.csv`, `websocket/ws-erlang-cowboy-29-1-1_burst.csv`, etc.

**CSV contents:** one row per run (server, load level, repeat); the columns are described below.

### The index: `manifest.jsonl` and `results/index.json`

Scripts, the GUI and reports find measurements through the index instead of file names and dates
(`tools/results_index.py`: `runs()`, `measurements(folder)`, `row(folder, line)`).

`results/<run>/manifest.jsonl`: one JSON object per line, one line per measurement, appended and
flushed the moment it is done (a crash never breaks earlier lines; a cut last line is skipped):

```json
{"schema": 1, "measured_at_utc": "2026-10-07T20:16:39Z", "server": "dy-java-netty-4-2-19",
 "image": "dy-java-netty-4-2-19", "name": "dy-java-netty-4-2-19", "variant": "", "deploy": "container",
 "repeat": 1, "session": 1,
 "facts": {"language": "java", "language_version": "27", "runtime": "jvm", "runtime_version": "Temurin 27+35",
           "kind": "framework", "framework": "netty", "framework_version": "4.2.19.Final"},
 "workload": {"kind": "http", "family": "dynamic", "requests": 20000, "workers": "100", "connection": "reuse"},
 "valid": true, "reason": "", "csv": "dynamic/dy-java-netty-4-2-19.csv", "csv_row": 1,
 "raw_log": "raw/dy-java-netty-4-2-19_dynamic_20261007T201443Z.json"}
```

- `server` is the folder in `benchmarks/`; `image` is what ran (a variant: `<server>-<variant>`);
  `name` is the CSV's Container Name (natively with `-native`).
- `facts` are the image's `wseb.*` labels (README: server contract).
- WebSocket workloads: `{"kind": "websocket", "test", "pattern", "clients", "size_kb", ...}` with the
  pattern's own parameters (`rate_per_s`, `duration_s` or `bursts`, `interval_s`).
- An invalid run has `"valid": false`, the `reason`, and points to its row in `invalid_runs.csv`.
- Only an index: no measured values, so it can never disagree with the CSVs.

`results/index.json`: every measurement folder with its config name, status (`running`, `finished`,
`unfinished`, `abandoned`), start and end, planned / measured / invalid counts, servers, deploys,
variants, machine and framework version. Rebuilt from the folders at the start and end of every run
and by `make index`. Folders measured before manifests existed are read from their CSVs;
`python3 tools/results_index.py backfill results/<run>` writes their manifest once.

---

## CSV Format

One row per run. The columns come in six blocks, defined once in `tools/csv_columns.py`; every measured
value starts with `Container`, `Host` or `Energy` to say whose it is. HTTP files have blocks 1 to 6 with the
HTTP columns, WebSocket files the same with the WebSocket columns.

| Block | Columns |
|---|---|
| 1. What was measured (HTTP) | Container Name, Variant, Deploy, Repeat, Session, Measured At (UTC), Type, Total Requests, HTTP Max Workers, HTTP Connection Mode |
| 1. What was measured (WebSocket) | Container Name, Variant, Deploy, Repeat, Session, Measured At (UTC), Test Type, Pattern, Num Clients, Message Size (KB), Rate (msg/s), Bursts, Interval (s), Duration (s) |
| 2. Performance (HTTP) | Successful Requests, Failed Requests, Execution Time (s), Requests/s |
| 2. Performance (WebSocket) | Total Messages, Successful Messages, Failed Messages, Execution Time (s), Messages/s, Throughput (MB/s), Avg Latency (ms), Min Latency (ms), Max Latency (ms) |
| 3. Container | Container CPU Limit, Container Energy (J), Container Energy, CPU-time method (J), Container Avg Power (W), Container Avg CPU (%), Container Peak CPU (%), Container Total CPU (%*s), Container Avg Mem (MB), Container Peak Mem (MB), Container Total Mem (MB*s) |
| 4. Host | Host CPUs, Host Energy (J), Host Avg Power (W), Host CPU Temp Start (C), Host CPU Temp End (C), Host Throttled (ms), Host CPU Speed Limit Min (MHz), Host CPU Avg Speed (MHz) |
| 5. Idle | Idle Time (s), Container Idle Energy (J), Container Idle Avg Power (W), Host Idle Avg Power (W) |
| 6. How the run went | Warm-up (s), Waited Before Start (s), Waited Before Load (s), Ready Check, Energy Samples, Energy Sampling Step (ms), Energy Window Coverage, Raw Log, Server Processes |
| 7. Other meters | Host Energy, psys (J), Container Energy, psys (J), Energy Window Coverage, psys, Host Energy, TC66 (J), Energy Window Coverage, TC66 |
| 8. Load tool (HTTP only) | Load Tool, Target Rate (req/s), Latency Corrected, Latency p50 (ms), Latency p95 (ms), Latency p99 (ms), Tool CPU (s), Load Client, Link |

Files written by earlier releases use older names (for example `Total Energy (J)` for `Container Energy (J)`,
`Num CPUs` for `Host CPUs`); the statistics and the graph window read them under the current names. The
full table of renamed columns is in the README.

**Deploy:** how the server ran: `container` (its image in Docker) or `native` (the same program copied out of
the image, run without Docker in a systemd user scope; `DEPLOY` in the config). Native rows are named
`<server>-native`; for them the Container columns describe the scope (its cgroup), and Container CPU Limit is
`none`. Files written before this column read as empty (container).

**Container Energy, CPU-time method (J):** a second split of the platform energy, next to the meter's: the
server's exact CPU-seconds (Total CPU / 100) x the price of one CPU-second over the load (Host Energy / (load
seconds x Host CPUs)), the rule Scaphandre applies every 0.5 s. It reads no threads, so it stays right when the
meter falls behind (a server with thousands of threads), but it prices every CPU-second at the load's average
power. Empty where the CPU counter could not be read, and in files written before this column. A run where the
two differ by more than 25% (both above 1 J) gets a warning.

**Other meters (METERS):** each meter next to Scaphandre has its own columns at the end, so the columns above
never move. psys is our own reader of the laptop's energy counter (RAPL psys), read every 0.5 s by
`tools/psys_sampler.py`: Host Energy, psys is the counter's difference over the load window; Container Energy,
psys is the server's CPU time over all CPU time of the machine in the same window (all CPUs, idle included) times
that energy, the same split as Scaphandre's. Its log is `raw/<run>.psys.txt` (deleted with RAW_DATA=delete).
Coverage 1.0 = its readings cover the whole window. The TC66 measures the power going into the laptop on its USB-C
cable (from outside the laptop, so it includes what psys does not see, such as the power supply's own loss);
Host Energy, TC66 is that power over the load window, from `tc66_<time>.txt` in the results folder (one log per
session, a reading every 0.5 s); coverage 0 = a gap of more than 2 s in its readings. It gives no server share.
Empty when the meter is not in METERS, did not start, or in files written before these columns.

**Load tool (LOAD_TOOL, HTTP only):** what sent the requests. `python` is the framework's own client (the
published results): it sends Total Requests as fast as it can, and the other columns of this block stay empty. A
load tool (oha, k6, k6-paced, vegeta, wrk2, pinned in `experiments/load-tools/bin`) sends Target Rate requests per
second for HTTP_SECONDS over HTTP_CONNECTIONS kept-alive connections (written in HTTP Max Workers). Total Requests
is then the plan (rate x seconds), so the repeats of a level group together; Successful and Failed Requests are
what the tool counted, and Requests/s is what it reached. Latency p50/p95/p99 are the tool's own percentiles of
the answered requests. Latency Corrected = True when the tool counts a late request's wait from when it should
have been sent (oha, wrk2), False when from when it was sent (k6, k6-paced, vegeta); only the first shows what a
user would wait when the server falls behind. Tool CPU is the tool's own CPU time over the load (it runs on the
same laptop, so its energy is part of Host Energy, not of Container Energy). The tool's output files go to `raw/`
with RAW_DATA=keep. Load Client is where the tool ran: `local` (this laptop) or `ssh` (another machine,
CLIENT in the config); with `ssh` Tool CPU is the client's CPU time and the laptop's energy has no tool in it.
Link is the network between them (ethernet, thunderbolt, wifi, routed, container; `local` on one machine). The
client's address, its delay, speed and clock offset are only in `network.json` of the results folder. Empty in
files written before these columns.

**Container CPU:** Total CPU (%*s, 100 = one core busy for one second) and Avg CPU are the server's CPU time
over exactly the load window, from its cgroup's own counter (`cpu.stat` usage_usec, read at the start and end
of the load), the same for Docker and native. Peak CPU comes from samples every 0.5 s. Up to v1.6.1 the total was
the sum of the samples × 0.5 s, but `docker stats` samples about every 1.8 s, so those totals and averages are
too low for Docker and inexact natively; only on/off ratios within one deploy are usable from those files.

**Server Processes:** the processes found in the server's box (container or scope) at the end of the load,
e.g. `beam.smp, erl_child_setup`. Anything besides the server (`epmd`, a build tool, a keep-alive loop) means
the run measured more than the server (README: server contract); the tool also prints a warning.

**Conditions during the load:** the machine is watched every 0.5 s while each load runs (`tools/load_conditions.py`).
**Host CPU Speed Limit Min (MHz)** is the lowest speed limit seen (the firmware can cap the CPU, and the cap can
come and go); **Host CPU Avg Speed (MHz)** the average speed of all cores. A run that broke a rule of the config
(CPU capped below the expected speed, throttling, charger unplugged) is **invalid**: it is not in these CSVs but
kept in `invalid_runs.csv` of the results folder (time, server, variant, deploy, measurement, reason, its values and
raw log) and measured again (`INVALID_RUN_RETRIES`). The end of a run lists the invalid runs per server: if they
pile up on one configuration, the cause may be that server rather than the machine.

**HTTP Max Workers:** the client's parallel requests (`HTTP_MAX_WORKERS`, default 100; `system` = Python's
default pool size, recorded as **System default**).

---

## Benchmark Parameters

Full runs use the config file's values (defaults below; see docs/CONFIG.md):

- **HTTP load levels:** 100 1000 5000 8000 10000 15000 20000 30000 40000 50000 60000 70000 80000 requests
- **WebSocket burst:** 5 50 100 clients × 8 1024 65536 KB × 3 bursts, 0.5 s apart
- **WebSocket stream:** 5 50 100 clients × 8 1024 65536 KB, 10 messages/s for 5 s
- **WebSocket concurrency:** 100 1000 5000 clients, 8 KB
- **WebSocket payload:** 5 clients, 8 1024 65536 KB

`--quick` (HTTP: 1000, 5000, 10000) and `--super-quick` (HTTP: 1000; one test of each WebSocket kind) keep
their short built-in lists.

---

## Graph Generator

```bash
make graph
# or
python3 tools/gui_graph_generator.py
```

- **File selection:** select CSV files or a whole results folder (summary files are skipped; the window computes
  the same statistics from the run files)
- **Scope:** Container, Host or All, to show only that scope's values in the metric list
- **Metric and Type:** the measured value, as lines, bars or (WebSocket) a heatmap
- **Repeats:** median + IQR, mean + 95% CI, every run, or one repeat only
- **Statistics:** table per server and load: runs, median, Q1, Q3, mean, 95% CI, CV% (the numbers of summary.csv)
- **Run detail:** how one run went: power over time from its raw Scaphandre log, with its conditions
- **Variants:** a `<server>-<variant>` series has its server's colour, dashed (bars hatched)
- **Export Studio:** PNG/PDF/SVG, sizes, DPI, a paper style, batch export
