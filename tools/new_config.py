#!/usr/bin/env python3
"""make new: build a measurement file of your own, step by step, in the terminal.

    python3 tools/new_config.py [--from FILE]

1. Start from a ready measurement file (a copy), from ready-made pieces, or from the defaults.
2. What to measure, which servers, which machine profile (Enter keeps what is there).
3. The settings it would use, as in make show; change any with KEY=VALUE (checked at once), ? KEY explains one.
4. save NAME writes campaigns/NAME.config and prints the command that runs it. Nothing is measured here.

Everything it does can be done without questions as well: make show CONFIG=... USE=... SET=... SAVE=...
"""
import argparse
import fnmatch
import glob
import os
import re
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bench_config  # noqa: E402
import ui  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAMPAIGNS = os.path.join(ROOT, "campaigns")
BENCHMARKS = os.path.join(ROOT, "benchmarks")
# The measurement kinds that use the servers of another folder
SERVER_TYPE = {"concurrency": "websocket", "payload": "websocket"}


class Quit(Exception):
    """The user left (q, Ctrl-C, end of input): nothing is saved."""


def ask(prompt):
    try:
        answer = input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        raise Quit
    if answer.strip().lower() in ("q", "quit", "exit"):
        raise Quit
    return answer.strip()


def first_comment(path):
    """The first comment line of a file, without the #."""
    try:
        with open(path, encoding="utf-8") as fh:
            return next((ln.lstrip("# ").strip() for ln in fh if ln.startswith("#") and ln.strip("# \n")), "")
    except OSError:
        return ""


def campaign_files():
    """The ready measurement files: campaigns/**/*.config (not custom.config, the file of make run USE=...)."""
    files = sorted(glob.glob(os.path.join(CAMPAIGNS, "**", "*.config"), recursive=True))
    return [os.path.relpath(f, ROOT) for f in files if os.path.basename(f) != "custom.config"]


def servers_of(kinds):
    """The server folder names (a Dockerfile inside) of the measurement kinds, sorted."""
    types = {SERVER_TYPE.get(k, k) for k in kinds}
    found = set()
    for t in types:
        for root, _, files in os.walk(os.path.join(BENCHMARKS, t)):
            if "Dockerfile" in files:
                found.add(os.path.basename(root))
    return sorted(found)


def set_lines(text, pairs):
    """The text with KEY=VALUE lines: a line already there is replaced where it stands, a new one is added at the
    end under one '# Changed with make new' note."""
    lines = text.rstrip("\n").splitlines()
    note = "# Changed with make new:"
    for key, value in pairs:
        line = f"{key}={value}"
        at = [i for i, ln in enumerate(lines) if not ln.lstrip().startswith("#") and ln.split("=", 1)[0].strip() == key]
        if at:
            lines[at[-1]] = line
            for i in reversed(at[:-1]):
                del lines[i]
        else:
            if note not in lines:
                lines += ["", note]
            lines.append(line)
    return "\n".join(lines) + "\n"


class Builder:
    """The measurement file being built (its text), checked as a whole after every change."""

    def __init__(self, text, source=""):
        self.text = text
        self.source = source                 # the file it started from, for the saved file's first lines
        self.folder = os.path.dirname(os.path.join(ROOT, source)) if source else CAMPAIGNS

    def value(self, key):
        seen, _ = bench_config._read(self.text)
        return seen[key][1] if key in seen else ""

    def _tmp(self):
        # Next to the file it came from, so a USE=x.config or MACHINE=x.config next to it is still found
        fd, path = tempfile.mkstemp(prefix=".make-new-", suffix=".config", dir=self.folder)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(self.text)
        return path

    def check(self, text=None):
        """None when the file is fine, else the error (each line saying which setting)."""
        old, self.text = self.text, text if text is not None else self.text
        path = self._tmp()
        try:
            bench_config.load(path)
            return None
        except (bench_config.ConfigError, OSError) as e:
            return re.sub(r"(?m)^line \d+: ", "", str(e))     # lines of a temporary file mean nothing to the user
        finally:
            os.remove(path)
            self.text = old

    def change(self, pairs):
        """Apply [(KEY, VALUE)]; returns the error and keeps the old text when the result is not valid."""
        unknown = [k for k, _ in pairs if k not in bench_config.SCHEMA]
        if unknown:
            import difflib
            hints = [difflib.get_close_matches(k.upper(), bench_config.SCHEMA, n=1) for k in unknown]
            return "\n".join(f"{k} is not a setting" + (f"; did you mean {h[0]}?" if h else "") for k, h in
                             zip(unknown, hints))
        new = set_lines(self.text, pairs)
        error = self.check(new)
        if error is None:
            self.text = new
        return error

    def show(self, console, every=False, title=""):
        path = self._tmp()
        try:
            return ui.show(path, "", every, console, title=title)
        finally:
            os.remove(path)

    def saved_text(self, name):
        head = [f"# {name}: made with make new on {date.today().isoformat()}"
                + (f", from {self.source}" if self.source else ""),
                f"#   make run CONFIG=campaigns/{name}.config"]
        if self.source:
            head.append("# The notes below come from that file and may not fit every change made since.")
        return "\n".join(head) + "\n" + self.text

    def save(self, name):
        """Write campaigns/<name>.config; returns its path. Raises ValueError (bad name, exists) and OSError."""
        name = name.removesuffix(".config").strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+(/[A-Za-z0-9_.\-]+)*", name) or ".." in name.split("/"):
            raise ValueError("a name has letters, digits, - _ . and / for a folder, e.g. mine/static-quick")
        path = os.path.join(CAMPAIGNS, f"{name}.config")
        if os.path.exists(path):
            raise ValueError(f"campaigns/{name}.config exists already; choose another name")
        text = self.saved_text(name)
        if self.source and os.path.dirname(path) != self.folder and re.search(r"^(USE|MACHINE)=.*\.config", text, re.M):
            raise ValueError("this file uses a .config next to the one it came from: save it in the same folder")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


