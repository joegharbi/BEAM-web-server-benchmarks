#!/usr/bin/env python3
"""make new-plugin KIND=<kind> NAME=<name> [BASE=<class>]: a new plugin file, ready to fill in.

    python3 tools/new_plugin.py KIND NAME [--base CLASS]

Writes tools/plugins/<kind>/<name>.py with the card `make help` reads (about, needs, settings, usage), and one
method for each one the base class asks for, with the base class's own description of it. Everything is read from
the kind's base class (tools/plugins/<kind>/__init__.py), so a new kind or a changed contract needs no change here.
The new plugin is in the help, the config checks and make doctor at once; make check tells what is still missing.
"""
import argparse
import importlib
import inspect
import os
import re
import sys
import textwrap

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import plugins  # noqa: E402

PLUGINS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugins")
TODO = "TODO"


def base_classes(kind):
    """{name: class} of the base classes of a kind: the classes of its __init__.py that have methods."""
    mod = importlib.import_module(f"plugins.{kind}")
    return {n: c for n, c in inspect.getmembers(mod, inspect.isclass)
            if c.__module__ == mod.__name__ and _methods(c)}


def _methods(cls):
    """[(name, is_classmethod, signature, docstring, must)] of the methods a base class defines; must = the base only
    raises NotImplementedError (the plugin has to write it)."""
    out = []
    for name, raw in cls.__dict__.items():
        if name.startswith("__") and name != "__init__":
            continue
        is_cm = isinstance(raw, classmethod)
        fn = raw.__func__ if is_cm else raw
        if not inspect.isfunction(fn) or name == "__init__":
            continue
        src = inspect.getsource(fn)
        out.append((name, is_cm, str(inspect.signature(fn)), inspect.getdoc(fn) or "",
                    "NotImplementedError" in src))
    return out


def _attributes(cls):
    """[(name, value)] of the plain class attributes of a base class (name, columns, ...), in order."""
    return [(n, v) for n, v in cls.__dict__.items()
            if not n.startswith("_") and not callable(v) and not isinstance(v, (classmethod, staticmethod, property))]


def config_name(kind, name):
    """The name configs use: load generators and clients have their own `name` (k6-paced); the other kinds are named
    by their file (plugins/__init__.py catalog), where - cannot be."""
    return name if kind in ("loadgen", "client") else name.replace("-", "_")


def render(kind, name, base_name, base):
    """The text of the new plugin file."""
    key = config_name(kind, name)
    lines = [f'"""{TODO}: {key}, a {kind} plugin. One paragraph: what it is, how it works, what to know when using it',
             f'(shown by make help {key})."""',
             f"from plugins.{kind} import {base_name}", "", "",
             f"class Plugin({base_name}):",
             "    # What `make help` says about it (read from this file, never imported for that)",
             f'    about = "{TODO}: what it is, in one line"',
             f'    needs = ("{TODO}: what must be installed or plugged in",)',
             "    settings = ()            # the config keys it reads, e.g. (\"HTTP_RATES\",)",
             f'    usage = "{plugins.KINDS[kind][2]}={key}"']
    card = set(plugins.CARD_FIELDS)
    for attr, value in _attributes(base):
        if attr in ("about", "needs", "settings", "usage"):
            continue
        if attr == "name":
            value = key
        elif attr not in card and value in ("", None, (), []):
            value = value                                # keep the base's empty default, to be filled in
        lines.append(f"    {attr} = " + (f'"{value}"' if isinstance(value, str) else repr(value)))
    musts = [m for m in _methods(base) if m[4]]
    optional = [m for m in _methods(base) if not m[4]]
    for mname, is_cm, sig, doc, _ in musts + [m for m in optional if m[0] == "check"]:
        lines.append("")
        if is_cm:
            lines.append("    @classmethod")
        lines.append(f"    def {mname}{sig}:")
        if doc:
            lines.append('        """' + doc.splitlines()[0])
            for d in doc.splitlines()[1:]:
                lines.append(("        " + d).rstrip())
            lines.append('        """')
        if mname == "check":
            lines.append("        # make doctor: [(\"ok\" | \"warn\" | \"fail\", what, what to do)]; the base class's own check:")
            lines.append(f"        return super().check(settings)" if is_cm else "        return []")
        else:
            lines.append(f'        raise NotImplementedError("{TODO}: {mname}")')
    others = [m[0] for m in optional if m[0] != "check"]
    if others:
        lines += ["", "    # The base class has a default for these; write one only to change it: " + ", ".join(others)]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="A new plugin file, ready to fill in")
    ap.add_argument("kind", nargs="?", default="")
    ap.add_argument("name", nargs="?", default="")
    ap.add_argument("--base", default="")
    a = ap.parse_args(argv)
    kinds = list(plugins.KINDS)
    if a.kind not in kinds:
        print(f"KIND must be one of: {', '.join(kinds)}  (e.g. make new-plugin KIND=meter NAME=wattmeter)")
        return 1
    if not re.fullmatch(r"[a-z][a-z0-9-]*", a.name or ""):
        print("NAME: small letters, digits and -, starting with a letter (e.g. NAME=wattmeter)")
        return 1
    path = os.path.join(PLUGINS_DIR, a.kind, a.name.replace("-", "_") + ".py")
    known = [c.key for c in plugins.catalog(a.kind)]
    if os.path.exists(path) or config_name(a.kind, a.name) in known:
        print(f"There is a {a.kind} plugin '{a.name}' already: {os.path.relpath(path)}")
        return 1
    bases = base_classes(a.kind)
    if a.base:
        if a.base not in bases:
            print(f"BASE must be one of: {', '.join(bases)}")
            return 1
        base_name = a.base
    elif len(bases) == 1:
        base_name = next(iter(bases))
    else:
        print(f"A {a.kind} plugin builds on one of these; choose with BASE=:")
        for n, c in bases.items():
            print(f"  {n:<14} {(inspect.getdoc(c) or '').splitlines()[0]}")
        return 1
    text = render(a.kind, a.name, base_name, bases[base_name])
    compile(text, path, "exec")                            # never write a file that is not valid Python
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    rel = os.path.relpath(path, os.path.dirname(PLUGINS_DIR.rstrip("/")) + "/..")
    must = [m[0] for m in _methods(bases[base_name]) if m[4]]
    print(f"Wrote {rel}: a {a.kind} plugin on {base_name}.")
    print(textwrap.fill(f"Fill in the TODO lines: the card at the top (make help reads it) and {', '.join(must)}.",
                        width=100))
    for cmd, why in ((f"make help {config_name(a.kind, a.name)}", "its help page, from the card"),
                     (f"make doctor SET=\"{plugins.KINDS[a.kind][2]}=...\"", "whether this machine has what it needs"),
                     ("make check", "the tests: they also check that every plugin keeps its contract")):
        print(f"  {cmd:<34} {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
