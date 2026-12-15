#!/usr/bin/env python3
"""Read and check a benchmark config file (KEY=VALUE lines), print shell assignments.

run_benchmarks.sh --config FILE calls this and evaluates the output. Every key has
a default, a check and a description. Unknown keys, duplicate keys and invalid
values stop the run with a clear message, so a typo can never silently fall back
to a default.

File format: one KEY=VALUE per line; blank lines and lines starting with # are
ignored; a value may be quoted; " # comment" after a value is ignored.

Two layers: a measurement file (what to measure, and how much) names a machine profile with
MACHINE=minimal (how the machine is prepared: configs/machine/minimal.config). Values come from
the defaults, then the machine profile, then the measurement file, which can override anything.

Settings given on the command line (make run CONFIG=... SET="METERS=scaphandre psys tc66 REPEATS=1") win over the
file, for that run only; they are checked the same way. The run keeps the file with them merged in (marked) as its
bench.config, so a resume continues with them.

Usage:
  python3 tools/bench_config.py bench.config        # checked shell assignments
  python3 tools/bench_config.py bench.config --set "KEY=VALUE KEY2=VALUE 2"   # the same, with settings that win
  python3 tools/bench_config.py --merge bench.config --set "..."              # the file with them merged in
  python3 tools/bench_config.py --example           # the short example measurement file
  python3 tools/bench_config.py --docs              # docs/CONFIG.md: every setting explained
"""
import difflib
import os
import re
import secrets
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plugins  # noqa: E402  (tools/plugins: the names a config may choose)

GOVERNORS = ("performance", "powersave", "schedutil", "ondemand", "conservative", "unchanged")


def _int(lo=None):
    def check(v):
        if not re.fullmatch(r"-?\d+", v):
            raise ValueError("must be a whole number")
        n = int(v)
        if lo is not None and n < lo:
            raise ValueError(f"must be at least {lo}")
        return str(n)
    return check


def _meters(v):
    """Meter names from tools/plugins/meter/, each once; the first is a primary one (it fills the Container and Host
    Energy columns)."""
    cards = {c.key: c for c in plugins.catalog("meter") if c.selectable}
    names = v.split()
    unknown = [n for n in names if n not in cards]
    if not names or unknown or len(set(names)) != len(names):
        near = [m for u in unknown for m in difflib.get_close_matches(u, list(cards), n=1)]
        bad = (" ".join(unknown) or "twice") if names else "empty"
        raise ValueError((f"has {bad}; did you mean {' '.join(near)}? " if near else f"has {bad}; ")
                         + f"Known meters: {', '.join(cards)}, each once (make help meters)")
    first = [k for k, c in cards.items() if c.primary]
    if not cards[names[0]].primary:
        raise ValueError(f"must start with {' or '.join(first)} (it fills the Container and Host Energy columns)")
    return v


def _plugin(kind):
    """One plugin name of this kind (tools/plugins/<kind>/), e.g. LOAD_TOOL."""
    def check(v):
        names = plugins.selectable(kind)
        if v not in names:
            near = difflib.get_close_matches(v, names, n=1)
            raise ValueError((f"is not known; did you mean {near[0]}? " if near else "")
                             + f"Known: {', '.join(names)} (make help {kind_topic(kind)})")
        return v
    return check


def kind_topic(kind):
    return {"loadgen": "load", "meter": "meters", "client": "ssh", "deploy": "deploy", "workload": "measure"}[kind]


def plugin_options(kind):
    """{name: what it is} of the selectable plugins of one kind, for docs/CONFIG.md and make help."""
    return {c.key: c.about for c in plugins.catalog(kind) if c.selectable}


def _use(v):
    for name in v.split():
        if not (re.fullmatch(r"([a-z0-9][a-z0-9-]*/)?[a-z0-9][a-z0-9-]*", name) or name.endswith(".config")):
            raise ValueError(f"'{name}' is not a piece name (kind/name, e.g. size/quick) or a .config file")
    return " ".join(v.split())


def _client(v):
    if v == "local" or re.fullmatch(r"ssh:[^@\s]+@[^@\s]+", v):
        return v
    raise ValueError("must be local or ssh:user@address")


def _choice(*options):
    def check(v):
        if v not in options:
            raise ValueError(f"must be one of: {', '.join(options)}")
        return v
    return check


def _optional_number(v):
    if v == "":
        return ""
    try:
        return str(float(v))
    except ValueError:
        raise ValueError("must be a number or empty")


def _optional_int(v):
    return "" if v == "" else _int(0)(v)


def _list(item_check, what, empty_ok=False):
    """Space-separated list of values, each checked by `item_check`; empty only when `empty_ok`."""
    def check(v):
        items = v.split()
        if not items and empty_ok:
            return ""
        if not items:
            raise ValueError(f"must list at least one {what}")
        try:
            return " ".join(item_check(x) for x in items)
        except ValueError as e:
            raise ValueError(f"must be {what}s separated by spaces ({e})")
    return check


MEASUREMENT_KINDS = ("static", "dynamic", "websocket", "concurrency", "payload", "echo")
SERVER_TYPES = ("static", "dynamic", "websocket", "echo")


# The measurement kinds that use the servers of another folder of benchmarks/
SERVER_FOLDER = {"concurrency": "websocket", "payload": "websocket"}


def servers_for(kinds, benchmarks_dir=None):
    """The server folder names (a Dockerfile inside) of these measurement kinds, sorted."""
    root = benchmarks_dir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benchmarks")
    found = set()
    for folder in {SERVER_FOLDER.get(k, k) for k in kinds}:
        for path, _, files in os.walk(os.path.join(root, folder)):
            if "Dockerfile" in files:
                found.add(os.path.basename(path))
    return sorted(found)


def _kind(v):
    if v not in MEASUREMENT_KINDS:
        raise ValueError(f"'{v}' is not one of: {', '.join(MEASUREMENT_KINDS)}")
    return v


def _servers(v):
    """Empty (all servers found), or names, each a server folder name or TYPE:IMAGE for an image
    built on this machine without a folder."""
    out = []
    for item in v.split():
        name = item.split(":", 1)[1] if ":" in item else item
        if ":" in item and item.split(":", 1)[0] not in SERVER_TYPES:
            raise ValueError(f"'{item}': the type before ':' must be one of: {', '.join(SERVER_TYPES)}")
        if not re.fullmatch(r"[A-Za-z0-9_.\-/]+(:[A-Za-z0-9_.\-]+)?", name):
            raise ValueError(f"'{item}' is not a container or image name")
        out.append(item)
    return " ".join(out)


def machine_profiles():
    """The machine profiles: the files of configs/machine/, by name."""
    return sorted(f[:-7] for f in os.listdir(PROFILES_DIR) if f.endswith(".config")) \
        if os.path.isdir(PROFILES_DIR) else []


def _machine(v):
    known = machine_profiles()
    if v == "none" or v.endswith(".config") or v in known:
        return v
    near = difflib.get_close_matches(v, known, n=1)
    raise ValueError((f"is not a machine profile; did you mean {near[0]}? " if near else "is not a machine profile; ")
                     + f"Profiles: {', '.join(known)} (make help machine), a .config file, or none")


def _variants(v):
    """Empty, or 'NAME:VAR=value[|VAR=value]' entries separated by ';'."""
    out = []
    for item in [x.strip() for x in v.split(";") if x.strip()]:
        name, _, envs = item.partition(":")
        if not re.fullmatch(r"[a-z0-9]+", name):
            raise ValueError(f"'{item}': a variant starts with a short lowercase name, e.g. nobw:ERL_FLAGS=...")
        pairs = [e.strip() for e in envs.split("|") if e.strip()]
        if not pairs or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", e) for e in pairs):
            raise ValueError(f"'{item}': after the name, give VAR=value (several separated by |)")
        out.append(f"{name}:{'|'.join(pairs)}")
    return ";".join(out)


def _deploy(v):
    """Deploy plugin names (tools/plugins/deploy/: container, native), one or more, each once."""
    items, known = v.split(), plugins.selectable("deploy")
    if not items or len(set(items)) != len(items) or not set(items) <= set(known):
        raise ValueError(f"must be {', '.join(known)}, or several separated by spaces (make help deploy)")
    return " ".join(items)


def _path(v):
    if any(c.isspace() for c in v):
        raise ValueError("must be a folder path without spaces")
    return v


def _number(lo=0.0):
    def check(v):
        try:
            n = float(v)
        except ValueError:
            raise ValueError(f"'{v}' is not a number")
        if n < lo:
            raise ValueError(f"must be at least {lo:g}")
        return v
    return check


def _workers(v):
    if v.lower() in ("system", "none", "default", "system_default"):
        return "system"
    return _int(1)(v)


def _names(v):
    if v and not re.fullmatch(r"[A-Za-z0-9_.-]+(,[A-Za-z0-9_.-]+)*", v):
        raise ValueError("must be comma-separated container names")
    return v


def _pause_timers(v):
    if v in ("maintenance", "none"):
        return v
    names = v.replace(",", " ").split()
    bad = [n for n in names if not re.fullmatch(r"[A-Za-z0-9_.@-]+\.timer", n)]
    if not names or bad:
        raise ValueError("must be maintenance, none, or timer names ending in .timer, e.g. apt-daily.timer")
    return v


