# Design note: one measuring core with plugins

Status: draft 3 Dec 2026; open questions decided 13 Dec 2026 (section 8); steps 1 to 5b and the battery settings
done 14 Dec 2026 (section 7). Each step is still agreed before code is written.

## 1. Why this note

The framework today has everything we need, but in two places:

| | Campaign path (`tools/measure_core.py`) | Experiment path (`experiments/load-tools/run.py`) |
|---|---|---|
| Used for | the paper campaigns (busy-wait, MIPRO) | the load tool, server design and Spring Boot runs |
| Plugins | Deploy (container, native), Workload (HTTP, WebSocket, echo), Meter (Scaphandre) | none: tools are functions inside the script |
| Load | the framework's own Python client (about 800 req/s) | oha, k6, vegeta, wrk2, Python; rate, clients, burst, connections |
| Extras | readiness gate, invalid-run handling, results index, GUI | limit search, held rule, who broke, CPU split, per-second recorder, energy against load curve |

The newer and stronger parts live in the experiment path, but it is one long script.
The goal is ONE measuring core that both paths become, where every part that can change is a plugin:
which server, where it runs, which load tool, where the load tool runs, and which meter measures.

## 2. Principles

1. **One core, the same steps for every run.** A plugin may only fill in its own step; it cannot change the order.
2. **Record raw inputs, compute later.** Meters deliver time series (time, value). Energy over a window is computed
   by the core, the same way for every meter. A result can be recomputed without measuring again.
3. **Every result says what made it.** Each run line names each plugin and its version (oha 1.x, Scaphandre 1.x,
   TC66, Wi-Fi or cable, ...).
4. **The measured machine stays quiet.** Only the server, the meters and a small part of the core run on it.
   The load tool runs on its own CPUs today, on another machine later.
5. **Nothing changes in the numbers by moving code.** Each step of the migration is checked against a short
   reference run: same columns, numbers within run-to-run noise.
6. **Settings in one file.** Everything a run needs is in its config file; a command-line option only overrides
   it for one run.

## 3. The machines and their roles

```
   Controller  ──starts──▶  Server machine (measured)        Client machine(s)
   (where you type)         server + meters + recorder  ◀──load──  load tool
                            this laptop                      here today, another machine later,
                                                             cloud (AWS, Azure, GCP) later still
```

- **Server machine:** the laptop. Always the measured one. Meters and the recorder run here.
- **Client machine:** where the load tool runs. Today the same laptop on other CPUs; later a second machine
  (Linux or Windows), over a cable or Wi-Fi; later a cloud machine. The roles can be swapped later, but the first
  version only needs this direction.
- **Controller:** where the run is started. For now the server machine itself; later possibly elsewhere
  (the "headless agent" idea), so that even the controller does not disturb the measurement.

## 4. The five plugin slots

| Slot | Exists today as | Must deliver | First members |
|---|---|---|---|
| **Server** | the server contract in README (`/app`, `/start.sh`, `PORT`, image labels) | a program that answers on `PORT`, labels describing it | all current servers, Spring Boot |
| **Deploy** | `tools/plugins/deploy` | start, stop, a "box" whose CPU time and memory can be read (cgroup), an ID for the meter | container, native; later Kubernetes |
| **Load tool** | functions in `run.py` | the command for a shape and level, and after the run: sent, answered, failed, p50, p99, its own CPU time | oha, k6, vegeta (wrk2 and Python kept only to repeat old runs) |
| **Client location** | new | run a command there, copy its output back, its clock offset, a network check | local (today), SSH host (Linux or Windows), later cloud |
| **Meter** | `tools/plugins/meter/scaphandre.py`, `Meter` in `run.py`, `psys_sampler.py` | start, stop, a time series with its scope (machine, process, container) and its step | Scaphandre, own RAPL reader (psys + cgroup CPU share), TC66, wall meter; any other tool (Kepler, EnergiBridge, ...) through the same contract (4.3) |

