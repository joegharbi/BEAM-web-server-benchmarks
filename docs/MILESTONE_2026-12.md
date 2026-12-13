# Milestone review, December 2026

Status: written 13 Dec 2026, after the department deck was approved. A step back before the next builds:
where we are, whether the method is right, what the next stages cost, and what to improve.
Nothing in this note changes code. Decisions are listed at the end.

## 1. Where we are

**Papers (eight).** Six published (MIPRO 2024, RAW 2024, SQAMIA 2024, BCI 2025, Erlang '26, SQAMIA 2026),
SN Computer Science in review (submitted 2025), MIPRO 2027 with Melinda for a last read (deadline 21 Dec).
Two awards (SQAMIA 2026 best paper, BCI 2025 runner-up). Four theses: code, runtime, servers, measurement.

**Framework (WSEB, this repo, branch `controlled-measurements`).**

| Part | What it is | State |
|---|---|---|
| Campaign path | `scripts/run_benchmarks.sh` (2,334 lines bash) calls `tools/measure_core.py` with plugins `deploy` (container, native), `workload` (http, websocket, echo), `meter` (scaphandre) | stable, used for the MIPRO 2027 campaign (2,520 runs, 0 invalid) |
| Experiment path | `experiments/load-tools/run.py` (1,087 lines): oha, k6, vegeta (wrk2 dropped), rate/clients/burst/connections shapes, limit search, "who broke", CPU split, per second recorder, energy against load curve | newest features, no plugins, one long file |
| Analysis | `analysis/` (exact Mann-Whitney, Cliff's delta, bootstrap CIs, sign test, figures, tables); `experiments/*/analyze.py` | good, but per paper, not a framework output |
| GUI | `tools/gui_graph_generator.py` (4,473 lines, one file) | works for the campaign path only; "Fix the GUI" still open in TODO |
| Servers | 37 server folders: static, dynamic, WebSocket in Erlang, Elixir, Gleam, Java; echo in C, Java, Erlang; plus the design variants (Erlang a to f, Java loop, Netty, Spring Boot, Cowboy variants) | all on the latest versions, byte identical answers checked |
| Tests | `tests/test_changes.py` | **317 pass** (13 Dec) |
| Git | one commit (`df73429`) not pushed; `docs/DESIGN_PLUGINS.md` and this note untracked | |

**Data.** 33 result folders (3.4 GB, local only). The important runs are all clean (no throttling, meter
coverage 1.0, fixed 1800 MHz).

**Hardware.** One laptop (i7-10610U, 8 logical CPUs, RAPL psys). TC66 USB-C meter and a wall meter in hand.
Second machine not yet here.

**Agreed next work.** Design note: one core with five plugin slots, steps 1 to 6, plus step 1b (latency,
latency mode, system limits). Next campaign: options A and B both (Melinda, 11 Dec). Then RabbitMQ against Kafka.

## 2. Is this state of the art?

Compared with the tools people use for software energy:

| Tool | What it does well | What it does not do |
|---|---|---|
| Green Metrics Tool | whole machine, containers, CI, public dashboards | no limit search, no request success rule, one phase energy (our SQAMIA 2026 showed >10x gaps and a 76 % success run looking "3x greener") |
| Scaphandre, Kepler | per process or per pod power from RAPL and CPU time | they are meters, not experiments: no load, no repeats, no checks |
| EnergiBridge (Sallou, Cruz, Durieux) | cross platform meter, simple, used in teaching | a meter around one command; no servers, no load |
| TechEmpower benchmarks | many frameworks, many workloads, long history | performance only, no energy |
| experiment-runner style harnesses | repeats, randomisation, rest between runs | generic; the server, load and checks are yours to build |

What WSEB has that we did not find together in any of them: **server energy and whole machine energy in the
same run, at a controlled request rate, with request success, the limit of each side ("who broke"),
CPU isolation, fixed frequency, randomised repeats and exact statistics.** That combination is the
contribution of Thesis IV, and it is real.

Where we are behind the state of the art:

1. **Ground truth.** All numbers come from RAPL (psys) and Scaphandre's CPU time share. No external meter
   has checked them yet. Reviewers increasingly ask for this.
2. **One machine.** Every result is from one laptop and one CPU model. A second machine of a different kind
   would test whether the conclusions travel.
3. **Repeats.** We use 3 to 5. The green software guides (Cruz) suggest about 30 for small effects. Our
   effects are large (busy-waiting 6x, request success 3x) and the exact tests show they are not chance, so
   5 is defensible, but it must be argued in the thesis, not assumed.
4. **Engineering.** Two code paths, a large bash script and a one file GUI. It works and is tested, but it
   is not yet the clean, pluggable tool the thesis will describe.

## 3. Is it the correct way? Question by question

**Comparing languages.** Yes, with one important framing. A recent ASE 2025 paper (van Kempen, Kwon, Nguyen,
Berger, "It's Not Easy Being Green") reanalysed the Pereira et al. ranking and found that, once CPU
utilisation is controlled, energy follows execution time and the language itself has no separate effect.
Our results agree and extend it to servers:
- JIT: energy fell with runtime, power stayed the same (Thesis II).
- Busy-waiting: the extra energy is extra CPU time (utilisation), exactly the confound they control for.
- Echo and design study: at the same work, Erlang is about 2x C, not 42x; design (Spring Boot 2.6x plain
  Java) moves energy as much as language.
For servers the metric is not "execution time" but **CPU time per request at a fixed rate**, and that is
what WSEB measures. **This paper must be cited in the thesis and the next papers**; it is the strongest
outside support for Theses I to III, and someone in the department may know it.

**Comparing frameworks.** Yes, if three rules stay fixed: (1) same request code where possible, otherwise
say what differs; (2) compare at the same absolute rate AND at a percent of each server's own limit (A and B
do exactly this); (3) defaults first, then a matched round (same workers, same limits). We have done all three
in pieces; the framework should make them standard profiles.

**Benchmarking code (GreenErl, Thesis I).** Correct for its time (micro benchmarks, repeats, Linux and
Windows), but it is the oldest part and was built before the method matured. It is fine as Thesis I. One
check for Melinda: **RAW 2024 came from the MSc work; confirm the doctoral school accepts it as a thesis
paper** (usually yes if it is your own and published during the PhD, but ask).

**Measuring energy.** Correct in structure: we report both the attributed server energy (CPU time share) and
the whole machine energy above idle, and the busy-wait paper shows why both are needed. Missing: an outside
check (TC66 or wall meter) of the whole machine number, and a clear statement of what attribution can and
cannot say. The TC66 check is the single most valuable next measurement.

## 4. Code: is it ready for the next builds?

**Mostly yes.** The plugin idea already exists in `tools/plugins/` (deploy, workload, meter); the design note
only moves the newer features of `run.py` behind the same kind of interface. The test suite is large and green.

Correction to the design note (section 4.4): `run.py` already records latency p50 and p99, already notes that
wrk2 and oha correct latency for late requests and k6 does not, and the recorder already reads context
switches and sockets. So step 1b is smaller than written: mostly making these columns standard in the new core,
adding p95, recording the latency mode per tool, and the system limit check (the open-file limit is already
raised by `run.py` since the November fix).

What I would improve in the code, in order:
1. **One core** (design note steps 1 to 6). The biggest win: one place for every feature.
2. **Statistics as a framework output.** `analysis/stats.py` is good; every campaign should end with the same
   table (median, spread, CI, effect size), not a per paper script.
3. **Retire the bash orchestrator gradually** once the new core runs the campaigns (step 6). Keep it until a
   campaign is reproduced.
4. **GUI**: only after the core; split it into files when it is touched. It is a plus, not thesis critical.

## 5. What the next stages cost

Working days are my estimate of focused work with you, plus the machine time for runs (nights).

| Stage | Work | Machine | Needs |
|---|---|---|---|
| MIPRO 2027 final | 1 to 2 days | none | Melinda's comments |
| Step 1 load tools as plugins | 2 to 3 days | 1 short reference run | nothing |
| Step 1b latency, latency mode, limits | 1 to 2 days | short check | nothing |
| Step 2 client location "local" | 1 day | short check | nothing |
| Step 3 meters on time series, own RAPL reader | 3 to 5 days | 1 night (agreement, overhead) | nothing |
| Step 4 TC66 (and wall meter) | 2 to 3 days | 1 night (idle, ramps) | full battery or charge limit |
| Step 5 client over SSH | 3 to 5 days | 1 night | second machine |
| Step 6 campaigns on the new core, reproduce one | 3 days | 1 to 2 nights | steps 1 to 4 |
| Campaign A and B (Erlang, Cowboy, Java, Netty, Spring Boot; HTTP and WebSocket; native; 5 repeats) | 2 days setup and analysis | about 3 to 5 nights | step 6 |
| RabbitMQ against Kafka | 3 to 4 weeks (new workload type, producer and consumer load, broker deploy, paper) | 1 to 2 weeks of nights | framework v3 |

Framework v3 (steps 1 to 6): about **4 to 6 weeks**, most of it laptop only. With the thesis draft planned for
February to March and the hard limit in May, this fits only if the brokers study stays small. That is the main
schedule risk.

## 6. Is the thesis consistent?

The four theses tell one story (code, runtime, servers, measurement), each level reusing the tools of the one
before. Two points to settle:
1. **Where the brokers go.** The deck shows them as step 6 (2027), the October plan had them as a separate
   thesis point. If time is short, they fit under Thesis III ("servers and services") or as future work, and the
   thesis stays four points. Decide with Melinda before starting them.
2. **Thesis IV carries the novelty.** The framework, the GMT comparison, the load tool effect and the busy-wait
   attribution bias are the parts nobody else has. The framework v3 chapter should be written as a method
   contribution with its own validation (hardware meter, second machine), not only as a tool description.

## 7. Improvements, by value

| # | Improvement | Why | Cost |
|---|---|---|---|
| 1 | TC66 check of RAPL psys (idle, ramps, full load) | ground truth for every number in Theses II to IV | small, 1 night |
| 2 | Cite and position against van Kempen et al. (ASE 2025) | strongest outside support; expected question | 1 hour |
| 3 | One core (design note) | clean framework for the thesis chapter | 4 to 6 weeks |
| 4 | Second machine as a second SERVER too, not only a client | shows results travel to another CPU | 1 to 2 nights |
| 5 | Argue the number of repeats (effect sizes, exact tests) in one place | answers the "only 5 runs?" question | small |
| 6 | Statistics table as standard campaign output | same rigour everywhere | 2 days |
| 7 | Archive trimmed data with a DOI (Zenodo) for the thesis | reproducibility, no machine data | 1 day |
| 8 | Settle which repo is the thesis framework (`unified` branch or this repo) | one place to cite | decision |

## 8. Decisions (closed 13 Dec 2026)

1. Design note questions: decided, see `DESIGN_PLUGINS.md` section 8 (BEAM repo; k6 plus our own WebSocket client;
   every meter tool as a plugin; wall meter model still to name).
2. TC66 check before step 1: yes, started 13 Dec.
3. `df73429` and these two notes: committed and pushed.
4. RAW 2024 (MSc work) as a thesis paper: accepted (rectified and published during the PhD).
5. MIPRO 2027: finished; Melinda reviews, changes only if she asks.
6. Still open, with Melinda: where the message brokers go.
