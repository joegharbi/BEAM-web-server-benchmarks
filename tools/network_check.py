#!/usr/bin/env python3
"""The network between this machine (the server) and the client machine, measured before the runs (step 5b).

Only SSH and Python 3 are needed on the client (it has both for the load tools); nothing is installed there.

  delay and jitter   20 pings (ICMP), 0.2 s apart; where ping is blocked, 20 round trips inside one SSH session.
                     The median round trip is the delay, their spread (standard deviation) the jitter
  speed              64 MB sent through SSH each way; SSH encrypts, so on fast links (Thunderbolt, 10 Gbit/s) this
                     is a lower bound: the CPU limits it, not the cable
  clock difference   the client's clock read 5 times inside one SSH session; the read with the shortest round trip
                     counts, against the middle of that round trip (only recorded: every time of a run is taken on
                     this machine)
  server_host        the address of this machine as the client sees it (SSH_CONNECTION on the client)
  link               the network port this machine uses to reach the client: ethernet, thunderbolt, wifi,
                     container (the pretend client box) or routed (through a router: another network, a cloud)

  ./srv/bin/python3 tools/network_check.py user@host [--ssh-key KEY]
"""
import argparse
import json
import os
import socket
import statistics
import subprocess
import time

SSH_OPTS = ["-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=5"]
PINGS = 20
SPEED_BYTES = 64 * 1024 * 1024


def ssh_cmd(target, key=None):
    return ["ssh"] + SSH_OPTS + (["-i", key] if key else []) + [target]


def _host(target):
    return target.rpartition("@")[2]


