#!/usr/bin/env python3
"""The terminal view of a measurement: every colour, symbol and layout lives here.

run_benchmarks.sh keeps two outputs apart: the log file gets every detail, the terminal gets this view.

  header  RESULTS_DIR --config F --set S --log L   the box at the start: what will run, where it goes
  live    RESULTS_DIR                              while measuring: one row per finished measurement and a
                                                   footer (progress, time left, what runs now, health)
  watch   [RESULTS_DIR]                            the same view from any other terminal (read only)
  end     RESULTS_DIR [--state finished|stopped|error] [--log L]   the table at the end
  status  [RESULTS_DIR]                            one look at the progress (make status)

The live view redraws its footer every 2 s between measurements and only every 15 s while one runs: a
busy screen costs CPU time and so energy, which would end up in the measurement.

Without the rich library, or when the output is not a terminal (a log, a pipe), the same content is printed
as plain lines. NO_COLOR=1 turns colours off. Nothing here may stop a measurement: every reading that fails
is left out of the view.
"""
import argparse
import csv
import datetime
import glob
import json
import os
import shlex
import re
import shutil
import signal
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import progress  # noqa: E402

try:                                                    # the view works without it, in plain text
    from rich.console import Console, Group
    from rich.live import Live
    from rich.padding import Padding
    from rich.panel import Panel
    from rich.progress_bar import ProgressBar
    from rich.rule import Rule
    from rich.table import Table
    from rich.text import Text
    HAVE_RICH = True
except ImportError:                                     # pragma: no cover - depends on the machine
    HAVE_RICH = False

UI_DIR = ".ui"                       # inside the results folder: events and what runs now, for the live view
REFRESH_BETWEEN_S = 2.0
REFRESH_MEASURING_S = 15.0
POLL_S = 0.5

# One meaning, one look: (symbol, ascii symbol, colour)
KINDS = {
    "ok": ("✓", "+", "green"),
    "warn": ("!", "!", "yellow"),
    "fail": ("✗", "x", "red"),
    "info": ("·", "-", "cyan"),
    "step": ("▸", ">", "bold"),
}


def unicode_ok(stream=None):
    enc = (getattr(stream or sys.stdout, "encoding", "") or "").lower()
    return "utf" in enc


def symbol(kind, stream=None):
    sym, ascii_sym, _ = KINDS.get(kind, KINDS["info"])
    return sym if unicode_ok(stream) else ascii_sym


def make_console(stream=None):
    """A rich console on `stream` (stdout), or None when plain text is printed instead."""
    if not HAVE_RICH:
        return None
    stream = stream or sys.stdout
    tty = stream.isatty()
    width = None
    if not tty:                                         # a log or a pipe: a fixed width (COLUMNS if given)
        width = int(os.environ["COLUMNS"]) if os.environ.get("COLUMNS", "").isdigit() else 110
    return Console(file=stream, highlight=False, soft_wrap=False, emoji=False,
                   force_terminal=tty or None, width=width,
                   no_color=bool(os.environ.get("NO_COLOR")))


def say(console, kind, text):
    """One event line: a symbol and the text."""
    if console is None:
        print(f"{symbol(kind)} {text}", flush=True)
        return
    console.print(_event_text(kind, text, console))


# ---------------------------------------------------------------- reading the results folder

