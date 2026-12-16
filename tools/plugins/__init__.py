"""Plugins: one file per plugin, five kinds, one folder each.

  loadgen/   what sends the load            (LOAD_TOOL)
  meter/     how the energy is measured     (METERS)
  client/    where the load tool runs       (CLIENT)
  deploy/    where the server runs          (DEPLOY)
  workload/  what load the server gets      (MEASURE)

The plugins of each kind are the files of its folder; make help map and make help <kind topic> list them.

`make new-plugin KIND=<kind> NAME=<name>` writes one, ready to fill in (tools/new_plugin.py).

A new plugin is one file with a class `Plugin` that has the methods of the base class in its folder's __init__.py,
and four plain facts at the top of the class for `make help` and the config checks (catalog() below reads them
from the file without importing it, so they work on a machine where the plugin itself could not run):

    about = "what it is, in one line"
    needs = ("what must be installed or plugged in", ...)
    settings = ("THE_CONFIG_KEYS", "IT_READS")
    usage = "KEY=value that selects it"

Optional: `selectable = False` (not offered in configs, e.g. loadgen idle), `primary = True` (a meter that fills
the main Container and Host Energy columns). Nothing else changes: the config checks and the help list it by itself.

`make doctor` asks each chosen plugin whether this machine has what it needs: the class method
`check(settings) -> [(state, what, fix)]` (state "ok", "warn" or "fail"; `fix` what to do, or ""). The base classes
give a sensible default (a meter's `tool` on PATH, a load tool's version command), so a plugin adds one only for
what is its own (a port, a kernel counter, a login).
"""
import ast
import importlib
import os
import pkgutil
from dataclasses import dataclass, field


def names(kind):
    """The plugins of one kind (deploy, workload, meter), by file name; for meter only the primary ones (--meter)."""
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), kind)
    found = sorted(m.name for m in pkgutil.iter_modules([folder]) if not m.name.startswith("_"))
    if kind == "meter":
        primary = {c.key for c in catalog("meter") if c.primary}
        found = [n for n in found if n in primary]
    return found


def side_meter(name):
    """The Plugin class of a side meter (METERS after the first name): plugins/meter/<name>.py."""
    cards = {c.key: c for c in catalog("meter")}
    if name not in cards or cards[name].primary:
        raise ValueError(f"no side meter '{name}' (available: {', '.join(k for k, c in cards.items() if not c.primary)})")
    return importlib.import_module(f"plugins.meter.{name}").Plugin


def plugin_class(kind, key):
    """The Plugin class of the plugin named `key` in configs (any kind; "k6-paced" is k6_paced.py)."""
    card = next((c for c in catalog(kind) if c.key == key), None)
    if card is None:
        raise ValueError(f"no {kind} plugin '{key}'")
    return importlib.import_module(f"plugins.{kind}.{card.module}").Plugin


def chosen(cfg):
    """[(kind, name, setting)] of the plugins a measurement's settings use, in the order of a run."""
    out = [("deploy", d, "DEPLOY") for d in cfg["DEPLOY"].split()]
    client = cfg["CLIENT"].split(":", 1)[0]
    out.append(("client", client, "CLIENT"))
    if client == "local" and any(k in ("static", "dynamic") for k in cfg["MEASURE"].split()):
        out.append(("loadgen", cfg["LOAD_TOOL"], "LOAD_TOOL"))
    out += [("meter", m, "METERS") for m in cfg["METERS"].split()]
    return out


def check(kind, key, settings):
    """[(state, what, fix)]: whether this machine has what one plugin needs (its class method `check`)."""
    try:
        cls = plugin_class(kind, key)
    except Exception as e:                                 # a plugin that cannot even be imported says so
        return [("fail", f"{key}: cannot be loaded ({e})", f"tools/plugins/{kind}/")]
    fn = getattr(cls, "check", None)
    if fn is None:
        return []
    try:
        return list(fn(settings))
    except Exception as e:
        return [("warn", f"{key}: its check failed ({e})", "")]


def load(kind, name):
    """The Plugin class of plugins/<kind>/<name>.py."""
    if name not in names(kind):
        raise ValueError(f"no {kind} plugin '{name}' (available: {', '.join(names(kind))})")
    return importlib.import_module(f"plugins.{kind}.{name}").Plugin


# ---------------------------------------------------------------- the catalog (make help, config checks)

KINDS = {
    "loadgen": ("Load generators", "what sends the load", "LOAD_TOOL"),
    "meter": ("Meters", "how the energy is measured", "METERS"),
    "client": ("Client machines", "where the load tool runs", "CLIENT"),
    "deploy": ("Deploy", "where the server runs", "DEPLOY"),
    "workload": ("Workloads", "what load the server gets", "MEASURE"),
}
CARD_FIELDS = ("about", "needs", "settings", "usage", "selectable", "primary", "name", "columns", "per_session",
               "required")


@dataclass
class Card:
    kind: str
    key: str                     # the name in configs: "oha", "k6-paced", "scaphandre", "ssh", "native"
    about: str = ""
    needs: tuple = ()
    settings: tuple = ()
    usage: str = ""
    selectable: bool = True
    primary: bool = False
    columns: tuple = ()          # side meters: their CSV columns
    per_session: bool = False    # side meters: one recorder for the whole measurement
    required: bool = False       # side meters: no readings stop the measurement
    details: str = ""            # the file's own description (its module docstring)
    module: str = ""             # its file name without .py (k6_paced for "k6-paced")
    problems: list = field(default_factory=list)


def _facts(path):
    """(module docstring, {field: value}) of class Plugin in one plugin file, read without importing it."""
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), path)
    facts = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Plugin":
            for item in node.body:
                if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name) \
                        and item.targets[0].id in CARD_FIELDS:
                    try:
                        facts[item.targets[0].id] = ast.literal_eval(item.value)
                    except ValueError:
                        pass
    return ast.get_docstring(tree) or "", facts


def catalog(kind):
    """[Card] of every plugin of one kind, in name order. A file that cannot be read gives a card with its problem."""
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), kind)
    cards = []
    for m in sorted(pkgutil.iter_modules([folder]), key=lambda m: m.name):
        if m.name.startswith("_"):
            continue
        card = Card(kind, m.name, module=m.name)
        try:
            doc, facts = _facts(os.path.join(folder, m.name + ".py"))
        except (OSError, SyntaxError) as e:
            card.problems.append(f"cannot be read: {e}")
            cards.append(card)
            continue
        # load generators and client machines are named in configs by their `name` (k6_paced.py is "k6-paced")
        if kind in ("loadgen", "client") and isinstance(facts.get("name"), str) and facts["name"]:
            card.key = facts["name"]
        for f in ("about", "usage"):
            setattr(card, f, str(facts.get(f, "")))
        for f in ("needs", "settings"):
            setattr(card, f, tuple(facts.get(f, ())))
        card.selectable = bool(facts.get("selectable", True))
        card.primary = bool(facts.get("primary", False))
        card.columns = tuple(facts.get("columns", ()))
        card.per_session = bool(facts.get("per_session", False))
        card.required = bool(facts.get("required", False))
        card.details = doc
        if not card.about:
            card.problems.append("no `about` line (see tools/plugins/__init__.py)")
        cards.append(card)
    return cards


def selectable(kind):
    """The names a config may choose for this kind, e.g. selectable("meter") -> ["psys", "scaphandre", "tc66"]."""
    return [c.key for c in catalog(kind) if c.selectable]