# -- the questions ---------------------------------------------------------------------------------------------

def choose(w, title, rows, allow_none="", one_line=False):
    """A numbered list; returns the index chosen, or None for Enter (when allow_none names what Enter does).
    one_line: each text cut to one line (long lists)."""
    w.section(title)
    name_w = max(len(name) for name, _ in rows) + 2
    num_w = len(str(len(rows)))
    keys = [f"{i:>{num_w}}  {name:<{name_w}}" for i, (name, _) in enumerate(rows, 1)]
    room = max(20, w.width - len(keys[0]) - 4)
    w.pairs([(k, _short(about, room) if one_line else about) for k, (_, about) in zip(keys, rows)])
    while True:
        answer = ask(f"  Number{f' (Enter: {allow_none})' if allow_none else ''}: ")
        if not answer and allow_none:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(rows):
            return int(answer) - 1
        names = [r[0] for r in rows]
        if answer.removesuffix(".config") in names:
            return names.index(answer.removesuffix(".config"))
        print(f"  Type a number from 1 to {len(rows)}" + (", or Enter" if allow_none else "") + "; q leaves.")


def start(w, from_file):
    if from_file:
        with open(from_file, encoding="utf-8") as fh:
            return Builder(fh.read(), os.path.relpath(os.path.abspath(from_file), ROOT))
    i = choose(w, "1. Start from", [("a ready measurement file", "a copy of one in campaigns/, to change"),
                                    ("ready-made pieces", "load, size, ... stacked (make help pieces)"),
                                    ("nothing", "the defaults")])
    if i == 0:
        files = campaign_files()
        j = choose(w, "Measurement files (campaigns/)",
                   [(os.path.relpath(f, "campaigns")[:-7], first_comment(os.path.join(ROOT, f))) for f in files],
                   one_line=True)
        with open(os.path.join(ROOT, files[j]), encoding="utf-8") as fh:
            return Builder(fh.read(), files[j])
    text = "# A measurement file of my own (make new)\n"
    if i == 1:
        chosen = []
        by_kind = {}
        for _, name, about, _ in bench_config.profiles_rows():
            by_kind.setdefault(name.split("/", 1)[0], []).append((name, about))
        for kind, rows in by_kind.items():
            j = choose(w, f"Pieces: {kind}", rows, allow_none=f"no {kind} piece")
            if j is not None:
                chosen.append(rows[j][0])
        if chosen:
            text += f"USE={' '.join(chosen)}\n"
    return Builder(text)


