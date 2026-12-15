"""Deploy: the image's own program without Docker, in a systemd user scope (tools/native_server.py).

The scope name takes the place of the container ID: energy by its cgroup, stop, statistics.
"""
import measure_failure
import native_server
from plugins.deploy import Deploy


class Plugin(Deploy):
    # What `make help` says about it (read from this file, never imported for that)
    about = "The image's own program without Docker, in a systemd user scope; measured as <server>-native"
    needs = ("systemd user scopes", "the same operating system as the image (checked before the runs)")
    settings = ("DEPLOY", "NATIVE_COPIES")
    usage = "DEPLOY=native  (or: container native)"
    label = "native start (no Docker)"

    @classmethod
    def check(cls, settings):
        import shutil
        import subprocess
        if not shutil.which("systemd-run"):
            return [("fail", "systemd-run is missing (native mode runs each server in a systemd user scope)",
                     "DEPLOY=container")]
        r = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True)
        if not r.stdout.strip():
            return [("fail", "no systemd user session", "log in normally (not only over su), or DEPLOY=container")]
        return [("ok", "systemd user scopes are available", "")]

    def __init__(self, *args):
        super().__init__(*args)
        self.unit = native_server.unit_name(self.name)

    def start(self):
        measure_failure.started_native(self.unit)
        native_server.start(self.image, self.name, self.port_mapping.split(":")[0], self.docker)

    def stop(self):
        native_server.stop(self.unit)

    def log_tail(self, lines):
        return native_server.log_tail(self.unit, lines)

    def energy_id(self):
        return self.unit

    def collect_stats(self, stop_event, interval=0.5):
        return native_server.collect_stats(self.unit, stop_event, interval)

    def cpu_limit(self):
        return "none"

    def box(self):
        return native_server.cgroup_dir(self.unit)