def _pause_services(v):
    names = v.replace(",", " ").split()
    bad = [n for n in names if not re.fullmatch(r"(user:)?[A-Za-z0-9_.@-]+", n)]
    if bad:
        raise ValueError(f"must be service names, e.g. cups packagekit user:claude-remote-control "
                         f"({', '.join(bad)} is not one)")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import run_metadata
    refused = [n for n in names if not n.startswith("user:") and run_metadata.protected_service(n)]
    if refused:
        raise ValueError(f"never paused, the machine or the measurement needs them: {', '.join(refused)}")
    return v


def _env_cpu_speed(v):
    if v in ("max", "unchanged"):
        return v
    try:
        return _int(100)(v)
    except ValueError:
        raise ValueError("must be max, unchanged, or a speed in MHz (100 or more)")


def _cpu_speed(v):
    if v in ("auto", "off"):
        return v
    try:
        return _int(1)(v)
    except ValueError:
        raise ValueError("must be auto, off, or a speed in MHz")


def _optional_percent(v):
    if v == "":
        return ""
    n = _optional_number(v)
    if not 0 <= float(n) <= 100:
        raise ValueError("must be between 0 and 100, or empty")
    return n


def _brightness(v):
    if v == "unchanged":
        return v
    n = _int(0)(v)
    if int(n) > 100:
        raise ValueError("must be 'unchanged' or a percentage 0-100")
    return n


def _optional_margin(v):
    if v == "":
        return ""
    n = _optional_number(v)
    if float(n) < 0:
        raise ValueError("must be 0 or more, or empty")
    return n


