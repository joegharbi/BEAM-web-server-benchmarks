"""idle: the server running and nothing sent for the run's length, to know what the laptop and the server use at
rest."""
from . import LoadGenerator


class Plugin(LoadGenerator):
    # What `make help` says about it (read from this file, never imported for that)
    about = "Nothing sent: the server only running, to know its resting energy (experiments only)"
    needs = ()
    settings = ()
    usage = "experiments/load-tools only"
    selectable = False
    name = "idle"
    shapes = ("rate",)
    fixed_rate = False

    def command(self, shape, level, seconds, conns, raw):
        return ["sleep", str(seconds)], None, None, None

    def parse(self, raw):
        return None
