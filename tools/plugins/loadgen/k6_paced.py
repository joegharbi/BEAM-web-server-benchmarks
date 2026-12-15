"""k6-paced: k6 with one scenario per connection, so every connection is paced like wrk2's (load-tools experiment).
Shape rate only."""
from .k6 import Plugin as K6


class Plugin(K6):
    # What `make help` says about it (read from this file, never imported for that)
    about = "k6 with one request at a time per connection"
    needs = ("k6 (experiments/load-tools/install.sh)",)
    settings = ("HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS")
    usage = "LOAD_TOOL=k6-paced"
    name = "k6-paced"
    shapes = ("rate",)
    script = "k6_paced.js"