# Every key: default, check, a one-line explanation, and either the unit of a number
# or the options of a choice (each with a short meaning). bench.config.example is
# generated from this, so the documentation always matches the code.
SCHEMA = {
    # --- Machine profile ---
    "USE": dict(default="", check=_use, unit="piece names (kind/name), separated by spaces, or empty",
        help="Ready-made pieces of settings (configs/pieces/<kind>/, `make profiles` lists them), stacked in this\n"
             "order: a later piece wins over an earlier one, this file wins over every piece, and SET=... wins over all.\n"
             "A piece is named kind/name (size/quick); the bare name (quick) works when only one kind has it.\n"
             "A piece holds no machine settings (those are MACHINE profiles) and uses no other pieces. A name ending\n"
             "in .config is a piece file of your own. The saved bench.config of a measurement has every value the\n"
             "pieces gave, so it can be repeated even when a piece changes later."),
    "MACHINE": dict(default="minimal", check=_machine, unit="profile name, .config file, or none",
        help="How the machine is prepared: a profile in configs/machine/ (make help machine lists them) or\n"
             "the path of a profile file. Any machine setting written in the measurement file overrides the\n"
             "profile. none = no profile, only the built-in defaults (which equal minimal)."),

    # --- What to measure ---
    "MEASURE": dict(default=" ".join(MEASUREMENT_KINDS), check=_list(_kind, "measurement kind"),
        unit="kinds, separated by spaces: " + " ".join(MEASUREMENT_KINDS),
        help="Which kinds of measurement to run. static/dynamic: HTTP load levels (HTTP_REQUESTS) on the\n"
             "static and dynamic HTTP servers; websocket: burst and stream tests; concurrency and payload:\n"
             "the WebSocket client-count and message-size sweeps; echo: the TCP echo tests (ECHO_*) on the\n"
             "echo servers. A type on the command line\n"
             "(make run-static ...) takes precedence over this setting."),
    "SERVERS": dict(default="", check=_servers, unit="names separated by spaces, or empty = all servers found",
        help="Which servers to measure. Empty = every server found in BENCHMARKS_DIR (a folder with a\n"
             "Dockerfile; its place, static/, dynamic/ or websocket/, gives its type). A name is a server\n"
             "folder name, e.g. st-erlang-cowboy-29-1-1. An image built on this machine without a folder is\n"
             "given with its type: static:my-nginx, dynamic:my-app, websocket:my-ws (port from the image).\n"
             "Every name must exist and every image must be built, or the measurement does not start."),
    "VARIANTS": dict(default="", check=_variants, unit="NAME:VAR=value[|VAR=value], several separated by ;",
        help="Measure every selected server also with other container settings, in the same shuffled order.\n"
             "For each variant an image <server>-<NAME> is built at the start (the server's image plus these\n"
             "environment variables) and measured next to the server as it is. Example, BEAM scheduler\n"
             "busy-waiting off: nobw:ERL_FLAGS=+sbwt none +sbwtdcpu none +sbwtdio none. Empty = no variants."),
    "DEPLOY": dict(default="container", check=_deploy, unit="container native (one or both)",
        help="How each selected server runs. container: its image in Docker. native: the same program\n"
             "copied out of the image and run without Docker, in a systemd user scope (only the box differs;\n"
             "same build, same settings). Both: every server (and variant) is measured both ways, the native\n"
             "runs named <server>-native, in the same shuffled order. Native needs a server that follows\n"
             "the contract (README: /app, /start.sh using APP_DIR)."),
    "VARIANT_ORDER": dict(default="separate", check=_choice("separate", "mixed"),
        help="With VARIANTS: the order of the servers and their variants within each repeat.",
        options={"separate": "all servers as built, then all of the first variant, ...; which group goes first\n"
                             "#            rotates from repeat to repeat, so each group runs early and late equally often",
                 "mixed": "servers and variants shuffled together"}),
    "BENCHMARKS_DIR": dict(default="", check=_path, unit="folder path, or empty = benchmarks/",
        help="The folder searched for servers. Empty = benchmarks/ (or BENCHMARKS_DIR from the environment).\n"
             "--bench on the command line takes precedence."),

    # --- Repeats and order ---
    "REPEATS": dict(default="5", check=_int(1), unit="runs, 1 or more",
        help="How many times every measurement is repeated. Each repeat is one full pass over all servers."),
    "SHUFFLE": dict(default="1", check=_choice("0", "1"),
        help="Shuffle the order of the servers in every repeat, so no server always runs first on a cool machine.",
        options={"1": "shuffle (recommended)", "0": "same order in every repeat"}),
    "SHUFFLE_SEED": dict(default="", check=_optional_int, unit="whole number, or empty",
        help="Number that decides the shuffled order. Empty = random; the number used is saved in\n"
             "metadata.json and schedule.txt. Put it here to rerun exactly the same order (same servers)."),

    # --- Machine settings (applied before the measurement, restored after) ---
    "ENV_GOVERNOR": dict(default="performance", check=_choice(*GOVERNORS),
        help="CPU frequency governor during the measurement.",
        options={"performance": "CPU stays at its highest allowed frequency (steadiest, recommended)",
                 "powersave": "CPU lowers its frequency when it can (Linux default on Intel laptops)",
                 "schedutil": "frequency follows the load (only with some CPU drivers, e.g. AMD)",
                 "ondemand": "frequency jumps up under load (only with some CPU drivers)",
                 "conservative": "frequency rises slowly under load (only with some CPU drivers)",
                 "unchanged": "leave the machine's current setting"}),
    "ENV_CPU_SPEED": dict(default="max", check=_env_cpu_speed, unit="max, unchanged, or MHz",
        help="Fix every core at one speed for the whole measurement (lowest speed = highest speed), saved and\n"
             "restored afterwards. The readiness check then expects exactly this speed (READY_CPU_SPEED=auto).",
        options={"max": "the highest speed allowed (with turbo off: the CPU's base speed) (recommended)",
                 "<MHz>": "a lower fixed speed, e.g. 1200, to measure a slower machine or a rented share of one;\n"
                          "#            the run refuses to start if the CPU does not accept it",
                 "unchanged": "leave the CPU's speed limits as they are (machines you do not control)"}),
    "ENV_TURBO": dict(default="off", check=_choice("off", "on", "unchanged"),
        help="Turbo boost: the CPU briefly running above its base frequency when it is cool enough.",
        options={"off": "no turbo; slower but much steadier results (recommended)",
                 "on": "turbo allowed; faster, closer to everyday use, but more variation",
                 "unchanged": "leave the machine's current setting"}),
    "ENV_POWER_PROFILE": dict(default="performance", check=_choice("performance", "balanced", "low-power", "unchanged"),
        help="Power profile: how much power and heat the machine's firmware allows. The firmware can slow the\n"
             "CPU on its own (heat, a laptop's lap sensor); with more headroom that is less likely. Set through\n"
             "power-profiles-daemon where it runs, else the kernel's platform profile; skipped on machines without\n"
             "one (most desktops, servers, VMs). Any slowdown that still happens is caught: a run during which the\n"
             "CPU was slower than expected is invalid and measured again (READY_CPU_SPEED, INVALID_RUN_RETRIES).",
        options={"performance": "the most headroom; the CPU speed itself stays as ENV_CPU_SPEED sets it (recommended)",
                 "balanced": "the usual laptop setting",
                 "low-power": "the least power and heat",
                 "unchanged": "leave the machine's current setting"}),
    "ENV_PAUSE_TIMERS": dict(default="maintenance", check=_pause_timers, unit="maintenance, none, or timer names",
        help="Scheduled maintenance that could start in the middle of a measurement (updates, disk trim, index\n"
             "rebuilds): its timers are stopped for the measurement and started again afterwards. Only stopped,\n"
             "never disabled: a reboot brings them back in any case, and a missed one runs once afterwards.",
        options={"maintenance": "the known maintenance timers that are active (apt-daily, apt-daily-upgrade, fstrim,\n"
                                "#            man-db, logrotate, fwupd-refresh, ...; tools/run_metadata.py) (recommended)",
                 "none": "leave them alone",
                 "<names>": "exactly these timers, e.g. apt-daily.timer fstrim.timer"}),
    "ENV_PAUSE_SERVICES": dict(default="", check=_pause_services, unit="service names, or empty",
        help="Background services to stop for the measurement and start again afterwards (empty = none). Only\n"
             "the ones named here. Services the machine or the measurement needs (dbus, systemd-*, the network,\n"
             "ssh, Docker, power-profiles-daemon, the desktop, ...) are refused. Which programs keep the machine\n"
             "busy is shown at the start of every measurement (resting state) and kept in metadata.json.\n"
             "user:<name> = a service of the person running the measurement (systemctl --user). Known ones\n"
             "(Claude Code Remote Control, tools/run_metadata.py KNOWN_USER_SERVICES) are paused without being named\n"
             "here; one the measurement was started from is left running (stopping it would stop the measurement)."),
    "ENV_STOP_CONTAINERS": dict(default="1", check=_choice("0", "1"),
        help="Other Docker containers running during the measurement.",
        options={"1": "stop them before, restart them after (recommended)", "0": "leave them running"}),
    "ENV_KEEP_CONTAINERS": dict(default="", check=_names, unit="container names, comma-separated, or empty",
        help="Containers that must keep running even when ENV_STOP_CONTAINERS=1."),
    "ENV_SCREEN_BRIGHTNESS": dict(default="1", check=_brightness, unit="percent 0-100, or 'unchanged'",
        help="Screen brightness during the measurement (restored after). 1 = dimmest that is still on (0 switches\n"
             "the backlight off on some laptops, and a brightness key pressed then would change it mid-run).\n"
             "It does not change the container's energy (the screen is not part of the CPU), only the whole\n"
             "machine's. The desktop may still dim or switch off the screen by itself. Machines without a\n"
             "screen are not affected."),
    "ENV_KEYBOARD_LIGHT": dict(default="off", check=_choice("off", "unchanged"),
        help="Keyboard backlight during the measurement.",
        options={"off": "switch it off, restored after (recommended)", "unchanged": "leave it as it is"}),
    "ENV_WIFI": dict(default="off", check=_choice("off", "unchanged"),
        help="Wi-Fi radio during the measurement. Off removes background network traffic and updates.\n"
             "The measurement needs no network. A run started over SSH through Wi-Fi refuses to switch it off\n"
             "(it would cut its own connection); set 'unchanged' there.",
        options={"off": "switch it off, restored after (recommended)", "unchanged": "leave it as it is"}),
    "ENV_BLUETOOTH": dict(default="off", check=_choice("off", "unchanged"),
        help="Bluetooth radio during the measurement.",
        options={"off": "switch it off, restored after (recommended)", "unchanged": "leave it as it is"}),
    "ENV_TCP_TW_REUSE": dict(default="unchanged", check=_choice("unchanged", "0", "1", "2"),
        help="Linux net.ipv4.tcp_tw_reuse during the measurement. A closed TCP connection keeps its port blocked\n"
             "for 60 s (TIME_WAIT); the machine has ~28,000 such ports. Many short connections into a Docker\n"
             "container use two ports each (client to Docker's port relay, relay to the container), and Linux\n"
             "reuses them early only for pure localhost traffic (2, its default): the echo nosleep test with\n"
             "10,000 clients x 5 rounds ran out of ports in Docker (~20% of connections reset). 1 lets Linux\n"
             "reuse them early for every connection. Restored after.",
        options={"unchanged": "leave it as it is (Linux default 2: early reuse for localhost only)",
                 "1": "early reuse for every connection (many short connections into Docker)",
                 "2": "early reuse for localhost only", "0": "never early"}),
    "ENV_BATTERY_CHARGING": dict(default="off", check=_choice("off", "unchanged"),
        help="Battery charging during the measurement. While a laptop charges, part of the charger's power goes\n"
             "into the battery, and how much changes with the battery's level and temperature: noise in a meter\n"
             "on the charger's cable (TC66) and extra heat in the laptop. Off: the charger powers the laptop\n"
             "directly and the battery neither charges nor drains. Restored after. Laptops that cannot switch it\n"
             "off (no charge_behaviour in Linux) and machines without a battery are left as they are.",
        options={"off": "the charger powers the laptop, the battery waits (recommended)",
                 "unchanged": "leave charging as it is"}),
    "ENV_MIN_BATTERY_PERCENT": dict(default="80", check=_int(0), unit="percent, 0 = no check",
        help="The measurement does not start while the battery is below this level: charge it first. With\n"
             "charging off the level stays where it is, and a nearly empty laptop may run under other power\n"
             "limits. 80, not higher: many laptops stop charging at 80 % to spare the battery (battery care),\n"
             "and would then never start. Machines without a battery are never affected."),
    "ON_BATTERY": dict(default="wait", check=_choice("wait", "stop", "ignore"),
        help="A laptop not on its charger: the CPU can run under other power limits on battery. Checked at\n"
             "the start and before every run; a run during which the charger was unplugged is invalid and\n"
             "measured again (INVALID_RUN_RETRIES).\n"
             "Machines without a battery are never affected.",
        options={"wait": "do not measure on battery; wait until the charger is back (recommended)",
                 "stop": "stop the measurement; continue later with make resume",
                 "ignore": "measure anyway"}),
    "SETTLE_SECONDS": dict(default="60", check=_int(0), unit="seconds",
        help="Wait after applying the machine settings, before the resting state is measured."),
    "QUIET_ASK_SECONDS": dict(default="60", check=_int(0), unit="seconds, 0 = never ask",
        help="Other programs used CPU while the machine rested (e.g. a browser): the run names them and asks you\n"
             "to close them, then measures the resting state again (its values are the reference of every\n"
             "readiness check). With no answer within this time it goes on, so an unattended run never waits\n"
             "for long. Without a terminal (e.g. started by a script) it never asks."),
    "RESTING_MEASURE_SECONDS": dict(default="10", check=_int(1), unit="seconds, 1 or more (one reading per second)",
        help="How long the resting temperature and CPU use are measured, after SETTLE_SECONDS. Longer = a more\n"
             "trustworthy resting value on a noisy machine. Used as the reference by the readiness checks."),

    # --- Readiness check before every run ---
    "READY_CHECK_EVERY_SECONDS": dict(default="5", check=_int(1), unit="seconds, 1 or more",
        help="While waiting for the machine to be ready, how often it is checked again."),
    "READY_TEMP_REFERENCE_C": dict(default="", check=_optional_number,
        unit="degrees Celsius, or empty = measured automatically",
        help="Temperature the CPU is compared to. Empty = the resting temperature, measured automatically\n"
             "for RESTING_MEASURE_SECONDS (middle value of the readings). A number = use this fixed temperature."),
    "READY_TEMP_MARGIN_C": dict(default="3", check=_optional_margin, unit="degrees Celsius, or empty = no temperature check",
        help="Ready when CPU temperature <= READY_TEMP_REFERENCE_C + this margin.\n"
             "Examples: reference empty + margin 3 = back within 3 C of today's resting temperature;\n"
             "reference 50 + margin 0 = never start above 50 C. The sensor reads in steps of 1 C."),
    "READY_CPU_BUSY_REFERENCE_PERCENT": dict(default="", check=_optional_percent,
        unit="percent 0-100, or empty = measured automatically",
        help="CPU use the whole machine is compared to. Empty = the resting CPU use, measured automatically\n"
             "(average over RESTING_MEASURE_SECONDS). A number = use this fixed value."),
    "READY_CPU_BUSY_MARGIN_PERCENT": dict(default="5", check=_optional_percent, unit="percent 0-100, or empty = no CPU check",
        help="Ready when whole-machine CPU use <= READY_CPU_BUSY_REFERENCE_PERCENT + this margin.\n"
             "Examples: reference empty + margin 5 = within 5% of the machine's resting use (shared machines);\n"
             "reference 0 + margin 5 = never start above 5% (your own quiet machine)."),
    "READY_NO_THROTTLING": dict(default="1", check=_choice("0", "1"),
        help="Thermal throttling: the CPU slowing itself down because it is too hot.",
        options={"1": "not ready while the CPU is throttling, and a run that throttled during its load is\n"
                      "#            invalid and measured again (recommended)", "0": "ignore throttling"}),
    "READY_CPU_SPEED": dict(default="auto", check=_cpu_speed, unit="auto, off, or MHz",
        help="Not ready while the CPU is capped below its expected speed. The firmware can cap it by\n"
             "itself, e.g. when the charger is too weak for the laptop; software cannot lift that cap. The\n"
             "cap can come and go, so it is also watched during every load: a run that was capped at any\n"
             "moment is invalid and measured again (INVALID_RUN_RETRIES).",
        options={"auto": "expect the speed set by ENV_CPU_SPEED=<MHz>; else with turbo off the CPU's rated base\n"
                         "#            speed (from its model name, e.g. @ 1.80GHz), with turbo on its maximum; fixed once at\n"
                         "#            the start of a run; unknown (no rated speed): not checked, with a warning (recommended)",
                 "off": "do not check", "<MHz>": "expect at least this speed"}),
    "READY_CONSECUTIVE_CHECKS": dict(default="2", check=_int(1), unit="checks, 1 or more",
        help="All checks must pass this many times in a row, so a short dip does not count."),
    "READY_MIN_WAIT_SECONDS": dict(default="10", check=_int(0), unit="seconds",
        help="Always wait at least this long before a run, even if the machine already looks ready\n"
             "(lets the previous container stop and its connections close)."),
    "READY_MAX_WAIT_SECONDS": dict(default="300", check=_int(0), unit="seconds, at least READY_MIN_WAIT_SECONDS",
        help="After this long without being ready, READY_ON_TIMEOUT decides what happens."),
    "READY_ON_TIMEOUT": dict(default="wait", check=_choice("wait", "stop", "measure"),
        help="What to do when the machine is still not ready after READY_MAX_WAIT_SECONDS.",
        options={"wait": "keep waiting; never measure in a bad state; prints every minute what fails (recommended)",
                 "stop": "stop the whole measurement with an error",
                 "measure": "measure anyway and write the reason in the CSV (cloud or shared servers)"}),

    # --- Failures ---
    "INVALID_RUN_RETRIES": dict(default="3", check=_int(0), unit="tries",
        help="A run whose conditions during the load broke a rule (CPU speed capped, throttling, charger\n"
             "unplugged; the READY_CPU_SPEED, READY_NO_THROTTLING and ON_BATTERY settings) is not added to the\n"
             "results: it is kept in invalid_runs.csv and measured again, after the readiness check, up to\n"
             "this many times; then it counts as a failed measurement. 0 = never measure again."),
    "FAILURES_STOP_AFTER": dict(default="5", check=_int(0), unit="failed measurements in a row",
        help="What to do when a measurement fails (server did not start, health check failed, ...).\n"
             "Every failure is written to failures.csv.",
        options={"1": "stop at the first failure",
                 "N": "keep going, but stop after N failures in a row, because then something is broken (default 5)",
                 "0": "never stop; measure everything that works"}),

    # --- Raw data ---
    "RAW_DATA": dict(default="keep", check=_choice("keep", "delete"),
        help="Scaphandre's raw power log of each run, after its energy has been calculated.",
        options={"keep": "keep it as it is (plain JSON) in <results>/raw/ (energy can be recalculated later; recommended)",
                 "delete": "delete it (saves disk space)"}),
    "NATIVE_COPIES": dict(default="prune", check=_choice("prune", "keep", "delete"),
        help="Native mode runs each server from a copy taken out of its image (.cache/native/<image>/, reused while the\n"
             "image's files are the same; a variant such as -nobw uses its server's copy). Copies hold no results;\n"
             "any copy is made again when needed. At the end of a run:",
        options={"prune": "delete the copies that can never be used again: image gone or rebuilt (recommended)",
                 "keep": "keep every copy",
                 "delete": "delete every copy (the next native run copies again, a few seconds per server)"}),

    # --- Workloads (full runs; --quick and --super-quick keep their short built-in lists) ---
    "HTTP_REQUESTS": dict(default="100 1000 5000 8000 10000 15000 20000 30000 40000 50000 60000 70000 80000",
        check=_list(_int(1), "request count"), unit="request counts, separated by spaces",
        help="Load levels of the static and dynamic HTTP measurements, measured in this order."),
    "WS_BURST_CLIENTS": dict(default="5 50 100", check=_list(_int(1), "client count"),
        unit="client counts, separated by spaces", help="WebSocket burst: how many clients connect at once."),
    "WS_BURST_SIZES_KB": dict(default="8 1024 65536", check=_list(_int(1), "size"),
        unit="KB per message, separated by spaces", help="WebSocket burst: message sizes."),
    "WS_BURST_BURSTS": dict(default="3", check=_list(_int(1), "count"),
        unit="bursts per client, separated by spaces", help="WebSocket burst: how many bursts each client sends."),
    "WS_BURST_INTERVAL_SECONDS": dict(default="0.5", check=_number(0),
        unit="seconds, 0 or more",
        help="Pause between bursts, also used by the concurrency and payload tests. 0.5 = as in the published\n"
             "results; 0 = back-to-back bursts (as fast as possible, like the Green Metrics Tool)."),
    "WS_STREAM_CLIENTS": dict(default="5 50 100", check=_list(_int(1), "client count"),
        unit="client counts, separated by spaces", help="WebSocket stream: how many clients send at the same time."),
    "WS_STREAM_SIZES_KB": dict(default="8 1024 65536", check=_list(_int(1), "size"),
        unit="KB per message, separated by spaces", help="WebSocket stream: message sizes."),
    "WS_STREAM_RATE_PER_SECOND": dict(default="10", check=_list(_int(1), "rate"),
        unit="messages per second per client, separated by spaces", help="WebSocket stream: sending rate."),
    "WS_STREAM_DURATION_SECONDS": dict(default="5", check=_list(_int(1), "duration"),
        unit="seconds, separated by spaces", help="WebSocket stream: how long each client sends."),
    "WS_CONCURRENCY_CLIENTS": dict(default="100 1000 5000", check=_list(_int(1), "client count"),
        unit="client counts, separated by spaces", help="WebSocket concurrency test: numbers of simultaneous clients."),
    "WS_CONCURRENCY_SIZE_KB": dict(default="8", check=_int(1), unit="KB per message",
        help="WebSocket concurrency test: message size."),
    "WS_PAYLOAD_CLIENTS": dict(default="5", check=_int(1), unit="clients",
        help="WebSocket payload test: number of clients."),
    "WS_PAYLOAD_SIZES_KB": dict(default="8 1024 65536", check=_list(_int(1), "size"),
        unit="KB per message, separated by spaces", help="WebSocket payload test: message sizes."),
    "ECHO_CONNECT_CLIENTS": dict(default="10 100 1000", check=_list(_int(1), "client count", empty_ok=True),
        unit="client counts, separated by spaces; empty = no spaced connect test",
        help="Echo connect test (the MIPRO 2024 echo paper, 'sleep' runs): this many clients each connect, send one\n"
             "message, wait for its echo and disconnect, starting ECHO_CONNECT_SPACING_SECONDS apart."),
    "ECHO_CONNECT_SPACING_SECONDS": dict(default="0.1", check=_list(_number(0), "spacing"),
        unit="seconds, separated by spaces",
        help="Echo connect test: seconds between client starts. 0.1 = the paper's 'sleep' runs. Each client count\n"
             "is measured with each spacing."),
    "ECHO_NOSLEEP_CLIENTS": dict(default="1000", check=_list(_int(1), "client count", empty_ok=True),
        unit="client counts, separated by spaces; empty = no nosleep test",
        help="Echo nosleep test (the paper's 'nosleep' runs): the connect test with all clients at once\n"
             "(spacing 0)."),
    "ECHO_NOSLEEP_ROUNDS": dict(default="1", check=_int(1), unit="rounds",
        help="Echo nosleep test: the whole set of clients runs this many times, one round after the other, in one\n"
             "measurement. All at once is over in a few seconds; more rounds give the meter more samples."),
    "ECHO_BURST_CLIENTS": dict(default="100", check=_list(_int(1), "client count", empty_ok=True),
        unit="client counts, separated by spaces; empty = no burst test",
        help="Echo burst test: clients that keep one connection and send their messages back to back."),
    "ECHO_BURST_MESSAGES": dict(default="1000", check=_list(_int(1), "count"),
        unit="messages per client, separated by spaces", help="Echo burst test: messages each client sends."),
    "ECHO_STREAM_CLIENTS": dict(default="100", check=_list(_int(1), "client count", empty_ok=True),
        unit="client counts, separated by spaces; empty = no stream test",
        help="Echo stream test: clients that keep one connection and send at a fixed rate."),
    "ECHO_STREAM_RATE_PER_SECOND": dict(default="10", check=_list(_int(1), "rate"),
        unit="messages per second per client, separated by spaces", help="Echo stream test: sending rate."),
    "ECHO_STREAM_DURATION_SECONDS": dict(default="10", check=_list(_int(1), "duration"),
        unit="seconds, separated by spaces", help="Echo stream test: how long each client sends."),
    "ECHO_SIZES_BYTES": dict(default="15", check=_list(_int(1), "size"),
        unit="bytes per message, separated by spaces",
        help="Echo tests: message sizes. 15 = the paper's message \"Hello, Servers!\"."),

    # --- Load and energy measurement ---
    "HTTP_MAX_WORKERS": dict(default="100", check=_workers, unit="threads, 1 or more, or 'system'",
        help="How many requests the HTTP client sends in parallel. 'system' = Python's default (differs per machine)."),
    "HTTP_CONNECTION": dict(default="reuse", check=_choice("reuse", "per-request"),
        help="How the HTTP client uses TCP connections.",
        options={"reuse": "one kept-alive connection per worker, like browsers (recommended)",
                 "per-request": "a new connection for every request, as in the published results;\n"
                                "#                fails above ~28,000 requests when the client runs out of ports"}),
    "LOAD_TOOL": dict(default="python", check=_plugin("loadgen"),
        help="What sends the HTTP load of static and dynamic (docs/DESIGN_PLUGINS.md 4.1). python sends HTTP_REQUESTS\n"
             "requests per level as fast as it can; a load tool sends HTTP_RATES requests per second for HTTP_SECONDS\n"
             "over HTTP_CONNECTIONS connections and adds latency and its own CPU time (Load Tool columns of the CSV).\n"
             "The tools are the pinned ones of experiments/load-tools (install.sh); they run where CLIENT says.",
        options=plugin_options("loadgen")),
    "HTTP_RATES": dict(default="1000 5000 10000", check=_list(_int(1), "rate"),
        unit="requests per second, separated by spaces",
        help="Load levels of a load tool (LOAD_TOOL other than python), measured in this order."),
    "HTTP_SECONDS": dict(default="60", check=_int(1), unit="seconds",
        help="How long a load tool sends at each rate. Total Requests in the CSV = rate x seconds (the plan)."),
    "HTTP_CONNECTIONS": dict(default="100", check=_int(1), unit="connections",
        help="How many kept-alive connections a load tool uses (written in HTTP Max Workers)."),
    "CLIENT": dict(default="local", check=_client, unit="local, or ssh:user@address",
        help="Where the load tool runs (docs/DESIGN_PLUGINS.md 4.2). local = this machine. ssh:user@address = another\n"
             "machine reached over SSH (step 6d): before the first run the framework checks the network (delay,\n"
             "speed, link kind), copies its pinned tools there and checks LOAD_TOOL starts there; all in network.json\n"
             "of the results folder (the address only there, not in the CSVs). Needs a load tool (not python). The\n"
             "laptop's energy then no longer includes the tool; Tool CPU is the client's."),
    "SSH_KEY": dict(default="", check=lambda v: os.path.expanduser(v) if v else v, unit="key file, or empty",
        help="The SSH key for CLIENT. Empty = SSH's usual key (~/.ssh/config)."),
    "SERVER_HOST": dict(default="auto", check=lambda v: v, unit="address, or auto",
        help="The server's address as the client reaches it. auto = the address this machine has towards the client."),
    "LINK": dict(default="auto", check=_choice("auto", "ethernet", "thunderbolt", "wifi", "routed", "container"),
        help="The network between the two machines (written in the Link column of the CSV).",
        options={"auto": "found by the network check (recommended)",
                 "ethernet": "a cable; another value than the check finds only gives a warning",
                 "thunderbolt": "a USB-C/Thunderbolt cable between the two machines",
                 "wifi": "both on Wi-Fi (keep ENV_WIFI unchanged)",
                 "routed": "through a router or the internet (a cloud client)",
                 "container": "the pretend client machine on this laptop (client-box)"}),
    "METERS": dict(default="scaphandre psys", check=_meters, unit="meter names, a primary one first",
        help="The energy meters of every run (docs/DESIGN_PLUGINS.md 4.3), one plugin each in tools/plugins/meter/.\n"
             "The first is the primary meter: it fills the Container and Host Energy columns. Each other meter adds\n"
             "its own columns at the end of the CSV, so the meters can be compared run by run. What a meter needs and\n"
             "what happens when it fails: make help <meter>.",
        options=plugin_options("meter")),
    "TC66_PORT": dict(default="/dev/ttyACM0", check=lambda v: v, unit="serial port",
        help="Where the TC66 meter is plugged in (METERS with tc66)."),
    "SCAPH_STEP_MS": dict(default="500", check=_int(10), unit="milliseconds, 10 or more",
        help="How often Scaphandre reads the power. Smaller = more detail but Scaphandre itself uses more power."),

    # --- Phases around the load ---
    "IDLE_SECONDS": dict(default="0", check=_int(0), unit="seconds, 0 = off",
        help="Measure every server doing nothing for this long, right before its load. Gives its idle\n"
             "energy and power (Idle ... columns in the CSV). 0 = off, as in the published results.\n"
             "Adds this many seconds to every measurement."),
    "WARMUP_SECONDS": dict(default="0", check=_int(0), unit="seconds, 0 = off",
        help="Unmeasured traffic of the same kind as the load (HTTP requests or WebSocket echo messages)\n"
             "for this long after the server starts, so the measurement does not include its very first\n"
             "requests. The readiness check afterwards lets the CPU cool down again. 0 = off, as in the\n"
             "published results."),
}



