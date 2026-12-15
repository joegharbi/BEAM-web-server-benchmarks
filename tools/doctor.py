#!/usr/bin/env python3
"""make doctor: is this machine ready for this measurement? Read only: it changes nothing.

    python3 tools/doctor.py [CONFIG] [--set "KEY=VALUE ..."]

Checks the settings, the machine (Docker, sudo, disk, charger, busy programs, the server images) and every plugin the settings
choose: each plugin says itself what it needs (its class method check(), tools/plugins/__init__.py), so a new
plugin brings its own check. Every problem comes with what to do. Exit 1 when something would stop the run.
"""
import argparse
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bench_config  # noqa: E402
import plugins  # noqa: E402
import readiness  # noqa: E402
import ui  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIN_FREE_GB = float(os.environ.get("BENCH_MIN_FREE_GB", "2"))   # as run_benchmarks.sh: below it a run stops
WARN_FREE_GB = 10


def _run(cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def machine_checks(cfg):
    """[(state, what, fix)] of the machine itself."""
    out = []
    venv = os.path.join(ROOT, "srv", "bin", "python3")
    out.append(("ok", "Python environment (srv/)", "") if os.path.exists(venv)
               else ("fail", "no Python environment (srv/)", "make setup"))

    if not shutil.which("docker"):
        out.append(("fail", "Docker is not installed", "sudo apt install docker.io"))
    else:
        r = _run(["docker", "info", "--format", "{{.ServerVersion}}"])
        err = (r.stderr if r else "").lower()
        if r is not None and r.returncode == 0:
            out.append(("ok", f"Docker {r.stdout.strip()} is running", ""))
        elif "permission denied" in err:
            out.append(("fail", "Docker refuses this user", "sudo usermod -aG docker $USER, then log in again"))
        else:
            out.append(("fail", "Docker is not running", "sudo systemctl start docker"))

    r = _run(["sudo", "-n", "true"], timeout=5)
    out.append(("ok", "sudo works without asking", "") if r is not None and r.returncode == 0 else
               ("ok", "sudo will ask for your password once, when the run starts", ""))

    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    free = shutil.disk_usage(os.path.join(ROOT, "results")).free / 1e9
    if free < MIN_FREE_GB:
        out.append(("fail", f"only {free:.1f} GB free on the disk (a run stops below {MIN_FREE_GB:g} GB)", "make tidy"))
    elif free < WARN_FREE_GB:
        out.append(("warn", f"{free:.1f} GB free on the disk; a long run keeps raw data (~45 KB per second)",
                    "make tidy, or RAW_DATA=delete"))
    else:
        out.append(("ok", f"{free:.0f} GB free on the disk", ""))

    supplies = [p for p in os.listdir("/sys/class/power_supply") if os.path.exists(
        f"/sys/class/power_supply/{p}/online")] if os.path.isdir("/sys/class/power_supply") else []
    online = []
    for p in supplies:
        try:
            with open(f"/sys/class/power_supply/{p}/online") as fh:
                online.append(fh.read().strip() == "1")
        except OSError:
            pass
    if online and not any(online):
        wait = cfg.get("ON_BATTERY") == "wait"
        out.append(("warn", "on battery" + (": the run will wait until the charger is plugged in" if wait else ""),
                    "plug in the charger"))
    elif online:
        out.append(("ok", "the charger is plugged in", ""))
    out += quiet_check(float(os.environ.get("BENCH_DOCTOR_QUIET_SECONDS", "3")))
    return out


def quiet_check(seconds=3.0):
    """[(state, what, fix)]: which programs use CPU right now (a run measures the machine at rest and asks you to
    close them); the desktop and the terminal are named as information, as nobody can close them."""
    import time
    before, t0 = readiness.process_cpu_ticks(), time.monotonic()
    time.sleep(seconds)
    busy = [(n, p) for n, p in readiness.busy_programs(before, readiness.process_cpu_ticks(), time.monotonic() - t0,
                                                       skip={os.getpid()}) if p > readiness.QUIET_LIMIT_PERCENT]
    close, desktop = readiness.split_desktop(busy)
    named = lambda rows: ", ".join(f"{n} {p:g}%" for n, p in rows[:5]) + (f" and {len(rows) - 5} more"
                                                                        if len(rows) > 5 else "")
    out = []
    if close:
        out.append(("warn", f"busy right now (% of one core): {named(close)}",
                    "close them before a measurement you publish; the run asks again at rest"))
    else:
        out.append(("ok", f"no other program is busy (looked for {seconds:g} s)", ""))
    if desktop:
        out.append(("info", f"the desktop and terminal, always running: {named(desktop)}", ""))
    return out


def server_checks(cfg, docker_ok):
    """The server images the settings measure: built or not."""
    kinds = cfg["MEASURE"].split()
    wanted = [s.split(":", 1)[-1] for s in cfg["SERVERS"].split()] or bench_config.servers_for(kinds)
    if not wanted:
        return [("fail", f"no servers for {' '.join(kinds)} in benchmarks/", "make help measure")]
    known = bench_config.servers_for(bench_config.MEASUREMENT_KINDS)
    unknown = [s for s in cfg["SERVERS"].split() if ":" not in s and s not in known]
    if unknown:                                        # a typo, not an unbuilt image (TYPE:IMAGE has no folder)
        import difflib
        near = [m for u in unknown for m in difflib.get_close_matches(u, known, n=1)]
        return [("fail", f"no server folder named {' '.join(unknown)} in benchmarks/"
                         + (f"; did you mean {' '.join(near)}?" if near else ""), "make new lists them")]
    if not docker_ok:
        return [("warn", f"{len(wanted)} servers; their images cannot be checked without Docker", "")]
    r = _run(["docker", "image", "ls", "--format", "{{.Repository}}"])
    built = set(r.stdout.split()) if r is not None and r.returncode == 0 else set()
    missing = [s for s in wanted if s not in built]
    if missing:
        shown = " ".join(missing[:4]) + (f" and {len(missing) - 4} more" if len(missing) > 4 else "")
        return [("fail", f"{len(missing)} of {len(wanted)} server images are not built: {shown}", "make build")]
    return [("ok", f"all {len(wanted)} server images are built", "")]


def chosen_plugins(cfg):
    """[(kind, name, why)] of the plugins these settings use, in the order of a run."""
    out = [("deploy", d, "DEPLOY") for d in cfg["DEPLOY"].split()]
    client = cfg["CLIENT"].split(":", 1)[0]
    out.append(("client", client, "CLIENT"))
    if client == "local" and any(k in ("static", "dynamic") for k in cfg["MEASURE"].split()):
        out.append(("loadgen", cfg["LOAD_TOOL"], "LOAD_TOOL"))
    out += [("meter", m, "METERS") for m in cfg["METERS"].split()]
    return out


def other_meters(cfg):
    """[(name, "yes"|"maybe"|"no", reason)] for each selectable meter these settings do not use: information only."""
    chosen = set(cfg["METERS"].split())
    out = []
    for name in plugins.selectable("meter"):
        if name in chosen:
            continue
        try:
            rows = plugins.check("meter", name, cfg)
        except Exception as e:                         # a broken plugin must not break the doctor
            rows = [("fail", f"its check failed: {e}", "")]
        bad = [what for state, what, _ in rows if state == "fail"]
        doubt = [what for state, what, _ in rows if state == "warn"]
        out.append((name, "no" if bad else "maybe" if doubt else "yes", "; ".join(bad or doubt)))
    return out


def show(w, rows):
    for state, what, fix in rows:
        ui.say(w.c, state, what)
        if fix and state != "ok":
            if w.c is None:
                print(f"    fix: {fix}")
            else:
                w.c.print(ui.Text.assemble("    → ", (fix, "dim")))


def doctor(config, settings="", console=None):
    w = ui.Writer(console)
    w.title("Is this machine ready?", "make doctor · reads only, changes nothing")
    states = []

    w.section("Your settings")
    try:
        cfg, _ = bench_config.load(config, settings)
        rows = [("ok", f"{os.path.relpath(config, ROOT) if os.path.isabs(config) else config}"
                       + (f" with {settings.strip()}" if settings.strip() else "") + " is valid", "")]
    except (bench_config.ConfigError, OSError) as e:
        show(w, [("fail", line, "") for line in str(e).splitlines()] +
             [("info", "the other checks need valid settings", "")])
        return 1
    show(w, rows)
    states += [r[0] for r in rows]

    w.section("This machine")
    rows = machine_checks(cfg)
    show(w, rows)
    states += [r[0] for r in rows]

    w.section("The servers")
    docker_ok = any(s == "ok" and what.startswith("Docker") for s, what, _ in rows)
    rows = server_checks(cfg, docker_ok)
    show(w, rows)
    states += [r[0] for r in rows]

    w.section("The plugins these settings choose", "each plugin checks what it needs itself")
    for kind, name, why in chosen_plugins(cfg):
        rows = plugins.check(kind, name, cfg)
        head = f"{name} ({why})"
        if not rows:
            ui.say(w.c, "ok", f"{head}: nothing to check")
            continue
        worst = "fail" if any(r[0] == "fail" for r in rows) else "warn" if any(r[0] == "warn" for r in rows) else "ok"
        ui.say(w.c, worst, head)
        for state, what, fix in rows:
            line = f"    {ui.symbol(state, w.c.file if w.c else None)} {what}"
            if w.c is None:
                print(line + (f"\n        fix: {fix}" if fix and state != "ok" else ""))
            else:
                colour = ui.KINDS[state][2]
                w.c.print(ui.Text.assemble("    ", (ui.symbol(state, w.c.file), colour), f" {what}"))
                if fix and state != "ok":
                    w.c.print(ui.Text.assemble("        → ", (fix, "dim")))
        states += [r[0] for r in rows]
    if cfg["CLIENT"] != "local":
        ui.say(w.c, "info", f"the load tool ({cfg['LOAD_TOOL']}) runs on the client: checked there when the run starts")

    others = other_meters(cfg)
    if others:
        w.section("Other meters", "not chosen, so not counted; METERS=... adds one")
        for name, ready, reason in others:
            ui.say(w.c, "info", f"{name}: " + {"yes": "would work", "maybe": f"might work ({reason})",
                                              "no": f"not ready ({reason})"}[ready])

    fails, warns = states.count("fail"), states.count("warn")
    w.blank()
    if fails:
        ui.say(w.c, "fail", f"Not ready: {fails} problem{'s' if fails > 1 else ''} would stop the run"
                            + (f", {warns} to look at" if warns else "") + ". Fix the ✗ lines, then make doctor again.")
        return 1
    ui.say(w.c, "warn" if warns else "ok", "Ready" + (f", with {warns} thing{'s' if warns > 1 else ''} to look at"
                                                     if warns else "") + ". Next: make run with the same settings.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Is this machine ready for this measurement? Changes nothing.")
    ap.add_argument("config", nargs="?", default=os.path.join("campaigns", "custom.config"))
    ap.add_argument("--set", dest="settings", action="append", default=[])
    args = ap.parse_args(argv)
    try:
        return doctor(args.config, " ".join(args.settings), ui.make_console())
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