def what_and_where(w, b):
    """What to measure, the servers, the machine profile; Enter keeps the value the file gives."""
    kinds = b.value("MEASURE") or bench_config.SCHEMA["MEASURE"]["default"]
    w.section("2. What to measure (MEASURE)")
    w.para("  Kinds: " + " ".join(bench_config.MEASUREMENT_KINDS) + "  (several separated by spaces)")
    while True:
        answer = ask(f"  Kinds (Enter keeps: {_short(kinds)}): ")
        if not answer:
            break
        error = b.change([("MEASURE", answer)])
        if error is None:
            kinds = answer
            break
        ui.say(w.c, "fail", error)

    servers = servers_of(kinds.split())
    current = b.value("SERVERS")
    w.section("3. Which servers (SERVERS)")
    w.para(f"  {len(servers)} servers for {kinds}:")
    _columns(w, servers)
    w.para("  Names separated by spaces; * matches any text (st-erlang-*); all = every one of them.")
    while True:
        answer = ask(f"  Servers (Enter keeps: {_short(current) or 'all'}): ")
        if not answer:
            break
        names = [] if answer == "all" else _expand(answer.split(), servers)
        if names is None:
            continue
        error = b.change([("SERVERS", " ".join(names))])
        if error is None:
            print(f"  {len(names) or len(servers)} servers")
            break
        ui.say(w.c, "fail", error)

    rows = bench_config.machine_profile_rows()
    machine = b.value("MACHINE") or bench_config.SCHEMA["MACHINE"]["default"]
    j = choose(w, "4. Machine profile (MACHINE): how quiet the machine is made", rows, allow_none=f"keep {machine}")
    if j is not None:
        b.change([("MACHINE", rows[j][0])])


def _short(text, n=50):
    return text if len(text) <= n else text[:n - 3] + "..."


def _expand(words, servers):
    out = []
    for word in words:
        found = fnmatch.filter(servers, word) if any(c in word for c in "*?[") else [word] if word in servers else []
        if not found:
            print(f"  No server matches {word}" + (f"; did you mean {' '.join(_near(word, servers))}?"
                                                    if _near(word, servers) else ""))
            return None
        out += [s for s in found if s not in out]
    return out


def _near(word, names):
    import difflib
    return difflib.get_close_matches(word, names, n=2)


def _columns(w, names):
    if not names:
        print("  (none found in benchmarks/)")
        return
    width = max(len(n) for n in names) + 2
    per_line = max(1, (w.width - 2) // width)
    for i in range(0, len(names), per_line):
        print("  " + "".join(f"{n:<{width}}" for n in names[i:i + per_line]).rstrip())


EDIT_HELP = (("KEY=VALUE", "change a setting, e.g. REPEATS=3 or HTTP_RATES=\"2000 8000\" (several on one line)"),
             ("? KEY", "what one setting means (? alone: these commands)"),
             ("show", "the settings again; all: every setting, defaults too"),
             ("save NAME", "write campaigns/NAME.config"),
             ("q", "leave without saving"))


def edit(w, b):
    w.section("5. The settings it would use")
    b.show(w.c, title="Your measurement file")
    w.section("Change, check, save")
    w.pairs(EDIT_HELP)
    while True:
        answer = ask("> ")
        if not answer:
            continue
        word = answer.split()[0].lower()
        if answer.startswith("?"):
            key = answer[1:].strip()
            if key:
                ui.topic(key, w.c)
            else:
                w.pairs(EDIT_HELP)
        elif word in ("show", "all"):
            b.show(w.c, every=word == "all", title="Your measurement file")
        elif word == "save":
            name = answer.split(None, 1)[1] if len(answer.split()) > 1 else ask("  Name (e.g. mine/static-quick): ")
            try:
                path = b.save(name)
            except (ValueError, OSError) as e:
                ui.say(w.c, "fail", str(e))
                continue
            rel = os.path.relpath(path, ROOT)
            ui.say(w.c, "ok", f"Saved as {rel}")
            w.command(f"make run CONFIG={rel}", "measure it")
            w.command(f"make show CONFIG={rel}", "look at it again")
            w.command(f"make new FROM={rel}", "change it again")
            return 0
        elif "=" in answer:
            try:
                pairs = bench_config.split_settings(answer)
            except (bench_config.ConfigError, ValueError) as e:
                ui.say(w.c, "fail", str(e))
                continue
            error = b.change(pairs)
            if error:
                ui.say(w.c, "fail", error)
            else:
                ui.say(w.c, "ok", ", ".join(f"{k}={v}" for k, v in pairs) + "  (show: the whole table)")
        else:
            print("  Not understood; ? lists the commands.")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a measurement file of your own, step by step")
    ap.add_argument("--from", dest="from_file", default="", help="start from a copy of this measurement file")
    args = ap.parse_args(argv)
    console = ui.make_console()
    w = ui.Writer(console)
    w.title("A measurement file of your own", "make new · q leaves at any time, nothing is saved until you say so")
    if args.from_file and not os.path.isfile(args.from_file):
        ui.say(console, "fail", f"FROM: no file {args.from_file}")
        return 1
    try:
        b = start(w, args.from_file)
        error = b.check()
        if error:
            ui.say(console, "fail", "The file it starts from has problems; change them below:\n" + error)
        what_and_where(w, b)
        return edit(w, b)
    except Quit:
        ui.say(console, "info", "Left; nothing saved.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
