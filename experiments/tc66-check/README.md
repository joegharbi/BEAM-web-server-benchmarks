# TC66 check: RAPL psys against a hardware meter

The TC66 (RDTech/Ruideng USB-C meter) sits between the charger and the laptop and measures the power going in.
It is read over its micro-USB port; the protocol comes from TheHWcave/TC66 (TC66C.py, MIT licence) and
https://sigrok.org/wiki/RDTech_TC66C. Needs `pyserial` and `pycryptodome` in `srv`. All scripts run with sudo
(psys and the battery setting need root). While the load check or the logger run, battery charging is off
(`charge_behaviour = inhibit-charge`, so the battery cannot charge and add to the reading); it is set back at
the end, also after Ctrl-C or kill.

| Script | What it does |
|---|---|
| `idle_check.py` | one minute idle, TC66 next to psys every 0.5 s |
| `load_check.py` | idle, 1 to 8 CPUs busy, idle again; `--cpu-mhz 1800` fixes the speed, turbo off (paper conditions) |
| `tc66_logger.py` | logs the TC66 with the clock time until Ctrl-C, next to any framework run |
| `busy-wait.config` | the MIPRO 2027 static campaign cut to its core: Erlang pure, Docker, 80,000 requests, busy-waiting on and off, 5 repeats |
| `compare.py` | cuts each run's load window out of the TC66 log and compares with psys |

Check of the MIPRO claim:

    terminal 1:  sudo ./srv/bin/python3 experiments/tc66-check/tc66_logger.py
    terminal 2:  make run CONFIG=experiments/tc66-check/busy-wait.config
    then Ctrl-C in terminal 1, and
    ./srv/bin/python3 experiments/tc66-check/compare.py results/<run folder> results/<time>_tc66-log/tc66.csv

## Results, 13 Dec 2026 (ThinkPad X13 Gen 1, i7-10610U, 65 W USB-C charger)

- The TC66's own energy counter matches the sum of its 0.5 s readings within 0.2 to 0.4 %.
- psys has two regimes. CPUs busy (1800 MHz, 1 to 8 CPUs): psys = 1.088 x TC66 - 0.17 W (R^2 0.9993), about
  8 % high. Idle: psys about 3 W low (51 to 60 % of the real power) and unstable.
- So psys totals over a load window are fine for comparisons (the factor cancels), but anything computed as
  "load minus psys idle" is overstated (1.5x with 8 CPUs busy, 2.4x with 1).
- With turbo on the laptop caps power at about 20 W (1 CPU) and 24 W (4 to 8 CPUs).
- MIPRO claim: the whole laptop saves 5.3 % (psys) and 5.4 % (TC66) with busy-waiting off; psys / TC66 was
  1.067 to 1.073 in every run; server energy on / off 6.4x (all 80,000 requests answered, no throttling).

Result folders stay local (`results/`, not committed).
