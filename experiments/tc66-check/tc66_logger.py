#!/usr/bin/env python3
"""TC66 logger: write the TC66's reading with the clock time (Unix seconds) twice a second, until Ctrl-C.

Run it in a second terminal while a framework run measures; compare.py then cuts each run's load window out of
the log by time. While it logs, battery charging is off (charge_behaviour = inhibit-charge), so the battery cannot
start charging and add to the reading; Ctrl-C or kill sets it back.

    sudo ./srv/bin/python3 experiments/tc66-check/tc66_logger.py            (writes results/<time>_tc66-log/tc66.csv)
"""
import os
import signal
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from idle_check import REPO, TC66, read_text  # noqa: E402
from load_check import BATTERY, current_choice  # noqa: E402

STEP_S = 0.5


def main():
    if os.geteuid() != 0:
        sys.exit("run with sudo (the battery setting needs root)")
    port = sys.argv[1] if len(sys.argv) > 1 else "/dev/ttyACM0"
    meter = TC66(port)
    if meter.read() is None:
        sys.exit("the TC66 did not answer properly: check the micro-USB cable and the port")

    out_dir = os.path.join(REPO, "results", datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_tc66-log")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "tc66.csv")
    original = current_choice(read_text(BATTERY))
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    count, skipped = 0, 0
    with open(path, "w", buffering=1) as f:
        f.write("epoch_s,tc66_volt,tc66_amp,tc66_watt,tc66_g0_mwh\n")
        uid, gid = int(os.environ.get("SUDO_UID", 0)), int(os.environ.get("SUDO_GID", 0))
        if uid:
            os.chown(out_dir, uid, gid)
            os.chown(path, uid, gid)
        try:
            with open(BATTERY, "w") as b:
                b.write("inhibit-charge")
            print(f"battery charging off while logging (was '{original}'); logging to {path}")
            print("leave this running; press Ctrl-C here when the measurement has finished")
            next_t = time.monotonic()
            while True:
                next_t += STEP_S
                time.sleep(max(0.0, next_t - time.monotonic()))
                r = meter.read()
                if r is None:
                    skipped += 1
                    continue
                f.write(f"{time.time():.3f},{r[0]:.4f},{r[1]:.5f},{r[2]:.4f},{r[4]}\n")
                count += 1
                if count % 120 == 0:
                    print(f"{datetime.now():%H:%M:%S}  {count} readings, last {r[2]:.2f} W, {skipped} skipped")
        except KeyboardInterrupt:
            pass
        finally:
            if original and current_choice(read_text(BATTERY)) != original:
                with open(BATTERY, "w") as b:
                    b.write(original)
                print(f"\nbattery charging set back to '{original}'")
    print(f"{count} readings ({skipped} skipped) saved: {path}")


if __name__ == "__main__":
    main()
