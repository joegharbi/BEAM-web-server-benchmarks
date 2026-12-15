"""Meter: Scaphandre's per-process power (RAPL), from its JSON log (tools/scaphandre_energy.py)."""
import logging
import os
import subprocess
import time

import load_phases
from plugins.meter import Meter
from scaphandre_energy import compute_window_energy, finish_raw, load_power_series, scaphandre_json_args, window_record

logger = logging.getLogger()


class Plugin(Meter):
    # What `make help` says about it (read from this file, never imported for that)
    about = ("Per-process power from the CPU's energy counters (RAPL): the server's share (Container Energy) and "
             "the whole machine (Host Energy)")
    needs = ("scaphandre on PATH",
             "readable RAPL energy counters (Intel or AMD; most clouds hide them)",
             "root, through sudo")
    settings = ("SCAPH_STEP_MS",)
    usage = "METERS=scaphandre ..."
    primary = True
    tool = "scaphandre"

    @classmethod
    def check(cls, settings):
        import glob
        out = Meter.check.__func__(cls, settings)
        if glob.glob("/sys/class/powercap/intel-rapl:*"):
            out.append(("ok", "the CPU's energy counters (RAPL) are there", ""))
        else:
            out.append(("fail", "no RAPL energy counters on this machine (/sys/class/powercap)",
                        "a machine that shows them: most Intel and AMD laptops and desktops; few clouds"))
        return out

    def __init__(self, output_json):
        super().__init__(output_json)
        self.path = subprocess.run(["which", "scaphandre"], capture_output=True, text=True, check=True).stdout.strip()
        self.process = None

    def prepare(self):
        subprocess.run(["sudo", "pkill", "-9", "scaphandre"], capture_output=True, text=True, check=False)
        time.sleep(2)  # Ensure OS releases resources

    def start(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.output_json)), exist_ok=True)
        self.process = subprocess.Popen(["sudo", self.path] + scaphandre_json_args(self.output_json),
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(2)
        if self.process.poll() is not None:
            out, err = self.process.communicate(timeout=1)
            logger.error("Scaphandre failed to start (exit code %s).", self.process.returncode)
            if (err or "").strip():
                logger.error("Scaphandre stderr: %s", err.strip())
            if (out or "").strip():
                logger.error("Scaphandre stdout: %s", out.strip())
            raise RuntimeError("Scaphandre failed to start")

    def stop(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:            # it did not end: stop it hard, so the next run starts clean
            subprocess.run(["sudo", "pkill", "-9", "scaphandre"], capture_output=True, check=False)
        time.sleep(2)  # Ensure OS releases resources

    def window(self, name, t0, t1, container_id=None, pids=None):
        """Energy over [t0, t1] of one container (container_id) or of some processes (pids); 0 J is no warning
        (an idle server or tool can use no CPU at all). Used by experiments/load-tools/run.py."""
        kinds = {pid: "process" for pid in pids} if pids else None
        return compute_window_energy(self.output_json, name, t0, t1, container_id=container_id,
                                     pids=set(pids) if pids else None, kinds=kinds, zero_is_normal=True)

    def power_series(self, name, container_id):
        """The server's and the laptop's power over time (for the per-second series)."""
        return load_power_series(self.output_json, name, container_id)

    def energy(self, name, energy_id, t0, t1):
        return compute_window_energy(self.output_json, name, t0, t1, container_id=energy_id)

    def finish(self, name, energy_id, t0, t1, energy, idle, warmup_s):
        phases = load_phases.idle_fields(self.output_json, name, energy_id, idle, warmup_s)
        record = window_record(name, energy_id, t0, t1, energy)
        if idle:
            record["idle_start_epoch"], record["idle_end_epoch"] = idle
        return phases, finish_raw(self.output_json, record)
