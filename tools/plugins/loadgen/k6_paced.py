"""k6-paced: k6 with one scenario per connection, so every connection is paced like wrk2's (load-tools experiment).
Shape rate only."""
from .k6 import Plugin as K6


class Plugin(K6):
    name = "k6-paced"
    shapes = ("rate",)
    script = "k6_paced.js"
