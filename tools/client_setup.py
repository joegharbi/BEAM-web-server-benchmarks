#!/usr/bin/env python3
"""Step 6d: the client machine of a campaign (CLIENT=ssh:user@address), prepared once before the first run.

  1. the network check (tools/network_check.py): link kind, delay, speed, clock offset;
  2. this machine's pinned load tools copied to the client when they changed (plugins/client/ssh.py sync, step 5c);
  3. the chosen load tool must start there as it does here (step 5d).

Everything goes into network.json in the results folder (the client's address only there, never in the CSVs).
Prints shell lines for run_benchmarks.sh (CLIENT_ROOT, CLIENT_SERVER_HOST, CLIENT_LINK, CLIENT_CLOCK_MS: the
client's clock minus this one's); messages go to stderr.
Exit 1 with the reason when the client is not usable.

  client_setup.py RESULTS_DIR user@address --tool oha [--key FILE] [--server-host auto] [--link auto] [--wifi off]
"""
import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import network_check  # noqa: E402
from plugins.client import ssh as ssh_client  # noqa: E402
from plugins.workload import http  # noqa: E402


def say(text):
    print(text, file=sys.stderr, flush=True)


def first_line(r):
    return ((r.stdout or r.stderr).strip().splitlines() or [""])[0]


def tool_on_client(target, key, root, tool):
    """Step 5d for one tool: (its version line there, its version line here). SystemExit when it does not start."""
    cmd = http.load_generator(tool, "http://localhost/").version_command()
    if not cmd:
        return "", ""
    here = subprocess.run(cmd, capture_output=True, text=True)
    probe = ssh_client.Plugin(target, os.path.join(ssh_client.ROOT, ".client-probe"), key=key, remote_root=root)
    there = subprocess.run(probe.ssh + [target, shlex.join(probe._map(c) for c in cmd)], capture_output=True, text=True)
    if there.returncode != here.returncode or not first_line(there):
        why = (there.stderr or there.stdout).strip().splitlines()
        raise SystemExit(f"{tool} does not start on the client {target}: {why[-1] if why else f'exit {there.returncode}'}"
                         + (" (wrk2 needs OpenSSL there)" if tool == "wrk2" else ""))
    return first_line(there), first_line(here)


def prepare(results_dir, target, key, tool, server_host="auto", link="auto", wifi="unchanged"):
    """The three checks; returns the network dict as saved in network.json."""
    key = key or None
    if not shutil.which("ssh"):
        raise SystemExit("ssh is not installed on this machine (Debian/Ubuntu: sudo apt install openssh-client)")
    try:
        net = network_check.check(target, key)
    except RuntimeError as e:
        hint = ("\n  ENV_WIFI=off has turned this machine's Wi-Fi off; keep it on (SET=\"ENV_WIFI=unchanged\") when "
                "the client is reached over Wi-Fi") if wifi == "off" else ""
        raise SystemExit(f"the client {target} does not answer over SSH: {e}{hint}")
    try:
        root, done = ssh_client.sync(target, key)
    except RuntimeError as e:
        raise SystemExit(f"the client {target}: {e}")
    say(f"Client tools in {root}: {done}")
    there, here = tool_on_client(target, key, root, tool)
    say(f"{tool} on the client: {there}" + ("" if there == here else f" (this machine: {here})"))
    net["server_host"] = net["server_host"] if server_host == "auto" else server_host
    net["client_root"], net["load_tool"] = root, tool
    net["tool_version"] = {"client": there, "here": here}
    if link not in ("auto", net["link"]["kind"]):
        say(f"WARNING: LINK={link}, but the network check found {net['link']['kind']}")
    with open(os.path.join(results_dir, "network.json"), "w") as fh:
        json.dump(net, fh, indent=2)
    say(network_check.summary(net) + f"; the tool sends to {net['server_host']}")
    return net


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results_dir")
    ap.add_argument("target", help="user@address of the client")
    ap.add_argument("--tool", required=True)
    ap.add_argument("--key", default="")
    ap.add_argument("--server-host", default="auto")
    ap.add_argument("--link", default="auto")
    ap.add_argument("--wifi", default="unchanged")
    a = ap.parse_args()
    try:
        net = prepare(a.results_dir, a.target, a.key, a.tool, a.server_host, a.link, a.wifi)
    except SystemExit as e:
        say(f"[ERROR] {e}")
        return 1
    for k, v in (("CLIENT_ROOT", net["client_root"]), ("CLIENT_SERVER_HOST", net["server_host"]),
                 ("CLIENT_LINK", net["link"]["kind"]), ("CLIENT_CLOCK_MS", net.get("clock_offset_ms") or 0)):
        print(f"{k}={shlex.quote(str(v))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