def read_cfg(folder):
    """{KEY: value} of the settings the run uses (written by run_benchmarks.sh into .ui/cfg)."""
    out = {}
    try:
        with open(os.path.join(folder, UI_DIR, "cfg"), encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("CFG_") and "=" in line:
                    k, v = line.rstrip("\n").split("=", 1)
                    try:
                        v = " ".join(shlex.split(v))
                    except ValueError:
                        pass
                    out[k[4:]] = v
    except OSError:
        pass
    return out


def read_now(folder):
    """What runs now: {start, pass, server, level, state} or {}."""
    try:
        with open(os.path.join(folder, UI_DIR, "now"), encoding="utf-8") as fh:
            parts = fh.read().rstrip("\n").split("\t")
        keys = ("start", "pass", "server", "level", "state")
        now = dict(zip(keys, parts))
        now["start"] = float(now.get("start") or 0)
        return now
    except (OSError, ValueError):
        return {}


def failure_reasons(folder):
    """[reason] of failures.csv, in order."""
    try:
        with open(os.path.join(folder, "failures.csv"), encoding="utf-8") as fh:
            return [r.get("Reason", "") for r in csv.DictReader(fh)]
    except (OSError, csv.Error):
        return []


def number(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def duration(seconds):
    """3 min, 1 h 05 min, 2 d 3 h: for people, not for files."""
    s = int(round(max(0, seconds)))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d} d {h} h"
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min"
    return f"{s} s"


def short_level(family, level):
    if family in progress.HTTP and level.isdigit():
        return f"{int(level):,} req"
    if family in progress.HTTP and level.endswith("/s") and level[:-2].isdigit():
        return f"{int(level[:-2]):,} req/s"
    return level.replace("_", " ")


def joules(value):
    v = number(value)
    if v is None:
        return ""
    return f"{v:,.0f} J" if v >= 100 else f"{v:.1f} J"


def cpu_mhz():
    """Current speed of CPU 0 in MHz, or None."""
    try:
        with open("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", encoding="ascii") as fh:
            return int(fh.read().strip()) // 1000
    except (OSError, ValueError):
        return None


def cpu_temp():
    try:
        import run_metadata
        t = run_metadata.cpu_package_temp_c()
        return None if t == "" else float(t)
    except Exception:  # noqa: BLE001 - a reading must never stop the view
        return None


def disk_free_gb(folder):
    try:
        import shutil
        return shutil.disk_usage(folder).free / 1e9
    except OSError:
        return None


# ---------------------------------------------------------------- one finished measurement

def csv_row_of(rows, n):
    """The CSV line of the n-th measurement (1-based) in timing.tsv: each successful measurement adds one line to
    its server's CSV, so it is the k-th line when it is the k-th successful one of that CSV. When the counts do not
    match (a CSV edited or recomputed by hand), the last line, as right after the measurement."""
    r = rows[n - 1]
    same = [x for x in rows if x["csv"] == r["csv"] and x["outcome"] == "ok"]
    k = sum(1 for x in rows[:n] if x["csv"] == r["csv"] and x["outcome"] == "ok")
    try:
        import csv_columns
        lines = csv_columns.read(r["csv"])[1]
    except (ImportError, OSError, csv.Error, ValueError, IndexError):
        return {}
    if not lines:
        return {}
    return lines[k - 1] if len(lines) == len(same) and k >= 1 else lines[-1]


def row_cells(rows, n, total, reason=""):
    """The cells of the n-th finished measurement (1-based in timing.tsv):
    (kind, counter, server, level, seconds, rate, laptop, server J, note)."""
    r = rows[n - 1]
    width = len(str(total))
    counter = f"{n:>{width}}/{total}"
    level = short_level(r["family"], r["level"])
    if r["outcome"] != "ok":
        return ("fail", counter, r["server"], level, "", "", "", "", f"failed: {reason or 'see the log'}")
    c = csv_row_of(rows, n)
    secs = number(c.get("Execution Time (s)"))
    rate = number(c.get("Requests/s") or c.get("Messages/s"))
    unit = "req/s" if c.get("Requests/s") else "msg/s"
    notes = []
    failed, word = progress.failed_ops(c) if c else (0, "requests")
    if failed:
        notes.append(f"{failed:,} failed {word}")
    if c and progress.meter_behind(c):
        notes.append("meter fell behind")
    kind = "warn" if notes else "ok"
    return (kind, counter, r["server"], level,
            f"{secs:.0f} s" if secs is not None else "",
            f"{rate:,.0f} {unit}" if rate is not None else "",
            joules(c.get("Host Energy (J)")),
            joules(c.get("Container Energy (J)")),
            " · ".join(notes))


class Columns:
    """Fixed column widths for the rows of one measurement, so they line up as a table on any screen: the longest
    server name sets the name column; on a narrow screen the seconds and the rate go first, then names are cut."""
    FIELDS = (("Level", 11), ("Time", 5), ("Rate", 11), ("Laptop", 8), ("Server", 8))

    def __init__(self, width, names, total):
        self.width = width
        self.counter_w = len(f"{total}/{total}")
        self.fields = list(self.FIELDS)
        longest = max([len(n) for n in names] + [12])
        fixed = lambda: 2 + self.counter_w + 2 + sum(w + 2 for _, w in self.fields)  # noqa: E731
        if width - fixed() < min(longest, 28):
            self.fields = [f for f in self.fields if f[0] not in ("Time", "Rate")]
        self.name_w = max(12, min(longest, width - fixed() - 1))

    @staticmethod
    def fit(text, w, right=False):
        text = text if len(text) <= w else text[: max(1, w - 1)] + "…"
        return text.rjust(w) if right else text.ljust(w)

    @staticmethod
    def fit_name(text, w):
        """Cut in the middle, so the end that tells variants apart (-nobw-native) stays visible."""
        if len(text) <= w:
            return text.ljust(w)
        keep = w - 1
        head = min(max(3, keep // 3), keep - 1)
        return text[:head] + "…" + text[len(text) - (keep - head):]

    def head(self):
        out = "  " + "#".rjust(self.counter_w) + "  " + "Server".ljust(self.name_w)
        for name, w in self.fields:
            out += "  " + name.rjust(w)
        return out

    def cells(self, cells):
        kind, counter, server, level, secs, rate, laptop, server_j, note = cells
        values = {"Level": level, "Time": secs, "Rate": rate, "Laptop": laptop, "Server": server_j}
        parts = [(counter.rjust(self.counter_w), "dim"), (self.fit_name(server, self.name_w), "bold")]
        for name, w in self.fields:
            if kind == "fail" and name != "Level":              # a failed run has no numbers: its reason instead
                break
            parts.append((self.fit(values[name], w, right=True), "dim" if name in ("Time", "Rate") else ""))
        return kind, parts, note


def row_renderable(cols, cells, stream=None):
    kind, parts, note = cols.cells(cells)
    _, _, colour = KINDS[kind]
    t = Text(no_wrap=True, overflow="ellipsis")
    t.append(symbol(kind, stream) + " ", style=colour)
    for i, (text, style) in enumerate(parts):
        t.append(("  " if i else "") + text, style=style)
    if not note:
        return t
    # a long note (the reason a measurement failed) wraps under itself, not back to the first column;
    # when the row leaves too little room, the note goes on its own indented line
    room = cols.width - t.cell_len - 2
    if room < 24:
        return Group(t, Padding(Text(note, style=colour), (0, 0, 0, 4)))
    grid = Table.grid(padding=(0, 0, 0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column(width=room)
    grid.add_row(t, Text(note, style=colour))
    return grid


def row_plain(cols, cells, stream=None):
    kind, parts, note = cols.cells(cells)
    return (symbol(kind, stream) + " " + "  ".join(p for p, _ in parts) + ("  " + note if note else "")).rstrip()


# ---------------------------------------------------------------- the header box

def describe_machine(cfg):
    parts = []
    if cfg.get("MACHINE"):
        parts.append(f"profile {cfg['MACHINE']}")
    speed = cfg.get("ENV_CPU_SPEED", "unchanged")
    if speed not in ("", "unchanged"):
        parts.append(f"CPU {speed} MHz" if speed.isdigit() else f"CPU {speed}")
    if cfg.get("ENV_TURBO") == "off":
        parts.append("turbo off")
    if cfg.get("ENV_BATTERY_CHARGING") == "off":
        parts.append("charging off")
    radios = [n for n, k in (("Wi-Fi", "ENV_WIFI"), ("Bluetooth", "ENV_BLUETOOTH")) if cfg.get(k) == "off"]
    if radios:
        parts.append(" and ".join(radios) + " off")
    if not parts or all(cfg.get(k, "unchanged") in ("unchanged", "none", "0", "")
                        for k in ("ENV_GOVERNOR", "ENV_TURBO", "ENV_CPU_SPEED", "ENV_WIFI")):
        parts.append("settings left as they are")
    return " · ".join(parts)


def describe_load(cfg, plan):
    tool = cfg.get("LOAD_TOOL") or plan.get("load_tool") or "python"
    where = "this machine" if cfg.get("CLIENT", "local") == "local" else cfg["CLIENT"].replace("ssh:", "") + " (SSH)"
    if tool == "python":
        levels = ", ".join(f"{int(x):,}" for x in plan.get("http_levels", []))
        return f"Python client on {where} · {levels} requests per level" if levels else f"Python client on {where}"
    rates = ", ".join(f"{int(x):,}" for x in plan.get("http_levels", []))
    return f"{tool} on {where} · {rates} req/s · {cfg.get('HTTP_SECONDS', '?')} s each"


def describe_what(plan, cfg):
    servers = plan.get("servers", {})
    parts = [f"{n} {fam}" for fam, n in servers.items() if n]
    what = ", ".join(parts) or "none"
    extra = []
    deploy = cfg.get("DEPLOY", "container").split()
    if deploy and deploy != ["container"]:
        extra.append("in Docker and native" if len(deploy) > 1 else "native (no Docker)")
    if cfg.get("VARIANTS"):
        names = [v.split(":")[0] for v in cfg["VARIANTS"].split(";") if v.strip()]
        extra.append("plus variant" + ("s " if len(names) > 1 else " ") + ", ".join(names))
    return what + (f" · {' · '.join(extra)}" if extra else "")


def describe_size(plan):
    """'6 servers × 1 level × 3 repeats = 18 measurements' (several kinds: a sum of them)."""
    levels = len(plan.get("http_levels", []))
    pieces = []
    for fam in progress.HTTP:
        n = plan.get("servers", {}).get(fam, 0)
        if n:
            pieces.append(f"{n} {fam} × {levels} level{'s' if levels != 1 else ''}")
    for fam in progress.WS:
        n = plan.get("servers", {}).get(progress.SERVER_GROUP[fam], 0)
        steps = plan.get("ws_steps", {}).get(fam, 0)
        if n and steps:
            pieces.append(f"{n} {fam} × {steps} test{'s' if steps != 1 else ''}")
    rep = plan.get("repeats", 1)
    text = " + ".join(pieces) if len(pieces) == 1 else "(" + " + ".join(pieces) + ")" if pieces else ""
    if rep > 1:
        text += f" × {rep} repeats"
    total = plan.get("total", 0)
    return f"{total} measurement{'s' if total != 1 else ''}" + (f" = {text}" if text else "")


def without_use(settings):
    """The command-line settings without USE (shown as Pieces)."""
    try:
        import bench_config
        pairs = bench_config.split_settings(settings)
    except Exception:  # noqa: BLE001 - shown as given
        return settings.strip()
    return "  ".join(f"{k}={v}" for k, v in pairs if k != "USE")


def header_rows(folder, config="", settings="", log=""):
    plan = progress.read_plan(folder) or {}
    cfg = read_cfg(folder)
    total = plan.get("total", 0)
    left, _ = progress.remaining_seconds(plan, []) if plan else (0, False)
    rows = [("Campaign", config or "none (built-in defaults)")]
    if cfg.get("USE"):
        rows.append(("Pieces", cfg["USE"] + "   (USE)"))
    changed = without_use(settings)
    if changed:
        rows.append(("Changed", changed + "   (SET, this run only)"))
    rows += [("Servers", describe_what(plan, cfg)),
             ("Load", describe_load(cfg, plan)),
             ("Meters", cfg.get("METERS", "scaphandre")),
             ("Machine", describe_machine(cfg))]
    size = describe_size(plan)
    if total:
        size += f" · about {duration(left)}"
    rows += [("Size", size), ("Results", folder)]
    import run_metadata
    release = run_metadata.framework_release()
    if release:
        rows.append(("Framework", release + ("   (uncommitted changes: the results say so)" if release.endswith("-dirty")
                                             else "")))
    if log:
        rows.append(("Log", log + "   (every detail)"))
    return plan.get("name") or "measurement", rows


def header(folder, config="", settings="", log="", console=None):
    name, rows = header_rows(folder, config, settings, log)
    if console is None:
        print(f"== WSEB · {name} ==")
        for k, v in rows:
            print(f"  {k:<9} {v}")
        print(flush=True)
        return
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", no_wrap=True)
    grid.add_column(overflow="fold")
    for k, v in rows:
        grid.add_row(k, v)
    console.print(Panel(grid, title=f"[bold]WSEB[/] · {name}", title_align="left", border_style="cyan",
                        expand=False, padding=(0, 1)))


# ---------------------------------------------------------------- the live footer

class Watch:
    """Follows a results folder: prints new events and finished measurements, keeps a footer up to date."""

    def __init__(self, folder, console, follow_events=True, history=0):
        self.folder = folder
        self.console = console
        self.plan = progress.read_plan(folder) or {}
        self.rows_seen = 0
        self.events_pos = 0
        self.follow_events = follow_events
        self.pass_shown = None
        self.health_cache = ("", 0)
        self.reasons = []
        self.cols = None
        width = console.width if console is not None else 110
        self.width = width
        rows = progress.read_timing(folder)
        if history is not None:                         # make watch: show only the last few rows
            self.rows_seen = max(0, len(rows) - history)
        if not follow_events:
            try:
                self.events_pos = os.path.getsize(os.path.join(folder, UI_DIR, "events"))
            except OSError:
                pass

    # -- reading
    def new_events(self):
        if not self.follow_events:
            return []
        path = os.path.join(self.folder, UI_DIR, "events")
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                fh.seek(self.events_pos)
                data = fh.read()
        except OSError:
            return []
        if not data.endswith("\n"):                      # a line being written: wait for its end
            data = data[: data.rfind("\n") + 1]
        self.events_pos += len(data.encode("utf-8"))
        out = []
        for line in data.splitlines():
            kind, _, text = line.partition("\t")
            out.append((kind if kind in KINDS else "info", text))
        return out

    def new_rows(self):
        rows = progress.read_timing(self.folder)
        fresh = [(i + 1, r) for i, r in enumerate(rows)][self.rows_seen:]
        self.rows_seen = len(rows)
        if fresh and any(r["outcome"] != "ok" for _, r in fresh):
            self.reasons = failure_reasons(self.folder)
        return fresh, rows

    def names(self, rows):
        """Every server name of the measurement (for the width of the name column)."""
        names = {r["server"] for r in rows}
        try:
            with open(os.path.join(self.folder, "schedule.txt"), encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("pass "):
                        names.update(line.split(":", 1)[1].split())
        except OSError:
            pass
        return names

    # -- printing above the footer
    def emit(self, printer):
        for kind, text in self.new_events():
            printer(("event", kind, text))
        now = read_now(self.folder)
        fresh, rows = self.new_rows()
        total = self.plan.get("total", 0) or len(rows)
        failed_seen = sum(1 for _, r in fresh if r["outcome"] != "ok")
        nfail_before = sum(1 for r in rows[: len(rows) - len(fresh)] if r["outcome"] != "ok")
        k = 0
        for n, r in fresh:
            self.show_pass(printer, r["pass"], rows)
            reason = ""
            if r["outcome"] != "ok":
                idx = nfail_before + k
                reason = self.reasons[idx] if idx < len(self.reasons) else ""
                k += 1
            printer(("row", self.cols, row_cells(rows, n, total, reason)))
        if now and now.get("pass"):
            self.show_pass(printer, now["pass"], rows)
        if fresh:
            self.health_cache = ("", 0)
        return now, rows, failed_seen

    def show_pass(self, printer, p, rows=()):
        if self.plan.get("repeats", 1) > 1 and p != self.pass_shown:
            self.pass_shown = p
            printer(("rule", f"Repeat {p} of {self.plan['repeats']}"))
        self.show_head(printer, rows)

    def show_head(self, printer, rows=()):
        if self.cols is None:
            total = self.plan.get("total", 0) or len(rows) or 1
            self.cols = Columns(self.width, self.names(rows), total)
            printer(("head", self.cols.head()))

    # -- the footer
    def health(self, rows):
        text, at = self.health_cache
        if text and time.time() - at < 60:
            return text
        parts = []
        failed = sum(r["outcome"] != "ok" for r in rows)
        parts.append(f"{failed} failed" if failed else "no failures")
        try:
            runs, ops, word, behind = progress.quality(self.folder)
            if runs:
                parts.append(f"{runs} with failed {word}")
            if behind:
                parts.append(f"meter behind in {behind}")
        except Exception:  # noqa: BLE001 - the view must never stop a measurement
            pass
        invalid = os.path.join(self.folder, "invalid_runs.csv")
        if os.path.isfile(invalid):
            try:
                with open(invalid, encoding="utf-8") as fh:
                    n = max(0, sum(1 for _ in fh) - 1)
                if n:
                    parts.append(f"{n} measured again")
            except OSError:
                pass
        text = " · ".join(parts)
        self.health_cache = (text, time.time())
        return text

    def footer(self, now, rows, width):
        total = self.plan.get("total", 0) or 1
        done = len(rows)
        left, measured = progress.remaining_seconds(self.plan, rows) if self.plan else (0, False)
        spent = sum(r["duration"] for r in rows)
        finish = (datetime.datetime.now() + datetime.timedelta(seconds=left)).strftime("%H:%M")
        if left > 20 * 3600:
            finish = (datetime.datetime.now() + datetime.timedelta(seconds=left)).strftime("%a %H:%M")
        bar_w = max(10, min(50, width - 30))
        top = Table.grid(padding=(0, 2))
        top.add_column()
        top.add_column(style="bold")
        top.add_row(ProgressBar(total=total, completed=done, width=bar_w, complete_style="cyan",
                                finished_style="green"),
                    f"{done}/{total}  {100 * done / total:.0f}%")
        info = Table.grid(padding=(0, 2))
        info.add_column(style="bold cyan", no_wrap=True)
        info.add_column(overflow="fold")
        when = f"spent {duration(spent)}"
        if done < total and getattr(self, "still", False):
            when += f" · {total - done} not measured yet"
        elif done < total:
            when += f" · left {'' if measured else 'about '}{duration(left)} · done around {finish}"
        if now.get("pass") and self.plan.get("repeats", 1) > 1:
            when = f"repeat {now['pass']} of {self.plan['repeats']} · " + when
        info.add_row("Time", when)
        if now.get("state") == "between" and done < total:
            mm, ss = divmod(int(max(0, time.time() - now["start"])), 60)
            info.add_row("Now", f"preparing the next measurement {mm}:{ss:02d}")
        elif now.get("server") and done < total:
            run_s = max(0, time.time() - now["start"])
            state = {"waiting": "waiting until the machine is ready",
                     "measuring": "measuring"}.get(now.get("state", ""), now.get("state", ""))
            mm, ss = divmod(int(run_s), 60)
            info.add_row("Now", f"[bold]{now['server']}[/] · {now.get('level', '')} · {state} {mm}:{ss:02d}")
            if now.get("state") == "waiting":
                try:
                    with open(os.path.join(self.folder, UI_DIR, "ready"), encoding="utf-8") as fh:
                        why = fh.read().strip()
                except OSError:
                    why = ""
                if why:
                    info.add_row("Why", Text(why, style="yellow"))
        health = self.health(rows)
        extra = []
        t = None if getattr(self, "still", False) else cpu_temp()
        if t is not None:
            extra.append(f"CPU {t:.0f} °C")
        mhz = None if getattr(self, "still", False) else cpu_mhz()
        if mhz:
            extra.append(f"{mhz:,} MHz")
        free = None if getattr(self, "still", False) else disk_free_gb(self.folder)
        if free is not None:
            extra.append(f"disk {free:.1f} GB free")
        info.add_row("Health", " · ".join([health] + extra))
        return Group(Rule(style="dim"), top, info)


def _printer(console, live=None):
    def show(item):
        if item[0] == "event":
            _, kind, text = item
            if live is not None:
                live.console.print(_event_text(kind, text, console))
            else:
                say(console, kind, text)
        elif item[0] == "rule":
            if console is None:
                print(f"-- {item[1]} --", flush=True)
            else:
                (live.console if live else console).print(Rule(item[1], style="dim", align="left"))
        elif item[0] == "head":
            if console is None:
                print(item[1], flush=True)
            else:
                (live.console if live else console).print(Text(item[1], style="dim", no_wrap=True))
        elif item[0] == "row":
            if console is None:
                print(row_plain(item[1], item[2]), flush=True)
            else:
                (live.console if live else console).print(row_renderable(item[1], item[2], console.file))
    return show


def _event_text(kind, text, console):
    """A symbol and the text; a long text wraps under itself, not under the symbol."""
    _, _, colour = KINDS.get(kind, KINDS["info"])
    g = Table.grid(padding=(0, 1))
    g.add_column(width=1, style=colour, no_wrap=True)
    g.add_column(overflow="fold")
    g.add_row(symbol(kind, console.file), Text(text, style="bold" if kind == "step" else ("red" if kind == "fail" else "")))
    return g


def follow(folder, console, follow_events=True, history=None, stop_when_done=False):
    """The live loop. Ends on SIGTERM (run_benchmarks.sh, after draining the events), or for make watch when the
    measurement is no longer running."""
    w = Watch(folder, console, follow_events=follow_events, history=history)
    stop = {"now": False}
    pause = {"on": False}

    def on_term(*_):
        stop["now"] = True

    def on_pause(*_):
        pause["on"] = True

    def on_resume(*_):
        pause["on"] = False

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, signal.SIG_IGN if follow_events else on_term)   # the run asks on Ctrl-C
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, on_pause)
        signal.signal(signal.SIGUSR2, on_resume)
    parent = os.getppid()

    def run_gone():
        """Whoever started this view is gone (the run killed with -9 or crashed; make watch closed with its
        terminal): end too, never outlive it."""
        return os.getppid() != parent

    tty = console is not None and console.is_terminal
    if not tty:                                        # a log or a pipe: rows and events only, no footer
        show = _printer(console)
        while True:
            w.emit(show)
            if stop["now"] or run_gone() or (stop_when_done and progress.state(folder) != "running"):
                w.emit(show)
                return
            time.sleep(POLL_S)
    live = None
    last_draw = 0.0
    try:
        while True:
            if pause["on"]:
                if live is not None:
                    live.stop()
                    live = None
                    # tell the run the footer is gone, so its question is not drawn over
                    try:
                        open(os.path.join(folder, UI_DIR, "paused"), "w").close()
                    except OSError:
                        pass
                time.sleep(0.1)
                if stop["now"]:
                    break
                continue
            if live is None:
                live = Live(console=console, auto_refresh=False, transient=True, redirect_stdout=False,
                            redirect_stderr=False)
                live.start()
                last_draw = 0.0
            show = _printer(console, live)
            now, rows, _ = w.emit(show)
            measuring = now.get("state") == "measuring"
            every = REFRESH_MEASURING_S if measuring else REFRESH_BETWEEN_S
            if time.time() - last_draw >= every or w.rows_seen != getattr(w, "_drawn_rows", -1):
                live.update(w.footer(now, rows, console.width), refresh=True)
                last_draw = time.time()
                w._drawn_rows = w.rows_seen
            if stop["now"] or run_gone() or (stop_when_done and progress.state(folder) != "running"):
                w.emit(show)
                break
            time.sleep(POLL_S)
    finally:
        if live is not None:
            live.stop()


# ---------------------------------------------------------------- the end

def results_table(folder):
    """[(family, server, level, runs, laptop median, laptop cv, server median, server cv, rate median, failed)]."""
    out = []
    try:
        import csv_columns
    except ImportError:
        return out
    for path in sorted(glob.glob(os.path.join(folder, "*", "*.csv"))):
        name = os.path.basename(path)
        if name.endswith("_summary.csv") or name in ("summary.csv", "failures.csv", "invalid_runs.csv"):
            continue
        family = os.path.basename(os.path.dirname(path))
        try:
            rows = csv_columns.read(path)[1]
        except (OSError, csv.Error, ValueError):
            continue
        groups = {}
        for r in rows:
            level = r.get("Target Rate (req/s)") and f"{r['Target Rate (req/s)']}/s" or r.get("Total Requests") \
                or r.get("Test Type") or r.get("Measurement Type") or ""
            groups.setdefault(level, []).append(r)
        for level, rs in groups.items():
            def col(key):
                return [v for v in (number(r.get(key)) for r in rs) if v is not None]
            host, cont = col("Host Energy (J)"), col("Container Energy (J)")
            rate = col("Requests/s") or col("Messages/s")
            failed = sum(progress.failed_ops(r)[0] for r in rs)
            out.append((family, name[:-4], str(level), len(rs), median(host), cv(host), median(cont), cv(cont),
                        median(rate), failed))
    return out


def median(xs):
    return statistics.median(xs) if xs else None


def cv(xs):
    if len(xs) < 2:
        return None
    m = statistics.mean(xs)
    return statistics.stdev(xs) / m * 100 if m else None


def end(folder, state="finished", log="", console=None):
    plan = progress.read_plan(folder) or {}
    rows = progress.read_timing(folder)
    total = plan.get("total", 0)
    done = len(rows)
    failed = sum(r["outcome"] != "ok" for r in rows)
    spent = sum(r["duration"] for r in rows)
    table = results_table(folder)
    lines = []
    if state == "finished":
        kind = "ok" if not failed else ("fail" if failed == done else "warn")
        head = (kind, f"Finished: {done} of {total} measurements in {duration(spent)}"
                      + (f" · {failed} failed" if failed else " · no failures"))
    elif state == "stopped" and not done:
        head = ("warn", f"Stopped before the first measurement finished. Start it again later with: "
                        f"make resume RESUME={folder}")
    elif state == "stopped":
        head = ("warn", f"Stopped after {done} of {total} measurements. Finished measurements are kept; continue "
                        f"with: make resume RESUME={folder}")
    else:
        head = ("fail", f"Stopped by an error after {done} of {total} measurements (reason above"
                        + (f"; details in {log})" if log else ")"))
    for q in progress.quality_lines(folder) if done else []:
        lines.append(("warn", q))
    if failed:
        lines.append(("warn", f"Failed measurements and why: {os.path.join(folder, 'failures.csv')}"))
    if console is None:
        print()
        say(None, *head)
        for kind, text in lines:
            say(None, kind, text)
        if table:
            print()
            print("server  level  runs  laptop J (cv)  server J (cv)  rate")
            for fam, srv, lvl, n, h, hcv, c, ccv, rate, nf in table:
                print(f"{srv}  {lvl}  {n}  {fmt_j(h)} ({fmt_cv(hcv)})  {fmt_j(c)} ({fmt_cv(ccv)})  "
                      f"{'' if rate is None else f'{rate:,.0f}/s'}" + (f"  {nf:,} failed" if nf else ""))
        print(f"\nResults  {folder}")
        if log:
            print(f"Log      {log}")
        return
    console.print()
    if table:
        many = plan.get("repeats", 1) > 1
        heads = ["Server", "Level", "Runs", "Laptop"] + (["±"] if many else []) + ["Server"] \
            + (["± "] if many else []) + ["Rate", "Failed"]
        data = []
        for fam in sorted({x[0] for x in table}):
            for _, srv, lvl, n, h, hcv, c, ccv, rate, nf in [x for x in table if x[0] == fam]:
                lv = short_level(fam, lvl) if lvl.replace("/s", "").isdigit() else lvl
                cells = [srv, lv, str(n), fmt_j(h)] + ([fmt_cv(hcv)] if many else []) + [fmt_j(c)] \
                    + ([fmt_cv(ccv)] if many else []) + ["" if rate is None else f"{rate:,.0f}/s", f"{nf:,}"]
                data.append((fam, cells, nf))
        keep = list(range(len(heads)))
        longest = max([len(d[1][0]) for d in data] + [len("Server")])
        natural = [max(len(heads[i]), *(len(d[1][i]) for d in data)) for i in range(len(heads))]
        def room():
            return console.width - sum(natural[i] + 2 for i in keep[1:]) - 1
        # a narrow screen drops the run count, the rate and an all-zero failure count before it cuts names
        for name in ("Runs", "Rate", "Failed"):
            if room() >= min(longest, 30):
                break
            if name != "Failed" or not any(d[2] for d in data):
                keep.remove(heads.index(name))
        name_w = min(longest, max(10, room()))
        t = Table(title=("Median of the repeats per server and level" if many else "Results per server and level"),
                  title_justify="left", title_style="bold", header_style="bold cyan", box=None,
                  padding=(0, 1), pad_edge=False)
        for i in keep:
            if i == 0:
                t.add_column(heads[i], no_wrap=True, width=name_w)
            else:
                t.add_column(heads[i], justify="right", no_wrap=True, min_width=natural[i],
                             style="dim" if heads[i].strip() == "±" else None)
        families = sorted({d[0] for d in data})
        for fam in families:
            if len(families) > 1:
                t.add_row(f"[bold]{fam}[/]", *[""] * (len(keep) - 1))
            for _, cells, nf in [d for d in data if d[0] == fam]:
                cells = list(cells)
                cells[0] = Columns.fit_name(cells[0], name_w).rstrip()
                if nf:
                    cells[-1] = f"[red]{cells[-1]}[/]"
                t.add_row(*[cells[i] for i in keep])
        console.print(t)
        console.print(Text("Laptop = the whole machine (Host Energy) · Server = the server's share (Container Energy)"
                           + ("\n± = how much the repeats differ (coefficient of variation)" if many else ""),
                           style="dim"))
        console.print()
    say(console, *head)
    for kind, text in lines:
        say(console, kind, text)
    files = Table.grid(padding=(0, 2))
    files.add_column(style="bold cyan", no_wrap=True)
    files.add_column(overflow="fold")
    files.add_row("Results", folder + ("  (summary.csv in each kind's folder)" if plan.get("repeats", 1) > 1 else ""))
    if log:
        files.add_row("Log", log)
    if state == "finished":
        files.add_row("Compare", f"make compare A=<older results folder> B={folder}")
    console.print(files)


def fmt_j(v):
    if v is None:
        return "–"
    return f"{v:,.0f} J" if v >= 100 else f"{v:.1f} J"


def fmt_cv(v):
    return "" if v is None else f"{v:.1f}%"


# ---------------------------------------------------------------- make status / make watch

def find_folder(folder=None):
    if folder:
        return folder
    found = [os.path.dirname(p) for p in glob.glob(os.path.join("results", "*", "plan.json"))]
    running = [f for f in found if progress.state(f) == "running"]
    pool = running or found
    if not pool:
        return None
    return max(pool, key=lambda f: os.path.getmtime(os.path.join(f, "plan.json")))


def not_a_run(folder, console):
    """Say why `folder` cannot be shown (missing, or no plan.json); False when it can."""
    if not os.path.isdir(folder):
        say(console, "fail", f"No such folder: {folder}")
        return True
    if not os.path.isfile(os.path.join(folder, "plan.json")):
        say(console, "warn", f"{folder} has no plan.json: not a measurement folder, or one made before this view "
                             "existed (its CSVs are still fine)")
        return True
    return False


def status(folder=None, console=None):
    folder = find_folder(folder)
    if not folder:
        say(console, "info", "No measurement found in results/.")
        return 1
    if not_a_run(folder, console):
        return 1
    st = progress.state(folder)
    rows = progress.read_timing(folder)
    plan = progress.read_plan(folder) or {}
    head = {"running": ("step", f"Running: {folder}"),
            "finished": ("ok", f"Finished: {folder}"),
            "stopped": ("warn", f"Stopped: {folder} · continue with: make resume RESUME={folder}")}[st]
    say(console, *head)
    w = Watch(folder, console, follow_events=False, history=5)
    show = _printer(console)
    now, rows, _ = w.emit(show)
    if console is None:
        total = plan.get("total", 0)
        left, _ = progress.remaining_seconds(plan, rows) if plan else (0, False)
        print(f"{len(rows)}/{total} done · left about {duration(left)}")
    else:
        w.still = st != "running"
        console.print(w.footer(now if st == "running" else {}, rows, console.width))
    if st == "running":
        say(console, "info", "Live view: make watch")
    return 0


def watch(folder=None, console=None):
    folder = find_folder(folder)
    if not folder:
        say(console, "info", "No measurement found in results/.")
        return 1
    if not_a_run(folder, console):
        return 1
    if progress.state(folder) != "running":
        return status(folder, console)
    header_name = (progress.read_plan(folder) or {}).get("name", "")
    say(console, "step", f"Watching {folder}{(' · ' + header_name) if header_name else ''} (Ctrl-C closes this view; "
                         "the measurement goes on)")
    try:
        follow(folder, console, follow_events=False, history=8, stop_when_done=True)
    except KeyboardInterrupt:
        pass
    if progress.state(folder) == "running":
        say(console, "info", "View closed; the measurement goes on (make watch opens it again)")
    else:
        status(folder, console)
    return 0


# ---------------------------------------------------------------- make profiles / make show / make help-all

def profiles(console=None):
    """make profiles: the machine profiles (MACHINE=) and the pieces (USE=), each with what it is for."""
    import bench_config
    machines = bench_config.machine_profile_rows()
    rows = bench_config.profiles_rows()
    w = Writer(console)
    w.section("Machine profiles", "MACHINE=<name>: how the machine is prepared and when it is ready (configs/machine/)")
    w.pairs([(name, about) for name, about in machines])
    w.section("Pieces", "USE=\"kind/name ...\": a few settings with one purpose, stacked (configs/pieces/<kind>/)")
    name_w = max([len(r[1]) for r in rows] + [10]) + 2
    for _, name, about, settings in rows:
        w.pairs([(name, about)], sub="  ".join(f"{a}={b}" for a, b in settings.items()), key_w=name_w)
    w.blank()
    w.para("A later piece wins over an earlier one; the config file wins over every piece, and SET over all. "
           "Single settings need no piece: SET=\"METERS=scaphandre psys\". make show prints the result; "
           "make help pieces explains more.")
    return 0


def _show_meanings(rows, console):
    """Before the table: in plain words, what the machine profile and each piece in use do."""
    import bench_config
    use = next((v for g, k, v, where in rows if k == "USE"), "")
    machine = next((where.split(" ", 1)[1] for *_, where in rows if where.startswith("machine ")), "")
    items = []
    if machine:
        items.append((f"machine {machine}", bench_config.machine_about(machine)))
    for name in use.split():
        items.append((bench_config.profile_full_name(name), bench_config.piece_about(name)))
    if not items:
        return
    w = Writer(console)
    w.section("What the profile and pieces do", "a later piece wins over an earlier one; the file and SET win over all")
    w.pairs(items)
    w.blank()


def show(config, settings="", every=False, console=None, title=""):
    import bench_config
    try:
        rows = bench_config.explain(config, settings)
    except (bench_config.ConfigError, OSError) as e:
        for line in str(e).splitlines():
            say(console, "fail", line)
        return 1
    shown = [r for r in rows if every or r[3] != "default"]
    defaults = sum(1 for r in rows if r[3] == "default")
    _show_meanings(rows, console)
    if console is None:
        group = None
        for g, k, v, where in shown:
            if g != group:
                print(f"\n{g}")
                group = g
            print(f"  {k:<34} {v or '(empty)':<30} {where}")
    else:
        t = Table(box=None, padding=(0, 2), header_style="bold cyan", pad_edge=False,
                  title=title or ("Settings of a run without a campaign file" if os.path.normpath(config) == os.path.join("campaigns", "custom.config")
                         else f"Settings of {config}") + (f" with {without_use(settings) or settings}" if settings.strip() else ""),
                  title_justify="left", title_style="bold")
        t.add_column("Setting", no_wrap=True, style="bold")
        t.add_column("Value", overflow="fold", ratio=3)
        t.add_column("From", no_wrap=True)
        group = None
        style = {"SET (command line)": "magenta", "file": "green", "default": "dim"}
        for g, k, v, where in shown:
            if g != group:
                t.add_row(f"[cyan]{g}[/]", "", "")
                group = g
            colour = style.get(where, "yellow" if where.startswith("piece") else "blue")
            t.add_row(f"  {k}", v if v != "" else "[dim](empty)[/]", f"[{colour}]{where}[/]")
        console.print(t)
    if not every:
        say(console, "info", f"{defaults} more settings keep their default values (make show ALL=1 lists every one; "
                             "docs/CONFIG.md explains each).")
    return 0


class Writer:
    """Help text on a rich console, or as plain text (a pipe, NO_COLOR, no rich): the same calls for both."""

    def __init__(self, console):
        self.c = console
        self.width = console.width if console is not None else min(100, shutil.get_terminal_size((100, 24)).columns)

    def _wrap(self, text, indent=0, first=""):
        import textwrap
        return textwrap.fill(text, width=max(40, self.width), initial_indent=" " * indent + first,
                             subsequent_indent=" " * (indent + len(first)))

    def title(self, text, sub=""):
        if self.c is None:
            print(text + (f"  ({sub})" if sub else ""))
            print("=" * min(len(text), self.width))
        else:
            self.c.print(Text.assemble((text, "bold"), ("  " + sub if sub else "", "dim")))

    def help_text(self, text):
        """A setting's help (bench_config.SCHEMA): its sentences as one paragraph, its indented lists as lists."""
        import re
        paras, items = [], []
        for line in text.split("\n"):
            m = re.match(r"^  (\S+)\s{2,}(.*)$", line)
            if m:
                items.append([m.group(1), m.group(2).strip()])
            elif line.startswith("   ") and items:
                items[-1][1] += " " + line.strip()
            else:
                if items:
                    paras.append(("list", items))
                    items = []
                if paras and paras[-1][0] == "text":
                    paras[-1] = ("text", paras[-1][1] + " " + line.strip())
                else:
                    paras.append(("text", line.strip()))
        if items:
            paras.append(("list", items))
        for kind, body in paras:
            if kind == "text" and body:
                self.para(body)
            elif kind == "list":
                self.pairs([tuple(i) for i in body])

    def section(self, text, sub=""):
        if self.c is None:
            print(f"\n{text}" + (f"\n{self._wrap(sub, 2)}" if sub else ""))
        else:
            self.c.print(f"\n[bold cyan]{text}[/]")
            if sub:
                self.c.print(Padding(Text(sub, style="dim"), (0, 0, 0, 2)))

    def para(self, text):
        if self.c is None:
            print(self._wrap(text))
        else:
            self.c.print(Text(text))

    def blank(self):
        print() if self.c is None else self.c.print()

    def pairs(self, items, sub="", indent=2, key_style="bold", key_w=None):
        """Name and text, the text wrapping under itself; `sub` a dim line under the last text."""
        if not items:
            return
        key_w = key_w or max(len(k) for k, _ in items) + 2
        if self.c is None:
            for i, (k, v) in enumerate(items):
                print(self._wrap(v, indent, first=f"{k:<{key_w}}") if v else " " * indent + k)
                if sub and i == len(items) - 1:
                    print(self._wrap(sub, indent + key_w))
            return
        g = Table.grid()
        g.add_column(no_wrap=True, width=key_w, style=key_style)
        g.add_column(overflow="fold")
        for i, (k, v) in enumerate(items):
            g.add_row(k, v if isinstance(v, Text) else Text(v))
            if sub and i == len(items) - 1:
                g.add_row("", Text(sub, style="dim"))
        self.c.print(Padding(g, (0, 0, 0, indent)))

    def command(self, cmd, why):
        """A command to type, and under it what it does."""
        if self.c is None:
            print(f"  {cmd}")
            print(self._wrap(why, 6))
        else:
            self.c.print(Padding(Text(cmd, style="bold"), (0, 0, 0, 2)))
            self.c.print(Padding(Text(why, style="dim"), (0, 0, 0, 6)))

    def steps(self, items):
        """Numbered steps; a step that starts with a command ("make watch  what it does") shows it in bold."""
        def text(t):
            if self.c is None or "  " not in t:
                return t
            cmd, rest = t.split("  ", 1)
            return Text.assemble((cmd, "bold"), "  " + rest)
        self.pairs([(f"{i}.", text(t)) for i, t in enumerate(items, 1)], key_style="bold cyan", key_w=4)

    def bullets(self, items):
        self.pairs([("·" if self.c is not None and unicode_ok(self.c.file) else "-", t) for t in items],
                   key_style="dim", key_w=2)


def _plugin_block(w, card, name_w):
    """A plugin: its name and what it is, then under it how to choose it, what it needs, the settings it reads."""
    w.pairs([(card.key, card.about or "(no description)")], key_w=name_w)
    facts = []
    if card.usage:
        facts.append(("Use", card.usage))
    if card.needs:
        facts.append(("Needs", "; ".join(card.needs)))
    if card.settings:
        facts.append(("Settings", " ".join(card.settings)))
    if facts:
        w.pairs(facts, indent=2 + name_w, key_style="dim", key_w=10)


ASCII_MAP = str.maketrans({"─": "-", "┐": "+", "├": "+", "┘": "+", "►": ">", "×": "x"})


def _fill_plugins(text):
    """{deploy}, {loadgen}, {meter}: the names of that kind's plugins, the primary meter first; {benchmarks}: the
    server kinds (folders of benchmarks/); {kinds}: the plugin kinds."""
    import plugins
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if "{benchmarks}" in text:
        folder = os.path.join(root, "benchmarks")
        kinds = sorted(d for d in os.listdir(folder) if os.path.isdir(os.path.join(folder, d))) \
            if os.path.isdir(folder) else []
        text = text.replace("{benchmarks}", ", ".join(kinds) or "(none yet)")
    text = text.replace("{kinds}", ", ".join(plugins.KINDS))
    if "{pieces}" in text:
        import bench_config
        text = text.replace("{pieces}", ", ".join(sorted({n.split("/", 1)[0] for n in bench_config.profile_names()})))
    for kind in plugins.KINDS:
        if "{" + kind + "}" in text:
            cards = sorted((c for c in plugins.catalog(kind) if c.selectable), key=lambda c: not c.primary)
            text = text.replace("{" + kind + "}", " | ".join(c.key for c in cards))
    return text


def _map_lines(w, rows, align_with=None):
    """Text on the left, the help to read on the right; the text folds under itself when the terminal is narrow.
    align_with: the rows of every block that shares the right-hand column."""
    ascii_only = not unicode_ok(w.c.file if w.c is not None else sys.stdout)
    every = align_with or rows
    right = max(len(m) for _, m in every)
    left = max(20, min(max(len(t) for t, _ in every) + 2, w.width - right - 4))
    for text, more in rows:
        if ascii_only:
            text = text.translate(ASCII_MAP)
        lines = [text]
        while len(lines[-1]) > left:                      # fold at a space, under the line's own indent
            cut = lines[-1].rfind(" ", 0, left)
            cut = cut if cut > len(lines[-1]) - len(lines[-1].lstrip()) else left
            col = re.match(r"\S+\s{2,}", text)                # "folder/   what": under the what
            pad = " " * (col.end() if col else len(text) - len(text.lstrip()) + 2)
            lines[-1:] = [lines[-1][:cut], pad + lines[-1][cut:].lstrip()]
        for i, line in enumerate(lines):
            tail = more if i == len(lines) - 1 else ""
            if w.c is None:
                print(f"  {line:<{left}}  {tail}".rstrip())
            else:
                w.c.print(Text.assemble("  ", (f"{line:<{left}}", ""), "  ", (tail, "dim cyan")), no_wrap=True,
                          overflow="ignore", crop=False)


def _map_parts(w, t):
    """The flow of a measurement and the folders (the map topic), each line with the help that explains it."""
    flow = [("   " * d + _fill_plugins(text), more) for d, text, more in t["flow"]]
    folders = [(f"{path:<18}{_fill_plugins(what)}", more) for path, what, more in t["folders"]]
    both = flow + folders                                  # one right-hand column for the two blocks
    w.section("A measurement, from start to end")
    _map_lines(w, flow, both)
    w.section("Where things live")
    _map_lines(w, folders, both)


def overview(console=None):
    """make help: what the framework does, how a measurement goes, where things live, the main commands, and where
    to read more. Everything is read from the topics, the plugins and the folders."""
    import help_topics
    w = Writer(console)
    import run_metadata
    release = run_metadata.framework_release()
    w.title("WSEB", "energy and performance of web servers" + (f" · {release}" if release else ""))
    w.blank()
    w.para("A measurement starts each server, sends it a load, and measures the energy of the whole machine and "
           "the server's share of it. You describe what to measure in a file (or with ready-made pieces); the "
           "framework makes the machine quiet, measures, and puts the machine back.")
    _map_parts(w, help_topics.TOPICS["map"])
    key_w = max(len(c) for _, rows in help_topics.COMMANDS for c, _ in rows) + 2
    for title, rows in help_topics.COMMANDS:
        w.section(title)
        w.pairs(list(rows), key_w=key_w)
    w.section("More help")
    w.pairs([("make help <topic>", " ".join(help_topics.TOPICS)),
             ("make help <SETTING>", "one setting, e.g. make help METERS"),
             ("make help <plugin>", "one plugin, e.g. make help oha"),
             ("make help-all", "every command")], key_w=key_w)
    return 0


def topic(word="", console=None):
    """make help <word>: one topic, one setting, or one plugin; the list of topics when the word is unknown."""
    import bench_config
    import help_topics
    import plugins
    w = Writer(console)
    what, key = help_topics.find(word) if word else ("unknown", [])
    if what == "setting":
        spec = bench_config.SCHEMA[key]
        w.title(key, bench_config.SHORT.get(key, ""))
        w.blank()
        w.pairs([("Default", spec["default"] or "(empty)")] + ([("Unit", spec["unit"])] if spec.get("unit") else []))
        w.blank()
        w.help_text(spec["help"])
        if spec.get("options"):
            w.section("Values")
            w.pairs([(o, " ".join(m.replace("#", "").split())) for o, m in spec["options"].items()])
        w.section("Give it")
        w.command(f"{key}=<value>", "a line in a config file (campaigns/), for every run of it")
        w.command(f"make run CONFIG=<file> SET=\"{key}=<value>\"", "for this run only, winning over the file")
        home = help_topics.topic_of_setting(key)
        if home:
            w.para(f"More: make help {home}")
        return 0
    if what == "plugin":
        kind, name = key
        card = next(c for c in plugins.catalog(kind) if c.key == name)
        title, about, setting = plugins.KINDS[kind]
        w.title(f"{name}", f"a {setting} plugin: {about}")
        w.blank()
        _plugin_block(w, card, len(card.key) + 2)
        if card.details:
            w.section("Details")
            for para in card.details.split("\n\n"):
                w.para(" ".join(para.split()))
        home = help_topics.topic_of_kind(kind)
        w.blank()
        more = f" · More: make help {home}" if home else ""
        w.para(f"File: tools/plugins/{kind}/{name.replace('-', '_')}.py{more}")
        return 0
    if what == "unknown":
        if word:
            w.para(f"No help topic '{word}'." + (f" Did you mean: {', '.join(key)}?" if key else ""))
            w.blank()
        w.title("Help topics", "make help <topic>")
        w.blank()
        w.pairs([(name, t["title"]) for name, t in help_topics.TOPICS.items()])
        w.blank()
        w.para("Also one setting (make help METERS) or one plugin (make help oha). "
               "Every command: make help-all.")
        return 0
    t = help_topics.TOPICS[key]
    w.title(t["title"], f"make help {key}")
    w.blank()
    w.para(t["intro"])
    if t.get("flow"):
        _map_parts(w, t)
    if t.get("steps"):
        w.section("How")
        w.steps(t["steps"])
    if t.get("kind"):
        title, about, setting = plugins.KINDS[t["kind"]]
        w.section(f"{title} ({setting})", f"each is one file in tools/plugins/{t['kind']}/; a new file adds one")
        cards = sorted((c for c in plugins.catalog(t["kind"]) if c.selectable), key=lambda c: not c.primary)
        name_w = max(len(c.key) for c in cards) + 2
        for card in cards:
            _plugin_block(w, card, name_w)
    if t.get("machine_profiles"):
        w.section("Machine profiles (MACHINE=)")
        w.pairs(bench_config.machine_profile_rows())
    if t.get("pieces"):
        w.section("Pieces (USE=)")
        w.pairs([(name, about) for _, name, about, _ in bench_config.profiles_rows()])
    if t.get("settings"):
        w.section("Settings", "make help <SETTING> explains one; make show lists the values a run would use")
        w.pairs([(k, f"{bench_config.SHORT.get(k, '')}  (default: {bench_config.SCHEMA[k]['default'] or 'empty'})")
                 for k in t["settings"]])
    if t.get("examples"):
        w.section("Examples")
        for cmd, why in t["examples"]:
            w.command(cmd, why)
    if t.get("notes"):
        w.section("Good to know")
        w.bullets(t["notes"])
    if t.get("see"):
        w.blank()
        w.para("See also: " + ", ".join(f"make help {x}" for x in t["see"]))
    return 0


def help_all(makefile="Makefile", console=None):
    """Every make target with its ## description, read from the Makefile (so it is never out of date), in the
    groups of help_topics.ALL_GROUPS; a target in no group comes under "Other"."""
    import re
    import help_topics
    try:
        with open(makefile, encoding="utf-8") as fh:
            items = dict(re.findall(r"^([a-zA-Z0-9_%-]+):[^#\n]*## (.*)$", fh.read(), re.M))
    except OSError:
        return 1
    groups, seen = [], set()
    for title, names in help_topics.ALL_GROUPS:
        rows = [(n, items[n]) for n in names if n in items]
        seen.update(n for n, _ in rows)
        if rows:
            groups.append((title, rows))
    other = [(n, t) for n, t in items.items() if n not in seen]
    if other:
        groups.append(("Other", other))
    w = Writer(console)
    w.title("Every command", "make help-all · make help shows the main ones and how they fit together")
    key_w = max(len(n) for n in items) + 7
    for title, rows in groups:
        w.section(title)
        w.pairs([(f"make {n}", t) for n, t in rows], key_w=key_w)
    return 0


def main():
    ap = argparse.ArgumentParser(description="The terminal view of a measurement")
    sub = ap.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("header")
    h.add_argument("folder")
    h.add_argument("--config", default="")
    h.add_argument("--set", dest="settings", default="")
    h.add_argument("--log", default="")
    lv = sub.add_parser("live")
    lv.add_argument("folder")
    e = sub.add_parser("end")
    e.add_argument("folder")
    e.add_argument("--state", default="finished", choices=("finished", "stopped", "error"))
    e.add_argument("--log", default="")
    for name in ("status", "watch"):
        s = sub.add_parser(name)
        s.add_argument("folder", nargs="?")
    sub.add_parser("profiles")
    sh = sub.add_parser("show")
    sh.add_argument("config")
    sh.add_argument("--set", dest="settings", action="append", default=[])
    sh.add_argument("--all", action="store_true")
    sub.add_parser("help-all")
    sub.add_parser("overview")
    tp = sub.add_parser("topic")
    tp.add_argument("word", nargs="?", default="")
    sy = sub.add_parser("say")
    sy.add_argument("kind", choices=sorted(KINDS))
    sy.add_argument("text", nargs="+")
    args = ap.parse_args()
    console = make_console()
    try:
        if args.cmd == "header":
            header(args.folder, args.config, args.settings, args.log, console)
        elif args.cmd == "live":
            follow(args.folder, console)
        elif args.cmd == "end":
            end(args.folder, args.state, args.log, console)
        elif args.cmd == "status":
            return status(args.folder, console)
        elif args.cmd == "watch":
            return watch(args.folder, console)
        elif args.cmd == "profiles":
            profiles(console)
        elif args.cmd == "show":
            return show(args.config, " ".join(args.settings), args.all, console)
        elif args.cmd == "help-all":
            return help_all(console=console)
        elif args.cmd == "overview":
            return overview(console)
        elif args.cmd == "topic":
            return topic(args.word, console)
        elif args.cmd == "say":
            say(console, args.kind, " ".join(args.text))
    except BrokenPipeError:                                 # the terminal went away: nothing to show it on
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
