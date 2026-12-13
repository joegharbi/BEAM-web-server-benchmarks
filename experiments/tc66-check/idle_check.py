#!/usr/bin/env python3
"""TC66 first check: read the TC66 USB-C meter next to RAPL psys for one minute, laptop idle.

Nothing is started and no machine setting is changed. Every 0.5 s one line: the TC66's power (the power going
from the charger into the laptop) and psys (the laptop's own estimate, the counter Scaphandre reads). At the end:
the average of both and their ratio. The readings are saved in results/<time>_tc66-check/ (local only).

Needs root, only because the psys counter is readable by root only (this also gives access to the TC66 port):

    sudo ./srv/bin/python3 experiments/tc66-check/idle_check.py            (60 s)
    sudo ./srv/bin/python3 experiments/tc66-check/idle_check.py --seconds 30 --port /dev/ttyACM0

TC66 protocol from TheHWcave/TC66 (TC66C.py, MIT licence, Copyright (c) 2022 TheHWcave), which follows
https://sigrok.org/wiki/RDTech_TC66C: serial 115200 8N2, the command "getva" returns 192 bytes, AES-ECB with a
fixed key, in three 64-byte packs; pack 1 holds volts (100 uV), amps (10 uA) and watts (100 uW).
"""
import argparse
import csv
import glob
import os
import struct
import sys
import time
from datetime import datetime

import serial
from Crypto.Cipher import AES

TC66_KEY = bytes([0x58, 0x21, 0xfa, 0x56, 0x01, 0xb2, 0xf0, 0x26, 0x87, 0xff, 0x12, 0x04, 0x62, 0x2a, 0x4f, 0xb0,
                  0x86, 0xf4, 0x02, 0x60, 0x81, 0x6f, 0x9a, 0x0b, 0xa7, 0xf1, 0x06, 0x61, 0x9a, 0xb8, 0x72, 0x88])
STEP_S = 0.5
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TC66:
    def __init__(self, port):
        self.port = serial.Serial(port=port, baudrate=115200, bytesize=8, parity="N", stopbits=2,
                                  xonxoff=0, rtscts=0, dsrdtr=1, timeout=2)
        time.sleep(1.0)
        self.aes = AES.new(TC66_KEY, AES.MODE_ECB)

    def read(self):
        """(volts, amps, watts, firmware, group 0 mWh, group 1 mWh) of one reading, or None if the answer was
        incomplete or not valid. The two mWh values are the TC66's own running energy counters."""
        self.port.reset_input_buffer()
        self.port.write(b"getva")
        raw = self.port.read(192)
        if len(raw) != 192:
            return None
        data = self.aes.decrypt(raw)
        pac1 = struct.unpack("<4s4s4s13I", data[0:64])
        if pac1[0] != b"pac1":
            return None
        pac2 = struct.unpack("<4s15I", data[64:128])
        return (pac1[12] * 1e-4, pac1[13] * 1e-5, pac1[14] * 1e-4, pac1[2].decode(errors="replace"),
                pac2[3], pac2[5])


def psys_domain():
    for d in glob.glob("/sys/class/powercap/intel-rapl:*"):
        try:
            if open(os.path.join(d, "name")).read().strip() == "psys":
                return d
        except OSError:
            pass
    sys.exit("no RAPL psys domain on this machine")


def read_int(path):
    with open(path) as f:
        return int(f.read().strip())


def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return "?"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--port", default="/dev/ttyACM0")
    args = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run with sudo (the psys counter is readable by root only)")

    psys = psys_domain()
    psys_range = read_int(os.path.join(psys, "max_energy_range_uj"))
    bat = "/sys/class/power_supply/BAT0"
    print(f"battery: {read_text(bat + '/status')}, {read_text(bat + '/capacity')} %, "
          f"charge behaviour {read_text(bat + '/charge_behaviour')} (not changed)")

    meter = TC66(args.port)
    first = meter.read()
    if first is None:
        sys.exit("the TC66 did not answer properly: check the micro-USB cable and the port")
    print(f"TC66 firmware {first[3]}; reading every {STEP_S} s for {args.seconds:.0f} s, laptop should stay idle\n")

    out_dir = os.path.join(REPO, "results", datetime.now().strftime("%Y-%m-%d_%H%M%S") + "_tc66-check")
    os.makedirs(out_dir, exist_ok=True)
    rows = []
    print(f"{'time s':>7} {'TC66 V':>8} {'TC66 A':>8} {'TC66 W':>8} {'psys W':>8}")
    t0 = time.monotonic()
    last_t, last_e = t0, read_int(os.path.join(psys, "energy_uj"))
    next_t = t0 + STEP_S
    while time.monotonic() - t0 < args.seconds:
        time.sleep(max(0.0, next_t - time.monotonic()))
        next_t += STEP_S
        r = meter.read()
        now, e = time.monotonic(), read_int(os.path.join(psys, "energy_uj"))
        de = e - last_e if e >= last_e else e + psys_range - last_e
        psys_w = de / 1e6 / (now - last_t)
        last_t, last_e = now, e
        if r is None:
            print(f"{now - t0:7.1f}   (TC66 reading skipped)")
            continue
        v, a, w = r[0], r[1], r[2]
        rows.append((round(now - t0, 3), v, a, w, round(psys_w, 4)))
        print(f"{now - t0:7.1f} {v:8.4f} {a:8.5f} {w:8.4f} {psys_w:8.3f}")

    with open(os.path.join(out_dir, "readings.csv"), "w", newline="") as f:
        csv.writer(f).writerows([("time_s", "tc66_volt", "tc66_amp", "tc66_watt", "psys_watt")] + rows)
    uid, gid = int(os.environ.get("SUDO_UID", 0)), int(os.environ.get("SUDO_GID", 0))
    if uid:
        for p in (out_dir, os.path.join(out_dir, "readings.csv")):
            os.chown(p, uid, gid)

    if not rows:
        sys.exit("no valid TC66 readings")
    tc = sum(r[3] for r in rows) / len(rows)
    ps = sum(r[4] for r in rows) / len(rows)
    print(f"\n{len(rows)} readings. Average: TC66 {tc:.3f} W, psys {ps:.3f} W, psys / TC66 = {ps / tc:.3f}")
    print(f"saved: {out_dir}/readings.csv")


if __name__ == "__main__":
    main()
