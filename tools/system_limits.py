"""The Linux limits that can make a run fail because of the setup instead of the server (docs/DESIGN_PLUGINS.md 4.4).

- open files: every connection is an open file, in the load tool and in the server (each has its own limit);
- local ports: every client connection to the server takes one local port of the client machine;
- connection queues (somaxconn, tcp_max_syn_backlog): how many new connections may wait to be accepted. Recorded
  only: what a level needs depends on how fast the server accepts, so there is no fixed number to check against.

run.py calls check() before the first run; on any other machine:  python3 tools/system_limits.py --connections 25000
"""
import argparse
import json
import resource
import sys

MARGIN = 1000          # files and ports for everything else: the tool's own files, other programs, the meter


def _read(path):
    try:
        with open(path) as fh:
            return fh.read().split()
    except OSError:
        return None


def read():
    """The limits as they are now, for this program and the programs it starts."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    ports = _read("/proc/sys/net/ipv4/ip_local_port_range")
    somaxconn = _read("/proc/sys/net/core/somaxconn")
    syn = _read("/proc/sys/net/ipv4/tcp_max_syn_backlog")
    return {"open_files_soft": soft, "open_files_hard": hard,
            "local_ports": int(ports[1]) - int(ports[0]) + 1 if ports else None,
            "local_port_range": " ".join(ports) if ports else None,
            "somaxconn": int(somaxconn[0]) if somaxconn else None,
            "tcp_max_syn_backlog": int(syn[0]) if syn else None}


def problems(limits, connections, server_open_files=None):
    """What is too low for `connections` open at once; empty when all is fine. server_open_files: the server's own
    limit when it differs from this program's (a Docker container gets its own, --ulimit nofile)."""
    need = connections + MARGIN
    out = []
    if limits["open_files_hard"] < need:
        out.append(f"open files: at most {limits['open_files_hard']} per program, {connections} connections need "
                   f"{need} (raise the hard limit 'nofile' in /etc/security/limits.conf)")
    if server_open_files is not None and server_open_files < need:
        out.append(f"open files in the server container: {server_open_files}, {connections} connections need {need}")
    if limits["local_ports"] is not None and limits["local_ports"] < need:
        out.append(f"local ports: {limits['local_ports']} ({limits['local_port_range']}), {connections} connections "
                   f"need {need} (widen net.ipv4.ip_local_port_range)")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--connections", type=int, required=True, help="the most connections open at once")
    a = ap.parse_args()
    limits = read()
    print(json.dumps(limits, indent=1))
    bad = problems(limits, a.connections)
    for p in bad:
        print("TOO LOW:", p)
    if not bad:
        print(f"OK for {a.connections} connections")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
