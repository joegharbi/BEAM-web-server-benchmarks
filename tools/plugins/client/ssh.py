"""The load tool on another machine, reached over SSH (design note 4.2, step 5).

The tool's command is the same as for `local`; only paths change: the run's folder becomes a fresh folder on the
client (/tmp/wseb-...), and the repository's folder becomes `remote_root` (the same path when the client has the
repository at the same place, as the client box has). On the client, tools/remote_run.py starts the tool and records
its CPU time. The tool's output and errors come back over SSH as it runs; the files it writes are copied back into
the run's folder when it ends, and the client's folder is removed.

Timing: the run's start and end, the rate per second and the energy are all taken on the server machine (this one),
so the client's clock is never needed. The tool's CPU time is the client's; its energy is not measured here.

What the client needs (step 5c): only SSH and Python 3 (and python3-requests for the Python client). Before the runs,
sync() copies this machine's own pinned tools and helper scripts to the client (~/.cache/wseb-client), and only
when they changed (a list of SHA-256 sums is kept there). Both machines then run the very same tool binaries.
oha, k6 and vegeta are self-contained; wrk2 needs OpenSSL on the client. The client must have the same processor
kind (x86_64) as this machine.
"""
import glob
import hashlib
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import uuid

from . import Client

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# What a client needs from this repository, relative to it (the same layout there)
CLIENT_FILES = ["tools/remote_run.py", "experiments/load-tools/python_client.py", "experiments/load-tools/*.js",
                "experiments/load-tools/bin/*"]
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null"]


def ssh_command(target, key=None):
    return ["ssh"] + SSH_OPTS + (["-i", key] if key else []) + [target]


def client_files():
    """{relative path: sha256} of everything the client needs."""
    found = {}
    for pattern in CLIENT_FILES:
        for path in sorted(glob.glob(os.path.join(ROOT, pattern))):
            if os.path.isfile(path):
                with open(path, "rb") as fh:
                    found[os.path.relpath(path, ROOT)] = hashlib.sha256(fh.read()).hexdigest()
    return found


def sync(target, key=None):
    """Copy the tools to the client when they changed. Returns (the folder there, what happened)."""
    ssh = ssh_command(target, key)
    r = subprocess.run(ssh + ['echo "$HOME"; uname -m; cat "$HOME/.cache/wseb-client/MANIFEST" 2>/dev/null; true'],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"ssh exit {r.returncode}")
    home, machine, *manifest = r.stdout.splitlines()
    root = f"{home}/.cache/wseb-client"
    if machine != os.uname().machine:
        raise RuntimeError(f"the client is {machine}, this machine {os.uname().machine}: the tools here do not run "
                           "there (not supported yet)")
    files = client_files()
    wanted = [f"{digest}  {path}" for path, digest in sorted(files.items())]
    if manifest == wanted:
        return root, "tools already there"
    pack = io.BytesIO()
    with tarfile.open(fileobj=pack, mode="w") as tar:
        for path in files:
            tar.add(os.path.join(ROOT, path), arcname=path)
        data = ("\n".join(wanted) + "\n").encode()
        info = tarfile.TarInfo("MANIFEST.new")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    q = shlex.quote(root)                           # the list comes last, so a cut-off copy is redone next time
    r = subprocess.run(ssh + [f"rm -rf {q} && mkdir -p {q} && tar -C {q} -xf - && mv {q}/MANIFEST.new {q}/MANIFEST"],
                       input=pack.getvalue(), capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"copying the tools failed: {r.stderr.decode().strip()}")
    return root, f"copied {len(files)} files ({pack.tell() / 1e6:.0f} MB)"


class Plugin(Client):
    # What `make help` says about it (read from this file, never imported for that)
    about = "The load tool on a second machine over SSH, so its CPU and energy stay out of the measured machine"
    needs = ("an SSH login with a key, no password (ssh-copy-id)",
             "Python 3 on the client",
             "the same processor kind (x86_64)",
             "a load tool, not python (LOAD_TOOL)")
    settings = ("CLIENT", "SSH_KEY", "SERVER_HOST", "LINK")
    usage = "CLIENT=ssh:user@address"
    name = "ssh"
    local = False

    @classmethod
    def check(cls, settings):
        import subprocess
        target = (settings.get("CLIENT") or "").removeprefix("ssh:")
        if not target:
            return []
        cmd = ssh_command(target, settings.get("SSH_KEY") or None)
        cmd[1:1] = ["-o", "ConnectTimeout=8"]
        try:
            r = subprocess.run(cmd + ["python3", "-c", "'import platform; print(platform.machine())'"],
                               capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as e:
            return [("fail", f"no SSH login to {target} ({e})", "make help ssh")]
        if r.returncode != 0:
            why = (r.stderr.strip().splitlines() or ["no answer"])[-1]
            return [("fail", f"no SSH login to {target} without a password: {why}", "ssh-copy-id " + target)]
        return [("ok", f"SSH login to {target} works; Python 3 there ({r.stdout.strip()})", "")]

    @classmethod
    def snapshot(cls, settings):
        """The client machine's picture: tools/machine_snapshot.py sent over SSH and run there (nothing is installed)."""
        import json
        import subprocess
        target = (settings.get("CLIENT") or "").removeprefix("ssh:")
        if not target:
            return None
        with open(os.path.join(ROOT, "tools", "machine_snapshot.py"), encoding="utf-8") as fh:
            code = fh.read()
        cmd = ssh_command(target, settings.get("SSH_KEY") or None)
        cmd[1:1] = ["-o", "ConnectTimeout=8"]
        try:
            r = subprocess.run(cmd + ["python3", "-"], input=code, capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout) if r.returncode == 0 else {"error": (r.stderr.strip() or "no answer")[-300:]}
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            return {"error": str(e)}

    def __init__(self, target, run_dir, key=None, remote_root=None, remote_python="python3"):
        self.target = target                              # user@host
        self.run_dir = run_dir                            # where the run's files go on this machine
        self.remote_dir = f"/tmp/wseb-{uuid.uuid4().hex[:12]}"
        self.remote_root = remote_root or ROOT
        self.remote_python = remote_python
        self.ssh = ["ssh"] + SSH_OPTS + (["-i", key] if key else [])
        self.proc = None
        self.window = None                                # (start, end) of the tool on the client's clock

    def _map(self, text):
        """A path of this machine as the client sees it: the run's folder first (it is inside the repository)."""
        if not isinstance(text, str):
            return text
        for local, remote in ((self.run_dir, self.remote_dir), (sys.executable, self.remote_python),
                              (ROOT, self.remote_root)):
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
                r = json.load(fh)
            cpu_s = r["cpu_s"]
            if "start_epoch" in r:
                self.window = (r["start_epoch"], r["end_epoch"])
            os.remove(usage)
        return code, cpu_s                                # cpu_s None: the tool never ran (SSH failed, code 255)