# Settings that describe how the machine is prepared; the only ones a machine profile may contain
MACHINE_KEYS = [k for k in SCHEMA if k.startswith(("ENV_", "READY_"))] + [
    "ON_BATTERY", "SETTLE_SECONDS", "RESTING_MEASURE_SECONDS", "QUIET_ASK_SECONDS", "INVALID_RUN_RETRIES"]
PROFILES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "configs", "machine")
USE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "configs", "pieces")


class ConfigError(Exception):
    pass


def _read(text, allowed=None, where=""):
    """{key: (line, checked value)} of the keys set in `text`, and the errors."""
    seen = {}
    errors = []
    origin = ""                 # after a "# From ..." line of with_settings/with_profiles: where the values came from
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        m = re.match(r"# From (the command line|piece (\S+)) ", line)
        if m:
            origin = "SET" if m.group(1) == "the command line" else f"piece {m.group(2)}"
        if not line or line.startswith("#"):
            continue
        at = origin or f"line {n}"
        if "=" not in line:
            errors.append(f"{at}: expected KEY=VALUE, got '{raw}'")
            continue
        key, value = (x.strip() for x in line.split("=", 1))
        value = re.sub(r"\s+#.*$", "", value).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key not in SCHEMA:
            hint = difflib.get_close_matches(key, SCHEMA, n=1)
            errors.append(f"{where}{at}: unknown key '{key}'" + (f" (did you mean {hint[0]}?)" if hint else ""))
            continue
        if allowed is not None and key not in allowed:
            errors.append(f"{where}{at}: {key} is not a machine setting; put it in the measurement file")
            continue
        if key in seen:
            errors.append(f"{where}{at}: {key} is set twice (first on line {seen[key][0]})")
            continue
        try:
            seen[key] = (n, SCHEMA[key]["check"](value))
        except ValueError as e:
            errors.append(f"{where}{at}: {key}={value} {e}")
    return seen, errors


