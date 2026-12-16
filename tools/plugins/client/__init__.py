"""Client location plugins: where the load tool runs (design note docs/DESIGN_PLUGINS.md, section 4.2).

Each module has a class `Plugin(Client)`. A client location starts the load tool's command, lets it write its output
into the given files, and waits for it: `local` (this machine, on the tool's CPUs) or `ssh` (another machine).
A new location is one new file here.
"""
import importlib
import os
import pkgutil


class Client:
    name = ""                 # as written in configs: "local"
    local = True              # False: the tool runs on another machine, so its CPU and energy are not measured here

    @classmethod
    def snapshot(cls, settings):
        """The machine picture (tools/machine_snapshot.py) of the client machine, or None when it is this machine."""
        return None

    def start(self, cmd, env, stdout, stderr, stdin_text=None):
        """Start the tool; stdout and stderr are open files (or subprocess.DEVNULL)."""
        raise NotImplementedError

    @property
    def pid(self):
        """The tool's process id on this machine (None when it runs elsewhere)."""
        return None

    def wait(self):
        """Wait until the tool ends: (exit code, CPU seconds the tool used, None when not measured)."""
        raise NotImplementedError


def available():
    """name -> Plugin class, for every module in this folder."""
    found = {}
    folder = os.path.dirname(os.path.abspath(__file__))
    for m in sorted(pkgutil.iter_modules([folder]), key=lambda m: m.name):
        if m.name.startswith("_"):
            continue
        cls = importlib.import_module(f"{__name__}.{m.name}").Plugin
        found[cls.name] = cls
    return found
