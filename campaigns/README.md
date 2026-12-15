# Campaigns

Quick runs need no file: ready-made pieces of settings (`make profiles` lists them, configs/pieces/<kind>/) stack
in order, and SET wins over them (`make help pieces`):

    make show USE="load/rate size/quick" SET="SERVERS=st-erlang-pure-29-1-1 METERS=scaphandre psys tc66"
    make run  USE="load/rate size/quick" SET="SERVERS=st-erlang-pure-29-1-1 METERS=scaphandre psys tc66"

`make new` builds a file of your own step by step: start from a ready file (`make new FROM=campaigns/paper/static.config`),
from pieces or from the defaults, pick what and which servers, change any setting (checked at once, `? KEY` explains
it), then `save NAME` writes `campaigns/NAME.config`. Nothing is measured until you run it.

`make show` prints every setting with where it comes from (SET, the file, a piece, the machine, the default);
`make show ... SAVE=campaigns/my.config` saves the merged settings as a file of your own to keep a campaign
(it never overwrites a file). A campaign file can also start with
`USE=...` and add its own lines (they win over the pieces).

Every server is measured twice, as built and as `<server>-nobw` (BEAM scheduler busy-waiting off:
`+sbwt none +sbwtdcpu none +sbwtdio none`). Order within each repeat (VARIANT_ORDER=separate, the default): all
servers as built, then all `-nobw`, shuffled within each group; which group goes first switches every repeat.
Why both: experiments/busy-wait/.
Each part is its own results folder: it can be resumed (`make resume`), checked and backed up on its own.

## Paper (MIPRO busy-wait paper: 4 HTTP load levels, Docker and native, CPU at 1800 MHz)

Every server as built and `-nobw` (not Java), each in Docker and natively (DEPLOY=container native).
WebSocket: burst and stream with 100 clients, 8 KB and 1 MB messages.

| Part | Command | Measurements | Time (estimate) | Disk (estimate) |
|---|---|---|---|---|
| Pilot (done 2026-10-08) | `make run CONFIG=campaigns/paper/pilot.config` | 40 | 1 h 13 min | small; timed every kind of step |
| Static HTTP | `make run CONFIG=campaigns/paper/static.config` | 1,000 | ~27 h | ~2.4 GB + ~1.2 GB native copies |
| Dynamic HTTP | `make run CONFIG=campaigns/paper/dynamic.config` | 1,000 | ~27 h | ~2.4 GB + ~1.2 GB native copies |
| WebSocket | `make run CONFIG=campaigns/paper/websocket.config` | 440 | ~10 h | ~0.5 GB + ~0.5 GB native copies |
| WebSocket, mist again | `make run CONFIG=campaigns/paper/websocket-mist.config` | 80 | ~2 h | small |

Again on the new code (step 6f, about 6-7 h), then compared with October, server by server:

    make run CONFIG=campaigns/paper/static.config SET="REPEATS=2 HTTP_REQUESTS=5000 80000 METERS=scaphandre"
    ./srv/bin/python3 tools/compare_campaigns.py results/2026-10-08_231638 results/<new folder> --out results/<new folder>/compare.md

The campaign ran 2026-10-08 to 2026-10-11 with WSEB v1.6.0. Its WebSocket client offered compression
(permessage-deflate); only mist accepted it, so mist compressed every message and the other servers did not. The
client no longer offers it, and `websocket-mist.config` measures mist again without it. Both mist runs are kept
(with and without compression: a finding of the paper); the other servers' results stay valid.

Time, from the pilot (one measurement, overhead included): HTTP 5k / 20k / 40k / 80k requests 69 / 86 / 110 /
158 s (~800 requests/s); a WebSocket step ~78 s. About 64 h for the three parts. Native copies (each image's /app,
50-180 MB, one per server; its -nobw variant uses the same copy) stay for the next run while the image is
unchanged; NATIVE_COPIES=prune removes only copies whose image is gone or rebuilt. A part stops (resumable) when
less than 2 GB is free.

## Echo (the MIPRO 2024 echo servers, C, Java and Erlang, with busy-waiting on and off; CPU at 1800 MHz)

Every echo server as built and Erlang also as `-nobw` (C and Java have no such setting), each in Docker and
natively, 5 repeats. Message: "Hello, Servers!" (15 B). A: the old paper's connect test as it was. B: tests chosen
for the meter (longer loads, open connections).

| Part | Command | Tests | Measurements | Time (estimate) |
|---|---|---|---|---|
| A, old setup | `make run CONFIG=campaigns/paper/echo-old.config` | sleep (0.1 s apart) 100 / 1000 / 10000 clients; nosleep 4000 | 160 | ~15 h |
| B, new setup | `make run CONFIG=campaigns/paper/echo-new.config` | sleep 100 / 1000; nosleep 10000 x 5 rounds; burst 100 x 2000; stream 100 at 10/s for 30 s | 200 | ~5 h |
| B, Docker nosleep again | `make run CONFIG=campaigns/paper/echo-new-docker-nosleep.config` | nosleep 10000 x 5 rounds, Docker only, ENV_TCP_TW_REUSE=1 | 20 | ~30 min |

A ran 2026-10-17 (results/2026-10-17_043756), B 2026-10-16 (results/2026-10-16_200724). In B, Docker nosleep lost
~20% of its connections for every server: Docker's port relay takes two ports per connection, each blocked for 60 s
after closing (TIME_WAIT), and the ~28,000 ports ran out. The re-run lets Linux reuse them early (ENV_TCP_TW_REUSE=1)
and replaces those 20 rows; B's other rows stay.

Time: about 60 s per measurement besides the load (from the echo check, 2026-10-16), plus the load: sleep
clients x 0.1 s (10000 clients = 1000 s, ~11 h of A), nosleep a few seconds per round, burst ~15 s, stream 30 s.

## Short (5 HTTP load levels: 5k, 10k, 20k, 40k, 80k)

| Part | Command | Measurements | Time (estimate) | Raw data (estimate) |
|---|---|---|---|---|
| Static HTTP | `make run CONFIG=campaigns/short/static.config` | 550 | ~16 h | ~1.3 GB |
| Dynamic HTTP | `make run CONFIG=campaigns/short/dynamic.config` | 550 | ~16 h | ~1.3 GB |
| WebSocket | `make run CONFIG=campaigns/short/websocket.config` | 1,200 | ~28 h | ~1.4 GB |

## Full (11 HTTP load levels: 5k, 8k, 10k, 15k, 20k, 30k ... 80k)

| Part | Command | Measurements | Time (estimate) | Raw data (estimate) |
|---|---|---|---|---|
| Static HTTP | `make run CONFIG=campaigns/full/static.config` | 1,210 | ~37 h | ~2.9 GB |
| Dynamic HTTP | `make run CONFIG=campaigns/full/dynamic.config` | 1,210 | ~37 h | ~2.9 GB |
| WebSocket | `make run CONFIG=campaigns/full/websocket.config` | 1,200 | ~28 h | ~1.4 GB |

The WebSocket part is the same in both (the published WebSocket workloads).

Estimates from the pilot (about 67 s per measurement on top of the load itself, about 800 requests
per second) and the WebSocket runs of May 2026 (about 400 s of load per server and pass).
Before a part: at least 5 GB free on the disk. After a part: copy its results folder to a backup.
`make watch` shows the live view from any terminal (also over SSH), `make status` one look at the progress.