def parse(text, machine_text=""):
    """Return {key: checked value}: the defaults, then the machine profile `machine_text`, then
    the measurement file `text`. Raises ConfigError."""
    machine, errors = _read(machine_text, allowed=MACHINE_KEYS, where="machine profile ")
    seen, more = _read(text)
    errors += more
    cfg = {k: seen[k][1] if k in seen else machine[k][1] if k in machine else SCHEMA[k]["default"]
           for k in SCHEMA}
    if not errors and int(cfg["READY_MAX_WAIT_SECONDS"]) < int(cfg["READY_MIN_WAIT_SECONDS"]):
        errors.append("READY_MAX_WAIT_SECONDS must be at least READY_MIN_WAIT_SECONDS")
    if not errors and cfg["CLIENT"] == "ssh:user@address":
        errors.append("CLIENT is still the example address: give your client, e.g. "
                      "SET=\"CLIENT=ssh:you@192.168.1.20\"")
    if not errors and cfg["CLIENT"] != "local" and cfg["LOAD_TOOL"] == "python":
        tools = ", ".join(n for n in plugins.selectable("loadgen") if n != "python")
        errors.append(f"CLIENT={cfg['CLIENT']} needs a load tool (LOAD_TOOL={tools}): the python client runs "
                      "inside the measuring program on this machine")
    if errors:
        raise ConfigError("\n".join(errors))
    if cfg["SHUFFLE_SEED"] == "":
        cfg["SHUFFLE_SEED"] = str(secrets.randbelow(2**31))
    return cfg


def split_settings(text):
    """'METERS=scaphandre psys REPEATS=1' -> [("METERS", "scaphandre psys"), ("REPEATS", "1")]: a value runs until
    the next KEY= (so it may contain spaces). Raises ConfigError for text that is not KEY=VALUE."""
    text = text.strip()
    if not text:
        return []
    if not re.match(r"[A-Z][A-Z0-9_]*=", text):
        raise ConfigError(f"command-line settings must be KEY=VALUE, got '{text}'")
    parts = re.split(r"\s+(?=[A-Z][A-Z0-9_]*=)", text)
    return [tuple(x.strip() for x in p.split("=", 1)) for p in parts]


