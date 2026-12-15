"""The topics of `make help <topic>`: what each one is about, how to use it, with examples.

Only the words that are not written anywhere else live here. The plugins of a topic come from their own files
(tools/plugins, catalog()), the settings from their own help (bench_config.SCHEMA), the pieces and machine profiles
from configs/. So a new plugin, setting or piece shows up in the help by itself, and the help never disagrees with the
code (tests check that every topic, plugin kind and setting is reachable).
"""
import difflib

# key: title, aliases, intro, plugin kind, settings, steps, examples, notes, see
TOPICS = {
    "map": dict(
        title="How it all fits together",
        aliases=("overview", "structure", "how", "framework", "flow", "folders"),
        intro="What you give, what happens in a measurement, and what you get. On the right of each line: the "
              "help that explains it.",
        # (depth, text, help): depth 0 = what you give / get, 1 = the machine, 2 = every run; {kind} = its plugins
        flow=((0, "campaign file (CONFIG) ─┐", "make help measure"),
              (0, "pieces (USE)            ├─► the settings", "make help pieces"),
              (0, "changes (SET)          ─┘", "make show"),
              (0, "machine profile (MACHINE) ─► the machine made quiet", "make help machine"),
              (1, "for every server × level × repeat:", "make help measure"),
              (2, "start the server: {deploy}", "make help deploy"),
              (2, "wait until the machine is calm", "make help running"),
              (2, "send the load: {loadgen}", "make help load"),
              (2, "  from this machine, or a second one over SSH", "make help ssh"),
              (2, "measure the energy: {meter}", "make help meters"),
              (2, "stop the server, write one CSV row", ""),
              (0, "the machine put back ─► results/<time>/", "make help results")),
        # (folder, what is in it, help)
        folders=(("campaigns/", "measurement files: ready ones, and yours", "make new"),
                 ("configs/machine/", "machine profiles: how quiet the machine is made", "make help machine"),
                 ("configs/pieces/", "ready-made pieces of settings, by kind: {pieces}", "make help pieces"),
                 ("benchmarks/", "the servers, by kind: {benchmarks}", "make help measure"),
                 ("tools/plugins/", "the plugins, by kind: {kinds}", "make help <plugin>"),
                 ("results/", "one folder per measurement", "make help results")),
        notes=("A new server, piece, machine profile or plugin is one new file or folder; the help finds it by "
               "itself. make new-plugin KIND=<kind> NAME=<name> writes a plugin file ready to fill in.",
               "make new builds a measurement file of your own, step by step."),
        see=("start", "pieces")),
    "start": dict(
        title="First steps",
        aliases=("first", "begin", "quickstart", "new"),
        intro="Set up once, try a short measurement, read its results, then measure a whole campaign.",
        steps=("make help  how it all fits together: the steps of a measurement, where things live, the commands",
               "make init  sets up the Python environment, builds the server images and checks the machine",
               "make doctor  whether this machine is ready, with what to fix (CONFIG, USE, SET as make run)",
               "make run USE=size/quick SET=\"SERVERS=st-erlang-pure-29-1-1\"  a first measurement of a few minutes",
               "Read the table at the end; the files are in results/<time>/ (make help results)",
               "make run CONFIG=campaigns/paper/static.config  a whole campaign (campaigns/README.md); "
               "make new builds one of your own"),
        see=("measure", "pieces", "running")),
    "measure": dict(
        title="What to measure: workloads and servers",
        aliases=("what", "servers", "workload", "workloads", "kinds"),
        intro="A measurement starts each server, gives it one kind of load (a workload) at a few levels, and "
              "measures the energy of the machine and the server's share of it. Servers are the folders in "
              "benchmarks/<kind>/ (each has a Dockerfile); their names start with the kind: st- static, dy- dynamic, "
              "ws- WebSocket, echo- TCP echo.",
        kind="workload",
        settings=("MEASURE", "SERVERS", "VARIANTS", "REPEATS", "HTTP_REQUESTS"),
        examples=(("make run USE=size/quick SET=\"MEASURE=static SERVERS=st-erlang-pure-29-1-1\"",
                   "one static server, a quick try"),
                  ("make run CONFIG=<file> SET=\"REPEATS=5\"", "five repeats, as the papers")),
        see=("load", "deploy", "meters")),
    "load": dict(
        title="The load: what sends the requests",
        aliases=("loadgen", "load-tool", "load-tools", "tool", "tools", "rate", "rates"),
        intro="Two ways to load a server. A fixed number of requests per level, sent as fast as possible "
              "(python, as in the published papers). Or a fixed rate for a fixed time from a load tool, the "
              "recommended way: the same work for every server, and latency on top. The load tools are pinned "
              "binaries, installed once with experiments/load-tools/install.sh.",
        kind="loadgen",
        settings=("LOAD_TOOL", "HTTP_RATES", "HTTP_SECONDS", "HTTP_CONNECTIONS", "HTTP_REQUESTS", "HTTP_MAX_WORKERS"),
        examples=(("make run CONFIG=<file> USE=load/rate", "1000, 5000, 10000 requests per second from oha"),
                  ("make run CONFIG=<file> SET=\"LOAD_TOOL=k6 HTTP_RATES=2000 HTTP_SECONDS=30\"",
                   "another tool, rate and length")),
        see=("ssh", "meters")),
    "meters": dict(
        title="Meters: how the energy is measured",
        aliases=("meter", "energy", "power"),
        intro="Every run is measured by a primary meter (Scaphandre): the whole machine (Host Energy) and the "
              "server's share of it (Container Energy). Other meters run next to it and add their own columns, so "
              "the meters can be compared run by run.",
        kind="meter",
        settings=("METERS", "TC66_PORT", "SCAPH_STEP_MS"),
        examples=(("make run CONFIG=<file> SET=\"METERS=scaphandre psys tc66\"", "every meter (TC66 plugged in)"),
                  ("make run CONFIG=<file> SET=\"METERS=scaphandre\"", "Scaphandre alone")),
        see=("load", "results")),
    "ssh": dict(
        title="A second machine over SSH (the client)",
        aliases=("client", "clients", "machines", "two-machines", "second", "remote-client", "network"),
        intro="By default the load tool runs on the measured machine, so its own work is in the energy. A second "
              "machine, the client, takes it out: the load comes over the network and only the server's machine is "
              "measured.",
        kind="client",
        settings=("CLIENT", "SSH_KEY", "SERVER_HOST", "LINK"),
        steps=("On the client: an SSH server and Python 3 (Debian/Ubuntu: sudo apt install openssh-server python3)",
               "Here, once: ssh-keygen, then ssh-copy-id you@client  (a login with a key, no password)",
               "Check it: ssh -o BatchMode=yes you@client true  (no question asked = ready)",
               "Measure with a load tool: make run CONFIG=<file> USE=load/rate SET=\"CLIENT=ssh:you@client\"",
               "Before the first run the framework checks the network (link, delay, speed), copies its pinned tools to "
               "the client and checks the tool starts there; all of it goes into network.json of the results folder"),
        notes=("No second machine yet: experiments/load-tools/client-box/box.sh up starts a pretend one in a "
               "container (its CPU still counts here, so it only tests the set-up).",
               "Native servers (DEPLOY=native) behind a firewall: allow the client to the server's port.",
               "This machine reached over SSH too: start long runs inside tmux (make help running)."),
        see=("load", "machine", "running")),
    "deploy": dict(
        title="Deploy: where the server runs",
        aliases=("docker", "where"),
        intro="Each server runs in its Docker container, or as the same program without Docker (native, measured "
              "as <server>-native), or both ways one after the other.",
        kind="deploy",
        settings=("DEPLOY", "NATIVE_COPIES"),
        examples=(("make run CONFIG=<file> SET=\"DEPLOY=container native\"", "every server both ways"),),
        see=("measure",)),
    "machine": dict(
        title="The machine: settings and readiness",
        aliases=("profile", "machines-profile", "env", "settings-machine", "readiness", "ready", "cpu", "battery"),
        intro="A machine profile (MACHINE=) says how the machine is prepared before measuring (CPU speed, turbo, "
              "screen, radios, other containers) and when it is ready for the next run (temperature, CPU use, CPU "
              "speed). Everything changed is put back at the end. make show lists every value it sets.",
        settings=("MACHINE", "ENV_CPU_SPEED", "ENV_TURBO", "ENV_BATTERY_CHARGING", "READY_TEMP_MARGIN_C",
                  "READY_CPU_SPEED", "READY_ON_TIMEOUT"),
        examples=(("make run CONFIG=<file> SET=\"MACHINE=untouched\"", "change nothing on this machine"),
                  ("make show CONFIG=<file>", "every machine setting, and where it comes from")),
        machine_profiles=True,
        see=("running", "ssh")),
    "pieces": dict(
        title="Pieces: ready-made settings (USE)",
        aliases=("use", "profiles", "piece", "presets"),
        intro="A piece is a few settings with one purpose, kept under a name in configs/pieces/<kind>/. Stack them "
              "with USE=\"a b\": a later piece wins over an earlier one, the config file over every piece, and SET "
              "over all. Single settings need no piece: give them with SET.",
        settings=("USE",),
        steps=("make profiles  lists the machine profiles and the pieces",
               "make show USE=\"load/rate size/quick\"  every setting it gives, and where it comes from",
               "make show ... SAVE=campaigns/mine.config  keeps that as a campaign file of your own",
               "make new  the same step by step: start from a ready file or pieces, change, check, save",
               "A piece of your own: a file configs/pieces/<kind>/<name>.config whose first line is a comment saying "
               "what it is for"),
        pieces=True,
        see=("machine", "start")),
    "running": dict(
        title="While it runs: watch, stop, resume",
        aliases=("watch", "status", "stop", "resume", "ctrl-c", "tmux", "log", "progress"),
        intro="A run shows one row per finished measurement and a footer with the progress; every detail goes to "
              "its log (logs/run_<time>.log). Machine settings are put back however it ends.",
        steps=("make watch  the same view from any other terminal or over SSH (Ctrl-C there closes only the view)",
               "make status  one look: running, finished or stopped",
               "Ctrl-C  asks first: y stops (finished measurements are kept), anything else goes on",
               "make resume  continues the newest stopped measurement (or RESUME=results/<folder>)",
               "Over SSH: tmux new -s bench, start the run, Ctrl-B then D to leave it; tmux attach -t bench to "
               "come back. A dropped connection then does not stop the run"),
        see=("results",)),
    "results": dict(
        title="Results: the files and how to compare",
        aliases=("output", "csv", "compare", "files", "index", "reproduce"),
        intro="Each measurement is one folder results/<time>/: a CSV per server and kind (one row per run), "
              "summary.csv with the median and spread of the repeats, metadata.json (the machine and software), "
              "bench.config (every setting used), failures.csv when something failed, and the raw meter logs.",
        steps=("make index  every results folder, with its state",
               "make compare A=results/<older> B=results/<newer>  server by server",
               "make reproduce FROM=results/<folder>  the same measurement again, in a new folder",
               "make graph  the graph window"),
        notes=("Raw logs and metadata.json describe your machine: look before you share a results folder.",),
        see=("running", "meters")),
}


