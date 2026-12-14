"""The load tool on another machine, reached over SSH (design note 4.2, step 5).

The tool's command is the same as for `local`; only paths change: the run's folder becomes a fresh folder on the
client (/tmp/wseb-...), and the repository's folder becomes `remote_root` (the same path when the client has the
repository at the same place, as the client box has). On the client, tools/remote_run.py starts the tool and records
its CPU time. The tool's output and errors come back over SSH as it runs; the files it writes are copied back into
the run's folder when it ends, and the client's folder is removed.

Timing: the run's start and end, the rate per second and the energy are all taken on the server machine (this one),
so the client's clock is never needed. The tool's CPU time is the client's; its energy is not measured here.
"""
import json
import os
import shlex
import subprocess
import uuid

from . import Client

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class Plugin(Client):
    name = "ssh"
    local = False

    def __init__(self, target, run_dir, key=None, remote_root=None, remote_python="python3"):
        self.target = target                              # user@host
        self.run_dir = run_dir                            # where the run's files go on this machine
        self.remote_dir = f"/tmp/wseb-{uuid.uuid4().hex[:12]}"
        self.remote_root = remote_root or ROOT
        self.remote_python = remote_python
        self.ssh = ["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "StrictHostKeyChecking=no",
                    "-o", "UserKnownHostsFile=/dev/null"] + (["-i", key] if key else [])
        self.proc = None

    def _map(self, text):
        """A path of this machine as the client sees it: the run's folder first (it is inside the repository)."""
        if not isinstance(text, str):
            return text
        for local, remote in ((self.run_dir, self.remote_dir), (ROOT, self.remote_root)):
            text = text.replace(local, remote)
        return text

    def start(self, cmd, env, stdout, stderr, stdin_text=None):
        extra = {k: v for k, v in (env or {}).items() if os.environ.get(k) != v}   # only what the tool adds
        remote = ([self.remote_python, self._map(os.path.join(ROOT, "tools", "remote_run.py")),
                   f"{self.remote_dir}/.rusage.json"] + [f"{k}={self._map(v)}" for k, v in extra.items()] +
                  ["--"] + [self._map(c) for c in cmd])
        line = f"mkdir -p {shlex.quote(self.remote_dir)} && exec {shlex.join(remote)}"
        self.proc = subprocess.Popen(self.ssh + [self.target, line], text=True, stdout=stdout, stderr=stderr,
                                     stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL)
        if stdin_text:
            self.proc.stdin.write(stdin_text)
            self.proc.stdin.close()

    def wait(self):
        """The tool's exit code and its CPU seconds on the client; its files copied back here."""
        code = self.proc.wait()
        os.makedirs(self.run_dir, exist_ok=True)
        pack = subprocess.Popen(self.ssh + [self.target, f"tar -C {shlex.quote(self.remote_dir)} -cf - . && "
                                            f"rm -rf {shlex.quote(self.remote_dir)}"], stdout=subprocess.PIPE)
        subprocess.run(["tar", "-C", self.run_dir, "-xf", "-"], stdin=pack.stdout, check=False)
        pack.wait()
        cpu_s = None
        usage = os.path.join(self.run_dir, ".rusage.json")
        if os.path.exists(usage):
            with open(usage) as fh:
                cpu_s = json.load(fh)["cpu_s"]
            os.remove(usage)
        return code, cpu_s                                # cpu_s None: the tool never ran (SSH failed, code 255)
