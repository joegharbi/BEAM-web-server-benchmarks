#!/usr/bin/env python3
"""The TC66 USB-C power meter (RDTech/Ruideng), between the charger and the laptop: the power going into the laptop.

Root helper of the TC66 meter (tools/plugins/meter/tc66.py): every 0.5 s one line with the clock time and the
reading, until stopped. While it runs, battery charging is off (charge_behaviour = inhibit-charge), so the battery
cannot start charging and add to the reading; it is set back when the helper ends (also on SIGTERM / Ctrl-C).

    sudo python3 tools/tc66.py OUTPUT_FILE [PORT]          (PORT: default /dev/ttyACM0)
    sudo python3 tools/tc66.py --show [SECONDS] [PORT]     live readings on the screen, nothing changed or saved
                                                           (a check of the switches: see below)

Protocol from TheHWcave/TC66 (TC66C.py, MIT licence) and https://sigrok.org/wiki/RDTech_TC66C: serial 115200 8N2,
"getva" asks for one reading, the answer is 192 bytes AES-ECB with a fixed key. Same reading as
experiments/tc66-check (checked there against psys, 13 Dec 2026). Needs pyserial and pycryptodome (in srv).
Lines: "<unix time> <volts> <amps> <watts> <TC66's own energy counter, mWh>"; first line "# ..." describes them.
Switches on the meter (from 14 Dec 2026): PD off (no trigger: charger and laptop agree on the voltage themselves) and
PWR off (the meter runs from its data cable, not from the cable it measures, so its own use is not in the reading).
The earlier TC66 runs (experiments/tc66-check, step 4, the idle overhead check) did not record the PWR position.
The meter does not report its switches over USB; their effect shows with --show: charger on the meter, laptop
unplugged from it: PWR off reads 0.000 A, PWR on reads the meter's own use (about 0.02 A).
"""
import os
import signal
import struct
import sys
import time

STEP_S = 0.5
BATTERY = "/sys/class/power_supply/BAT0/charge_behaviour"
TC66_KEY = bytes([
    0x58, 0x21, 0xfa, 0x56, 0x01, 0xb2, 0xf0, 0x26, 0x87, 0xff, 0x12, 0x04, 0x62, 0x2a, 0x4f, 0xb0,
    0x86, 0xf4, 0x02, 0x60, 0x81, 0x6f, 0x9a, 0x0b, 0xa7, 0xf1, 0x06, 0x61, 0x9a, 0xb8, 0x72, 0x88])


class TC66:
    def __init__(self, port):
        import serial                                   # here, so the plugin can be imported without them
        from Crypto.Cipher import AES
        self.port = serial.Serial(port=port, baudrate=115200, bytesize=8, parity="N", stopbits=2,
                                  xonxoff=0, rtscts=0, dsrdtr=1, timeout=2)
        time.sleep(1.0)
        self.aes = AES.new(TC66_KEY, AES.MODE_ECB)

    def read(self):
        """(volts, amps, watts, firmware, energy counter mWh), or None when the answer was incomplete."""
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
        return pac1[12] * 1e-4, pac1[13] * 1e-5, pac1[14] * 1e-4, pac1[2].decode(errors="replace"), pac2[3]


def _choice(text):
    """'[auto] inhibit-charge force-discharge' -> 'auto'."""
    return next((w.strip("[]") for w in text.split() if w.startswith("[")), None)


def show(seconds=10, port="/dev/ttyACM0"):
    """Live readings every 0.5 s for `seconds`; nothing is changed or saved."""
    meter = TC66(port)
    print("   time     volts    amps    watts")
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        r = meter.read()
        if r is not None:
            print(f"{time.monotonic() - t0:7.1f} {r[0]:9.3f} {r[1]:7.3f} {r[2]:8.3f}", flush=True)
        time.sleep(STEP_S)


def main():
    if sys.argv[1] == "--show":
        show(float(sys.argv[2]) if len(sys.argv) > 2 else 10, sys.argv[3] if len(sys.argv) > 3 else "/dev/ttyACM0")
        return
    out_path = sys.argv[1]
    port = sys.argv[2] if len(sys.argv) > 2 else "/dev/ttyACM0"
    meter = TC66(port)
    first = meter.read()
    if first is None:
        sys.exit(f"the TC66 on {port} did not answer properly: check the micro-USB cable and the port")
    original = _choice(open(BATTERY).read()) if os.path.exists(BATTERY) else None
    running = [True]
    signal.signal(signal.SIGTERM, lambda *_: running.__setitem__(0, False))
    signal.signal(signal.SIGINT, lambda *_: running.__setitem__(0, False))
    try:
        if original:
            with open(BATTERY, "w") as b:
                b.write("inhibit-charge")
        with open(out_path, "w", buffering=1) as out:
            out.write(f"# tc66 firmware {first[3]} port {port} battery_charging_was {original} "
                      f"columns: epoch_s volt amp watt mwh\n")
            nxt = time.monotonic()
            while running[0]:
                nxt += STEP_S
                time.sleep(max(0.0, nxt - time.monotonic()))
                r = meter.read()
                if r is not None:
                    out.write(f"{time.time():.3f} {r[0]:.4f} {r[1]:.5f} {r[2]:.4f} {r[4]}\n")
    finally:
        if original and _choice(open(BATTERY).read()) != original:
            with open(BATTERY, "w") as b:
                b.write(original)


if __name__ == "__main__":
    main()