def _ping(host):
    """Round trips in ms with ping (ICMP), 0.2 s apart; [] when ping is missing or blocked (common in clouds)."""
    try:
        r = subprocess.run(["ping", "-n", "-c", str(PINGS), "-i", "0.2", "-W", "2", host], capture_output=True,
                           text=True, timeout=PINGS * 0.2 + 10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [float(w[5:]) for line in r.stdout.splitlines() for w in line.split() if w.startswith("time=")]


def _echo(ssh):
    """Round trips in ms inside one SSH session (a line sent, the same line back): works wherever SSH does, but
    adds SSH's own work, about 1 ms (the client box: 1.03 ms this way, 0.10 ms with ping)."""
    p = subprocess.Popen(ssh + ["python3 -u -c 'import sys\nfor l in sys.stdin: sys.stdout.write(l)'"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    times = []
    try:
        for i in range(PINGS + 1):
            t = time.perf_counter()
            p.stdin.write(f"{i}\n")
            p.stdin.flush()
            if p.stdout.readline() != f"{i}\n":
                break
            if i:                                   # the first one also starts Python's loop: left out
                times.append((time.perf_counter() - t) * 1000)
            time.sleep(0.1)
    except OSError:
        pass
    finally:
        p.kill()
        p.wait()
    return times


def delay(target, ssh):
    """Delay (median round trip) and jitter (standard deviation of the round trips) in ms; None if neither works."""
    times, method = _ping(_host(target)), "ping, 20 round trips 0.2 s apart"
    if not times:
        times, method = _echo(ssh), "inside SSH (ping blocked), 20 round trips 0.1 s apart"
    if not times:
        return None
    return {"median_ms": round(statistics.median(times), 3), "min_ms": round(min(times), 3),
            "max_ms": round(max(times), 3), "jitter_ms": round(statistics.pstdev(times), 3), "samples": len(times),
            "method": method}


def speed(ssh):
    """Mbit/s to the client and from the client, 64 MB through SSH each way (a lower bound on fast links)."""
    block = b"\0" * (1024 * 1024)
    t = time.perf_counter()
    p = subprocess.Popen(ssh + ["cat > /dev/null"], stdin=subprocess.PIPE)
    for _ in range(SPEED_BYTES // len(block)):
        p.stdin.write(block)
    p.stdin.close()
    up_ok = p.wait() == 0
    up = time.perf_counter() - t
    t = time.perf_counter()
    r = subprocess.run(ssh + [f"head -c {SPEED_BYTES} /dev/zero"], capture_output=True)
    down = time.perf_counter() - t
    mbit = lambda s: round(SPEED_BYTES * 8 / s / 1e6)
    return {"to_client_mbit_s": mbit(up) if up_ok else None,
            "from_client_mbit_s": mbit(down) if r.returncode == 0 and len(r.stdout) == SPEED_BYTES else None,
            "method": "64 MB through SSH each way (encrypted: a lower bound on fast links)"}


def _clock(ssh):
    """The client's clock minus ours in ms, and its uncertainty (half the shortest of 5 round trips)."""
    p = subprocess.Popen(ssh + ["python3 -u -c 'import sys, time\nfor l in sys.stdin: print(repr(time.time()))'"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
    best = None
    try:
        for _ in range(6):
            t0 = time.time()
            p.stdin.write("t\n")
            p.stdin.flush()
            remote = float(p.stdout.readline())
            t1 = time.time()
            if best is None or t1 - t0 < best[1] - best[0]:
                best = (t0, t1, remote)
    except (OSError, ValueError):
        pass
    finally:
        p.kill()
        p.wait()
    if best is None:
        return None, None
    t0, t1, remote = best
    return round((remote - (t0 + t1) / 2) * 1000, 2), round((t1 - t0) / 2 * 1000, 2)


def about_client(ssh):
    """The address the client sees us at, its system and CPUs (one SSH call), and its clock against ours."""
    r = subprocess.run(ssh + ["echo $SSH_CONNECTION; uname -srm; nproc"], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"ssh exit {r.returncode}")
    conn, system, cpus = r.stdout.strip().splitlines()[:3]
    offset, uncertainty = _clock(ssh)
    return {"server_host": conn.split()[0], "clock_offset_ms": offset, "clock_uncertainty_ms": uncertainty,
            "client_system": system, "client_cpus": int(cpus)}


def link(client_host):
    """The kind of network port this machine reaches the client through, from the route the kernel picks."""
    try:
        addr = socket.getaddrinfo(client_host, None)[0][4][0]
        route = subprocess.run(["ip", "route", "get", addr], capture_output=True, text=True).stdout.split()
    except (OSError, socket.gaierror):
        return {"kind": "unknown"}
    dev = route[route.index("dev") + 1] if "dev" in route else ""
    sysdir = f"/sys/class/net/{dev}"
    try:                                  # the port's own speed (-1 or missing for wifi and virtual ports)
        with open(f"{sysdir}/speed") as fh:
            v = int(fh.read().strip())
            speed_mbit = v if v > 0 else None
    except (OSError, ValueError):
        speed_mbit = None
    if "via" in route:
        kind = "routed"
    elif os.path.exists(f"{sysdir}/wireless") or os.path.exists(f"{sysdir}/phy80211"):
        kind = "wifi"
    elif dev.startswith("thunderbolt") or "thunderbolt" in os.path.realpath(f"{sysdir}/device"):
        kind = "thunderbolt"
    elif os.path.exists(f"{sysdir}/bridge") or dev.startswith(("docker", "br-", "veth")):
        kind = "container"
    elif os.path.exists(f"{sysdir}/device"):
        kind = "ethernet"
    else:
        kind = "unknown"
    return {"kind": kind, "device": dev,           # a port's speed means something only for a real cable
            "port_speed_mbit_s": speed_mbit if kind in ("ethernet", "thunderbolt") else None}


def check(target, key=None):
    """Everything above, as one dict (saved as network.json in the run's folder)."""
    ssh = ssh_cmd(target, key)
    result = {"client": target, **about_client(ssh)}
    result["link"] = link(_host(target))
    result["delay"] = delay(target, ssh)
    result["speed"] = speed(ssh)
    return result


def reach(target, key, host, port):
    """Can the client open a TCP connection to the server's port? '' if yes, else the reason."""
    probe = (f"python3 -c \"import socket; socket.create_connection(({host!r}, {port}), timeout=5)\"")
    r = subprocess.run(ssh_cmd(target, key) + [probe], capture_output=True, text=True)
    return "" if r.returncode == 0 else (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1]


def summary(n):
    d, s, ln = n.get("delay") or {}, n["speed"], n["link"]
    speed_txt = (f"{s['to_client_mbit_s']}/{s['from_client_mbit_s']} Mbit/s to/from it (through SSH)"
                 if s["to_client_mbit_s"] else "speed not measured")
    delay_txt = f"delay {d['median_ms']:.2f} ms, jitter {d['jitter_ms']:.2f} ms" if d else "delay not measured"
    return (f"network to {n['client']}: {ln['kind']} ({ln.get('device', '?')}), {delay_txt}, {speed_txt}, "
            f"clock {'?' if n['clock_offset_ms'] is None else format(n['clock_offset_ms'], '+.1f')} ms, the client sees this machine at {n['server_host']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", help="user@host of the client")
    ap.add_argument("--ssh-key")
    a = ap.parse_args()
    n = check(a.target, a.ssh_key)
    print(summary(n))
    print(json.dumps(n, indent=2))