def with_settings(text, settings):
    """The file's text with command-line settings merged in: each one replaces the file's line for its key (or is
    added), marked as coming from the command line. Unknown keys are errors, as in the file."""
    pairs = split_settings(settings) if isinstance(settings, str) else list(settings)
    unknown = [k for k, _ in pairs if k not in SCHEMA]
    if unknown:
        hints = [difflib.get_close_matches(k, SCHEMA, n=1) for k in unknown]
        raise ConfigError("\n".join(f"command line: unknown key '{k}'" + (f" (did you mean {h[0]}?)" if h else "")
                                     for k, h in zip(unknown, hints)))
    keys = {k for k, _ in pairs}
    kept = [line for line in text.splitlines()
            if not (("=" in line) and not line.strip().startswith("#") and line.split("=", 1)[0].strip() in keys)]
    added = [f"{k}={v}" for k, v in pairs]
    return "\n".join(kept).rstrip("\n") + "\n# From the command line (SET=...), for this measurement:\n" + \
        "\n".join(added) + "\n"


def profile_names():
    """The pieces in configs/pieces/<kind>/ (USE), as kind/name: ["load/rate", "size/quick", ...]."""
    if not os.path.isdir(USE_DIR):
        return []
    out = []
    for kind in sorted(os.listdir(USE_DIR)):
        folder = os.path.join(USE_DIR, kind)
        if os.path.isdir(folder):
            out += [f"{kind}/{f[:-7]}" for f in sorted(os.listdir(folder)) if f.endswith(".config")]
    return out


def profile_full_name(name):
    """kind/name of a piece given as kind/name or, when only one kind has it, as its bare name; else unchanged."""
    if "/" in name or name.endswith(".config"):
        return name
    found = [n for n in profile_names() if n.split("/", 1)[1] == name]
    return found[0] if len(found) == 1 else name


def profile_file(name, config_path=""):
    if name.endswith(".config"):
        here = os.path.join(os.path.dirname(os.path.abspath(config_path or ".")), name)
        return here if os.path.isfile(here) else name
    return os.path.join(USE_DIR, f"{profile_full_name(name)}.config")


def read_profile(name, config_path=""):
    """{key: value} of one piece (USE). Raises ConfigError."""
    path = profile_file(name, config_path)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        names = profile_names()
        near = difflib.get_close_matches(name, names + [n.split("/", 1)[1] for n in names], n=1)
        raise ConfigError(f"USE: no piece '{name}'" + (f" (did you mean {near[0]}?)" if near else "")
                          + (f"; pieces: {', '.join(names)} (make profiles)" if names else ""))
    seen, errors = _read(text, where=f"profile {name}: ")
    bad = [k for k in seen if k in MACHINE_KEYS or k == "USE"]
    if bad:
        errors.append(f"piece {name}: {', '.join(bad)} cannot be in a piece (machine settings belong in a "
                      "MACHINE profile, configs/machine/; a piece uses no other pieces)")
    if errors:
        raise ConfigError("\n".join(errors))
    return {k: v for k, (_, v) in seen.items()}


def with_profiles(text, config_path=""):
    """The file's text with the settings of its pieces (USE) added for every key the file does not set itself;
    a later piece wins over an earlier one. Each added line says which piece it comes from."""
    seen, _ = _read(text)                      # the file's own errors are reported by parse()
    names = seen["USE"][1].split() if "USE" in seen else []
    if not names:
        return text
    winner = {}
    for name in names:
        for k, v in read_profile(name, config_path).items():
            winner[k] = (v, name)
    out = []
    for name in names:
        lines = [f"{k}={v}" for k, (v, who) in winner.items() if who == name and k not in seen]
        if lines:
            out += [f"# From piece {profile_full_name(name)} (USE):"] + lines
    return text.rstrip("\n") + "\n" + "\n".join(out) + "\n" if out else text


def profiles_text():
    """`make profiles`: every piece, its first comment line and its settings."""
    out = []
    for name in profile_names():
        with open(profile_file(name), encoding="utf-8") as fh:
            text = fh.read()
        about = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#") and ln.strip("# ")), "")
        settings = "  ".join(f"{k}={v}" for k, v in read_profile(name).items())
        out.append(f"{name:18s} {about}\n{'':18s} {settings}")
    return "\n".join(out) + "\n"


def machine_profile_rows():
    """[(name, what it is for)] of configs/machine/: the name and the first sentence of its description."""
    out = []
    for f in sorted(os.listdir(PROFILES_DIR)) if os.path.isdir(PROFILES_DIR) else []:
        if not f.endswith(".config"):
            continue
        with open(os.path.join(PROFILES_DIR, f), encoding="utf-8") as fh:
            lines = [ln.lstrip("#").strip() for ln in fh if ln.startswith("#")]
        text = " ".join(ln for ln in lines if ln and not ln.startswith("Profile:"))
        cut = re.search(r"\.(\s|$)", text)
        out.append((f[:-7], text[: cut.start() + 1] if cut else text))
    return out


# The kinds of pieces: the folders of configs/pieces/, in this order (any other folder comes after them)
PIECE_KINDS = {"load": "Load", "size": "Size", "meters": "Meters", "machines": "Machines"}


def piece_about(name):
    """What one piece is for: the first comment line of its file ("" when it has none or is not found)."""
    try:
        with open(profile_file(name), encoding="utf-8") as fh:
            return next((ln.lstrip("# ").strip() for ln in fh if ln.startswith("#") and ln.strip("# \n")), "")
    except OSError:
        return ""


def machine_about(name):
    """What one machine profile is for: the first sentence of its description."""
    return dict(machine_profile_rows()).get(name, "")


def profiles_rows():
    """[(kind, kind/name, what it is for, {key: value})] of every piece in configs/pieces/, grouped by kind."""
    out = []
    for name in profile_names():
        about = piece_about(name)
        kind = name.split("/", 1)[0]
        out.append((PIECE_KINDS.get(kind, kind.capitalize()), name, about, read_profile(name)))
    order = list(PIECE_KINDS.values())
    return sorted(out, key=lambda r: (order.index(r[0]) if r[0] in order else len(order), r[0], r[1]))


# Short names of the DOCS_LAYOUT sections, for make show
SECTION_NAMES = {"Readiness check before every run, and the conditions during its load": "Readiness",
                 "Machine settings": "Machine", "Load and energy measurement": "Load and meters",
                 "Client machine": "Client machine", "WebSocket workloads": "WebSocket",
                 "Echo workloads": "Echo"}


def explain(path, settings=""):
    """[(group, key, value, where it comes from)] of every setting the run would use: 'SET (command line)', 'file',
    'piece <name>', 'machine <name>' or 'default'. Raises ConfigError and OSError as load() does."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    pairs = split_settings(settings) if settings and settings.strip() else []
    from_set = {k for k, _ in pairs}
    file_seen, _ = _read(text)
    merged = with_settings(text, pairs) if pairs else text
    merged_seen, _ = _read(merged)
    pieces = merged_seen["USE"][1].split() if "USE" in merged_seen else []
    from_piece = {}
    for name in pieces:
        for k in read_profile(name, path):
            from_piece[k] = profile_full_name(name)
    cfg, machine_path = load(path, settings)
    machine_keys = {}
    if machine_path:
        try:
            with open(machine_path, encoding="utf-8") as fh:
                machine_keys, _ = _read(fh.read(), allowed=MACHINE_KEYS)
        except OSError:
            pass
    machine_name = os.path.basename(machine_path)[:-7] if machine_path.endswith(".config") else machine_path
    group_of, order = {}, []
    for title, keys in DOCS_LAYOUT:
        short = SECTION_NAMES.get(title.split(" (")[0], title.split(" (")[0])
        for k in keys:
            group_of[k] = short
            order.append(k)
    order += [k for k in SCHEMA if k not in order]
    rows = []
    for k in order:
        if k in from_set:
            where = "SET (command line)"
        elif k in file_seen:
            where = "file"
        elif k in from_piece:
            where = f"piece {from_piece[k]}"
        elif k in machine_keys:
            where = f"machine {machine_name}"
        else:
            where = "default"
        rows.append((group_of.get(k, "Other"), k, cfg[k], where))
    return rows


def machine_file(machine, config_path):
    """The profile file MACHINE refers to ("" for none). BENCH_MACHINE_FILE (set when resuming) wins:
    a resumed measurement uses the copy kept in its results folder."""
    override = os.environ.get("BENCH_MACHINE_FILE")
    if override:
        return override
    if machine == "none":
        return ""
    if machine.endswith(".config"):
        here = os.path.join(os.path.dirname(os.path.abspath(config_path)), machine)
        return here if os.path.isfile(here) else machine
    return os.path.join(PROFILES_DIR, f"{machine}.config")


def load(path, settings=""):
    """Read the measurement file at `path` (with command-line `settings` merged in) and its machine profile; returns
    (cfg, profile path)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if settings and settings.strip():
        text = with_settings(text, settings)
    text = with_profiles(text, path)
    seen, _ = _read(text)
    machine = seen["MACHINE"][1] if "MACHINE" in seen else SCHEMA["MACHINE"]["default"]
    profile = machine_file(machine, path)
    machine_text = ""
    if profile:
        try:
            with open(profile, encoding="utf-8") as fh:
                machine_text = fh.read()
        except OSError:
            names = sorted(f[:-7] for f in os.listdir(PROFILES_DIR) if f.endswith(".config")) \
                if os.path.isdir(PROFILES_DIR) else []
            raise ConfigError(f"MACHINE={machine}: no profile {profile}" +
                              (f" (profiles: {', '.join(names)})" if names else ""))
    return parse(text, machine_text), profile


