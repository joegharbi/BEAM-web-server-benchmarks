#!/bin/bash
# Run a command while keeping sudo auth alive.
# Usage: ./scripts/make_with_sudo_keepalive.sh <cmd> [args...]
set -euo pipefail

if [ "$#" -eq 0 ]; then
    echo "Usage: $0 <cmd> [args...]"
    exit 1
fi

# Nested call support: if a parent wrapper already authenticated and
# keeps sudo alive for this flow, reuse it and avoid duplicate prompts.
if [ "${BENCH_SUDO_AUTH_READY:-0}" = "1" ]; then
    "$@"
    exit $?
fi

if ! command -v sudo >/dev/null 2>&1; then
    "$@"
    exit $?
fi

# Asks only when sudo has no fresh password; the prompt says why it is needed
sudo -v -p "· The measurement changes machine settings and reads the energy counters as root. Password for %p: "

SUDO_KEEPALIVE_PID=""
cleanup() {
    if [ -n "$SUDO_KEEPALIVE_PID" ]; then
        kill "$SUDO_KEEPALIVE_PID" >/dev/null 2>&1 || true
        wait "$SUDO_KEEPALIVE_PID" 2>/dev/null || true
        SUDO_KEEPALIVE_PID=""
    fi
}
trap cleanup EXIT INT TERM

(
    while true; do
        sudo -n true >/dev/null 2>&1 || exit 0
        sleep 60
    done
) &
SUDO_KEEPALIVE_PID=$!

export BENCH_SUDO_AUTH_READY=1
"$@"