# make help (no topic): the main commands, by what you want to do; (command, what it does)
COMMANDS = (
    ("Start here", (("make init", "set up once: Python, server images, checks"),
                    ("make doctor [CONFIG=<file>]", "is this machine ready? what to fix, if not"),
                    ("make run USE=size/quick SET=SERVERS=x", "a first short measurement (minutes)"),
                    ("make new", "build a measurement file of your own, step by step"))),
    ("Measure", (("make run CONFIG=<file>", "measure a campaign (campaigns/)"),
                 ("make run ... USE=\"a b\" SET=\"K=V\"", "add ready-made pieces, change settings"),
                 ("make show CONFIG=<file> ...", "the settings it would use, and where each comes from"),
                 ("make profiles", "the machine profiles and ready-made pieces"),
                 ("make resume [RESUME=results/<f>]", "continue a stopped measurement"),
                 ("make reproduce FROM=results/<f>", "measure an earlier one again"))),
    ("While it runs", (("make watch", "the live view (any terminal, also over SSH)"),
                       ("make status", "one look at the progress"),
                       ("Ctrl-C", "asks first; y stops and puts the machine settings back"))),
    ("Results", (("make index", "every measurement in results/"),
                 ("make compare A=<folder> B=<folder>", "two measurements side by side, server by server"),
                 ("make graph", "the graph window"))),
    ("Servers and upkeep", (("make build", "build every server image"),
                            ("make test", "build, then check every server answers"),
                            ("make tidy", "free disk space (asks first)"),
                            ("make check", "the framework's own tests (measures nothing)"))),
)