# One line per setting, for the example files (the full text is in docs/CONFIG.md)
SHORT = {
    "USE": "ready-made pieces of settings, stacked in order (configs/pieces/, make profiles); this file wins",
    "MACHINE": "machine profile: " + " | ".join(machine_profiles()) + " (configs/machine/), a .config file, or none",
    "MEASURE": "kinds: " + " ".join(MEASUREMENT_KINDS),
    "SERVERS": "server folder names, or TYPE:IMAGE; empty = every server found",
    "VARIANTS": "also measure each server with these container settings, e.g. nobw:ERL_FLAGS=+sbwt none",
    "DEPLOY": "container | native | container native (each server both ways; native = no Docker)",
    "VARIANT_ORDER": "with VARIANTS: separate (one variant after the other, rotating) | mixed",
    "BENCHMARKS_DIR": "folder searched for servers; empty = benchmarks/",
    "REPEATS": "runs of every measurement (each repeat = one pass over all servers)",
    "SHUFFLE": "1 = shuffle the server order in every repeat, 0 = same order",
    "SHUFFLE_SEED": "number that decides the order; empty = random (saved, to rerun the same order)",
    "ENV_GOVERNOR": "CPU governor: performance | powersave | schedutil | ondemand | conservative | unchanged",
    "ENV_TURBO": "turbo boost: off | on | unchanged",
    "ENV_POWER_PROFILE": "firmware power profile: performance | balanced | low-power | unchanged",
    "ENV_PAUSE_TIMERS": "maintenance timers stopped while measuring: maintenance | none | names",
    "ENV_PAUSE_SERVICES": "background services stopped while measuring (names; protected ones refused; user:<name> = systemctl --user)",
    "ENV_CPU_SPEED": "fix every core at one speed: max | MHz | unchanged",
    "ENV_STOP_CONTAINERS": "1 = stop other Docker containers (restarted after), 0 = leave them",
    "ENV_KEEP_CONTAINERS": "containers to keep running anyway, comma-separated",
    "ENV_SCREEN_BRIGHTNESS": "screen brightness in % (1 = dimmest still on), or unchanged",
    "ENV_KEYBOARD_LIGHT": "keyboard light: off | unchanged",
    "ENV_TCP_TW_REUSE": "Linux tcp_tw_reuse: unchanged | 1 (many short connections into Docker) | 2 | 0",
    "ENV_WIFI": "Wi-Fi: off | unchanged (off cuts a remote SSH-over-Wi-Fi session, so it refuses then)",
    "ENV_BLUETOOTH": "Bluetooth: off | unchanged",
    "ENV_BATTERY_CHARGING": "battery charging while measuring: off (charger powers the laptop) | unchanged",
    "ENV_MIN_BATTERY_PERCENT": "do not start below this battery level (%), 0 = no check",
    "ON_BATTERY": "laptop on battery: wait | stop | ignore",
    "SETTLE_SECONDS": "seconds to let the machine settle after the settings are applied",
    "QUIET_ASK_SECONDS": "seconds to wait for you to close busy programs before it goes on; 0 = never ask",
    "RESTING_MEASURE_SECONDS": "seconds the resting temperature and CPU use are measured",
    "READY_CHECK_EVERY_SECONDS": "seconds between readiness checks",
    "READY_TEMP_REFERENCE_C": "reference temperature in C; empty = the measured resting temperature",
    "READY_TEMP_MARGIN_C": "ready when CPU temperature <= reference + this (C); empty = no check",
    "READY_CPU_BUSY_REFERENCE_PERCENT": "reference CPU use in %; empty = the measured resting use",
    "READY_CPU_BUSY_MARGIN_PERCENT": "ready when CPU use <= reference + this (%); empty = no check",
    "READY_NO_THROTTLING": "1 = not ready while the CPU throttles, 0 = ignore",
    "READY_CPU_SPEED": "not ready while the CPU is capped below its expected speed: auto | off | MHz",
    "READY_CONSECUTIVE_CHECKS": "checks that must pass in a row",
    "READY_MIN_WAIT_SECONDS": "always wait at least this long before a run",
    "READY_MAX_WAIT_SECONDS": "after this long not ready, READY_ON_TIMEOUT decides",
    "READY_ON_TIMEOUT": "still not ready: wait | stop | measure (and record why)",
    "INVALID_RUN_RETRIES": "measure a run again this many times when the conditions during its load broke a rule",
    "FAILURES_STOP_AFTER": "stop after this many failed measurements in a row (1 = first failure, 0 = never)",
    "RAW_DATA": "Scaphandre's raw power logs: keep | delete",
    "NATIVE_COPIES": "native-mode copies at the end of a run: prune (stale ones) | keep | delete",
    "HTTP_REQUESTS": "HTTP load levels (request counts)",
    "WS_BURST_CLIENTS": "burst test: client counts",
    "WS_BURST_SIZES_KB": "burst test: message sizes (KB)",
    "WS_BURST_BURSTS": "burst test: bursts per client",
    "WS_BURST_INTERVAL_SECONDS": "pause between bursts (s); 0 = back to back",
    "WS_STREAM_CLIENTS": "stream test: client counts",
    "WS_STREAM_SIZES_KB": "stream test: message sizes (KB)",
    "WS_STREAM_RATE_PER_SECOND": "stream test: messages per second per client",
    "WS_STREAM_DURATION_SECONDS": "stream test: seconds each client sends",
    "WS_CONCURRENCY_CLIENTS": "concurrency test: client counts",
    "WS_CONCURRENCY_SIZE_KB": "concurrency test: message size (KB)",
    "WS_PAYLOAD_CLIENTS": "payload test: client count",
    "WS_PAYLOAD_SIZES_KB": "payload test: message sizes (KB)",
    "ECHO_CONNECT_CLIENTS": "echo connect test (one message per connection, spaced): client counts; empty = none",
    "ECHO_CONNECT_SPACING_SECONDS": "echo connect test: seconds between client starts (0.1 = the paper's sleep)",
    "ECHO_NOSLEEP_CLIENTS": "echo nosleep test (connect, all clients at once): client counts; empty = none",
    "ECHO_NOSLEEP_ROUNDS": "echo nosleep test: rounds of all clients, one after the other, per measurement",
    "ECHO_BURST_CLIENTS": "echo burst test: client counts; empty = none",
    "ECHO_BURST_MESSAGES": "echo burst test: messages per client",
    "ECHO_STREAM_CLIENTS": "echo stream test: client counts; empty = none",
    "ECHO_STREAM_RATE_PER_SECOND": "echo stream test: messages per second per client",
    "ECHO_STREAM_DURATION_SECONDS": "echo stream test: seconds each client sends",
    "ECHO_SIZES_BYTES": "echo tests: message sizes (bytes)",
    "HTTP_MAX_WORKERS": "parallel HTTP requests (threads), or system",
    "HTTP_CONNECTION": "reuse = one kept-alive connection per worker, per-request = a new one each time",
    "LOAD_TOOL": "what sends the HTTP load: " + " | ".join(plugins.selectable("loadgen")),
    "HTTP_RATES": "a load tool's levels (requests per second)",
    "HTTP_SECONDS": "a load tool's seconds per level",
    "HTTP_CONNECTIONS": "a load tool's connections",
    "CLIENT": "where the load tool runs: local | ssh:user@address",
    "SSH_KEY": "SSH key for CLIENT; empty = the usual one",
    "SERVER_HOST": "the server's address as the client reaches it; auto = found",
    "LINK": "network between the machines: auto | ethernet | thunderbolt | wifi | routed | container",
    "METERS": "energy meters of every run, a primary one first: " + " ".join(
        c.key if c.primary else f"[{c.key}]"
        for c in sorted((c for c in plugins.catalog("meter") if c.selectable), key=lambda c: not c.primary)),
    "TC66_PORT": "serial port of the TC66 meter (METERS with tc66)",
    "SCAPH_STEP_MS": "Scaphandre sampling step (ms)",
    "IDLE_SECONDS": "measure each server idle this long before its load; 0 = off",
    "WARMUP_SECONDS": "unmeasured traffic this long after the server starts; 0 = off",
}

