"""idle: the server running and nothing sent for the run's length, to know what the laptop and the server use at
rest."""
from . import LoadGenerator


class Plugin(LoadGenerator):
    name = "idle"
    shapes = ("rate",)
    fixed_rate = False

    def command(self, shape, level, seconds, conns, raw):
        return ["sleep", str(seconds)], None, None, None

    def parse(self, raw):
        return None