# make help-all: every command with a ## description in the Makefile, in these groups; a command in no group is
# listed under "Other", so a new one is never hidden.
ALL_GROUPS = (
    ("Start and check", ("help", "help-all", "init", "doctor", "new", "setup", "install", "check-tools", "check-env")),
    ("Measure", ("run", "show", "profiles", "resume", "reproduce")),
    ("While it runs", ("watch", "status")),
    ("Results", ("index", "compare", "graph")),
    ("Servers", ("build", "test", "check-health", "clean-port")),
    ("The framework itself", ("check", "new-plugin")),
    ("Disk space and cleaning", ("tidy", "clean-results", "clean-build", "clean-env", "clean-all", "clean-repo",
                                 "clean-benchmarks", "clean-nuclear")),
    ("Older commands (still work; the ones above are the current way)",
     ("run-single", "run-single-super-quick", "run-all", "build-test-run", "clean-build-run", "clean-all-build-run",
      "gui")),
)


def all_names():
    """Every word that opens a topic: the topic names and their aliases."""
    out = {}
    for key, t in TOPICS.items():
        out[key] = key
        for a in t.get("aliases", ()):
            out[a] = key
    return out


def find(word):
    """('topic', key) | ('setting', KEY) | ('plugin', (kind, name)) | ('unknown', [close words])."""
    import bench_config
    import plugins
    w = (word or "").strip()
    names = all_names()
    if w.isupper() and w in bench_config.SCHEMA:            # METERS: the setting, meters: the topic
        return "setting", w
    if w.lower() in names:
        return "topic", names[w.lower()]
    if w.upper() in bench_config.SCHEMA:
        return "setting", w.upper()
    for kind in plugins.KINDS:
        for card in plugins.catalog(kind):
            if card.key == w.lower():
                return "plugin", (kind, card.key)
    words = list(names) + list(bench_config.SCHEMA) + [c.key for k in plugins.KINDS for c in plugins.catalog(k)]
    by_lower = {x.lower(): x for x in words}
    return "unknown", [by_lower[x] for x in difflib.get_close_matches(w.lower(), list(by_lower), n=3, cutoff=0.6)]


def topic_of_setting(key):
    """The topic a setting is explained in, or None."""
    for name, t in TOPICS.items():
        if key in t.get("settings", ()):
            return name
    import plugins
    for kind in plugins.KINDS:
        for card in plugins.catalog(kind):
            if key in card.settings:
                return topic_of_kind(kind)
    return None


def topic_of_kind(kind):
    for name, t in TOPICS.items():
        if t.get("kind") == kind:
            return name
    return None