Not plugins, part of the core: readiness gate, recorder (per-second machine series), held rule, limit search,
who broke, invalid-run handling, results index.

### 4.1 Load tool plugin

Each tool is one small file with three things: which shapes it supports (rate, clients, burst, connections),
how to build its command for one level, and how to read its output. The core does the rest (ramp, limit search,
the held rule). This is what `run.py` already does with `oha_cmd` and `oha_parse`; the change is only to move them
out and give them one common shape. A new tool then means a new file, nothing else.

### 4.2 Client location plugin

- **local:** as today, the tool starts on `TOOL_CPUS`.
- **ssh:** the core sends the tool's command over SSH, waits, copies the tool's output back. Works for Linux and
  Windows (Windows has an OpenSSH server built in; oha, k6 and vegeta run on Windows).
- **Clocks:** the core already counts the bytes arriving at the server each second, on the server machine. So the
  rate, steadiness and the energy window are all timed on ONE clock, the server's. The client's clock is only used
  for its own latency numbers, which do not depend on clock offset. This avoids needing clock sync.
- **Network check:** before a campaign, and saved with it: round-trip time, its jitter, and bandwidth between the
  two machines. Wi-Fi is allowed, but its jitter is then reported as a limitation. A cable is preferred.

Built (steps 5a, 5b):
- `tools/plugins/client/ssh.py`: the tool's command runs on the client through `tools/remote_run.py` (records its
  CPU time), in a fresh folder `/tmp/wseb-...` that is copied back and removed after the run. Only SSH and Python 3
  are needed there. Linux clients only so far (the plugin uses a Linux shell and tar).
