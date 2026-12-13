# Defaults check: is 60 s per load level enough, and is the 20 s warm-up enough?

Answered from runs already measured (no new measurement), with the per-second recorder series of
`experiments/load-tools/run.py`:

    ./srv/bin/python3 experiments/defaults-check/check_defaults.py results/2026-11-25_212947_load-tools results/2026-11-16_184156_load-tools

Note: in a 60 s series the first second and the last two are partial (the load starts and ends inside them),
so the steady part is seconds 1 to 58.

## Result, 13 Dec 2026 (designs with oha and with wrk2: 473 held curve runs, 96 server starts)

**Length.** The mean power of the first 30 s differs from the 58 s mean by 0.30 % (server, median; 90 % of runs
within 1.3 %) and 0.16 % (laptop; within 0.4 %). That is far below the spread between repeats (server 2.4 to
2.7 %, laptop 0.7 %). After 10 to 15 s the mean is still moving (up to 3.8 % for the server). So 30 s would be
enough for the power mean; 60 s is on the safe side and stays the default (it also gives a 2 Hz hardware meter
120 readings, and more requests at low rates).

**Warm-up.** Erlang: the first run after the warm-up costs the same in its first 10 s as later (-0.1 %), so the
20 s warm-up is more than enough. Java (plain Java, Netty, Spring Boot): the first run after the warm-up still
costs 7.1 % more CPU per request in its first 10 s (90th percentile 15.9 %); later runs 0.1 %. Second by second
the extra is 22 to 65 % in second 1, 2 to 9 % in seconds 2 to 5, and gone after about 10 to 15 s. Over the whole
run that is about 1 to 2 % extra, in the first run after each server start only. Likely reason: the warm-up runs
k6 at no more than 5,000 req/s, and the first measured level is higher (10,000 req/s or more), so the JVM's
compiler still has work at the start of the first real level.

Proposal for the new core: warm up with the same load generator and at the rate of the first level, for 30 s.