# The example measurement file; machine settings live in the profiles (configs/machine/)
EXAMPLE_LAYOUT = [
    ("Machine profile and pieces", ["USE", "MACHINE"]),
    ("What to measure", ["MEASURE", "SERVERS", "VARIANTS", "VARIANT_ORDER", "DEPLOY", "BENCHMARKS_DIR"]),
    ("How much", ["REPEATS", "HTTP_REQUESTS", "IDLE_SECONDS", "WARMUP_SECONDS"]),
    ("Failures and raw data", ["FAILURES_STOP_AFTER", "RAW_DATA", "NATIVE_COPIES"]),
    ("Order of the runs", ["SHUFFLE", "SHUFFLE_SEED"]),
    ("Load and energy measurement", ["HTTP_MAX_WORKERS", "HTTP_CONNECTION", "LOAD_TOOL", "HTTP_RATES", "HTTP_SECONDS",
                                     "HTTP_CONNECTIONS", "METERS", "TC66_PORT", "SCAPH_STEP_MS"]),
    ("Client machine (where the load tool runs)", ["CLIENT", "SSH_KEY", "SERVER_HOST", "LINK"]),
    ("WebSocket workloads (full runs; --quick and --super-quick keep their short lists)",
     ["WS_BURST_CLIENTS", "WS_BURST_SIZES_KB", "WS_BURST_BURSTS", "WS_BURST_INTERVAL_SECONDS",
      "WS_STREAM_CLIENTS", "WS_STREAM_SIZES_KB", "WS_STREAM_RATE_PER_SECOND", "WS_STREAM_DURATION_SECONDS",
      "WS_CONCURRENCY_CLIENTS", "WS_CONCURRENCY_SIZE_KB", "WS_PAYLOAD_CLIENTS", "WS_PAYLOAD_SIZES_KB"]),
    ("Echo workloads (TCP echo servers; --super-quick keeps one short test each)",
     ["ECHO_CONNECT_CLIENTS", "ECHO_CONNECT_SPACING_SECONDS", "ECHO_NOSLEEP_CLIENTS", "ECHO_NOSLEEP_ROUNDS",
      "ECHO_BURST_CLIENTS", "ECHO_BURST_MESSAGES",
      "ECHO_STREAM_CLIENTS", "ECHO_STREAM_RATE_PER_SECOND", "ECHO_STREAM_DURATION_SECONDS", "ECHO_SIZES_BYTES"]),
]

# docs/CONFIG.md: every setting, the machine ones grouped as in the profiles
DOCS_LAYOUT = EXAMPLE_LAYOUT[:2] + [
    ("Machine settings (configs/machine/ profiles)",
     ["ENV_GOVERNOR", "ENV_TURBO", "ENV_CPU_SPEED", "ENV_POWER_PROFILE", "ENV_PAUSE_TIMERS", "ENV_PAUSE_SERVICES",
      "ENV_STOP_CONTAINERS", "ENV_KEEP_CONTAINERS", "ENV_SCREEN_BRIGHTNESS",
      "ENV_KEYBOARD_LIGHT", "ENV_WIFI", "ENV_BLUETOOTH", "ENV_TCP_TW_REUSE", "ENV_BATTERY_CHARGING",
      "ENV_MIN_BATTERY_PERCENT", "ON_BATTERY", "SETTLE_SECONDS", "RESTING_MEASURE_SECONDS", "QUIET_ASK_SECONDS"]),
    ("Readiness check before every run, and the conditions during its load (configs/machine/ profiles)",
     ["READY_CHECK_EVERY_SECONDS", "READY_TEMP_REFERENCE_C", "READY_TEMP_MARGIN_C",
      "READY_CPU_BUSY_REFERENCE_PERCENT", "READY_CPU_BUSY_MARGIN_PERCENT", "READY_NO_THROTTLING", "READY_CPU_SPEED",
      "READY_CONSECUTIVE_CHECKS", "READY_MIN_WAIT_SECONDS", "READY_MAX_WAIT_SECONDS", "READY_ON_TIMEOUT",
      "INVALID_RUN_RETRIES"]),
] + EXAMPLE_LAYOUT[2:]


def example():
    out = ["# Measurement file:  make run CONFIG=bench.config",
           "# Every line is optional; the value shown is the default. Every setting is explained in",
           "# docs/CONFIG.md. The machine settings (CPU, turbo, screen, radios, readiness check) come from",
           "# the MACHINE profile; any of them written here overrides the profile for this measurement.", ""]
    for title, keys in EXAMPLE_LAYOUT:
        out += [f"# ===== {title} ====="]
        for key in keys:
            out += [f"# {SHORT[key]}", f"{key}={SCHEMA[key]['default']}"]
        out.append("")
    return "\n".join(out).rstrip()


def docs():
    out = ["# Benchmark configuration", "",
           "<!-- Generated by: python3 tools/bench_config.py --docs > docs/CONFIG.md (do not edit by hand) -->", "",
           "A measurement is described by a short **measurement file** (`make run CONFIG=my.config`) that names a "
           "**machine profile**:", "",
           "```", "MACHINE=minimal", "MEASURE=static", "HTTP_REQUESTS=1000 20000 80000", "```", "",
           "Values come from the built-in defaults, then the machine profile (`configs/machine/<name>.config`), "
           "then the measurement file, which can override any setting. Every value actually used is written to "
           "`bench.config.resolved` in the results folder.", "",
           "Settings given on the command line win over the file, for that run only, and are checked the same way: "
           "`make run CONFIG=my.config SET=\"REPEATS=1 METERS=scaphandre psys tc66\"` (a value runs until the next "
           "`KEY=`, so it may contain spaces). The run keeps the file with them merged in, marked, as its "
           "`bench.config`, so `make resume` continues with them.", "",
           "| Profile | For |", "|---|---|",
           "| `minimal` | A machine you control, left alone while it measures: CPU at a fixed speed, turbo off, other "
           "containers stopped, screen at 1%, keyboard light, Wi-Fi and Bluetooth off |",
           "| `tolerable` | As minimal, but Wi-Fi stays on (reached over the network, or must stay online) |",
           "| `remote` | A machine you control over SSH (desktop, lab or university server): CPU fixed, turbo off, "
           "other containers stopped, nothing that could cut the connection; stops cleanly (resumable) after "
           "15 minutes without calm |",
           "| `cloud` | A rented machine: CPU settings where the provider allows them; shared hardware, so it "
           "measures after 10 minutes without calm and records why. Needs visible RAPL energy counters "
           "(bare-metal instances); the measurement stops at the start without them |",
           "| `untouched` | A machine you must not change (shared with others, or no rights): nothing is changed; "
           "if it never becomes calm, it measures anyway and records why |", "",
           "Ready-made pieces of the other settings (USE, configs/pieces/<kind>/) stack on top of each other; the file "
           "wins over every piece and SET over all. No config file is needed: `make run USE=\"load/rate "
           "size/quick\" SET=\"SERVERS=st-erlang-pure-29-1-1 METERS=scaphandre psys\"`. "
           "`make show` with the same USE and SET prints the "
           "settings without measuring, ready to save as a campaign file; `make profiles` lists the pieces:", "",
           "| Piece | For | Settings |", "|---|---|---|"]
    for name in profile_names():
        with open(profile_file(name), encoding="utf-8") as fh:
            about = next((ln.lstrip("# ").strip() for ln in fh if ln.startswith("#") and ln.strip("# \n")), "")
        out.append(f"| `{name}` | {about} | " + ", ".join(f"`{k}={v}`" for k, v in read_profile(name).items()) + " |")
    out.append("")
    for title, keys in DOCS_LAYOUT:
        out += [f"## {title}", ""]
        for key in keys:
            spec = SCHEMA[key]
            out += [f"### `{key}`", "", f"Default: `{spec['default'] or '(empty)'}`", ""]
            out += [" ".join(spec["help"].split("\n")), ""]
            if "options" in spec:
                out += ["| Option | Meaning |", "|---|---|"]
                out += [f"| `{o}` | {' '.join(m.replace('#', '').split())} |" for o, m in spec["options"].items()]
                out.append("")
            else:
                out += [f"Unit: {spec['unit']}", ""]
    return "\n".join(out).rstrip() + "\n"


def main():
    settings = ""
    if "--set" in sys.argv:                   # --set "KEY=VALUE ..." (may be given more than once)
        args, i = [], 1
        while i < len(sys.argv):
            if sys.argv[i] == "--set" and i + 1 < len(sys.argv):
                settings += " " + sys.argv[i + 1]
                i += 2
            else:
                args.append(sys.argv[i])
                i += 1
        sys.argv = [sys.argv[0]] + args
    if len(sys.argv) == 3 and sys.argv[1] == "--merge":
        try:
            with open(sys.argv[2], encoding="utf-8") as fh:
                text = with_settings(fh.read(), settings) if settings.strip() else fh.read()
            print(with_profiles(text, sys.argv[2]), end="")
        except ConfigError as e:
            sys.exit(f"Config: {e}")
        return
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if sys.argv[1] == "--profiles":
        try:
            print(profiles_text(), end="")
        except ConfigError as e:
            sys.exit(f"Profiles: {e}")
        return
    if sys.argv[1] == "--example":
        print(example())
        return
    if sys.argv[1] == "--docs":
        print(docs(), end="")
        return
    try:
        cfg, profile = load(sys.argv[1], settings)
    except OSError as e:
        sys.exit(f"Config: cannot read {sys.argv[1]}: {e}")
    except ConfigError as e:
        sys.exit(f"Config {sys.argv[1]} is invalid:\n{e}")
    for k, v in cfg.items():
        print(f"CFG_{k}={shlex.quote(v)}")
    print(f"BENCH_MACHINE_FILE={shlex.quote(profile)}")


if __name__ == "__main__":
    main()