- Nothing to install on the client (step 5c): before the runs, this machine copies its pinned tools and helper
  scripts to `~/.cache/wseb-client` there (92 MB, about 1.4 s over the pretend machine's network), only when a
  file changed (a list of SHA-256 sums is kept there). Both machines then run the very same binaries. oha, k6 and
  vegeta are self-contained; wrk2 needs OpenSSL there. The client must have the same processor kind (x86_64).
- Then each chosen tool must start there as it does here (the same exit code, a version line; step 5d), else the
  run stops before measuring and names what is missing. The client's versions go into `tools.txt`; a difference
  (the client's own Python and requests) is recorded, not refused.
- `tools/network_check.py`, run before the runs and saved as `network.json`: delay and jitter (20 pings; inside SSH
  where ping is blocked, which adds about 1 ms), speed (64 MB through SSH each way, a lower bound on fast links),
  the clock difference (recorded only), the server's address as the client sees it, and the link (ethernet,
  thunderbolt, wifi, routed, container). Each run line records the link. The first try with TCP connections to
  the SSH port was dropped: OpenSSH 10 treats many connections without a login as an attack and blocks the sender.
- Before the first run of each deploy, the client must open a connection to the server's port; if not, the run
  stops with the firewall command to allow it (native servers: ufw blocks them; Docker's published ports pass).
- Settings (one machine by default): `SERVER=local` (a remote server is refused for now: the meters need the
  server's sudo and RAPL, so a third machine would drive the runs), `CLIENT=local | ssh:user@address`, `SSH_KEY`,
  `SERVER_HOST=auto`, `LINK=auto` (a value given is checked against what is found).
- The pretend second machine (`experiments/load-tools/client-box/`): a container with its own network and CPUs,
  reached over SSH; `box.sh delay 5 1` fakes 5 ms more delay with 1 ms jitter (the check then reads 5.5 ms and
  0.58 ms). It shows the path works; its tool still runs on the laptop, so only a real second machine takes the
  tool's energy out of the laptop's numbers.
- First finding: with the client elsewhere, Docker's port relay (docker-proxy) does no work (0 s CPU against
  1 to 4 J per run with a local client), so the laptop's numbers lose that part too.
- Connection between two machines: a network cable (the laptop has a port; a USB-C to Ethernet adapter on the
  other machine if it has none), or a Thunderbolt/USB4 cable when both machines have such a port (Linux makes a
  network of it). A plain USB-C cable between two ordinary USB-C ports does not make a network.

### 4.3 Meter plugin

Every meter delivers the same thing: a list of (time, power or energy counter) with what it covers.
- **Scaphandre:** machine and per-process, step 0.5 s.
- **Own RAPL reader:** psys counter for the machine, and the server's share from cgroup CPU time over all CPU time
  (agreed on 4 Oct). Fewer moving parts than Scaphandre, no top-50 process cut-off. Built (`tools/psys_sampler.py`,
  step 0.5 s): over 36 runs it agrees with Scaphandre within 1.1 % (laptop, median) and 1.9 % (server); its
  overhead is below what the TC66 can see at idle (`experiments/meter-overhead/`).
- **TC66:** power on the USB-C cable into the laptop, read every 0.5 s over USB. Valid only while the battery
  does not charge: the battery settings below switch charging off. Built (`tools/tc66.py`); psys reads about 6 %
  above it under load and well below it at idle.
- **Defaults:** Scaphandre and the own reader whenever energy is measured; the TC66 when its port is given.
  In the experiment path today; in the campaigns with step 6.
- **Wall meter:** power at the socket, including the charger's loss. Plugin only if the model can send data;
  otherwise a manual check.
- **Any other tool** (Kepler, EnergiBridge, CodeCarbon, PowerJoular, ...): decided 13 Dec, every meter tool must fit
  as a plugin. The contract is kept small so that a new tool means one file: (1) how to start and stop it, (2) how
  to turn its output into the common time series (time, power or energy counter), (3) its scope (machine, CPU
  package, process, container, pod) and its step, (4) its version. Tools that only give one total per run (no
  series) are allowed and marked as such; the core then uses the total for the whole window only.

Several meters can run in the same run. Each result line then has one energy column per meter, which is exactly what
the meter comparison needs. The meter-overhead experiment becomes a standard check for any meter.

How the core sees meters (built with 6g; `tools/plugins/meter/__init__.py`):
- **Primary meter** (the first name in METERS, a `Meter`): fills the Container and Host Energy columns.
- **Side meters** (the other names, each a `SideMeter`): each brings its own CSV columns (`columns` in its card), and
  `fields(t0, t1, cpu)` gives their values for one run's window. A side meter records either per run (it starts and
  stops with the run, like psys) or per session (one recorder for the whole measurement, started by
  run_benchmarks.sh with `session_command`, like the TC66). `required` says whether a meter that gives no readings
  stops the measurement (TC66) or only leaves its columns empty (psys).
- measure_core.py and run_benchmarks.sh name no meter: a new meter is one file in tools/plugins/meter/.

### 4.4 Three additions to the measurement (agreed 13 Dec 2026)

Taken from a comparison with general benchmarking practice. Small, and they make the numbers easier to defend.

1. **Latency at every load level.** Each result line gets p50, p95 and p99 latency (from the load tool's output).
   `run.py` already records p50 and p99 per run; the new core makes them standard columns and adds p95. The energy against load curve gets latency at the same levels, so we can
   see where the server starts to struggle and whether its energy rises at the same point.
2. **How each tool reports latency when the server falls behind.** A tool that waits for slow answers before
   sending the next request hides the bad latency ("coordinated omission"). Each load tool plugin declares whether
   it sends on a fixed schedule and whether its latency is corrected, and the result line records it. Already known
   in `run.py`: wrk2 and oha correct latency for late requests, k6 does not; vegeta to check.
3. **System limits checked before a run, on every machine involved.** Open files limit, connection queue
   (`somaxconn`), local port range. Saved in `metadata.json`; the run does not start if a limit is below what the
   level needs, so a run cannot fail because of the setup instead of the server. (`run.py` already raises the
   open-file limit since the November fix; the check makes it explicit on every machine.)
   Done in `tools/system_limits.py`: open files and local ports are checked against the most connections a run
   opens (plus 1,000); the connection queues are recorded only, since what a level needs there depends on how fast
   the server accepts. On another machine: `python3 tools/system_limits.py --connections N`.

Also already in `run.py`'s recorder and kept in the new core: context switches and TCP sockets per second.

### 4.5 Defaults with evidence (agreed 13 Dec 2026)

Checked on 473 held runs already measured (`experiments/defaults-check/`, README there):
- **Length of one load level: 60 s.** The mean power of the first 30 s is within 0.3 % (server) and 0.16 %
  (laptop) of the whole run, below the spread between repeats (2.4 % and 0.7 %). 60 s is double what is needed.
- **Warm-up: the same load generator, at the rate of the first level, for 30 s (unmeasured).** With the old
  warm-up (k6 at no more than 5,000 req/s for 20 s) Erlang was ready, but Java's first measured run still cost
  7.1 % more CPU per request in its first 10 s (the JVM compiler meeting the higher rate).

### 4.6 The battery (14 Dec 2026)

A laptop that charges while measuring sends part of the charger's power into the battery, and how much changes with
the battery's level and temperature. So, by default and restored after:
- `ENV_BATTERY_CHARGING=off`: the charger powers the laptop directly (Linux `charge_behaviour = inhibit-charge`).
  Laptops that cannot do this, and machines without a battery, are left as they are.
- `ENV_MIN_BATTERY_PERCENT=80`: the measurement does not start below it (not higher: many laptops stop charging at
  80 % to spare the battery; the message says so when the laptop's own limit is below the setting).
- `ON_BATTERY=wait` (already there): never measure on battery; a run during which the charger was unplugged is
  invalid.
The battery's level and charging choice are in `metadata.json`. The `untouched` machine profile leaves all of it.
The published MIPRO runs were measured with charging on.

## 5. One run, step by step

1. Check the settings, the machine, the system limits (4.4) and the tools (on every machine involved).
2. Start the server (Deploy), wait until it answers.
3. Warm-up (unmeasured, 4.5), then the readiness gate.
4. Start the meters and the recorder.
5. Run the load tool (Client location + Load tool) for the level.
6. Stop the meters and the recorder; collect the tool's output.
7. Compute energy per meter over the same window; judge the run (held, who broke, valid); write one line.

The ramp, the limit search and the energy against load curve sit around these seven steps, unchanged from `run.py`.

## 6. Results

The same layout as `results/<time>_<name>/` today: `runs.jsonl` (one line per run), `raw/`, `metadata.json`,
the config, `console.log`. New in each line: the plugin names and versions, the client location, and one energy
column per meter. The results index gets the same fields, so the GUI and the analysis scripts can filter by them.
Raw logs stay local (they describe the machine); only trimmed data is published.

## 7. How we get there: small steps, each checked

| Step | What | Check | State |
|---|---|---|---|
| 1 | Move the load tools out of `run.py` into load tool plugins. Nothing else changes. | a short reference run gives the same columns and numbers within noise | done |
| 1b | The three additions of 4.4: latency columns, the tool's latency mode, the system-limit check. | latency matches the tool's own report; a run with a too low limit is refused | done |
| 2 | Add the client location slot with only "local". | same check | done |
| 3 | Meter slot on time series: Scaphandre and the own RAPL reader side by side. | both agree on machine energy; the overhead check | done |
| 4 | TC66 plugin (the wall meter stays a manual check). | a run with known idle and full load against psys | done |
| 5a | Client location "ssh", tried on the pretend second machine (a container). | the same runs through it as locally | done |
| 5b | Network check and the machine settings (4.2). | a faked delay is measured | done |
| — | Battery settings (4.6). | charging off and restored on the laptop | done |
| 5c | Client install: the framework copies its own pinned tools to the client (only when they changed). | the pretend machine, with nothing of the repository, runs every tool | done |
| 5d | Before the runs, each chosen tool must start on the client as here; the client's versions go into `tools.txt`. | a client without OpenSSL and requests is refused before any run | done |
| 5e | The second machine, when it is here. | the same server measured with one machine and with two | waits |
| 6 | The HTTP and WebSocket campaigns run on the new core (meters, profiles); the old path is kept until a campaign result is reproduced. | one campaign config reproduced | done (6a-6f) |
| 6a | A reference measurement (`campaigns/check/reference.config`, quiet machine, 2026-12-14). | numbers to compare every later step with | done |
| 6b | Other meters in campaigns: METERS=scaphandre psys tc66 (own CSV columns at the end). | containers as in 6a; psys = Scaphandre on the laptop | done |
| 6c | Load tools in campaigns: LOAD_TOOL, HTTP_RATES, HTTP_SECONDS, HTTP_CONNECTIONS (Load tool CSV columns); settings on the command line (SET). | python as in 6a; oha holds 1000 and 5000/s | done (2026-12-14_185956, 2026-12-14_192721) |
| 6d | The ssh client in campaigns: CLIENT, SSH_KEY, SERVER_HOST, LINK; network check, tools copied and checked once (network.json); Load Client and Link columns; the energy window is the tool's own start and end (client clock moved onto ours), without SSH's start and copying back (about 0.4 s). | the 6c oha check from the pretend client machine | done (2026-12-14_204912) |
| 6e | Profiles: ready-made pieces of settings (configs/profiles/) stacked with USE="..."; file and SET win; `make profiles`, `make show`; `make run USE=... SET=...` needs no config file. | reference.config rebuilt from pieces gives the same settings; every old campaign file unchanged | done (tests) |
| 6f | The paper's static campaign again on the new code: all 50 servers and variants, 5k and 80k requests, 2 repeats, Scaphandre only (`campaigns/paper/static.config` with SET); `tools/compare_campaigns.py` against 2026-10-08_231638. | most server and level pairs the same (inside October's range or within 5 %), every different one explained | done (2026-12-14_223809: requests/s 100/100, laptop 92/100, server 75/100 the same; the rest = busy-wait servers in two states, plus a small shift of a few percent on every server, Java too. Running the October code again on the same machine gave values close to today's code, so the code is not the likely cause. The run conditions of that night (battery charging switched off, the TC66 in the charging cable, a long night run) may have affected the values a little, but this is not certain; absolute values are estimates and vary between runs; busy-wait on/off ratio 6.2x then, 5.7x now) |
| 6g | Terminal and help: tools/ui.py (start box, one row per measurement under a live footer, end table; `make watch`, `make status`); `make help <topic, setting or plugin>` built from each plugin's own card (about, needs, settings, usage in its class) and the settings' help; config checks (METERS, LOAD_TOOL, DEPLOY) read the plugin catalog, so a new plugin is one file; pieces by kind in configs/pieces/<kind>/ (load/rate, load/max, size/quick); `make help map` (the steps of a measurement and the folders, each line pointing to its help); `make new` (a measurement file of your own, step by step, checked at every change). | tests; runs in a pseudo-terminal at 64 and 100 columns | done (branch terminal-ui) |

Steps 1 to 5d need only the laptop. Each step is agreed before it starts.

## 8. Decisions (13 Dec 2026)

1. **Repo:** the new core is built in BEAM-web-server-benchmarks and brought to web-server-benchmarks when stable.
2. **WebSocket load:** k6 becomes the WebSocket load tool; our own client stays as a load tool plugin, so old
   results can be repeated and compared.
3. **Meters:** not only Kepler. Every meter tool (Kepler, EnergiBridge and others) must fit as a plugin through
   the small contract in 4.3. Which ones are actually used is decided per study.
4. **Wall meter:** model still to be named by the user.
5. **Order:** the TC66 check of RAPL psys comes first (milestone review, improvement 1), then step 1.
6. **Still with Melinda:** where the message brokers go (own thesis point, part of Thesis III, or future work).

## 9. Not in this note

GUI and web UI, cloud clients beyond a plain `ssh:` address, Kubernetes, scores (SCI, ratings), recommendations, notifications. The slots above
leave room for them, but none is planned before the thesis framework version.
