#!/usr/bin/env python3
"""Runs one load tool on a client machine, for the ssh client location (tools/plugins/client/ssh.py, step 5).

    python3 remote_run.py RUSAGE_FILE [NAME=VALUE ...] -- COMMAND ...

Starts COMMAND with these extra environment variables; its input, output and errors are this program's (so they
travel over SSH). When it ends: its CPU time (all its threads and children) and its exit code go to RUSAGE_FILE as
JSON, with the client's clock times right before it started and right after it ended (start_epoch,
end_epoch: the load window without SSH's own start and the copying back), and this program ends with the same
exit code. Only the standard library: it runs on whatever the client has.
"""
import json
import os
import subprocess
import sys
import time


def main():
    rusage_file, rest = sys.argv[1], sys.argv[2:]
    split = rest.index("--")
    env = dict(os.environ, **dict(item.split("=", 1) for item in rest[:split]))
    start = time.time()
    proc = subprocess.Popen(rest[split + 1:], env=env)
    _, status, usage = os.wait4(proc.pid, 0)
    end = time.time()
    code = os.waitstatus_to_exitcode(status)
    with open(rusage_file, "w") as fh:
        json.dump({"cpu_s": usage.ru_utime + usage.ru_stime, "exit": code, "max_rss_kb": usage.ru_maxrss,
                   "start_epoch": start, "end_epoch": end}, fh)
    sys.exit(code if code >= 0 else 128 - code)


if __name__ == "__main__":
    main()
