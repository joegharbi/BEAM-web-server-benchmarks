"""The load tool on this machine, on its own CPUs (as run.py did before step 2)."""
import os
import subprocess

from . import Client


class Plugin(Client):
    # What `make help` says about it (read from this file, never imported for that)
    about = "The load tool on this machine, on its own CPUs (default)"
    needs = ()
    settings = ()
    usage = "CLIENT=local"
    name = "local"

    def __init__(self, tool_cpus=None):
        self.tool_cpus = tool_cpus      # None: all CPUs
        self.proc = None

    def _pin(self):
        """In the tool's process before it starts: only the tool's CPUs (its threads and children inherit it)."""
        if self.tool_cpus:
            os.sched_setaffinity(0, self.tool_cpus)

    def start(self, cmd, env, stdout, stderr, stdin_text=None):
        self.proc = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL,
                                     stdout=stdout, stderr=stderr, text=True, preexec_fn=self._pin)
        if stdin_text:
            self.proc.stdin.write(stdin_text)
            self.proc.stdin.close()

    @property
    def pid(self):
        return self.proc.pid

    def wait(self):
        _, status, usage = os.wait4(self.proc.pid, 0)    # rusage of the tool process and all its threads
        self.proc.returncode = os.waitstatus_to_exitcode(status)
        return self.proc.returncode, usage.ru_utime + usage.ru_stime
