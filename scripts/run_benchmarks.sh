#!/bin/bash
# Run benchmarks for discovered Docker containers (static, dynamic, websocket).
# Usage: ./scripts/run_benchmarks.sh [static|dynamic|websocket] [--quick|--super-quick]
# Called by: make run, make run-static, make run-quick, etc.
set -e
ORIGINAL_ARGS="$*"   # recorded in metadata.json before option parsing consumes them

# ---- Two outputs: the terminal and the log ----
# File descriptor 3 is the terminal. Once the log file exists, stdout and stderr of everything go to the log
# only (every detail), and the terminal gets the view: a box at the start (tools/ui.py header), one line per
# step (print_status), one row per finished measurement with a footer (tools/ui.py live), a table at the end.
exec 3>&1
BENCH_LOG_ON=0        # 1 once stdout is the log file
BENCH_UI_PID=""       # the live view while it runs; lines for the terminal then go through its events file
BENCH_UI_EVENTS=""
BENCH_SAID_FAIL=0     # an error was shown: no need to show the end of the log as well
UI_COLOR=0
{ [ -t 3 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; } 2>/dev/null && UI_COLOR=1
UI_TTY=0
{ [ -t 3 ]; } 2>/dev/null && UI_TTY=1
UI_UNICODE=0
case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in *UTF-8*|*utf8*|*UTF8*|*utf-8*) UI_UNICODE=1 ;; esac

# One line for the terminal: a symbol by its meaning, then the text (no colour on a log, a pipe, NO_COLOR)
ui_line() {
    local kind=$1 text=$2 sym col=""
    case $kind in
        ok)   sym="✓"; [ "$UI_UNICODE" = 1 ] || sym="+"; col='\033[32m' ;;
        warn) sym="!"; col='\033[33m' ;;
        fail) sym="✗"; [ "$UI_UNICODE" = 1 ] || sym="x"; col='\033[31m' ;;
        step) sym="▸"; [ "$UI_UNICODE" = 1 ] || sym=">"; col='\033[1m' ;;
        ask)  sym="?"; col='\033[1;35m' ;;
        *)    sym="·"; [ "$UI_UNICODE" = 1 ] || sym="-"; col='\033[36m' ;;
    esac
    # On a terminal, a long line wraps under its own text (two spaces in), not back to the first column
    local w=0
    [ "$UI_TTY" = 1 ] && w=$(stty size <&3 2>/dev/null) && w=${w#* }
    case $w in ''|*[!0-9]*) w=0 ;; esac
    if [ "$w" -ge 30 ] && [ "${#text}" -gt $((w - 2)) ]; then
        text=$(printf '%s\n' "$text" | fold -s -w $((w - 2)) 2>/dev/null | sed '1!s/^/  /') || true
    fi
    if [ "$UI_COLOR" = 1 ]; then
        case $kind in
            fail) printf "${col}%s %s\033[0m\n" "$sym" "$text" ;;
            step) printf "\n${col}%s %s\033[0m\n" "$sym" "$text" ;;
            *)    printf "${col}%s\033[0m %s\n" "$sym" "$text" ;;
        esac
    else
        [ "$kind" = step ] && printf '\n'
        printf '%s %s\n' "$sym" "$text"
    fi
}

# print_status KIND TEXT: INFO | OK | SUCCESS | STEP | WARNING | ERROR on the terminal (and in the log);
# DETAIL in the log only. Never fails: a closed terminal must not stop a measurement.
print_status() {
    local kind
    case $1 in
        SUCCESS|OK) kind=ok ;; WARNING) kind=warn ;; ERROR) kind=fail ;; STEP) kind=step ;;
        DETAIL) kind=detail ;; *) kind=info ;;
    esac
    [ "$kind" = fail ] && BENCH_SAID_FAIL=1
    [ "$BENCH_LOG_ON" = 1 ] && printf '[%s] %s\n' "$1" "$2"
    [ "$kind" = detail ] && return 0
    if [ -n "$BENCH_UI_PID" ] && printf '%s\t%s\n' "$kind" "${2//$'\n'/ }" 2>/dev/null >> "$BENCH_UI_EVENTS"; then
        return 0
    fi
    ui_line "$kind" "$2" 2>/dev/null >&3 || true
}

# Several lines (a list of problems) as one message each
print_lines() {
    local kind=$1 line
    while IFS= read -r line; do
        [ -n "$line" ] && print_status "$kind" "$line"
    done
    return 0
}

# Ctrl-C goes to every program in the terminal's foreground, so a plain `sleep` between measurements
# would die with it and `set -e` would end the run even when the answer is "go on". A sleep started in
# the background does not get Ctrl-C (bash ignores it there); waiting for it can be cut short by the
# Ctrl-C question, and the rest of the second is then simply skipped.
sleep() {
    command sleep "$@" &
    wait $! 2>/dev/null || true
}

ulimit -n 100000
# Prefer venv; fall back to system python3 if venv missing or not executable
# Use script location for repo root so paths work when repo path contains spaces or script is run from another dir
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT" || exit 1
if [ -x "$REPO_ROOT/srv/bin/python3" ]; then
    PYTHON_PATH="$REPO_ROOT/srv/bin/python3"
else
    PYTHON_PATH="python3"
fi

# Benchmark root directory (default: ./benchmarks)
# Override with BENCHMARKS_DIR=/path/to/benchmarks
BENCHMARKS_DIR="${BENCHMARKS_DIR:-./benchmarks}"
if [[ "$BENCHMARKS_DIR" != /* ]]; then
    BENCHMARKS_DIR="$REPO_ROOT/$BENCHMARKS_DIR"
fi
if [ ! -d "$BENCHMARKS_DIR" ]; then
    print_status ERROR "Benchmarks directory not found: $BENCHMARKS_DIR"
    echo "Set BENCHMARKS_DIR to a valid path (default: ./benchmarks)."
    exit 1
fi

# Check for help first, before any other processing
case "${1:-}" in
    "help"|"--help"|"-h")
        echo "Usage: $0 [TYPE] [IMAGES...] [OPTIONS]"
        echo ""
        echo "Types:"
        echo "  static      Run static container benchmarks"
        echo "  dynamic     Run dynamic container benchmarks"
        echo "  websocket   Run WebSocket benchmarks"
        echo "  echo        Run TCP echo benchmarks (connect, burst, stream)"
        echo ""
        echo "Options:"
        echo "  --quick     Run quick benchmarks with reduced parameters"
        echo "  --super-quick Run super quick benchmarks with single test per type"
        echo "  --single IMAGE  Run a single server (e.g. --single ws-erlang-yaws-27)"
        echo "  --bench PATH    Benchmark root directory (default: ./benchmarks)"
        echo "Environment:"
        echo "  HTTP_MAX_WORKERS     Max HTTP client workers for measure_docker.py (default: 100)"
        echo "                       Set to 'system' to use Python ThreadPoolExecutor default (CSV: System default)."
        echo "                       Applies to HTTP (static/dynamic) only; WebSocket is unaffected."
        echo "  BENCH_MEASURE_QUIET  logs: 1=compact [MEASURE]+heartbeats (default), 0=verbose"
        echo "  MEASURE_HEARTBEAT_SEC  Seconds between quiet-mode load progress lines (default: 60, min: 10)"
        echo "  clean       Clean repository to fresh state"
        echo ""
        echo "Examples:"
        echo "  $0                    # Run all benchmarks"
        echo "  $0 static             # Run all static containers"
        echo "  $0 dynamic dy-erlang-pure-27   # Run specific container(s)"
        echo "  $0 --single ws-erlang-yaws-27   # Run single server (type auto-detected)"
        echo "  $0 --bench ./benchmarks static   # Run from custom benchmark root"
        echo "  $0 --quick static     # Quick static benchmarks"
        echo "  HTTP_MAX_WORKERS=100 $0 static   # Override HTTP worker count"
        echo "  HTTP_MAX_WORKERS=system $0 static   # Use ThreadPoolExecutor default"
        echo "  BENCH_MEASURE_QUIET=0 $0 static # Verbose logs"
        echo "  BENCH_MEASURE_QUIET=1 MEASURE_HEARTBEAT_SEC=60 $0 static # Compact mode for both + heartbeat interval"
        echo ""
        echo "Port Assignment:"
        echo "  - Fixed host port: ${HOST_PORT:-8001}"
        echo "  - Container port determined from Dockerfile EXPOSE directive"
        echo "  - Default container port: 80"
        echo "  - Benchmark root: ${BENCHMARKS_DIR}"
        exit 0
        ;;
    "concurrency")
        echo "Run Concurrency: test increasing client counts with fixed payload size."
        exit 0
        ;;
    "payload")
        echo "Run Payload: test increasing payload sizes with fixed client count."
        exit 0
        ;;
esac

# Fixed port for all containers (configurable via HOST_PORT env var)
HOST_PORT=${HOST_PORT:-8001}

# Full test parameters for HTTP benchmarks
full_http_requests=(100 1000 5000 8000 10000 15000 20000 30000 40000 50000 60000 70000 80000)

# Quick test parameters for HTTP benchmarks (3 request counts)
quick_http_requests=(1000 5000 10000)
# Super-quick: single request count
super_quick_http_requests=(1000)
# Default HTTP client worker pool size for reproducible HTTP runs.
# Override with HTTP_MAX_WORKERS=N (for example 64 or 200),
# or HTTP_MAX_WORKERS=system to use ThreadPoolExecutor default (None).
HTTP_MAX_WORKERS="${HTTP_MAX_WORKERS:-100}"
HTTP_MAX_WORKERS_RAW="$HTTP_MAX_WORKERS"
case "${HTTP_MAX_WORKERS_RAW,,}" in
    system|none|default|system_default)
        HTTP_MAX_WORKERS=""
        ;;
esac
if [ -n "$HTTP_MAX_WORKERS" ] && ! [[ "$HTTP_MAX_WORKERS" =~ ^[1-9][0-9]*$ ]]; then
    print_status ERROR "HTTP_MAX_WORKERS must be a positive integer or 'system'. Got: $HTTP_MAX_WORKERS_RAW"
    exit 1
fi
# HTTP measurements: 1 = one-line measure_docker output (default); 0 = full logs.
# VERBOSE=1 (make run ... VERBOSE=1): every detail of every measurement
[ "${VERBOSE:-0}" = "1" ] && BENCH_MEASURE_QUIET=0
BENCH_MEASURE_QUIET="${BENCH_MEASURE_QUIET:-1}"

# Full test parameters for WebSocket benchmarks (balanced set)
full_ws_burst_clients=(5 50 100)
full_ws_burst_sizes=(8 1024 65536)
full_ws_burst_bursts=(3)
full_ws_burst_intervals=(0.5)
full_ws_stream_clients=(5 50 100)
full_ws_stream_sizes=(8 1024 65536)
full_ws_stream_rates=(10)
full_ws_stream_durations=(5)

# Quick test parameters for WebSocket benchmarks (was super quick)
quick_ws_burst_clients=(5)
quick_ws_burst_sizes=(8)
quick_ws_burst_bursts=(1)
quick_ws_burst_intervals=(0.5)
quick_ws_stream_clients=(5)
quick_ws_stream_sizes=(8)
quick_ws_stream_rates=(1)
quick_ws_stream_durations=(1)
quick_concurrency_clients=(100)
quick_concurrency_size=8
quick_payload_clients=5
quick_payload_sizes=(8)

# Pause between WebSocket bursts (also concurrency and payload tests); WS_BURST_INTERVAL_SECONDS in a config
WS_BURST_INTERVAL=0.5

# Echo tests (TCP echo servers, benchmarks/echo/); ECHO_* in a config
full_echo_connect_clients=(10 100 1000)
full_echo_connect_spacings=(0.1)
full_echo_nosleep_clients=(1000)
full_echo_nosleep_rounds=1
full_echo_burst_clients=(100)
full_echo_burst_messages=(1000)
full_echo_stream_clients=(100)
full_echo_stream_rates=(10)
full_echo_stream_durations=(10)
full_echo_sizes=(15)

# Concurrency parameters (balanced)
concurrency_clients=(100 1000 5000)
concurrency_size=8

# Payload parameters (balanced)
payload_clients=5
payload_sizes=(8 1024 65536)

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

# Long-run progress (grep-friendly): [PROGRESS] step/total | elapsed | ETA | phase | detail
BENCH_RUN_T0=""
BENCH_STEP=0
BENCH_TOTAL_STEPS=0
BENCH_PHASE=""
# Resolved once in bench_init_run_plan; main() loops use these so step totals match execution.
BENCH_PLAN_STATIC=()
BENCH_PLAN_DYNAMIC=()
BENCH_PLAN_WEBSOCKET=()
BENCH_PLAN_ECHO=()

print_section() {
    print_status DETAIL "=== $1 ==="
}

# A load tool (LOAD_TOOL other than python, step 6c): its levels are rates (HTTP_RATES), also in quick runs
bench_uses_load_tool() { [ "${CFG_LOAD_TOOL:-python}" != "python" ]; }

bench_http_steps_per_container() {
    if bench_uses_load_tool; then echo ${#http_rates[@]}
    elif [[ $SUPER_QUICK_BENCH -eq 1 ]]; then echo ${#super_quick_http_requests[@]}
    elif [[ $QUICK_BENCH -eq 1 ]]; then echo ${#quick_http_requests[@]}
    else echo ${#full_http_requests[@]}   # the config's HTTP_REQUESTS when one is used
    fi
}

bench_ws_burst_stream_steps_per_container() {
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then echo 2
    else
        local b s
        b=$((${#full_ws_burst_clients[@]} * ${#full_ws_burst_sizes[@]} * ${#full_ws_burst_bursts[@]} * ${#full_ws_burst_intervals[@]}))
        s=$((${#full_ws_stream_clients[@]} * ${#full_ws_stream_sizes[@]} * ${#full_ws_stream_rates[@]} * ${#full_ws_stream_durations[@]}))
        echo $((b + s))
    fi
}

bench_echo_steps_per_container() {
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then echo 3          # one connect, one burst, one stream
    else
        local n=${#full_echo_sizes[@]}
        echo $(( n * (${#full_echo_connect_clients[@]} * ${#full_echo_connect_spacings[@]} + ${#full_echo_nosleep_clients[@]}
                      + ${#full_echo_burst_clients[@]} * ${#full_echo_burst_messages[@]}
                      + ${#full_echo_stream_clients[@]} * ${#full_echo_stream_rates[@]} * ${#full_echo_stream_durations[@]}) ))
    fi
}

bench_ws_concurrency_steps_per_container() {
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then echo 1
    else echo ${#concurrency_clients[@]}
    fi
}

bench_ws_payload_steps_per_container() {
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then echo 1
    else echo ${#payload_sizes[@]}
    fi
}

bench_elapsed_human() {
    [ -n "$BENCH_RUN_T0" ] || { printf "?"; return; }
    local sec=$(( $(date +%s) - BENCH_RUN_T0 ))
    local h=$(( sec / 3600 ))
    local m=$(( (sec % 3600) / 60 ))
    local s=$(( sec % 60 ))
    if [ "$h" -gt 0 ]; then printf "%dh%02dm" "$h" "$m"
    elif [ "$m" -gt 0 ]; then printf "%dm%02ds" "$m" "$s"
    else printf "%ds" "$s"
    fi
}

# ETA from average time per completed step (after step >= 1)
bench_eta_human() {
    local step=$1
    local total=$2
    if [ -z "$BENCH_RUN_T0" ] || [ "$step" -lt 1 ] || [ "$total" -lt 1 ] || [ "$step" -ge "$total" ]; then
        printf "%s" "—"
        return
    fi
    local now elapsed eta
    now=$(date +%s)
    elapsed=$((now - BENCH_RUN_T0))
    eta=$(( elapsed * (total - step) / step ))
    local eh=$(( eta / 3600 ))
    local em=$(( (eta % 3600) / 60 ))
    if [ "$eh" -gt 0 ]; then printf "~%dh%02dm" "$eh" "$em"
    elif [ "$em" -gt 0 ]; then printf "~%dm" "$em"
    else printf "~%ds" "$eta"
    fi
}

print_bench_progress() {
    local detail=$1
    BENCH_STEP=$((BENCH_STEP + 1))
    # The live view (tools/ui.py) shows it; the log keeps a line
    BENCH_NOW_DESC="${detail//|/·}"
    printf '[PROGRESS] %s/%s · %s · %s\n' "$BENCH_STEP" "$BENCH_TOTAL_STEPS" "${BENCH_PHASE:-?}" "$BENCH_NOW_DESC"
}

# Call once at start of main(): sets timers, step counter, total steps (shown by tools/ui.py header).
bench_init_run_plan() {
    BENCH_RUN_T0=$(date +%s)
    BENCH_STEP=0
    BENCH_PLAN_STATIC=()
    BENCH_PLAN_DYNAMIC=()
    BENCH_PLAN_WEBSOCKET=()
    BENCH_PLAN_ECHO=()
    local H bs c p e ns nd nw ne
    H=$(bench_http_steps_per_container)
    e=$(bench_echo_steps_per_container)
    ne=0
    bs=$(bench_ws_burst_stream_steps_per_container)
    c=$(bench_ws_concurrency_steps_per_container)
    p=$(bench_ws_payload_steps_per_container)
    ns=0
    nd=0
    nw=0

    if [[ $RUN_ALL -eq 1 ]]; then
        local sa da wa ea
        if [ "$BENCH_SELECTED" = 1 ]; then
            sa=("${SELECT_STATIC[@]}"); da=("${SELECT_DYNAMIC[@]}"); wa=("${SELECT_WEBSOCKET[@]}"); ea=("${SELECT_ECHO[@]}")
        else
            sa=($(discover_containers static))
            da=($(discover_containers dynamic))
            wa=($(discover_containers websocket))
            ea=($(discover_containers echo))
        fi
        BENCH_PLAN_ECHO=("${ea[@]}")
        ne=${#ea[@]}
        BENCH_PLAN_STATIC=("${sa[@]}")
        BENCH_PLAN_DYNAMIC=("${da[@]}")
        BENCH_PLAN_WEBSOCKET=("${wa[@]}")
        ns=${#sa[@]}
        nd=${#da[@]}
        nw=${#wa[@]}
        bs=$(( bs * BENCH_DO_WS )); c=$(( c * BENCH_DO_CONC )); p=$(( p * BENCH_DO_PAYLOAD )); e=$(( e * BENCH_DO_ECHO ))
        BENCH_TOTAL_STEPS=$(( ns * H + nd * H + nw * bs + nw * c + nw * p + ne * e ))
    else
        case $TARGET_TYPE in
            "static"|"--static")
                local ta=("${TARGET_IMAGES[@]}")
                [ ${#ta[@]} -eq 0 ] && ta=($(discover_containers static))
                TARGET_IMAGES=("${ta[@]}")
                BENCH_PLAN_STATIC=("${ta[@]}")
                ns=${#ta[@]}
                BENCH_TOTAL_STEPS=$(( ns * H ))
                ;;
            "dynamic"|"--dynamic")
                local ta=("${TARGET_IMAGES[@]}")
                [ ${#ta[@]} -eq 0 ] && ta=($(discover_containers dynamic))
                TARGET_IMAGES=("${ta[@]}")
                BENCH_PLAN_DYNAMIC=("${ta[@]}")
                nd=${#ta[@]}
                BENCH_TOTAL_STEPS=$(( nd * H ))
                ;;
            "websocket"|"--websocket")
                local ta=("${TARGET_IMAGES[@]}")
                [ ${#ta[@]} -eq 0 ] && ta=($(discover_containers websocket))
                TARGET_IMAGES=("${ta[@]}")
                BENCH_PLAN_WEBSOCKET=("${ta[@]}")
                nw=${#ta[@]}
                BENCH_TOTAL_STEPS=$(( nw * bs ))
                ;;
            "concurrency")
                local ta=("${TARGET_IMAGES[@]}")
                [ ${#ta[@]} -eq 0 ] && ta=($(discover_containers websocket))
                TARGET_IMAGES=("${ta[@]}")
                BENCH_PLAN_WEBSOCKET=("${ta[@]}")
                nw=${#ta[@]}
                BENCH_TOTAL_STEPS=$(( nw * c ))
                ;;
            "echo"|"--echo")
                local ta=("${TARGET_IMAGES[@]}")
                [ ${#ta[@]} -eq 0 ] && ta=($(discover_containers echo))
                TARGET_IMAGES=("${ta[@]}")
                BENCH_PLAN_ECHO=("${ta[@]}")
                ne=${#ta[@]}
                BENCH_TOTAL_STEPS=$(( ne * e ))
                ;;
            "payload")
                local ta=("${TARGET_IMAGES[@]}")
                [ ${#ta[@]} -eq 0 ] && ta=($(discover_containers websocket))
                TARGET_IMAGES=("${ta[@]}")
                BENCH_PLAN_WEBSOCKET=("${ta[@]}")
                nw=${#ta[@]}
                BENCH_TOTAL_STEPS=$(( nw * p ))
                ;;
            *)
                BENCH_TOTAL_STEPS=0
                ;;
        esac
    fi

}

SUDO_KEEPALIVE_PID=""

cleanup_sudo_keepalive() {
    if [ -n "$SUDO_KEEPALIVE_PID" ]; then
        kill "$SUDO_KEEPALIVE_PID" >/dev/null 2>&1 || true
        wait "$SUDO_KEEPALIVE_PID" 2>/dev/null || true
        SUDO_KEEPALIVE_PID=""
    fi
}

start_sudo_keepalive() {
    if ! command -v sudo >/dev/null 2>&1; then
        print_status "WARNING" "sudo not found; scaphandre calls may fail."
        return
    fi

    print_status DETAIL "Requesting sudo authentication once for long benchmark run..."
    if ! sudo -v; then
        print_status "ERROR" "sudo did not accept the password; the run needs it for the machine settings and the meters. Try again with the same command."
        exit 1
    fi

    (
        while true; do
            sudo -n true >/dev/null 2>&1 || exit 0
            sleep 60
        done
    ) &
    SUDO_KEEPALIVE_PID=$!                           # stopped by bench_on_exit
}

# Find container dir by image name (benchmarks/type/language/framework/container-name)
find_container_dir() {
    local image_name="$1"
    find "$BENCHMARKS_DIR" -type d -name "$image_name" -exec test -f {}/Dockerfile \; -print 2>/dev/null | head -1
}

# Function to get container port mapping based on Dockerfile EXPOSE directive
get_container_port_mapping() {
    local image_name=$1
    local host_port=$2
    local container_dir
    container_dir=$(find_container_dir "$image_name")
    local container_port="80"
    if [ -n "$container_dir" ] && [ -f "${container_dir}/Dockerfile" ]; then
        local exposed_port=$(grep -i "^EXPOSE" "${container_dir}/Dockerfile" | head -1 | awk '{print $2}')
        if [ -n "$exposed_port" ]; then
            container_port="$exposed_port"
        fi
    else
        # An image without a server folder (SERVERS=type:image): the port it exposes, e.g. 8080/tcp
        local image_port
        image_port=$(docker image inspect --format '{{range $p, $_ := .Config.ExposedPorts}}{{$p}} {{end}}' "$image_name" 2>/dev/null \
            | tr ' ' '\n' | grep -m1 -o '^[0-9]*' || true)
        [ -n "$image_port" ] && container_port="$image_port"
    fi
    echo "${host_port}:${container_port}"
}

# Auto-discover all containers (benchmarks/type/language/framework/container-name)
function discover_containers() {
    local container_type=$1
    local discovered=()
    local base=""
    case $container_type in
        "static")  base="$BENCHMARKS_DIR/static" ;;
        "dynamic") base="$BENCHMARKS_DIR/dynamic" ;;
        "websocket") base="$BENCHMARKS_DIR/websocket" ;;
        "echo") base="$BENCHMARKS_DIR/echo" ;;
    esac
    if [ -n "$base" ]; then
        while IFS= read -r d; do
            [ -n "$d" ] && discovered+=("$(basename "$d")")
        done < <(find "$base" -type d -exec test -f {}/Dockerfile \; -print 2>/dev/null)
    fi
    echo "${discovered[@]}"
}

clean_repo() {
  echo "Cleaning repository to bare minimum (fresh clone state)..."
  git clean -xfd
  git reset --hard
  echo "Repository is now clean."
}

# --resume DIR: continue an unfinished measurement in its own folder, with its own saved
# config, original arguments and shuffle seed; measurements listed in progress.txt are skipped.
RESUME_DIR=""
for ((_i = 1; _i <= $#; _i++)); do
    if [ "${!_i}" = "--resume" ]; then _j=$((_i + 1)); RESUME_DIR="${!_j:-}"; fi
done
if [ -n "$RESUME_DIR" ]; then
    RESUME_DIR="${RESUME_DIR%/}"
    eval "$("$PYTHON_PATH" "$REPO_ROOT/tools/run_metadata.py" resume-info "$RESUME_DIR")"
    if [ -n "$RESUME_PROBLEMS" ]; then
        print_status ERROR "Cannot resume $RESUME_DIR: $RESUME_PROBLEMS"
        exit 1
    fi
    # Raw logs of a measurement that was cut off have no window file: keep them apart, never mix them in
    for _raw in "$RESUME_DIR"/raw/*.json; do
        [ -e "$_raw" ] || continue
        case "$_raw" in *.window.json) continue ;; esac
        if [ ! -f "${_raw%.json}.window.json" ]; then
            mkdir -p "$RESUME_DIR/raw/incomplete" && mv "$_raw" "$RESUME_DIR/raw/incomplete/"
        fi
    done
    # The machine profile as it was at the start: the copy kept in the results folder
    [ -f "$RESUME_DIR/machine.config" ] && export BENCH_MACHINE_FILE="$RESUME_DIR/machine.config"
    ORIGINAL_ARGS="$*"
fi

# --reproduce DIR: make a finished (or unfinished) measurement again, in a new folder, with every
# setting it used (bench.config.resolved, shuffle seed included) and its original arguments.
REPRODUCE_DIR=""
for ((_i = 1; _i <= $#; _i++)); do
    if [ "${!_i}" = "--reproduce" ]; then _j=$((_i + 1)); REPRODUCE_DIR="${!_j:-}"; fi
done
if [ -n "$REPRODUCE_DIR" ]; then
    REPRODUCE_DIR="${REPRODUCE_DIR%/}"
    eval "$("$PYTHON_PATH" "$REPO_ROOT/tools/run_metadata.py" reproduce-info "$REPRODUCE_DIR")"
    if [ -n "$REPRODUCE_PROBLEMS" ]; then
        print_status ERROR "Cannot reproduce $REPRODUCE_DIR: $REPRODUCE_PROBLEMS"
        exit 1
    fi
    print_status INFO "Reproducing $REPRODUCE_DIR in a new folder, with the settings and arguments it used"
    print_status INFO "The original was made with the config: ${REPRODUCE_CONFIG:-unknown} (every value is in its bench.config.resolved)"
    if [ -n "$REPRODUCE_DIFFERENCES" ]; then
        print_status INFO "Different from the original (recorded in metadata.json):"
        echo "$REPRODUCE_DIFFERENCES"
    else
        print_status INFO "Same software, machine and images as the original"
    fi
    ORIGINAL_ARGS="$*"
fi

# A fresh run of a config that has an unfinished measurement: continue it (same folder), start from
# zero (the old one is marked abandoned: never resumed, skipped by graphs and reports), or stop.
# No answer within 30 s, or no terminal to answer on: continue (no work is repeated). When it can no
# longer be continued (framework, machine or images changed since it started), only from zero (then the
# default) or stop are offered.
# BENCH_UNFINISHED_ANSWER=c|n|s answers in advance (scripts, tests).
_cfg=""
for ((_i = 1; _i <= $#; _i++)); do
    if [ "${!_i}" = "--config" ]; then _j=$((_i + 1)); _cfg="${!_j:-}"; fi
done
if [ -z "$RESUME_DIR" ] && [ -z "$REPRODUCE_DIR" ] && [ -n "$_cfg" ] && [ -f "$_cfg" ]; then
    read -r _kind _folder _done _total _resumable <<< "$("$PYTHON_PATH" "$REPO_ROOT/tools/run_metadata.py" unfinished results "$_cfg")"
    if [ "$_kind" = "SAME" ]; then
        _answer="${BENCH_UNFINISHED_ANSWER:-}"
        _default=c
        if [ "$_resumable" = "no" ]; then
            _default=n
            print_status INFO "An unfinished measurement of this config exists: $_folder ($_done of $_total done), but it cannot be continued: the framework, machine or images changed since it started (details: make resume RESUME=$_folder)."
            case "$_answer" in [cC]*) _answer=n ;; esac                     # continuing would only be refused
        fi
        if [ -z "$_answer" ]; then
            _tty="${BENCH_TTY:-/dev/tty}"
            if { : < "$_tty"; } 2>/dev/null; then
                if [ "$_resumable" = "no" ]; then
                    ui_line ask "n = start from zero (the old one is marked abandoned; its data stays) · s = stop" >&3
                    printf '  No answer within 30 s: start from zero. Your choice: ' >&3
                else
                    ui_line ask "An unfinished measurement of this config exists: $_folder ($_done of $_total done)." >&3
                    printf '  c = continue it (same folder) · n = start from zero (the old one is marked abandoned) · s = stop\n' >&3
                    printf '  No answer within 30 s: continue. Your choice: ' >&3
                fi
                read -r -t 30 _answer < "$_tty" || true
                printf '\n' >&3
            fi
        fi
        case "${_answer:-$_default}" in
            [nN]*)
                "$PYTHON_PATH" "$REPO_ROOT/tools/run_metadata.py" abandon "$_folder" "started again from zero"
                print_status INFO "$_folder is marked abandoned (kept on disk; never resumed; graphs and reports skip it). Starting from zero."
                ;;
            [sS]*)
                print_status INFO "Stopped. Continue later with: make resume RESUME=$_folder"
                exit 0
                ;;
            *)
                print_status INFO "Continuing the unfinished measurement $_folder (make resume)"
                exec bash "$REPO_ROOT/scripts/run_benchmarks.sh" --resume "$_folder"
                ;;
        esac
    elif [ "$_kind" = "OTHER" ]; then
        print_status INFO "An unfinished measurement of another config exists: $_folder (make resume RESUME=$_folder continues it)"
    fi
fi

RESULTS_PARENT_DIR="results"
TIMESTAMP=$(date +"%Y-%m-%d_%H%M%S")
RESULTS_DIR="${RESUME_DIR:-$RESULTS_PARENT_DIR/$TIMESTAMP}"
mkdir -p "$RESULTS_DIR/static" "$RESULTS_DIR/dynamic" "$RESULTS_DIR/websocket" "$RESULTS_DIR/echo" logs

LOG_FILE="logs/run_${TIMESTAMP}.log"
# From here on every detail goes to the log only; the terminal (fd 3) gets the view (see "Two outputs")
exec >>"$LOG_FILE" 2>&1
BENCH_LOG_ON=1
echo "Measurement log: $RESULTS_DIR, started $(date), arguments: $ORIGINAL_ARGS"

# The end of the log on the terminal when the run stops with an error nobody explained there yet
bench_show_log_end() {
    if [ "$BENCH_SAID_FAIL" = 0 ]; then
        ui_line fail "Stopped by an error. The last lines of the log:" 2>/dev/null >&3 || true
        tail -n 15 "$LOG_FILE" 2>/dev/null | grep -v '^\[DETAIL\]' | sed 's/^/    /' 2>/dev/null >&3 || true
    fi
    ui_line info "Full log: $LOG_FILE" 2>/dev/null >&3 || true
}

# Until main() takes over (bench_on_exit): an early stop explains itself and leaves no empty results folder
bench_early_exit() {
    local rc=$?
    if [ -z "$RESUME_DIR" ] && [ -d "$RESULTS_DIR" ] && [ -z "$(find "$RESULTS_DIR" -type f 2>/dev/null | head -1)" ]; then
        rm -rf "$RESULTS_DIR"
    fi
    [ "$rc" = 0 ] || bench_show_log_end
}
trap bench_early_exit EXIT

QUICK_BENCH=0
BENCH_SET=""
SUPER_QUICK_BENCH=0
args=()
while [[ $# -gt 0 ]]; do
    arg="$1"
    if [[ "$arg" == "--quick" ]]; then
        QUICK_BENCH=1
        shift
    elif [[ "$arg" == "--super-quick" ]]; then
        SUPER_QUICK_BENCH=1
        shift
    elif [[ "$arg" == "--set" ]]; then
        # Settings that win over the config file for this run (make run CONFIG=... SET="KEY=VALUE ...")
        BENCH_SET="${BENCH_SET:-} ${2:-}"
        shift 2
    elif [[ "$arg" == "--config" ]]; then
        if [[ -z "${2:-}" ]]; then
            print_status ERROR "--config requires a file argument"
            exit 1
        fi
        CONFIG_FILE="$2"
        shift 2
    elif [[ "$arg" == "--bench" ]]; then
        if [[ -z "${2:-}" ]]; then
            print_status ERROR "--bench requires a path argument"
            exit 1
        fi
        BENCHMARKS_DIR="$2"
        BENCH_DIR_FROM_CLI=1
        if [[ "$BENCHMARKS_DIR" != /* ]]; then
            BENCHMARKS_DIR="$REPO_ROOT/$BENCHMARKS_DIR"
        fi
        if [ ! -d "$BENCHMARKS_DIR" ]; then
            print_status ERROR "Benchmarks directory not found: $BENCHMARKS_DIR"
            exit 1
        fi
        shift 2
    else
        args+=("$arg")
        shift
    fi
done
set -- "${args[@]}"
if [ -n "${BENCH_SET// /}" ] && [ -z "${CONFIG_FILE:-}" ]; then
    CONFIG_FILE="campaigns/custom.config"      # USE=... / SET=... alone: profiles and command line only (step 6e)
fi

# Benchmark configuration (--config FILE). Without a config the run behaves as before:
# one pass, no rest between measurements, machine settings left unchanged.
if [ -n "${CONFIG_FILE:-}" ]; then
    if [ ! -f "$CONFIG_FILE" ]; then
        print_status ERROR "Config file not found: $CONFIG_FILE (the ready ones are in campaigns/; make new builds one of your own)"
        exit 1
    fi
    _cfg_err="$RESULTS_DIR/.config_errors"
    if ! cfg_out=$("$PYTHON_PATH" ./tools/bench_config.py "$CONFIG_FILE" --set "${BENCH_SET:-}" 2>"$_cfg_err"); then
        print_lines ERROR < "$_cfg_err"
        rm -f "$_cfg_err"
        exit 1
    fi
    rm -f "$_cfg_err"
    eval "$cfg_out"
    if [ "$CFG_HTTP_MAX_WORKERS" = "system" ]; then HTTP_MAX_WORKERS=""; else HTTP_MAX_WORKERS="$CFG_HTTP_MAX_WORKERS"; fi
    export MEASURE_SCAPH_STEP_MS="$CFG_SCAPH_STEP_MS"
    export MEASURE_METERS="$CFG_METERS"
    # The config's server folder, unless --bench was given on the command line
    if [ -n "$CFG_BENCHMARKS_DIR" ] && [ "${BENCH_DIR_FROM_CLI:-0}" != "1" ]; then
        BENCHMARKS_DIR="$CFG_BENCHMARKS_DIR"
        [[ "$BENCHMARKS_DIR" != /* ]] && BENCHMARKS_DIR="$REPO_ROOT/$BENCHMARKS_DIR"
        if [ ! -d "$BENCHMARKS_DIR" ]; then
            print_status ERROR "BENCHMARKS_DIR of the config not found: $BENCHMARKS_DIR (make help BENCHMARKS_DIR)"
            exit 1
        fi
    fi
    export MEASURE_IDLE_SECONDS="$CFG_IDLE_SECONDS"
    export MEASURE_ON_BATTERY="$CFG_ON_BATTERY"
    export MEASURE_WARMUP_SECONDS="$CFG_WARMUP_SECONDS"
    # Workloads of full runs (defaults equal the built-in lists)
    read -r -a full_http_requests <<< "$CFG_HTTP_REQUESTS"
    read -r -a http_rates <<< "$CFG_HTTP_RATES"
    # The pretend client machine (experiments/load-tools/client-box) keeps running when it is the client
    if [ "$CFG_CLIENT" != "local" ] && docker ps --format '{{.Names}}' 2>/dev/null | grep -qx wseb-client-box; then
        CFG_ENV_KEEP_CONTAINERS="${CFG_ENV_KEEP_CONTAINERS:+$CFG_ENV_KEEP_CONTAINERS,}wseb-client-box"
    fi
    if bench_uses_load_tool; then
        why=$("$PYTHON_PATH" -c 'import sys; sys.path.insert(0, "tools"); from plugins.workload import http; print(http.check_tool(sys.argv[1]))' "$CFG_LOAD_TOOL") || why="could not check $CFG_LOAD_TOOL"
        if [ -n "$why" ]; then
            print_status ERROR "LOAD_TOOL=$CFG_LOAD_TOOL: $why"
            exit 1
        fi
    fi
    read -r -a full_ws_burst_clients <<< "$CFG_WS_BURST_CLIENTS"
    read -r -a full_ws_burst_sizes <<< "$CFG_WS_BURST_SIZES_KB"
    read -r -a full_ws_burst_bursts <<< "$CFG_WS_BURST_BURSTS"
    full_ws_burst_intervals=("$CFG_WS_BURST_INTERVAL_SECONDS")
    quick_ws_burst_intervals=("$CFG_WS_BURST_INTERVAL_SECONDS")
    WS_BURST_INTERVAL="$CFG_WS_BURST_INTERVAL_SECONDS"
    read -r -a full_ws_stream_clients <<< "$CFG_WS_STREAM_CLIENTS"
    read -r -a full_ws_stream_sizes <<< "$CFG_WS_STREAM_SIZES_KB"
    read -r -a full_ws_stream_rates <<< "$CFG_WS_STREAM_RATE_PER_SECOND"
    read -r -a full_ws_stream_durations <<< "$CFG_WS_STREAM_DURATION_SECONDS"
    read -r -a concurrency_clients <<< "$CFG_WS_CONCURRENCY_CLIENTS"
    concurrency_size="$CFG_WS_CONCURRENCY_SIZE_KB"
    payload_clients="$CFG_WS_PAYLOAD_CLIENTS"
    read -r -a payload_sizes <<< "$CFG_WS_PAYLOAD_SIZES_KB"
    read -r -a full_echo_connect_clients <<< "$CFG_ECHO_CONNECT_CLIENTS"
    read -r -a full_echo_connect_spacings <<< "$CFG_ECHO_CONNECT_SPACING_SECONDS"
    read -r -a full_echo_nosleep_clients <<< "$CFG_ECHO_NOSLEEP_CLIENTS"
    full_echo_nosleep_rounds="$CFG_ECHO_NOSLEEP_ROUNDS"
    read -r -a full_echo_burst_clients <<< "$CFG_ECHO_BURST_CLIENTS"
    read -r -a full_echo_burst_messages <<< "$CFG_ECHO_BURST_MESSAGES"
    read -r -a full_echo_stream_clients <<< "$CFG_ECHO_STREAM_CLIENTS"
    read -r -a full_echo_stream_rates <<< "$CFG_ECHO_STREAM_RATE_PER_SECOND"
    read -r -a full_echo_stream_durations <<< "$CFG_ECHO_STREAM_DURATION_SECONDS"
    read -r -a full_echo_sizes <<< "$CFG_ECHO_SIZES_BYTES"
    # Raw Scaphandre logs go into this measurement's own folder; keep or delete after parsing
    export MEASURE_RAW_DIR="$RESULTS_DIR/raw"
    export MEASURE_RAW_DATA="$CFG_RAW_DATA"
    [ -n "$RESUME_DIR" ] && [ -n "$RESUME_SEED" ] && CFG_SHUFFLE_SEED="$RESUME_SEED"
else
    CFG_REPEATS=1; CFG_SHUFFLE=0; CFG_SHUFFLE_SEED=""; CFG_SETTLE_SECONDS=0; CFG_FAILURES_STOP_AFTER=0
    CFG_ENV_GOVERNOR=unchanged; CFG_ENV_TURBO=unchanged; CFG_ENV_CPU_SPEED=unchanged; CFG_ENV_POWER_PROFILE=unchanged; CFG_ENV_PAUSE_TIMERS=none; CFG_ENV_PAUSE_SERVICES=""; CFG_ENV_STOP_CONTAINERS=0; CFG_ENV_KEEP_CONTAINERS=""
    CFG_ENV_SCREEN_BRIGHTNESS=unchanged; CFG_ENV_KEYBOARD_LIGHT=unchanged; CFG_ENV_WIFI=unchanged; CFG_ENV_BLUETOOTH=unchanged; CFG_ENV_TCP_TW_REUSE=unchanged
    CFG_ENV_BATTERY_CHARGING=unchanged; CFG_ENV_MIN_BATTERY_PERCENT=0
    CFG_ON_BATTERY=ignore
    CFG_HTTP_CONNECTION=reuse
    CFG_LOAD_TOOL=python
    CFG_CLIENT=local
fi

# Help/short-info check after option parsing (supports e.g. --bench PATH --help); printed on the terminal
case "${1:-}" in
    "help"|"--help"|"-h"|"concurrency"|"payload") exec >&3 2>&3; [ -z "$RESUME_DIR" ] && rm -rf "$RESULTS_DIR" ;;
esac
case "${1:-}" in
    "help"|"--help"|"-h")
        echo "Usage: $0 [TYPE] [IMAGES...] [OPTIONS]"
        echo ""
        echo "Types:"
        echo "  static      Run static container benchmarks"
        echo "  dynamic     Run dynamic container benchmarks"
        echo "  websocket   Run WebSocket benchmarks"
        echo "  echo        Run TCP echo benchmarks (connect, burst, stream)"
        echo ""
        echo "Options:"
        echo "  --quick     Run quick benchmarks with reduced parameters"
        echo "  --super-quick Run super quick benchmarks with single test per type"
        echo "  --single IMAGE  Run a single server (e.g. --single ws-erlang-yaws-27)"
        echo "  --bench PATH    Benchmark root directory (default: ./benchmarks)"
        echo "Environment:"
        echo "  HTTP_MAX_WORKERS     Max HTTP client workers for measure_docker.py (default: 100)"
        echo "                       Set to 'system' to use Python ThreadPoolExecutor default (CSV: System default)."
        echo "                       Applies to HTTP (static/dynamic) only; WebSocket is unaffected."
        echo "  BENCH_MEASURE_QUIET  logs: 1=compact [MEASURE]+heartbeats (default), 0=verbose"
        echo "  MEASURE_HEARTBEAT_SEC  Seconds between quiet-mode load progress lines (default: 60, min: 10)"
        echo "  clean       Clean repository to fresh state"
        echo ""
        echo "Examples:"
        echo "  $0                    # Run all benchmarks"
        echo "  $0 static             # Run all static containers"
        echo "  $0 dynamic dy-erlang-pure-27   # Run specific container(s)"
        echo "  $0 --single ws-erlang-yaws-27   # Run single server (type auto-detected)"
        echo "  $0 --bench ./benchmarks static   # Run from custom benchmark root"
        echo "  $0 --quick static     # Quick static benchmarks"
        echo "  HTTP_MAX_WORKERS=100 $0 static   # Override HTTP worker count"
        echo "  HTTP_MAX_WORKERS=system $0 static   # Use ThreadPoolExecutor default"
        echo "  BENCH_MEASURE_QUIET=0 $0 static # Verbose logs"
        echo "  BENCH_MEASURE_QUIET=1 MEASURE_HEARTBEAT_SEC=60 $0 static # Compact mode for both + heartbeat interval"
        echo ""
        echo "Port Assignment:"
        echo "  - Fixed host port: ${HOST_PORT:-8001}"
        echo "  - Container port determined from Dockerfile EXPOSE directive"
        echo "  - Default container port: 80"
        echo "  - Benchmark root: ${BENCHMARKS_DIR}"
        exit 0
        ;;
    "concurrency")
        echo "Run Concurrency: test increasing client counts with fixed payload size."
        exit 0
        ;;
    "payload")
        echo "Run Payload: test increasing payload sizes with fixed client count."
        exit 0
        ;;
esac

RUN_ALL=1
TARGET_TYPE=""
TARGET_IMAGES=()

if [[ $# -gt 0 ]]; then
    # Check for special commands first
    if [[ "$1" == "clean" ]]; then
        exec >&3 2>&3
        clean_repo
        exit 0
    fi
    RUN_ALL=0
    if [[ "$1" == "--single" && -n "${2:-}" ]]; then
        # Run a single server: --single ws-erlang-yaws-27
        SINGLE_IMAGE="$2"
        SINGLE_DIR=$(find_container_dir "$SINGLE_IMAGE")
        if [[ -z "$SINGLE_DIR" ]]; then
            print_status ERROR "Container '$SINGLE_IMAGE' not found under $BENCHMARKS_DIR"
            print_status INFO "Use the Docker image name (e.g. ws-erlang-yaws-27, dy-erlang-pure-27, st-erlang-cowboy-27)"
            exit 1
        fi
        if [[ "$SINGLE_DIR" == *"/echo/"* ]]; then
            TARGET_TYPE="echo"
        elif [[ "$SINGLE_DIR" == *"/websocket/"* ]]; then
            TARGET_TYPE="websocket"
        elif [[ "$SINGLE_DIR" == *"/dynamic/"* ]]; then
            TARGET_TYPE="dynamic"
        elif [[ "$SINGLE_DIR" == *"/static/"* ]]; then
            TARGET_TYPE="static"
        else
            print_status ERROR "Cannot infer type for '$SINGLE_IMAGE' (path: $SINGLE_DIR)"
            exit 1
        fi
        TARGET_IMAGES=("$SINGLE_IMAGE")
    else
        TARGET_TYPE="$1"
        shift
        TARGET_IMAGES=("$@")
    fi
fi

# What to measure, from the config (MEASURE, SERVERS) when the command line does not choose.
# Resolved and checked here, before anything starts: every name must exist, every image be built.
BENCH_DO_STATIC=1; BENCH_DO_DYNAMIC=1; BENCH_DO_WS=1; BENCH_DO_CONC=1; BENCH_DO_PAYLOAD=1; BENCH_DO_ECHO=1
declare -A BENCH_VARIANT_OF=()     # variant image -> variant name (the "Variant" column)
declare -A BENCH_NATIVE_OF=()      # native item <image>-native -> the image it runs (DEPLOY)
BENCH_SELECTED=0
SELECT_STATIC=(); SELECT_DYNAMIC=(); SELECT_WEBSOCKET=(); SELECT_ECHO=()

bench_type_of_dir() {
    case "$1" in
        */websocket/*) echo websocket ;;
        */echo/*) echo echo ;;
        */dynamic/*) echo dynamic ;;
        */static/*) echo static ;;
    esac
}

# Stop before anything started: also remove the still empty results folder of this run
bench_stop_early() {
    [ -z "$RESUME_DIR" ] && [ -z "$(find "$RESULTS_DIR" -type f 2>/dev/null | head -1)" ] && rm -rf "$RESULTS_DIR"
    exit 1
}

# VARIANTS: for every server in the named list, also an image <server>-<name> = the server's image plus
# environment variables, built here (Docker reuses it when nothing changed) and measured like any other
# server, in the same shuffled order. Stops before anything starts if a build fails.
# A variant applies when every variable it sets is one the image reads (its wseb.options label)
bench_variant_applies() {
    local envs=$1 reads=" $2 " e
    local -a _vars
    IFS='|' read -r -a _vars <<< "$envs"
    for e in "${_vars[@]}"; do
        [[ "$reads" == *" ${e%%=*} "* ]] || return 1
    done
    return 0
}

bench_add_variants() {
    local -n _list=$1
    local img v name envs e dockerfile out=()
    local -a _variants _envs
    IFS=';' read -r -a _variants <<< "$CFG_VARIANTS"
    for img in "${_list[@]}"; do
        out+=("$img")
        # An image may name the option variables its runtime reads (LABEL wseb.options, e.g. the JVM:
        # JAVA_TOOL_OPTIONS); a variant setting another variable would measure the same server again
        local reads
        reads=$(docker image inspect --format '{{index .Config.Labels "wseb.options"}}' "$img" 2>/dev/null || true)
        [ "$reads" = "<no value>" ] && reads=""
        for v in "${_variants[@]}"; do
            name="${v%%:*}"; envs="${v#*:}"
            if [ -n "$reads" ] && ! bench_variant_applies "$envs" "$reads"; then
                print_status INFO "VARIANTS: $name does not apply to $img (it reads ${reads// /, }); skipped"
                continue
            fi
            dockerfile="FROM $img"
            IFS='|' read -r -a _envs <<< "$envs"
            for e in "${_envs[@]}"; do
                dockerfile+=$'\n'"ENV ${e%%=*}=\"${e#*=}\""
            done
            if ! printf '%s\n' "$dockerfile" | docker build -q -t "$img-$name" - >/dev/null 2>&1; then
                print_status ERROR "VARIANTS: could not build $img-$name from $img. Is $img built (make build)? The form of VARIANTS: make help VARIANTS"
                bench_stop_early
            fi
            out+=("$img-$name")
            BENCH_VARIANT_OF["$img-$name"]="$name"
        done
    done
    _list=("${out[@]}")
}

# DEPLOY: with native, every server (and variant) is also an item <image>-native: the image's own
# program without Docker (tools/native_server.py), measured like any other server in the same shuffled
# order; bench_measure turns it into --deploy native. Without container, only the native items remain.
bench_add_native() {
    local -n _list=$1
    local img out=()
    for img in "${_list[@]}"; do
        [[ " $CFG_DEPLOY " == *" container "* ]] && out+=("$img")
        out+=("$img-native")
        BENCH_NATIVE_OF["$img-native"]="$img"
        BENCH_VARIANT_OF["$img-native"]="${BENCH_VARIANT_OF[$img]:-}"
    done
    _list=("${out[@]}")
}

bench_select_from_config() {
    local kinds=" $CFG_MEASURE " s t img dir missing=()
    [[ "$kinds" == *" static "* ]] || BENCH_DO_STATIC=0
    [[ "$kinds" == *" dynamic "* ]] || BENCH_DO_DYNAMIC=0
    [[ "$kinds" == *" websocket "* ]] || BENCH_DO_WS=0
    [[ "$kinds" == *" concurrency "* ]] || BENCH_DO_CONC=0
    [[ "$kinds" == *" payload "* ]] || BENCH_DO_PAYLOAD=0
    [[ "$kinds" == *" echo "* ]] || BENCH_DO_ECHO=0
    if [ -z "$CFG_SERVERS" ]; then
        read -r -a SELECT_STATIC <<< "$(discover_containers static)"
        read -r -a SELECT_DYNAMIC <<< "$(discover_containers dynamic)"
        read -r -a SELECT_WEBSOCKET <<< "$(discover_containers websocket)"
        read -r -a SELECT_ECHO <<< "$(discover_containers echo)"
    else
        for s in $CFG_SERVERS; do
            if [[ "$s" == *:* ]]; then
                t="${s%%:*}"; img="${s#*:}"
            else
                img="$s"; dir=$(find_container_dir "$img")
                if [ -z "$dir" ]; then
                    print_status ERROR "SERVERS: '$s' is not a server folder under $BENCHMARKS_DIR."
                    print_status INFO "For an image built on this machine without a folder, give its type: static:$s, dynamic:$s, websocket:$s or echo:$s"
                    bench_stop_early
                fi
                t=$(bench_type_of_dir "$dir")
            fi
            case "$t" in
                static) SELECT_STATIC+=("$img") ;;
                dynamic) SELECT_DYNAMIC+=("$img") ;;
                websocket) SELECT_WEBSOCKET+=("$img") ;;
                echo) SELECT_ECHO+=("$img") ;;
            esac
        done
    fi
    [ "$BENCH_DO_STATIC" = 1 ] || SELECT_STATIC=()
    [ "$BENCH_DO_DYNAMIC" = 1 ] || SELECT_DYNAMIC=()
    [ "$BENCH_DO_WS$BENCH_DO_CONC$BENCH_DO_PAYLOAD" != "000" ] || SELECT_WEBSOCKET=()
    [ "$BENCH_DO_ECHO" = 1 ] || SELECT_ECHO=()
    if [ $(( ${#SELECT_STATIC[@]} + ${#SELECT_DYNAMIC[@]} + ${#SELECT_WEBSOCKET[@]} + ${#SELECT_ECHO[@]} )) -eq 0 ]; then
        print_status ERROR "Nothing to measure: no server of the kinds in MEASURE ($CFG_MEASURE) among SERVERS (${CFG_SERVERS:-all found in $BENCHMARKS_DIR}). make new lists the servers of each kind."
        bench_stop_early
    fi
    for img in "${SELECT_STATIC[@]}" "${SELECT_DYNAMIC[@]}" "${SELECT_WEBSOCKET[@]}" "${SELECT_ECHO[@]}"; do
        docker image inspect "$img" >/dev/null 2>&1 || missing+=("$img")
    done
    if [ ${#missing[@]} -gt 0 ]; then
        print_status ERROR "These images are not built: ${missing[*]}. Build them first (make build)."
        bench_stop_early
    fi
    # An image built before its recipe last changed would be measured in its old form
    local stale
    stale=$("$PYTHON_PATH" -c 'import sys; sys.path.insert(0, "tools"); import run_metadata as m
for name, why in m.stale_images(sys.argv[1], sys.argv[2:]): print(f"  {name}: {why}")' \
        "$BENCHMARKS_DIR" "${SELECT_STATIC[@]}" "${SELECT_DYNAMIC[@]}" "${SELECT_WEBSOCKET[@]}" "${SELECT_ECHO[@]}")
    if [ -n "$stale" ]; then
        print_status ERROR "These images are older than their recipe. Rebuild them first (make build):"
        print_lines ERROR <<< "$stale"
        bench_stop_early
    fi
    if [ -n "${CFG_VARIANTS:-}" ]; then
        bench_add_variants SELECT_STATIC
        bench_add_variants SELECT_DYNAMIC
        bench_add_variants SELECT_WEBSOCKET
        bench_add_variants SELECT_ECHO
    fi
    if [[ " ${CFG_DEPLOY:-container} " == *" native "* ]]; then
        bench_add_native SELECT_STATIC
        bench_add_native SELECT_DYNAMIC
        bench_add_native SELECT_WEBSOCKET
        bench_add_native SELECT_ECHO
        local problems
        print_status INFO "Preparing the native copies of ${#BENCH_NATIVE_OF[@]} server(s) (DEPLOY=native; reused when unchanged) ..."
        problems=$("$PYTHON_PATH" ./tools/native_server.py check "${BENCH_NATIVE_OF[@]}")
        if [ -n "$problems" ]; then
            print_status ERROR "DEPLOY=native: these servers cannot run without Docker (README: server contract):"
            print_lines ERROR <<< "$problems"
            bench_stop_early
        fi
    fi
    BENCH_SELECTED=1
}

# Docker must answer before anything is chosen or started: a stopped daemon would look like "not built"
if ! command -v docker >/dev/null 2>&1; then
    print_status ERROR "Docker is not installed (Debian/Ubuntu: sudo apt install docker.io)."
    exit 1
fi
if ! _docker_err=$(timeout 30 docker info --format '{{.ServerVersion}}' 2>&1 >/dev/null); then
    echo "$_docker_err"
    case "$_docker_err" in
        *"permission denied"*)
            print_status ERROR "This user may not use Docker: sudo usermod -aG docker $USER, then log out and in again." ;;
        *)
            print_status ERROR "Docker does not answer (is it running? sudo systemctl start docker)." ;;
    esac
    exit 1
fi

if [ -n "${CONFIG_FILE:-}" ]; then
    if [ "$RUN_ALL" -eq 0 ]; then
        print_status INFO "The command line chooses what to measure ($TARGET_TYPE${TARGET_IMAGES[*]:+ ${TARGET_IMAGES[*]}}); MEASURE, SERVERS, VARIANTS and DEPLOY of the config are not used."
    else
        bench_select_from_config
    fi
fi

# Something listens on the port: ss when the machine has it, else a connection attempt (bash /dev/tcp)
port_listening() {
    if command -v ss >/dev/null 2>&1; then
        ss -ltn 2>/dev/null | grep -q ":$1 "
    else
        (: < "/dev/tcp/127.0.0.1/$1") 2>/dev/null
    fi
}

check_port_free() {
    local port=$1 i who
    for i in {1..10}; do
        port_listening "$port" || return 0
        print_status DETAIL "Port $port is busy, waiting... ($i/10)"
        sleep 1
    done
    # Still busy after 10 s: say who holds it, on the terminal
    who=$(docker ps --filter "publish=$port" --format '{{.Names}}' 2>/dev/null | paste -sd, -)
    [ -n "$who" ] || who=$(ss -ltnp 2>/dev/null | grep ":$port " | grep -o 'users:(("[^"]*' | sed 's/users:(("//' | paste -sd, -)
    print_status ERROR "Port $port is still in use after 10 s${who:+ (by $who)}. Free it with: make clean-port PORT=$port"
    return 1
}

run_websocket_tests() {
    local image=$1
    local host_port=$2
    if [ ! -f "./tools/measure_websocket.py" ]; then
        echo "Error: ./tools/measure_websocket.py not found"
        return 1
    fi
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then
        print_section "WebSocket Burst Test (Super Quick)"
        print_bench_progress "${image} | super-quick BURST | clients=${quick_ws_burst_clients[0]} size_kb=${quick_ws_burst_sizes[0]}"
        bench_measure ./tools/measure_websocket.py \
            --server_image "$image" \
            --pattern burst \
            --mode echo \
            --clients ${quick_ws_burst_clients[0]} \
            --size_kb ${quick_ws_burst_sizes[0]} \
            --bursts ${quick_ws_burst_bursts[0]} \
            --interval ${quick_ws_burst_intervals[0]} \
            --output_csv "$RESULTS_DIR/websocket/${image}_burst.csv" \
            --measurement_type "burst_${quick_ws_burst_clients[0]}_${quick_ws_burst_sizes[0]}_${quick_ws_burst_bursts[0]}_${quick_ws_burst_intervals[0]}"
        print_csv_summary "$RESULTS_DIR/websocket/${image}_burst.csv"
        print_section "WebSocket Stream Test (Super Quick)"
        print_bench_progress "${image} | super-quick STREAM | clients=${quick_ws_stream_clients[0]} size_kb=${quick_ws_stream_sizes[0]}"
        bench_measure ./tools/measure_websocket.py \
            --server_image "$image" \
            --pattern stream \
            --mode echo \
            --clients ${quick_ws_stream_clients[0]} \
            --size_kb ${quick_ws_stream_sizes[0]} \
            --rate ${quick_ws_stream_rates[0]} \
            --duration ${quick_ws_stream_durations[0]} \
            --output_csv "$RESULTS_DIR/websocket/${image}_stream.csv" \
            --measurement_type "stream_${quick_ws_stream_clients[0]}_${quick_ws_stream_sizes[0]}_${quick_ws_stream_rates[0]}_${quick_ws_stream_durations[0]}"
        print_csv_summary "$RESULTS_DIR/websocket/${image}_stream.csv"
    else
        burst_clients=("${full_ws_burst_clients[@]}")
        burst_sizes=("${full_ws_burst_sizes[@]}")
        burst_bursts=("${full_ws_burst_bursts[@]}")
        burst_intervals=("${full_ws_burst_intervals[@]}")
        stream_clients=("${full_ws_stream_clients[@]}")
        stream_sizes=("${full_ws_stream_sizes[@]}")
        stream_rates=("${full_ws_stream_rates[@]}")
        stream_durations=("${full_ws_stream_durations[@]}")
        echo "Running WebSocket tests for $image on port $host_port"
        local port_mapping=$(get_container_port_mapping "$image" "$host_port")
        local container_port=$(echo $port_mapping | cut -d: -f2)
        local ws_url="ws://localhost:$host_port/ws"
        local bn=0
        local bt=$((${#burst_clients[@]} * ${#burst_sizes[@]} * ${#burst_bursts[@]} * ${#burst_intervals[@]}))
        for clients in "${burst_clients[@]}"; do
            for size_kb in "${burst_sizes[@]}"; do
                for bursts in "${burst_bursts[@]}"; do
                    for interval in "${burst_intervals[@]}"; do
                        bn=$((bn + 1))
                        print_bench_progress "${image} | BURST ${bn}/${bt} | clients=$clients size_kb=$size_kb bursts=$bursts interval=${interval}s"
                        bench_measure ./tools/measure_websocket.py \
                            --server_image "$image" \
                            --pattern burst \
                            --mode echo \
                            --clients $clients \
                            --size_kb $size_kb \
                            --bursts $bursts \
                            --interval $interval \
                            --output_csv "$RESULTS_DIR/websocket/${image}_burst.csv" \
                            --measurement_type "burst_${clients}_${size_kb}_${bursts}_${interval}"
                    done
                done
            done
        done
        local sn=0
        local st=$((${#stream_clients[@]} * ${#stream_sizes[@]} * ${#stream_rates[@]} * ${#stream_durations[@]}))
        for clients in "${stream_clients[@]}"; do
            for size_kb in "${stream_sizes[@]}"; do
                for rate in "${stream_rates[@]}"; do
                    for duration in "${stream_durations[@]}"; do
                        sn=$((sn + 1))
                        print_bench_progress "${image} | STREAM ${sn}/${st} | clients=$clients size_kb=$size_kb rate=$rate duration=${duration}s"
                        bench_measure ./tools/measure_websocket.py \
                            --server_image "$image" \
                            --pattern stream \
                            --mode echo \
                            --clients $clients \
                            --size_kb $size_kb \
                            --rate $rate \
                            --duration $duration \
                            --output_csv "$RESULTS_DIR/websocket/${image}_stream.csv" \
                            --measurement_type "stream_${clients}_${size_kb}_${rate}_${duration}"
                    done
                done
            done
        done
    fi
}

# Echo tests of one server (TCP echo, tools/measure_echo.py): connect (the MIPRO 2024 echo paper: one message
# per connection, clients started SPACING s apart), then burst and stream on long-lived connections
run_echo_tests() {
    local image=$1 host_port=$2
    local port_mapping
    port_mapping=$(get_container_port_mapping "$image" "$host_port")
    local -a sizes=("${full_echo_sizes[@]}") cc=("${full_echo_connect_clients[@]}") cs=("${full_echo_connect_spacings[@]}")
    local -a nc=("${full_echo_nosleep_clients[@]}")
    local rounds=$full_echo_nosleep_rounds
    local -a bc=("${full_echo_burst_clients[@]}") bm=("${full_echo_burst_messages[@]}")
    local -a sc=("${full_echo_stream_clients[@]}") sr=("${full_echo_stream_rates[@]}") sd=("${full_echo_stream_durations[@]}")
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then
        sizes=(15); cc=(10); cs=(0.01); nc=(10); rounds=1; bc=(5); bm=(10); sc=(5); sr=(1); sd=(1)
    fi
    local size clients spacing messages rate duration
    for size in "${sizes[@]}"; do
        for clients in "${cc[@]}"; do
            for spacing in "${cs[@]}"; do
                print_bench_progress "${image} | CONNECT | clients=$clients size=${size}B spacing=${spacing}s"
                bench_measure ./tools/measure_echo.py --server_image "$image" --port_mapping "$port_mapping" \
                    --pattern connect --clients "$clients" --size_bytes "$size" --spacing "$spacing" \
                    --output_csv "$RESULTS_DIR/echo/${image}_connect.csv" \
                    --measurement_type "connect_${clients}_${size}_${spacing}"
            done
        done
        for clients in "${nc[@]}"; do
            print_bench_progress "${image} | NOSLEEP | clients=$clients size=${size}B rounds=$rounds"
            bench_measure ./tools/measure_echo.py --server_image "$image" --port_mapping "$port_mapping" \
                --pattern connect --clients "$clients" --size_bytes "$size" --spacing 0 --rounds "$rounds" \
                --output_csv "$RESULTS_DIR/echo/${image}_connect.csv" \
                --measurement_type "nosleep_${clients}_${size}_x${rounds}"
        done
        for clients in "${bc[@]}"; do
            for messages in "${bm[@]}"; do
                print_bench_progress "${image} | BURST | clients=$clients size=${size}B messages=$messages"
                bench_measure ./tools/measure_echo.py --server_image "$image" --port_mapping "$port_mapping" \
                    --pattern burst --clients "$clients" --size_bytes "$size" --messages "$messages" \
                    --output_csv "$RESULTS_DIR/echo/${image}_burst.csv" \
                    --measurement_type "burst_${clients}_${size}_${messages}"
            done
        done
        for clients in "${sc[@]}"; do
            for rate in "${sr[@]}"; do
                for duration in "${sd[@]}"; do
                    print_bench_progress "${image} | STREAM | clients=$clients size=${size}B rate=$rate duration=${duration}s"
                    bench_measure ./tools/measure_echo.py --server_image "$image" --port_mapping "$port_mapping" \
                        --pattern stream --clients "$clients" --size_bytes "$size" --rate "$rate" --duration "$duration" \
                        --output_csv "$RESULTS_DIR/echo/${image}_stream.csv" \
                        --measurement_type "stream_${clients}_${size}_${rate}_${duration}"
                done
            done
        done
    done
}

# Every echo server of the plan, one after the other (the same steps as the other kinds)
bench_run_echo_servers() {
    BENCH_PHASE="echo"
    BENCH_CTOTAL=${#BENCH_PLAN_ECHO[@]}
    if [ ${#BENCH_PLAN_ECHO[@]} -gt 0 ]; then print_section "Echo Tests"; fi
    local _si=0 container
    for container in "${BENCH_PLAN_ECHO[@]}"; do
        _si=$((_si + 1))
        BENCH_CIDX=$_si
        if ! check_port_free "$HOST_PORT"; then
            print_status DETAIL "Port $HOST_PORT is already in use; stopping."
            exit 1
        fi
        if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
            print_status DETAIL "Stopping and removing dangling container: $container"
            docker stop "$container" > /dev/null 2>&1 || true
            docker rm "$container" > /dev/null 2>&1 || true
            sleep 1
        fi
        run_echo_tests "$container" "$HOST_PORT"
        sleep 1
    done
}

# Helper to print a short summary from the last line of a CSV file
print_csv_summary() {
    local csv_file="$1"
    [ -f "$csv_file" ] || return 0
    local header last_row
    header=$(head -1 "$csv_file")
    last_row=$(tail -1 "$csv_file")
    IFS=',' read -r -a cols <<EOF
$header
EOF
    IFS=',' read -r -a vals <<EOF
$last_row
EOF
    total_idx=-1; fail_idx=-1; latency_idx=-1; throughput_idx=-1
    for i in $(seq 0 $((${#cols[@]} - 1))); do
        col="${cols[$i]}"
        case "$col" in
            Total\ Requests|Total\ Messages) total_idx=$i ;;
            Failed\ Requests|Failed\ Messages) fail_idx=$i ;;
            Avg\ Latency*) latency_idx=$i ;;
            Throughput*) throughput_idx=$i ;;
        esac
    done
    total="-"; fail="-"; latency="-"; throughput="-"
    [ $total_idx -ge 0 ] && total="${vals[$total_idx]}"
    [ $fail_idx -ge 0 ] && fail="${vals[$fail_idx]}"
    [ $latency_idx -ge 0 ] && latency="${vals[$latency_idx]}"
    [ $throughput_idx -ge 0 ] && throughput="${vals[$throughput_idx]}"
    if [[ "$total" =~ ^[0-9]+$ ]] && [[ "$fail" =~ ^[0-9]+$ ]] && [ "$total" -gt 0 ] && [ "$total" -eq "$fail" ]; then
        echo "  -> [WARNING] All failed ($fail/$total)"
    elif [[ "$total" =~ ^[0-9]+$ ]] && [[ "$fail" =~ ^[0-9]+$ ]] && [ "$total" -ge "$fail" ]; then
        if [ $latency_idx -lt 0 ] && [ $throughput_idx -lt 0 ]; then
            echo "  -> ok $((total-fail))/$total requests (see CSV for energy/CPU/mem)"
        else
            echo "  -> [SUCCESS] $((total-fail))/$total, Avg Latency: $latency ms, Throughput: $throughput MB/s"
        fi
    else
        echo "  -> [INFO] Total: $total, Failed: $fail, Avg Latency: $latency ms, Throughput: $throughput MB/s"
    fi
}

run_concurrency() {
    local image=$1
    local host_port=$2
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then
        print_section "WebSocket Concurrency (Super Quick)"
        local csv_file="$RESULTS_DIR/websocket/${image}_concurrency.csv"
        print_bench_progress "${image} | super-quick concurrency | clients=${quick_concurrency_clients[0]} size_kb=$quick_concurrency_size"
        bench_measure ./tools/measure_websocket.py \
            --server_image "$image" \
            --pattern burst \
            --mode echo \
            --clients ${quick_concurrency_clients[0]} \
            --size_kb $quick_concurrency_size \
            --bursts 1 \
            --interval "$WS_BURST_INTERVAL" \
            --output_csv "$csv_file" \
            --measurement_type "concurrency_${quick_concurrency_clients[0]}_${quick_concurrency_size}"
        print_csv_summary "$csv_file"
        print_status "SUCCESS" "Concurrency completed for $image at $(date)"
        print_status "INFO" "Results saved to: $csv_file"
    else
        print_section "WebSocket Concurrency: $image"
        local port_mapping=$(get_container_port_mapping "$image" "$host_port")
        local ws_url="ws://localhost:$host_port/ws"
        local ntests=${#concurrency_clients[@]}
        local idx=1
        for clients in "${concurrency_clients[@]}"; do
            local csv_file="$RESULTS_DIR/websocket/${image}_concurrency.csv"
            print_bench_progress "${image} | concurrency ${idx}/${ntests} | clients=$clients size_kb=$concurrency_size"
            bench_measure ./tools/measure_websocket.py \
                --server_image "$image" \
                --pattern burst \
                --mode echo \
                --clients $clients \
                --size_kb $concurrency_size \
                --bursts 3 \
                --interval "$WS_BURST_INTERVAL" \
                --output_csv "$csv_file" \
                --measurement_type "concurrency_${clients}_${concurrency_size}"
            print_csv_summary "$csv_file"
            idx=$((idx+1))
        done
        print_status "SUCCESS" "Concurrency completed for $image at $(date)"
        print_status "INFO" "Results saved to: $RESULTS_DIR/websocket/${image}_concurrency.csv"
    fi
}

run_payload() {
    local image=$1
    local host_port=$2
    if [[ $SUPER_QUICK_BENCH -eq 1 ]]; then
        print_section "WebSocket Payload (Super Quick)"
        local csv_file="$RESULTS_DIR/websocket/${image}_payload.csv"
        print_bench_progress "${image} | super-quick payload | clients=$quick_payload_clients size_kb=${quick_payload_sizes[0]}"
        bench_measure ./tools/measure_websocket.py \
            --server_image "$image" \
            --pattern burst \
            --mode echo \
            --clients $quick_payload_clients \
            --size_kb ${quick_payload_sizes[0]} \
            --bursts 1 \
            --interval "$WS_BURST_INTERVAL" \
            --output_csv "$csv_file" \
            --measurement_type "payload_${quick_payload_clients}_${quick_payload_sizes[0]}"
        print_csv_summary "$csv_file"
        print_status "SUCCESS" "Payload completed for $image at $(date)"
        print_status "INFO" "Results saved to: $csv_file"
    else
        print_section "WebSocket Payload: $image"
        local port_mapping=$(get_container_port_mapping "$image" "$host_port")
        local ws_url="ws://localhost:$host_port/ws"
        local ntests=${#payload_sizes[@]}
        local idx=1
        for size_kb in "${payload_sizes[@]}"; do
            local csv_file="$RESULTS_DIR/websocket/${image}_payload.csv"
            print_bench_progress "${image} | payload ${idx}/${ntests} | clients=$payload_clients size_kb=$size_kb"
            bench_measure ./tools/measure_websocket.py \
                --server_image "$image" \
                --pattern burst \
                --mode echo \
                --clients $payload_clients \
                --size_kb $size_kb \
                --bursts 3 \
                --interval "$WS_BURST_INTERVAL" \
                --output_csv "$csv_file" \
                --measurement_type "payload_${payload_clients}_${size_kb}"
            print_csv_summary "$csv_file"
            idx=$((idx+1))
        done
        print_status "SUCCESS" "Payload completed for $image at $(date)"
        print_status "INFO" "Results saved to: $RESULTS_DIR/websocket/${image}_payload.csv"
    fi
}

# For static and dynamic runs, add test numbering and summary
run_docker_tests() {
    local image=$1
    local host_port=$2
    local test_type=$3
    local cpart="${BENCH_CIDX:-?}/${BENCH_CTOTAL:-?}"
    echo "Running $test_type tests for $image on port $host_port (${cpart})"
    local port_mapping=$(get_container_port_mapping "$image" "$host_port")
    local ntests=0
    local -a test_counts
    if bench_uses_load_tool; then
        test_counts=("${http_rates[@]}")
    elif [[ $SUPER_QUICK_BENCH -eq 1 ]]; then
        test_counts=("${super_quick_http_requests[@]}")
    elif [[ $QUICK_BENCH -eq 1 ]]; then
        test_counts=("${quick_http_requests[@]}")
    else
        test_counts=("${full_http_requests[@]}")
    fi
    ntests=${#test_counts[@]}
    local idx=1
    for num_requests in "${test_counts[@]}"; do
        local csv_file="$RESULTS_DIR/$test_type/${image}.csv"
        if bench_uses_load_tool; then
            # num_requests is a rate here: the tool sends it for HTTP_SECONDS over HTTP_CONNECTIONS connections
            print_bench_progress "${image} | level ${idx}/${ntests} | ${CFG_LOAD_TOOL} ${num_requests}/s for ${CFG_HTTP_SECONDS} s"
            bench_measure ./tools/measure_docker.py \
                --server_image "$image" \
                --port_mapping "$port_mapping" \
                --load_tool "$CFG_LOAD_TOOL" \
                --rate "$num_requests" \
                --seconds "$CFG_HTTP_SECONDS" \
                --connections "$CFG_HTTP_CONNECTIONS" \
                --output_csv "$csv_file" \
                --measurement_type "$test_type"
        else
            print_bench_progress "${image} | level ${idx}/${ntests} | ${num_requests} requests"
            local worker_arg=()
            if [ -n "$HTTP_MAX_WORKERS" ]; then
                worker_arg=(--max_workers "$HTTP_MAX_WORKERS")
            fi
            bench_measure ./tools/measure_docker.py \
                --server_image "$image" \
                --port_mapping "$port_mapping" \
                --num_requests "$num_requests" \
                --output_csv "$csv_file" \
                --measurement_type "$test_type" \
                --connection "$CFG_HTTP_CONNECTION" \
                "${worker_arg[@]}"
        fi
        if [ "${BENCH_MEASURE_QUIET:-1}" = "0" ]; then
            print_csv_summary "$csv_file"
        fi
        idx=$((idx+1))
    done
}

# After all benchmarks are run, print a summary of containers with 100% failed requests
print_run_summary() {
    local failed_containers=()
    local results_dir="$RESULTS_DIR"
    for csv in "$results_dir"/static/*.csv "$results_dir"/dynamic/*.csv "$results_dir"/websocket/*.csv; do
        [ -f "$csv" ] || continue
        # Get the header and the last row (most recent run)
        header=$(head -1 "$csv")
        last_row=$(tail -1 "$csv")
        # Determine column indices
        IFS=',' read -r -a cols <<EOF
$header
EOF
        IFS=',' read -r -a vals <<EOF
$last_row
EOF
        total_idx=-1
        fail_idx=-1
        for i in $(seq 0 $((${#cols[@]} - 1))); do
            col="${cols[$i]}"
            case "$col" in
                Total\ Requests|Total\ Messages) total_idx=$i ;;
                Failed\ Requests|Failed\ Messages) fail_idx=$i ;;
            esac
        done
        if [[ $total_idx -ge 0 ]] && [[ $fail_idx -ge 0 ]]; then
            total="${vals[$total_idx]}"
            fail="${vals[$fail_idx]}"
            if [ -n "$total" ] && [ "$total" -gt 0 ] && [ "$total" = "$fail" ]; then
                container_name="${vals[0]}"
                failed_containers+=("$container_name ($csv)")
            fi
        fi
    done
    if [ ${#failed_containers[@]} -eq 0 ]; then
        print_status DETAIL "No container failed completely (100% failed requests or messages)."
    else
        for c in "${failed_containers[@]}"; do
            print_status WARNING "Every request or message failed: $c"
        done
    fi
    # Runs that only partly failed, and runs where the meter fell behind: on the end screen (tools/ui.py)
}

# ---- Repeats, rest and machine settings (from --config) ----
BENCH_ENV_APPLIED=0
BENCH_ENV_STATE=""
BENCH_RESTING_TEMP=""
BENCH_TEMP_REFERENCE=""
BENCH_RESTING_CPU=""
BENCH_CPU_REFERENCE=""
BENCH_GATE_ARGS=()

# Readiness gate before every run (only with --config): waits until the CPU is near its
# temperature reference + margin, the machine is not busy and the CPU is not throttling, checked
# every READY_CHECK_EVERY_SECONDS (see tools/readiness.py). The result goes into the
# CSV row of the run ("Waited (s)", "Ready Check").
# Free disk space (GB) where the results are written
bench_free_gb() {
    df -Pk "$RESULTS_DIR" | awk 'NR == 2 { printf "%.1f", $4 / 1048576 }'
}

# Stop cleanly (machine restored, resumable) before a full disk breaks Docker or the CSV files.
# The raw Scaphandre data kept with RAW_DATA=keep is about 45 KB per second of measuring.
BENCH_MIN_FREE_GB="${BENCH_MIN_FREE_GB:-2}"
bench_check_disk() {
    local free
    free=$(bench_free_gb)
    if awk -v f="$free" -v m="$BENCH_MIN_FREE_GB" 'BEGIN { exit !(f < m) }'; then
        print_status "ERROR" "Only ${free} GB free on the disk (minimum ${BENCH_MIN_FREE_GB} GB); stopping before it fills up. Free some space, then: make resume RESUME=$RESULTS_DIR"
        exit 1
    fi
}

bench_ready_gate() {
    BENCH_GATE_ARGS=()
    [ -n "${CONFIG_FILE:-}" ] || return 0
    bench_check_disk
    local result="$RESULTS_DIR/.ready.json" rc=0
    bench_run "$PYTHON_PATH" ./tools/readiness.py wait --result "$result" \
        --temp-reference "$BENCH_TEMP_REFERENCE" --temp-margin "$CFG_READY_TEMP_MARGIN_C" \
        --cpu-reference "$BENCH_CPU_REFERENCE" --cpu-margin "$CFG_READY_CPU_BUSY_MARGIN_PERCENT" \
        --no-throttling "$CFG_READY_NO_THROTTLING" \
        --cpu-speed "${BENCH_CPU_SPEED:-$CFG_READY_CPU_SPEED}" \
        --check-every "$CFG_READY_CHECK_EVERY_SECONDS" --consecutive "$CFG_READY_CONSECUTIVE_CHECKS" \
        --min-wait "$CFG_READY_MIN_WAIT_SECONDS" --max-wait "$CFG_READY_MAX_WAIT_SECONDS" \
        --on-timeout "$CFG_READY_ON_TIMEOUT" --on-battery "$CFG_ON_BATTERY" \
        --status-file "$RESULTS_DIR/.ui/ready" || rc=$?
    if [ "$rc" -ne 0 ]; then
        local why
        why=$(cat "$RESULTS_DIR/.ui/ready" 2>/dev/null)
        print_status "ERROR" "Machine not ready: ${why:-see the log}. Stopping the measurement. What it waits for: make help running"
        exit 1
    fi
    rm -f "$RESULTS_DIR/.ui/ready"
    local g
    mapfile -t g < <("$PYTHON_PATH" -c 'import json, sys
d = json.load(open(sys.argv[1]))
print(d["waited_s"]); print(d["ready_check"])' "$result")
    rm -f "$result"
    [ "${g[1]}" != "yes" ] && print_status "WARNING" "Still not ready after ${g[0]} s, measuring anyway (READY_ON_TIMEOUT=measure): ${g[1]#no: }"
    BENCH_GATE_ARGS=(--waited_s "${g[0]}" --ready_check "${g[1]}")
}

# Failed measurements: recorded in failures.csv, the campaign continues (see tools/measure_failure.py).
BENCH_PASS=1
BENCH_FAILED_IN_A_ROW=0
BENCH_FAILURES=0

bench_record_failure() {
    local image=$1 reason=$2 measurement=$3
    local f="$RESULTS_DIR/failures.csv"
    [ -f "$f" ] || echo "Time (UTC),Pass,Container Name,Measurement,Reason" > "$f"
    "$PYTHON_PATH" -c 'import csv, sys, datetime
csv.writer(sys.stdout).writerow([datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")] + sys.argv[1:])' \
        "$BENCH_PASS" "$image" "$measurement" "$reason" >> "$f"
}

# What the whole measurement contains, for the progress panel and `make status` (kept on resume)
bench_write_plan() {
    mkdir -p "$RESULTS_DIR/.ui"
    [ -f "$RESULTS_DIR/plan.json" ] && return 0
    local plan_name="${CONFIG_FILE:-default}"
    plan_name="${plan_name#./}"
    case "$plan_name" in campaigns/*) plan_name="${plan_name#campaigns/}" ;; *) plan_name=$(basename "$plan_name") ;; esac
    plan_name="${plan_name%.config}"
    local -a levels
    local seconds=None tool=python
    if bench_uses_load_tool; then levels=("${http_rates[@]}"); seconds="$CFG_HTTP_SECONDS"; tool="$CFG_LOAD_TOOL"
    elif [[ $SUPER_QUICK_BENCH -eq 1 ]]; then levels=("${super_quick_http_requests[@]}")
    elif [[ $QUICK_BENCH -eq 1 ]]; then levels=("${quick_http_requests[@]}")
    else levels=("${full_http_requests[@]}"); fi
    local ws=0 conc=0 pay=0 echo_steps=0
    case "$TARGET_TYPE" in
        echo|--echo) echo_steps=$(bench_echo_steps_per_container) ;;
        websocket|--websocket) ws=$(bench_ws_burst_stream_steps_per_container) ;;
        concurrency) conc=$(bench_ws_concurrency_steps_per_container) ;;
        payload) pay=$(bench_ws_payload_steps_per_container) ;;
        *) if [[ $RUN_ALL -eq 1 ]]; then
               ws=$(( $(bench_ws_burst_stream_steps_per_container) * BENCH_DO_WS ))
               conc=$(( $(bench_ws_concurrency_steps_per_container) * BENCH_DO_CONC ))
               pay=$(( $(bench_ws_payload_steps_per_container) * BENCH_DO_PAYLOAD ))
               echo_steps=$(( $(bench_echo_steps_per_container) * BENCH_DO_ECHO ))
           fi ;;
    esac
    "$PYTHON_PATH" - "$RESULTS_DIR/plan.json" <<PLAN || print_status "WARNING" "Could not write plan.json"
import json, sys
json.dump({"name": "$plan_name", "total": $BENCH_TOTAL_STEPS, "repeats": $CFG_REPEATS,
           "servers": {"static": ${#BENCH_PLAN_STATIC[@]}, "dynamic": ${#BENCH_PLAN_DYNAMIC[@]},
                       "websocket": ${#BENCH_PLAN_WEBSOCKET[@]}, "echo": ${#BENCH_PLAN_ECHO[@]}},
           "http_levels": [$(IFS=,; echo "${levels[*]}")], "load_tool": "$tool", "http_seconds": $seconds,
           "ws_steps": {"websocket": $ws, "concurrency": $conc, "payload": $pay, "echo": $echo_steps}}, open(sys.argv[1], "w"), indent=1)
PLAN
}

# CLIENT=ssh:user@address (step 6d): the network check, the tools copied there and checked, once before the
# first run (tools/client_setup.py, network.json); then every run sends its load from there
bench_prepare_client() {
    case "${CFG_CLIENT:-local}" in ssh:*) ;; *) return 0 ;; esac
    local out
    print_status "INFO" "Preparing the client ${CFG_CLIENT#ssh:} (network check, tools) ..."
    local err="$RESULTS_DIR/.client_errors"
    if ! out=$("$PYTHON_PATH" ./tools/client_setup.py "$RESULTS_DIR" "${CFG_CLIENT#ssh:}" --tool "$CFG_LOAD_TOOL" \
            --key "$CFG_SSH_KEY" --server-host "$CFG_SERVER_HOST" --link "$CFG_LINK" --wifi "$CFG_ENV_WIFI" 2>"$err"); then
        cat "$err"
        print_lines ERROR < <(grep -v '^ \|^Traceback' "$err" | tail -3)
        rm -f "$err"
        bench_stop_early
    fi
    cat "$err" 2>/dev/null; rm -f "$err"
    eval "$out"
    export MEASURE_CLIENT="$CFG_CLIENT" MEASURE_SSH_KEY="$CFG_SSH_KEY" MEASURE_CLIENT_ROOT="$CLIENT_ROOT" \
        MEASURE_SERVER_HOST="$CLIENT_SERVER_HOST" MEASURE_LINK="$CLIENT_LINK" MEASURE_CLIENT_CLOCK_MS="$CLIENT_CLOCK_MS"
    print_status OK "Client ${CFG_CLIENT#ssh:} ready: ${CLIENT_LINK:-?} link, load tool checked (details in network.json)"
}

# Kind of measurement for timing.tsv, from the phase the loops set
bench_family() {
    case "${BENCH_PHASE:-}" in
        "static HTTP") echo static ;;
        "dynamic HTTP") echo dynamic ;;
        "WebSocket burst/stream") echo websocket ;;
        "WebSocket concurrency") echo concurrency ;;
        "WebSocket payload") echo payload ;;
        "echo") echo echo ;;
        *) echo other ;;
    esac
}

bench_measure() {
    # What this measurement is: pass + tool arguments (without the output path)
    local measurement key
    measurement=$(printf '%s ' "$@" | sed -E 's# --output_csv [^ ]+##; s#\./tools/##; s/ +$//')
    key="pass $BENCH_PASS | $measurement"
    if [ -f "$RESULTS_DIR/progress.txt" ] && grep -Fxq "$key" "$RESULTS_DIR/progress.txt"; then
        BENCH_SKIPPED=$(( ${BENCH_SKIPPED:-0} + 1 ))
        return 0
    fi
    if [ "${BENCH_SKIPPED:-0}" -gt 0 ]; then
        print_status "INFO" "Resumed: skipped $BENCH_SKIPPED measurements that were already done"
        BENCH_SKIPPED=0
    fi
    # What is measured now, for timing.tsv and the progress panel
    local a prev="" m_server="" m_level="" m_csv="" m_type=""
    for a in "$@"; do
        case "$prev" in
            --server_image) m_server="$a" ;;
            --num_requests) m_level="$a" ;;
            --rate) m_level="$a/s" ;;
            --output_csv) m_csv="$a" ;;
            --measurement_type) m_type="$a" ;;
        esac
        prev="$a"
    done
    [ -n "$m_level" ] || m_level="$m_type"
    # What runs now, for the live view (tools/ui.py): start, pass, server, level, state
    local m_text="$m_level"
    case "$m_level" in
        *[!0-9]*) [[ "$m_level" == */s ]] && m_text="$(printf "%'d" "${m_level%/s}" 2>/dev/null || echo "${m_level%/s}") req/s" ;;
        *) m_text="$(printf "%'d" "$m_level" 2>/dev/null || echo "$m_level") requests" ;;
    esac
    local now_file="$RESULTS_DIR/.ui/now"
    printf '%s\t%s\t%s\t%s\twaiting\n' "$(date +%s)" "$BENCH_PASS" "$m_server" "$m_text" 2>/dev/null > "$now_file" || true
    local t_start=$SECONDS log_mark
    log_mark=$(wc -l < "$LOG_FILE" 2>/dev/null || echo 0)
    export MEASURE_VARIANT="${BENCH_VARIANT_OF[$m_server]:-}" MEASURE_REPEAT="${BENCH_PASS:-}" \
        MEASURE_SESSION="${BENCH_SESSION:-}"
    bench_ready_gate
    printf '%s\t%s\t%s\t%s\tmeasuring\n' "$(date +%s)" "$BENCH_PASS" "$m_server" "$m_text" 2>/dev/null > "$now_file" || true
    # DEPLOY=native: the item <image>-native runs that image's program without Docker
    local -a tool_args=("$@")
    local native_of="${BENCH_NATIVE_OF[$m_server]:-}"
    if [ -n "$native_of" ]; then
        tool_args=()
        prev=""
        for a in "$@"; do
            [ "$prev" = "--server_image" ] && a="$native_of"
            tool_args+=("$a")
            prev="$a"
        done
        tool_args+=(--container_name "$m_server" --deploy native)
    fi
    local reason_file="$RESULTS_DIR/.failure_reason" rc=0 tries=0
    # Exit code 4: the conditions during the load broke a rule (tools/load_conditions.py); the run is
    # kept in invalid_runs.csv and measured again once the machine is ready, INVALID_RUN_RETRIES times
    while :; do
        rc=0
        rm -f "$reason_file"
        bench_run env MEASURE_FAILURE_REASON_FILE="$reason_file" "$PYTHON_PATH" "${tool_args[@]}" "${BENCH_GATE_ARGS[@]}" || rc=$?
        [ "$rc" = 4 ] || break
        tries=$((tries + 1))
        if [ "$tries" -gt "${CFG_INVALID_RUN_RETRIES:-3}" ]; then
            echo "the conditions during the load broke a rule in $tries tries (see invalid_runs.csv)" > "$reason_file"
            rc=1
            break
        fi
        print_status "WARNING" "Invalid run (conditions during the load, see invalid_runs.csv); measuring it again ($tries/${CFG_INVALID_RUN_RETRIES:-3})"
        bench_ready_gate
    done
    if [ "$rc" != 2 ] && [ "$rc" != 3 ] && [ "$rc" != 130 ] && [ "$rc" != 143 ]; then
        local outcome=ok
        [ "$rc" = 0 ] || outcome="failed"
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date +%s)" "$((SECONDS - t_start))" "$BENCH_PASS" \
            "$(bench_family)" "$m_server" "$m_level" "$outcome" "$m_csv" >> "$RESULTS_DIR/timing.tsv"
    fi
    case "$rc" in
        0)
            BENCH_FAILED_IN_A_ROW=0
            [ -n "${CONFIG_FILE:-}" ] && echo "$key" >> "$RESULTS_DIR/progress.txt"
            ;;
        2)
            print_status "ERROR" "Machine not ready before the load (READY_ON_TIMEOUT=stop); stopping. Finished measurements are kept; make resume continues (make help READY_ON_TIMEOUT)."
            exit 1
            ;;
        3)
            print_status "ERROR" "The measurement setup is broken; stopping. What the measurement tool said:"
            local said
            said=$(tail -n +"$((log_mark + 1))" "$LOG_FILE" 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g' \
                | grep -v '^\[' | grep -v '^Running ' | tail -n 8)
            printf '%s\n' "${said:-(nothing; see the log)}" | print_lines ERROR
            exit 1
            ;;
        130|143)
            # Stopped by Ctrl-C or a termination signal: not a failed measurement; it is redone on resume
            BENCH_INTERRUPTED=1
            exit 130
            ;;
        *)
            # This measurement failed: record why, remove what is left, continue with the next one.
            local image="" a prev="" reason
            for a in "$@"; do [ "$prev" = "--server_image" ] && image="$a"; prev="$a"; done
            reason=$(cat "$reason_file" 2>/dev/null || true)
            [ -n "$reason" ] || reason="tool exited with code $rc (see log)"
            rm -f "$reason_file"
            bench_record_failure "$image" "$reason" "$measurement"
            [ -n "$image" ] && docker rm -f "$image" >/dev/null 2>&1 || true
            [ -n "${BENCH_NATIVE_OF[$image]:-}" ] && systemctl --user stop "wseb-$image.scope" >/dev/null 2>&1 || true
            BENCH_FAILURES=$((BENCH_FAILURES + 1))
            BENCH_FAILED_IN_A_ROW=$((BENCH_FAILED_IN_A_ROW + 1))
            print_status DETAIL "Measurement failed ($reason); recorded in failures.csv, continuing"
            if [ "$CFG_FAILURES_STOP_AFTER" -gt 0 ] && [ "$BENCH_FAILED_IN_A_ROW" -ge "$CFG_FAILURES_STOP_AFTER" ]; then
                print_status "ERROR" "$BENCH_FAILED_IN_A_ROW measurements failed in a row (FAILURES_STOP_AFTER); stopping. Why: $RESULTS_DIR/failures.csv; after the fix, make resume continues."
                exit 1
            fi
            ;;
    esac
    return 0
}

bench_report_failures() {
    if [ -f "$RESULTS_DIR/invalid_runs.csv" ]; then
        # Counted per configuration: if they pile up on one, the cause may be the server, not the machine
        print_status "WARNING" "Invalid runs measured again (conditions during the load; see $RESULTS_DIR/invalid_runs.csv):"
        "$PYTHON_PATH" -c 'import csv, collections, sys
rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8")))
for name, n in sorted(collections.Counter(r["Container Name"] for r in rows).items()):
    print(f"  {name}: {n}")' "$RESULTS_DIR/invalid_runs.csv" || true
    fi
    [ "$BENCH_FAILURES" -gt 0 ] || return 0
    print_status DETAIL "$BENCH_FAILURES measurement(s) failed; see $RESULTS_DIR/failures.csv"
}

# Deterministic shuffle of the arguments for one pass (seed + pass number).
# VARIANT_ORDER=separate: within a pass, all servers of one variant, then all of the next ("as
# built" counts as the first group). Which group goes first rotates from pass to pass, so every
# group runs early and late equally often. The order inside each group stays as shuffled.
bench_group_variants() {
    local pass=$1 item g
    shift
    local -a groups=("")
    local -a _vs
    IFS=';' read -r -a _vs <<< "$CFG_VARIANTS"
    for g in "${_vs[@]}"; do groups+=("${g%%:*}"); done
    local n=${#groups[@]} k
    for ((k = 0; k < n; k++)); do
        g="${groups[$(( (k + pass - 1) % n ))]}"
        for item in "$@"; do
            [ "${BENCH_VARIANT_OF[$item]:-}" = "$g" ] && echo "$item"
        done
    done
    return 0
}

bench_shuffle() {
    local pass=$1
    shift
    [ $# -eq 0 ] && return 0
    "$PYTHON_PATH" -c 'import random, sys
items = sys.argv[3:]
random.Random(f"{sys.argv[1]}-{sys.argv[2]}").shuffle(items)
print("\n".join(items))' "$CFG_SHUFFLE_SEED" "$pass" "$@"
}

bench_apply_environment() {
    if [ "$CFG_ENV_GOVERNOR" = "unchanged" ] && [ "$CFG_ENV_TURBO" = "unchanged" ] && [ "$CFG_ENV_STOP_CONTAINERS" = "0" ] \
            && [ "${CFG_ENV_CPU_SPEED:-unchanged}" = "unchanged" ] && [ "${CFG_ENV_POWER_PROFILE:-unchanged}" = "unchanged" ] \
            && [ "${CFG_ENV_PAUSE_TIMERS:-none}" = "none" ] && [ -z "${CFG_ENV_PAUSE_SERVICES:-}" ] \
            && [ "$CFG_ENV_SCREEN_BRIGHTNESS" = "unchanged" ] && [ "$CFG_ENV_KEYBOARD_LIGHT" = "unchanged" ] \
            && [ "$CFG_ENV_WIFI" = "unchanged" ] && [ "$CFG_ENV_BLUETOOTH" = "unchanged" ] \
            && [ "${CFG_ENV_TCP_TW_REUSE:-unchanged}" = "unchanged" ] \
            && [ "${CFG_ENV_BATTERY_CHARGING:-unchanged}" = "unchanged" ]; then
        print_status "INFO" "Machine settings: left unchanged"
        return 0
    fi
    # Settings of an earlier run that never restored them (kill -9, crash, power loss): saving the
    # machine now would record those changed settings as "the state before". Restore them first.
    local leftover
    for leftover in "$RESULTS_PARENT_DIR"/*/.environment_state.json; do
        [ -f "$leftover" ] || continue
        print_status "ERROR" "The machine settings of an earlier run were never restored ($(dirname "$leftover")). Restore them first, then start again:"
        print_status INFO "sudo \"$PYTHON_PATH\" ./tools/prepare_environment.py restore --state $leftover"
        bench_stop_early
    done
    local env_args=(--governor "$CFG_ENV_GOVERNOR" --turbo "$CFG_ENV_TURBO" --cpu-speed "${CFG_ENV_CPU_SPEED:-unchanged}"
        --power-profile "${CFG_ENV_POWER_PROFILE:-unchanged}" --pause-timers "${CFG_ENV_PAUSE_TIMERS:-none}"
        --pause-services "${CFG_ENV_PAUSE_SERVICES:-}"
        --keep "$CFG_ENV_KEEP_CONTAINERS"
        --screen-brightness "$CFG_ENV_SCREEN_BRIGHTNESS" --keyboard-light "$CFG_ENV_KEYBOARD_LIGHT"
        --wifi "$CFG_ENV_WIFI" --bluetooth "$CFG_ENV_BLUETOOTH" --tcp-tw-reuse "${CFG_ENV_TCP_TW_REUSE:-unchanged}"
        --battery-charging "${CFG_ENV_BATTERY_CHARGING:-unchanged}" --min-battery "${CFG_ENV_MIN_BATTERY_PERCENT:-0}")
    [ "$CFG_ENV_STOP_CONTAINERS" = "0" ] && env_args+=(--no-stop-containers)
    # Checked here, not under sudo: sudo drops SSH_CONNECTION
    if [ "$CFG_ENV_WIFI" = "off" ] && ! "$PYTHON_PATH" -c 'import sys; sys.path.insert(0, "tools"); import prepare_environment as p; sys.exit(1 if p.remote_over_wifi() else 0)'; then
        print_status "ERROR" "This session is connected over SSH through Wi-Fi; ENV_WIFI=off would cut it. Set ENV_WIFI=unchanged in the config."
        exit 1
    fi
    BENCH_ENV_STATE="$RESULTS_DIR/.environment_state.json"
    print_status DETAIL "Machine settings: governor=$CFG_ENV_GOVERNOR turbo=$CFG_ENV_TURBO cpu_speed=${CFG_ENV_CPU_SPEED:-unchanged} power_profile=${CFG_ENV_POWER_PROFILE:-unchanged} pause_timers=${CFG_ENV_PAUSE_TIMERS:-none} pause_services=${CFG_ENV_PAUSE_SERVICES:-none} stop_containers=$CFG_ENV_STOP_CONTAINERS screen=$CFG_ENV_SCREEN_BRIGHTNESS keyboard_light=$CFG_ENV_KEYBOARD_LIGHT wifi=$CFG_ENV_WIFI bluetooth=$CFG_ENV_BLUETOOTH tcp_tw_reuse=${CFG_ENV_TCP_TW_REUSE:-unchanged}"
    local applied="$RESULTS_DIR/.ui/applied"
    mkdir -p "$RESULTS_DIR/.ui"
    sudo "$PYTHON_PATH" ./tools/prepare_environment.py apply "${env_args[@]}" --state "$BENCH_ENV_STATE" > "$applied"
    BENCH_ENV_APPLIED=1
    cat "$applied"
    local n_set
    n_set=$(grep -c ': ' "$applied" 2>/dev/null) || n_set=0
    print_status OK "Machine settings applied ($n_set; put back at the end; each one is in the log)"
    bench_env_notes < "$applied"
    if ! "$PYTHON_PATH" ./tools/prepare_environment.py verify "${env_args[@]}" > "$applied"; then
        cat "$applied"
        print_lines ERROR < <(grep 'NOT AS REQUESTED' "$applied" | sed 's/^ *NOT AS REQUESTED: //')
        print_status "ERROR" "Machine settings could not be applied as configured (the lines above say which); not measuring. make doctor and make help machine help."
        exit 1
    fi
    cat "$applied"
    rm -f "$applied"
}

# The lines of a machine-settings step that need a look: what could not be done as asked (warnings) and what this
# machine does not have (information); everything else is only in the log
bench_env_notes() {
    local line
    while IFS= read -r line; do
        case "$line" in
            *"NOT "*|*"could not"*|*"cannot"*|*"holds it at"*|*"is not offered"*|*"Not everything"*)
                print_status WARNING "${line#"${line%%[! ]*}"}" ;;
            *"not available"*|*"no battery"*) print_status INFO "${line#"${line%%[! ]*}"}" ;;
        esac
    done
    return 0
}

# Long steps (a measurement, the readiness check, the settle wait) run in the background and are
# waited for. Background commands of a script ignore Ctrl-C, so a Ctrl-C reaches only this script,
# which asks whether to stop (bench_on_ctrl_c) while the step goes on undisturbed. Returns the step's
# exit code.
BENCH_CHILD=""
bench_run() {
    "$@" &
    BENCH_CHILD=$!
    local rc
    while :; do
        # "|| rc=$?": under set -e a wait cut short by Ctrl-C (130) would otherwise end the script
        rc=0
        wait "$BENCH_CHILD" || rc=$?
        # A wait cut short by a handled signal (> 128) while the step still runs: after a Ctrl-C ask
        # whether to stop (here, outside the signal handler, so a second Ctrl-C is handled at once),
        # then wait again
        if [ "$rc" -gt 128 ] && kill -0 "$BENCH_CHILD" 2>/dev/null; then
            [ -n "$BENCH_CTRL_C" ] && { BENCH_CTRL_C=""; bench_ask_stop; }
            continue
        fi
        [ "$rc" -gt 128 ] && { rc=0; wait "$BENCH_CHILD" 2>/dev/null || rc=$?; }
        break
    done
    BENCH_CHILD=""
    return "$rc"
}

# Stop now: end the running step (it cleans up: container, Scaphandre), then exit; the EXIT trap
# restores the machine settings.
bench_stop() {
    BENCH_INTERRUPTED=1
    if [ -n "$BENCH_CHILD" ] && kill -0 "$BENCH_CHILD" 2>/dev/null; then
        kill -TERM "$BENCH_CHILD" 2>/dev/null || true
        wait "$BENCH_CHILD" 2>/dev/null || true
    fi
    exit 130
}

# Ctrl-C: ask, so an accidental one does not end a long measurement. y = stop; anything else or no
# answer within BENCH_STOP_CONFIRM_SECONDS (default 30) = continue; a second Ctrl-C while asking =
# stop. Without a terminal to answer on, or with BENCH_STOP_CONFIRM_SECONDS=0, stop at once.
# During a long step the handler only notes the Ctrl-C and bench_run asks.
BENCH_ASKING=""
BENCH_CTRL_C=""
bench_on_ctrl_c() {
    [ -n "$BENCH_ASKING" ] && bench_stop
    if [ -n "$BENCH_CHILD" ]; then
        BENCH_CTRL_C=1
        return 0
    fi
    bench_ask_stop
}

# The live view steps aside while a question is on the terminal (bench_ui_resume brings it back)
bench_ui_pause() {
    local ui_pid="${BENCH_UI_PID:-}" i
    [ -n "$ui_pid" ] || return 0
    # wait (at most 2 s) until the live view has taken its footer away, or it would draw over the question
    rm -f "$RESULTS_DIR/.ui/paused"
    kill -USR1 "$ui_pid" 2>/dev/null || true
    for i in $(seq 20); do
        [ -e "$RESULTS_DIR/.ui/paused" ] && break
        sleep 0.1
    done
}

bench_ui_resume() {
    [ -n "${BENCH_UI_PID:-}" ] && { kill -USR2 "$BENCH_UI_PID" 2>/dev/null || true; }
    return 0
}

# Other programs used CPU while the machine rested. Asks: close them and measure the rest again, or go on.
# Returns 0 = measure again; 1 = go on (c, or no answer within QUIET_ASK_SECONDS, or nobody at a terminal).
bench_ask_quiet() {
    local tty="${BENCH_TTY:-/dev/tty}" seconds="${CFG_QUIET_ASK_SECONDS:-60}" answer="" rc=0
    if [ "$seconds" -le 0 ] || ! { : < "$tty"; } 2>/dev/null; then
        return 1
    fi
    BENCH_ASKING=1
    bench_ui_pause
    {
        ui_line ask "Close them, then press Enter: the resting state is measured again without them."
        printf '  c + Enter goes on as it is; Ctrl-C stops. No answer within %s s: it goes on (QUIET_ASK_SECONDS).\n' "$seconds"
    } 2>/dev/null >&3 || true
    read -r -t "$seconds" answer < "$tty" || rc=$?
    BENCH_ASKING=""
    bench_ui_resume
    if [ "$rc" -eq 0 ] && [[ "$answer" != [cC]* ]]; then
        return 0
    fi
    print_status "INFO" "Going on with these programs running ($([ "$rc" -eq 0 ] && echo "you chose c" || echo "no answer within $seconds s"); noted in metadata.json)"
    return 1
}

bench_ask_stop() {
    local tty="${BENCH_TTY:-/dev/tty}" seconds="${BENCH_STOP_CONFIRM_SECONDS:-30}" answer="" t0=$SECONDS rc
    if [ "$seconds" -le 0 ] || ! { : < "$tty"; } 2>/dev/null; then
        bench_stop
    fi
    BENCH_ASKING=1
    bench_ui_pause
    {
        printf '\n'
        ui_line ask "Stop the measurement? y + Enter stops it (settings put back; make resume continues later)."
        printf '  Enter, anything else, or no answer within %s s: it goes on.\n' "$seconds"
    } 2>/dev/null >&3 || true
    rc=0
    read -r -t "$seconds" answer < "$tty" || rc=$?
    BENCH_ASKING=""
    bench_ui_resume
    # read cut short before the timeout (a second Ctrl-C), or y: stop
    if [[ "$answer" == [yY]* ]] || { [ "$rc" -gt 128 ] && [ $((SECONDS - t0)) -lt "$seconds" ]; }; then
        print_status "WARNING" "Stopping (Ctrl-C confirmed)"
        bench_stop
    fi
    print_status "INFO" "Going on (the running measurement was not disturbed)"
}

# Side meters that record for the whole session (plugins/meter/<name>.py with per_session = True, e.g. tc66):
# one recorder each, run as root, with a log of its own per session (a resumed measurement gets a second one);
# every run cuts its window out of it (tools/measure_core.py, MEASURE_METER_LOGS). A recorder that gives no
# readings stops the measurement. Stopped before the machine settings are restored.
BENCH_SESSION_PIDS=()
BENCH_SESSION_LOGS=()

bench_start_session_meters() {
    local rows line name label base log pid i n err
    local -a cmd
    rows=$(for v in $(compgen -v CFG_); do export "$v"; done
           "$PYTHON_PATH" ./tools/meters.py session ${CFG_METERS:-}) || {
        print_status "ERROR" "Could not read the meters' plugins (tools/meters.py)"; exit 1; }
    local logs=""
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        IFS=$'\t' read -r -a cmd <<<"$line"
        name=${cmd[0]}; label=${cmd[1]}; cmd=("${cmd[@]:2}")
        base="$RESULTS_DIR/${name}_$(date +%Y%m%d_%H%M%S)"
        log="$base.txt"; i=2
        while [ -e "$log" ]; do log="${base}_$i.txt"; i=$((i + 1)); done   # never an older log: its readings would hide a dead recorder
        err="$RESULTS_DIR/.$name.err"
        for i in "${!cmd[@]}"; do [ "${cmd[$i]}" = "{log}" ] && cmd[$i]=$log; done
        ( trap '' INT; exec sudo -n "${cmd[@]}" ) </dev/null >/dev/null 2>"$err" &
        pid=$!
        BENCH_SESSION_PIDS+=("$pid"); BENCH_SESSION_LOGS+=("$log")
        n=0
        for i in $(seq 100); do                  # the first readings, at most 10 s
            sleep 0.1
            kill -0 "$pid" 2>/dev/null || break
            n=$(grep -vc '^#' "$log" 2>/dev/null) || true   # no file yet: 0
            [ "${n:-0}" -ge 2 ] && break
        done
        n=$(grep -vc '^#' "$log" 2>/dev/null) || true
        if [ "${n:-0}" -lt 2 ]; then
            print_status "ERROR" "No readings from the $name meter ($label): $(tail -1 "$err" 2>/dev/null). make doctor checks the meters."
            bench_stop_session_meters
            exit 1
        fi
        rm -f "$err"
        logs="${logs:+$logs;}$name=$log"
        print_status "INFO" "$label: recording into $(basename "$log")"
    done <<<"$rows"
    [ -z "$logs" ] || export MEASURE_METER_LOGS="$logs"
}

bench_stop_session_meters() {
    local k pid i
    for k in "${!BENCH_SESSION_PIDS[@]}"; do
        pid=${BENCH_SESSION_PIDS[$k]}
        kill "$pid" 2>/dev/null || true          # sudo passes it on; the recorder cleans up (tc66: charging back on)
        for i in $(seq 100); do
            kill -0 "$pid" 2>/dev/null || break
            sleep 0.1
        done
        kill -0 "$pid" 2>/dev/null && sudo -n pkill -f -- "${BENCH_SESSION_LOGS[$k]}" 2>/dev/null
    done
    BENCH_SESSION_PIDS=(); BENCH_SESSION_LOGS=()
}

bench_restore_environment() {
    [ "$BENCH_ENV_APPLIED" -eq 1 ] || return 0
    BENCH_ENV_APPLIED=0
    # A second Ctrl-C must not cut the restore short (prepare_environment.py ignores it as well).
    # Caught with a no-op rather than ignored: an ignored signal would be inherited as ignored by
    # every process started afterwards, which then outlives the run.
    trap ':' INT TERM
    print_status "INFO" "Restoring machine settings ... (Ctrl-C is ignored until it is done)"
    # Started with Ctrl-C and TERM already ignored (only in this subshell), so the restore ignores them
    # from its first instruction, even while Python starts up; it stays on this terminal, where sudo
    # remembers the password (a separate session, e.g. setsid, would need it again)
    local restored="$RESULTS_DIR/.restore.out" rc=0
    ( trap '' INT TERM; exec sudo -n "$PYTHON_PATH" ./tools/prepare_environment.py restore --state "$BENCH_ENV_STATE" ) \
        > "$restored" 2>&1 || rc=$?
    cat "$restored" 2>/dev/null
    if [ "$rc" = 0 ]; then
        print_status OK "Machine settings restored"
        bench_env_notes < "$restored"
    else
        bench_env_notes < "$restored"
        print_status "WARNING" "Restore failed; run: sudo $PYTHON_PATH tools/prepare_environment.py restore --state $BENCH_ENV_STATE"
    fi
    rm -f "$restored"
}

# Keep the machine awake (no sleep, also not when the laptop lid is closed) while measuring
bench_block_sleep() {
    if ! command -v systemd-inhibit >/dev/null 2>&1; then
        print_status "WARNING" "systemd-inhibit not found; make sure the machine does not go to sleep while measuring"
        return 0
    fi
    # In its own process group (setsid): systemd-inhibit starts its sleep with Ctrl-C reset to normal,
    # so a Ctrl-C at the terminal would end the block while the measurement goes on
    # It ends by itself once this script is gone (even after kill -9), so no block outlives the run
    setsid systemd-inhibit --what=sleep:handle-lid-switch --mode=block --who="web-server benchmarks" \
        --why="energy measurement running" sh -c 'while kill -0 "$0" 2>/dev/null; do sleep 5; done' "$$" &
    BENCH_INHIBIT_PID=$!
    print_status OK "Sleep and lid-close suspend are blocked until the measurement ends"
}

bench_unblock_sleep() {
    [ -n "${BENCH_INHIBIT_PID:-}" ] || return 0
    # The whole group: systemd-inhibit and its sleep (setsid made the inhibitor the group's leader)
    kill -- "-$BENCH_INHIBIT_PID" >/dev/null 2>&1 || kill "$BENCH_INHIBIT_PID" >/dev/null 2>&1 || true
    BENCH_INHIBIT_PID=""
}

# ON_BATTERY at the start: wait for the charger, stop, or ignore (machines without a battery: no check)
bench_on_battery() {
    [ "$("$PYTHON_PATH" -c 'import sys; sys.path.insert(0, "tools"); import run_metadata; print(run_metadata.ac_power())')" = "no" ]
}

bench_wait_for_charger() {
    [ "$CFG_ON_BATTERY" = "ignore" ] && return 0
    bench_on_battery || return 0
    if [ "$CFG_ON_BATTERY" = "stop" ]; then
        print_status "ERROR" "The laptop is on battery (ON_BATTERY=stop). Connect the charger and start again."
        exit 1
    fi
    print_status "WARNING" "The laptop is on battery. Connect the charger; the measurement starts when it is connected (ON_BATTERY=wait)."
    local n=0
    while bench_on_battery; do
        sleep 5
        n=$((n + 1))
        [ $((n % 12)) -eq 0 ] && print_status "WARNING" "Still on battery; waiting for the charger ..."
    done
    print_status "INFO" "Charger connected."
}

# The live view (tools/ui.py live): rows of finished measurements and a footer, from the results folder; it
# ignores Ctrl-C (the run asks), and every line for the terminal goes through its events file while it runs
bench_ui_start() {
    mkdir -p "$RESULTS_DIR/.ui"
    BENCH_UI_EVENTS="$RESULTS_DIR/.ui/events"
    : > "$BENCH_UI_EVENTS"
    ( trap '' INT; exec "$PYTHON_PATH" ./tools/ui.py live "$RESULTS_DIR" ) 2>>"$LOG_FILE" >&3 &
    BENCH_UI_PID=$!
}

# Ends the live view after it has shown everything that is left; never waits more than 5 s
bench_ui_stop() {
    [ -n "$BENCH_UI_PID" ] || return 0
    local pid=$BENCH_UI_PID i
    BENCH_UI_PID=""
    kill -TERM "$pid" 2>/dev/null || true
    for i in $(seq 50); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
    done
    kill -KILL "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
}

# The end screen (tools/ui.py end); fails when it cannot be shown (the caller then prints a short line)
bench_ui_end() {
    [ -n "${PYTHON_PATH:-}" ] || return 1
    "$PYTHON_PATH" ./tools/ui.py end "$RESULTS_DIR" --state "$1" --log "${LOG_FILE:-}" 2>>"${LOG_FILE:-/dev/null}" >&3
}

bench_on_exit() {
    local rc=$?
    # A closed terminal must not stop the restore (a write to it would end the script)
    trap '' PIPE
    bench_ui_stop
    rm -f "$RESULTS_DIR/.running"
    bench_stop_session_meters
    bench_restore_environment
    bench_unblock_sleep
    "$PYTHON_PATH" ./tools/results_index.py index "$RESULTS_PARENT_DIR" --quiet 2>/dev/null || true
    # Native copies (NATIVE_COPIES): by default the ones that can never be used again are deleted
    if [ -d "${MEASURE_NATIVE_DIR:-.cache/native}" ]; then
        "$PYTHON_PATH" ./tools/native_server.py tidy "${CFG_NATIVE_COPIES:-prune}" || true
    fi
    # Stopped before the measurement wrote anything (e.g. during the settle wait): nothing to keep or to
    # continue, so remove its empty folder (empty folders only; a file is never removed here)
    # (the plan and the view's own files are not a measurement)
    if [ -z "$RESUME_DIR" ] && [ ! -f "$RESULTS_DIR/metadata.json" ]; then
        rm -rf "$RESULTS_DIR/.ui" "$RESULTS_DIR/plan.json"
    fi
    if [ -z "$RESUME_DIR" ] && [ ! -f "$RESULTS_DIR/metadata.json" ] && [ -z "$(find "$RESULTS_DIR" -type f 2>/dev/null | head -1)" ]; then
        find "$RESULTS_DIR" -depth -type d -empty -delete 2>/dev/null || true
        [ -d "$RESULTS_DIR" ] || print_status "INFO" "Nothing was measured yet; removed the empty $RESULTS_DIR"
        [ "$rc" = 0 ] || [ "${BENCH_INTERRUPTED:-0}" = "1" ] || bench_show_log_end
    elif [ "${BENCH_INTERRUPTED:-0}" = "1" ]; then
        bench_ui_end stopped || {
            print_status WARNING "Stopped (Ctrl-C). Finished measurements are kept in $RESULTS_DIR"
            print_status INFO "To continue where it stopped: make resume RESUME=$RESULTS_DIR"; }
    elif [ "${BENCH_DONE:-0}" = "1" ]; then
        bench_ui_end finished || print_status OK "Finished. Results in $RESULTS_DIR"
    else
        [ "$BENCH_SAID_FAIL" = 1 ] || bench_show_log_end
        bench_ui_end error || print_status ERROR "Stopped by an error. Finished measurements are kept in $RESULTS_DIR; after the fix, make resume continues."
    fi
    cleanup_sudo_keepalive
}

# Statistics per configuration: <csv>_summary.csv per server, and one summary.csv per family
# folder (static, dynamic, websocket, echo) with all servers in one table.
bench_write_summaries() {
    [ "$CFG_REPEATS" -gt 1 ] || return 0
    local csv family files
    while IFS= read -r csv; do
        "$PYTHON_PATH" ./tools/aggregate_repeats.py "$csv" >/dev/null \
            || print_status "WARNING" "Could not summarise $csv"
    done < <(bench_measurement_csvs "$RESULTS_DIR")
    for family in "$RESULTS_DIR"/static "$RESULTS_DIR"/dynamic "$RESULTS_DIR"/websocket "$RESULTS_DIR"/echo; do
        mapfile -t files < <(bench_measurement_csvs "$family")
        [ ${#files[@]} -gt 0 ] || continue
        "$PYTHON_PATH" ./tools/aggregate_repeats.py "${files[@]}" --output "$family/summary.csv" >/dev/null \
            || print_status "WARNING" "Could not summarise $family"
    done
    print_status DETAIL "Statistics per configuration: <family>/summary.csv (all servers) and <server>_summary.csv"
}

# The measurement CSVs in a folder (not summaries, failures or raw data)
bench_measurement_csvs() {
    find "$1" -path "$1/raw" -prune -o -name '*.csv' ! -name '*_summary.csv' ! -name 'summary.csv' \
        ! -name 'failures.csv' -print 2>/dev/null | sort
}

# Only one measurement at a time: two runs would share port 8001, stop each other's containers and
# save each other's changed machine settings as "the state before".
bench_refuse_parallel_run() {
    local marker pid
    for marker in "$RESULTS_PARENT_DIR"/*/.running; do
        [ -f "$marker" ] || continue
        pid=$(cat "$marker" 2>/dev/null)
        [ -n "$pid" ] && [ "$pid" != "$$" ] || continue
        if kill -0 "$pid" 2>/dev/null && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q "run_benchmarks.sh"; then
            print_status "ERROR" "Another measurement is running ($(dirname "$marker"), process $pid). Wait for it to end, or stop it with one Ctrl-C in its terminal."
            exit 1
        fi
    done
}

main() {
    bench_refuse_parallel_run
    export BENCH_MEASURE_QUIET
    # Optional: concurrency/payload modes set this so the shared footer SUCCESS line matches the suite.
    BENCH_SUCCESS_TAIL=""
    # What will run, before anything changes on the machine: the plan and the box on the terminal
    bench_init_run_plan
    BENCH_TOTAL_STEPS=$(( BENCH_TOTAL_STEPS * CFG_REPEATS ))
    bench_write_plan
    [ -n "${cfg_out:-}" ] && printf '%s\n' "$cfg_out" > "$RESULTS_DIR/.ui/cfg"
    "$PYTHON_PATH" ./tools/ui.py header "$RESULTS_DIR" --config "${CONFIG_FILE:-}" --set "${BENCH_SET:-}" \
        --log "$LOG_FILE" 2>>"$LOG_FILE" >&3 || true
    # Over SSH without tmux or screen, a dropped connection ends the measurement (restored, resumable)
    if [ -n "${SSH_CONNECTION:-}" ] && [ -z "${TMUX:-}" ] && [ -z "${STY:-}" ] && [ "${BENCH_TOTAL_STEPS:-0}" -gt 3 ]; then
        print_status WARNING "Started over SSH without tmux or screen: if the connection drops, the measurement stops (the machine is restored; make resume continues). For long runs, start it inside tmux."
    fi
    print_status STEP "Preparing the machine"
    # Restore machine settings on any exit (normal end, error, Ctrl-C), then stop the sudo keepalive.
    # Set before anything starts, so a Ctrl-C at any moment from here on is handled the same way.
    trap bench_on_exit EXIT
    trap bench_on_ctrl_c INT
    trap bench_stop TERM
    echo $$ > "$RESULTS_DIR/.running"
    start_sudo_keepalive
    bench_block_sleep
    if [ -n "${CONFIG_FILE:-}" ]; then
        # Each chosen meter checks itself (its check() in tools/plugins/meter/, as make doctor): a meter that cannot
        # measure here stops the run now, not after hours (e.g. no RAPL counters in most cloud virtual machines)
        local said state text rc=0
        said=$(for v in $(compgen -v CFG_); do export "$v"; done
               "$PYTHON_PATH" ./tools/meters.py check ${CFG_METERS:-}) || rc=$?
        while IFS=$'\t' read -r state text; do
            [ -n "$state" ] || continue
            print_status "$([ "$state" = fail ] && echo ERROR || echo WARNING)" "$text"
        done <<<"$said"
        [ "$rc" -eq 0 ] || exit 1
        bench_wait_for_charger
        bench_check_disk
        print_status DETAIL "Free disk space: $(bench_free_gb) GB (raw data kept: ~45 KB per second of measuring; RAW_DATA=$CFG_RAW_DATA)"
    fi
    bench_apply_environment
    bench_start_session_meters                    # before the settle wait: the laptop settles as it is measured (tc66: charging off)
    bench_prepare_client                          # after the machine settings: the network as it is measured
    if [ -n "${CONFIG_FILE:-}" ]; then
        if [ "$CFG_SETTLE_SECONDS" -gt 0 ]; then
            print_status "INFO" "Letting the machine settle for ${CFG_SETTLE_SECONDS} s ..."
            bench_run sleep "$CFG_SETTLE_SECONDS"
        fi
        local _resting
        while :; do
            print_status "INFO" "Measuring the resting state for ${CFG_RESTING_MEASURE_SECONDS} s ..."
            mapfile -t _resting < <("$PYTHON_PATH" ./tools/readiness.py baseline --seconds "$CFG_RESTING_MEASURE_SECONDS" --programs)
            read -r BENCH_RESTING_TEMP BENCH_RESTING_CPU <<< "${_resting[0]:-}"
            # Who kept the machine busy while it rested: a quiet machine has nobody here
            BENCH_BUSY_PROGRAMS=$(printf '%s\n' "${_resting[@]:1}" | awk '$3 != "desktop" && NF {printf "%s%s %s%%", (n++ ? ", " : ""), $1, $2}')
            # the desktop and the terminal are always busy a little and cannot be closed: named in the log only
            BENCH_DESKTOP_PROGRAMS=$(printf '%s\n' "${_resting[@]:1}" | awk '$3 == "desktop" {printf "%s%s %s%%", (n++ ? ", " : ""), $1, $2}')
            [ -z "$BENCH_DESKTOP_PROGRAMS" ] || print_status DETAIL "The desktop and terminal at rest (always running): $BENCH_DESKTOP_PROGRAMS"
            [ -n "$BENCH_BUSY_PROGRAMS" ] || break
            print_status "WARNING" "Not quiet: these programs used CPU while the machine rested (% of one core): $BENCH_BUSY_PROGRAMS. Close them for a measurement you publish (README: machine checklist)"
            # the resting values are the reference of every readiness check: measured again once they are closed
            bench_ask_quiet || break
        done
        # References the readiness checks compare to: fixed if configured, else the measured resting values
        BENCH_TEMP_REFERENCE="${CFG_READY_TEMP_REFERENCE_C:-$BENCH_RESTING_TEMP}"
        BENCH_CPU_REFERENCE="${CFG_READY_CPU_BUSY_REFERENCE_PERCENT:-$BENCH_RESTING_CPU}"
        local ready_text=()
        if [ -z "$CFG_READY_CPU_BUSY_MARGIN_PERCENT" ]; then
            print_status DETAIL "Resting CPU use: ${BENCH_RESTING_CPU:-unknown}% (CPU check off)"
        else
            print_status DETAIL "Resting CPU use: ${BENCH_RESTING_CPU:-unknown}%; ready when CPU use <= ${BENCH_CPU_REFERENCE:-0} + ${CFG_READY_CPU_BUSY_MARGIN_PERCENT}%"
            ready_text+=("CPU use at most $(awk -v a="${BENCH_CPU_REFERENCE:-0}" -v b="$CFG_READY_CPU_BUSY_MARGIN_PERCENT" 'BEGIN{printf "%.1f", a+b}') %")
        fi
        if [ -n "$BENCH_RESTING_CPU" ] && awk -v c="$BENCH_RESTING_CPU" 'BEGIN{exit !(c > 20)}'; then
            print_status "WARNING" "The machine is busy at rest (${BENCH_RESTING_CPU}% CPU); other programs may disturb the measurement"
        fi
        if [ -z "$CFG_READY_TEMP_MARGIN_C" ]; then
            print_status DETAIL "Resting CPU temperature: ${BENCH_RESTING_TEMP:-unknown} C (temperature check off)"
        else
            print_status DETAIL "Resting CPU temperature: ${BENCH_RESTING_TEMP:-unknown} C; ready when CPU <= ${BENCH_TEMP_REFERENCE:-?} + ${CFG_READY_TEMP_MARGIN_C} C"
            [ -n "$BENCH_TEMP_REFERENCE" ] && ready_text+=("CPU at most $(awk -v a="$BENCH_TEMP_REFERENCE" -v b="$CFG_READY_TEMP_MARGIN_C" 'BEGIN{printf "%.0f", a+b}') °C")
        fi
        # Settings for readiness check 2, done by the measurement tools right before the load
        export MEASURE_READY_TEMP_REFERENCE_C="$BENCH_TEMP_REFERENCE"
        export MEASURE_READY_TEMP_MARGIN_C="$CFG_READY_TEMP_MARGIN_C"
        export MEASURE_READY_NO_THROTTLING="$CFG_READY_NO_THROTTLING"
        # The expected CPU speed, fixed once for the whole run: every check before and during a load
        # uses this number (live firmware values can move together with a cap)
        BENCH_CPU_SPEED="$CFG_READY_CPU_SPEED"
        if [ "$CFG_READY_CPU_SPEED" = "auto" ]; then
            local speed_mhz="" speed_source=""
            read -r speed_mhz speed_source <<< "$("$PYTHON_PATH" ./tools/run_metadata.py expected-cpu-speed "${CFG_ENV_CPU_SPEED:-}")"
            if [ -n "$speed_mhz" ]; then
                BENCH_CPU_SPEED="$speed_mhz"
                print_status DETAIL "Expected CPU speed: $speed_mhz MHz ($speed_source); a run capped below it is not ready, or invalid during its load"
            else
                BENCH_CPU_SPEED=off
                print_status "WARNING" "Expected CPU speed unknown (the CPU states no rated speed): the CPU speed check is off. Set READY_CPU_SPEED=<MHz> or ENV_CPU_SPEED=<MHz> in the config to check it"
            fi
        fi
        export MEASURE_READY_CPU_SPEED="$BENCH_CPU_SPEED"
        case "$BENCH_CPU_SPEED" in ''|off) ;; *) ready_text+=("CPU at $BENCH_CPU_SPEED MHz") ;; esac
        local resting="Resting: CPU ${BENCH_RESTING_TEMP:-?} °C, ${BENCH_RESTING_CPU:-?} % busy"
        if [ ${#ready_text[@]} -gt 0 ]; then
            local joined
            joined=$(printf '%s, ' "${ready_text[@]}")
            resting+=" · every run starts when: ${joined%, }"
        fi
        print_status OK "$resting"
        export MEASURE_READY_CHECK_EVERY_SECONDS="$CFG_READY_CHECK_EVERY_SECONDS"
        export MEASURE_READY_CONSECUTIVE_CHECKS="$CFG_READY_CONSECUTIVE_CHECKS"
        export MEASURE_READY_MAX_WAIT_SECONDS="$CFG_READY_MAX_WAIT_SECONDS"
        export MEASURE_READY_ON_TIMEOUT="$CFG_READY_ON_TIMEOUT"
    fi
    # Provenance of this measurement, written once to $RESULTS_DIR/metadata.json
    local meta_phase=start
    if [ -n "$RESUME_DIR" ]; then
        meta_phase=resume
        print_status "INFO" "Resuming $RESUME_DIR: measurements in progress.txt are skipped"
        echo "resumed: $(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$RESULTS_DIR/schedule.txt"
    elif [ -n "${CONFIG_FILE:-}" ]; then
        # The config as used: with the command-line settings merged in (marked), so a resume continues with them
        "$PYTHON_PATH" ./tools/bench_config.py --merge "$CONFIG_FILE" --set "${BENCH_SET:-}" > "$RESULTS_DIR/bench.config"
        # The machine profile it used (MACHINE=...), kept so a resume uses exactly this one
        [ -n "${BENCH_MACHINE_FILE:-}" ] && cp "$BENCH_MACHINE_FILE" "$RESULTS_DIR/machine.config"
        # Every key with the value actually used (defaults, machine profile and the drawn seed included)
        { echo "# Values used by this measurement (defaults, machine profile ${BENCH_MACHINE_FILE:-none} and $CONFIG_FILE${BENCH_SET:+, command line:$BENCH_SET})"
          printf '%s\n' "$cfg_out" | grep '^CFG_' | sed 's/^CFG_//'; } > "$RESULTS_DIR/bench.config.resolved"
    fi
    "$PYTHON_PATH" ./tools/run_metadata.py "$meta_phase" "$RESULTS_DIR" \
        --set quick="$QUICK_BENCH" --set super_quick="$SUPER_QUICK_BENCH" \
        --set http_max_workers="${HTTP_MAX_WORKERS:-System default}" \
        --set benchmarks_dir="${BENCHMARKS_DIR:-}" --set arguments="$ORIGINAL_ARGS" \
        --set config_file="${CONFIG_FILE:-}" --set repeats="$CFG_REPEATS" --set shuffle="$CFG_SHUFFLE" \
        --set shuffle_seed="$CFG_SHUFFLE_SEED" --set settle_s="$CFG_SETTLE_SECONDS" \
        --set resting_measure_s="${CFG_RESTING_MEASURE_SECONDS:-}" \
        --set resting_temp_c="$BENCH_RESTING_TEMP" --set ready_temp_reference_c="$BENCH_TEMP_REFERENCE" \
        --set ready_check_every_s="${CFG_READY_CHECK_EVERY_SECONDS:-}" --set ready_temp_margin_c="${CFG_READY_TEMP_MARGIN_C:-}" \
        --set resting_cpu_busy_percent="$BENCH_RESTING_CPU" --set ready_cpu_busy_reference_percent="$BENCH_CPU_REFERENCE" \
        --set ready_cpu_busy_margin_percent="${CFG_READY_CPU_BUSY_MARGIN_PERCENT:-}" --set ready_no_throttling="${CFG_READY_NO_THROTTLING:-}" --set ready_cpu_speed="${CFG_READY_CPU_SPEED:-}" --set env_cpu_speed="${CFG_ENV_CPU_SPEED:-}" --set ready_cpu_speed_expected_mhz="${BENCH_CPU_SPEED:-}" \
        --set ready_consecutive_checks="${CFG_READY_CONSECUTIVE_CHECKS:-}" --set ready_min_wait_s="${CFG_READY_MIN_WAIT_SECONDS:-}" \
        --set ready_max_wait_s="${CFG_READY_MAX_WAIT_SECONDS:-}" --set ready_on_timeout="${CFG_READY_ON_TIMEOUT:-}" \
        --set env_governor="$CFG_ENV_GOVERNOR" --set env_power_profile="${CFG_ENV_POWER_PROFILE:-}" \
        --set env_pause_timers="${CFG_ENV_PAUSE_TIMERS:-}" --set env_pause_services="${CFG_ENV_PAUSE_SERVICES:-}" \
        --set resting_busy_programs="${BENCH_BUSY_PROGRAMS:-}" --set resting_desktop_programs="${BENCH_DESKTOP_PROGRAMS:-}" \
        --set env_turbo="$CFG_ENV_TURBO" --set env_stop_containers="$CFG_ENV_STOP_CONTAINERS" \
        --set http_connection="$CFG_HTTP_CONNECTION" --set failures_stop_after="$CFG_FAILURES_STOP_AFTER" \
        --set idle_s="${CFG_IDLE_SECONDS:-0}" --set warmup_s="${CFG_WARMUP_SECONDS:-0}" \
        --set reproduces="${REPRODUCE_DIR:-}" \
        --set measure="${CFG_MEASURE:-}" --set servers="${CFG_SERVERS:-}" --set variants="${CFG_VARIANTS:-}" --set deploy="${CFG_DEPLOY:-container}" \
        --set variant_order="${CFG_VARIANT_ORDER:-}" \
        --set machine="${CFG_MACHINE:-}" --set machine_file="${BENCH_MACHINE_FILE:-}" \
        --set env_screen_brightness="${CFG_ENV_SCREEN_BRIGHTNESS:-}" --set env_keyboard_light="${CFG_ENV_KEYBOARD_LIGHT:-}" \
        --set env_wifi="${CFG_ENV_WIFI:-}" --set env_bluetooth="${CFG_ENV_BLUETOOTH:-}" --set env_tcp_tw_reuse="${CFG_ENV_TCP_TW_REUSE:-}" --set env_battery_charging="${CFG_ENV_BATTERY_CHARGING:-}" --set on_battery="${CFG_ON_BATTERY:-}" \
        || print_status "WARNING" "Could not write $RESULTS_DIR/metadata.json"
    print_status DETAIL "Starting benchmarks at $(date)"
    print_status DETAIL "Results will be saved to: $RESULTS_DIR"
    if [ -n "$HTTP_MAX_WORKERS" ]; then
        print_status DETAIL "HTTP client max workers: $HTTP_MAX_WORKERS (column \"HTTP Max Workers\" in static/dynamic CSVs)"
    else
        print_status DETAIL "HTTP client max workers: System default (column \"HTTP Max Workers\" in static/dynamic CSVs)"
    fi
    # Session: 1 for the first start, 2 after the first resume, ... (the "Session" column)
    BENCH_SESSION=$("$PYTHON_PATH" -c 'import json, sys
try:
    print(1 + len(json.load(open(sys.argv[1])).get("resumes", [])))
except (OSError, ValueError):
    print(1)' "$RESULTS_DIR/metadata.json")
    # The ID of every image before the first run, so a resume can tell whether one was rebuilt since
    if [ -z "$RESUME_DIR" ]; then
        "$PYTHON_PATH" ./tools/run_metadata.py images "$RESULTS_DIR" \
            "${BENCH_PLAN_STATIC[@]}" "${BENCH_PLAN_DYNAMIC[@]}" "${BENCH_PLAN_WEBSOCKET[@]}" "${BENCH_PLAN_ECHO[@]}" \
            || print_status "WARNING" "Could not record the image IDs in metadata.json"
    fi
    # The results index lists this measurement as running (rebuilt again at the end)
    "$PYTHON_PATH" ./tools/results_index.py index "$RESULTS_PARENT_DIR" --quiet || true
    if [ "$CFG_REPEATS" -gt 1 ]; then
        print_status DETAIL "Repeats: $CFG_REPEATS passes (shuffle=$CFG_SHUFFLE seed=$CFG_SHUFFLE_SEED), $BENCH_TOTAL_STEPS measurements in total"
    fi
    print_status OK "Machine and software recorded (metadata.json)"
    print_status STEP "Measuring · Ctrl-C asks before it stops · make watch shows this from another terminal"
    bench_ui_start
    local base_static=("${BENCH_PLAN_STATIC[@]}")
    local base_dynamic=("${BENCH_PLAN_DYNAMIC[@]}")
    local base_websocket=("${BENCH_PLAN_WEBSOCKET[@]}")
    local base_echo=("${BENCH_PLAN_ECHO[@]}")
    local base_target_type="$TARGET_TYPE"
    local pass
    for ((pass = 1; pass <= CFG_REPEATS; pass++)); do
        BENCH_PASS=$pass
        TARGET_TYPE="$base_target_type"
        if [ "$CFG_SHUFFLE" = "1" ]; then
            mapfile -t BENCH_PLAN_STATIC < <(bench_shuffle "$pass" "${base_static[@]}")
            mapfile -t BENCH_PLAN_DYNAMIC < <(bench_shuffle "$pass" "${base_dynamic[@]}")
            mapfile -t BENCH_PLAN_WEBSOCKET < <(bench_shuffle "$pass" "${base_websocket[@]}")
            mapfile -t BENCH_PLAN_ECHO < <(bench_shuffle "$pass" "${base_echo[@]}")
        fi
        if [ -n "${CFG_VARIANTS:-}" ] && [ "${CFG_VARIANT_ORDER:-separate}" = "separate" ]; then
            mapfile -t BENCH_PLAN_STATIC < <(bench_group_variants "$pass" "${BENCH_PLAN_STATIC[@]}")
            mapfile -t BENCH_PLAN_DYNAMIC < <(bench_group_variants "$pass" "${BENCH_PLAN_DYNAMIC[@]}")
            mapfile -t BENCH_PLAN_WEBSOCKET < <(bench_group_variants "$pass" "${BENCH_PLAN_WEBSOCKET[@]}")
            mapfile -t BENCH_PLAN_ECHO < <(bench_group_variants "$pass" "${BENCH_PLAN_ECHO[@]}")
        fi
        # The order of every pass, so a drift over time can be checked afterwards.
        if [ -n "${CONFIG_FILE:-}" ]; then
            local sched="$RESULTS_DIR/schedule.txt"
            grep -q "^seed: " "$sched" 2>/dev/null || echo "seed: $CFG_SHUFFLE_SEED (shuffle=$CFG_SHUFFLE)" >> "$sched"
            local order=("${BENCH_PLAN_STATIC[@]}" "${BENCH_PLAN_DYNAMIC[@]}" "${BENCH_PLAN_WEBSOCKET[@]}" "${BENCH_PLAN_ECHO[@]}")
            # Written once per pass, also when a resumed measurement reaches a pass for the first time
            grep -q "^pass $pass: " "$sched" 2>/dev/null || echo "pass $pass: ${order[*]}" >> "$sched"
        fi
        [ "$CFG_REPEATS" -gt 1 ] && print_section "Repeat $pass of $CFG_REPEATS"
        bench_run_pass
    done
    bench_finish_main
}

# One pass over every planned target (the measurement loop of a single repeat).
bench_run_pass() {
    local _si=0
    if [[ $RUN_ALL -eq 1 ]]; then
        print_status DETAIL "Running all benchmarks..."
        local static_containers=("${BENCH_PLAN_STATIC[@]}")
        [ ${#static_containers[@]} -gt 0 ] && print_section "Static Container Tests"
        BENCH_PHASE="static HTTP"
        BENCH_CTOTAL=${#static_containers[@]}
        _si=0
        for container in "${static_containers[@]}"; do
            _si=$((_si + 1))
            BENCH_CIDX=$_si
            if ! check_port_free "$HOST_PORT"; then
                print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                exit 1
            fi
            # Before starting each container:
            if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                print_status DETAIL "Stopping and removing dangling container: $container"
                docker stop "$container" > /dev/null 2>&1 || true
                docker rm "$container" > /dev/null 2>&1 || true
                sleep 1
            fi
            run_docker_tests "$container" "$HOST_PORT" "static"
            sleep 1
        done
        local dynamic_containers=("${BENCH_PLAN_DYNAMIC[@]}")
        [ ${#dynamic_containers[@]} -gt 0 ] && print_section "Dynamic Container Tests"
        BENCH_PHASE="dynamic HTTP"
        BENCH_CTOTAL=${#dynamic_containers[@]}
        _si=0
        for container in "${dynamic_containers[@]}"; do
            _si=$((_si + 1))
            BENCH_CIDX=$_si
            if ! check_port_free "$HOST_PORT"; then
                print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                exit 1
            fi
            # Before starting each container:
            if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                print_status DETAIL "Stopping and removing dangling container: $container"
                docker stop "$container" > /dev/null 2>&1 || true
                docker rm "$container" > /dev/null 2>&1 || true
                sleep 1
            fi
            run_docker_tests "$container" "$HOST_PORT" "dynamic"
            sleep 1
        done
        local websocket_containers=("${BENCH_PLAN_WEBSOCKET[@]}")
        [ "$BENCH_DO_WS" = 1 ] || websocket_containers=()
        [ ${#websocket_containers[@]} -gt 0 ] && print_section "WebSocket Tests"
        BENCH_PHASE="WebSocket burst/stream"
        BENCH_CTOTAL=${#websocket_containers[@]}
        _si=0
        for container in "${websocket_containers[@]}"; do
            _si=$((_si + 1))
            BENCH_CIDX=$_si
            if ! check_port_free "$HOST_PORT"; then
                print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                exit 1
            fi
            # Before starting each container:
            if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                print_status DETAIL "Stopping and removing dangling container: $container"
                docker stop "$container" > /dev/null 2>&1 || true
                docker rm "$container" > /dev/null 2>&1 || true
                sleep 1
            fi
            run_websocket_tests "$container" "$HOST_PORT"
            sleep 1
        done
        # Also run sweeps for all websocket servers
        websocket_containers=("${BENCH_PLAN_WEBSOCKET[@]}")
        [ "$BENCH_DO_CONC$BENCH_DO_PAYLOAD" != "00" ] || websocket_containers=()
        BENCH_CTOTAL=${#websocket_containers[@]}
        _si=0
        for container in "${websocket_containers[@]}"; do
            _si=$((_si + 1))
            BENCH_CIDX=$_si
            if ! check_port_free "$HOST_PORT"; then
                print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                exit 1
            fi
            # Before starting each container:
            if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                print_status DETAIL "Stopping and removing dangling container: $container"
                docker stop "$container" > /dev/null 2>&1 || true
                docker rm "$container" > /dev/null 2>&1 || true
                sleep 1
            fi
            if [ "$BENCH_DO_CONC" = 1 ]; then
                BENCH_PHASE="WebSocket concurrency"
                run_concurrency "$container" "$HOST_PORT"
            fi
            if [ "$BENCH_DO_PAYLOAD" = 1 ]; then
                BENCH_PHASE="WebSocket payload"
                run_payload "$container" "$HOST_PORT"
            fi
            sleep 1
        done
        if [ "$BENCH_DO_ECHO" = 1 ]; then
            bench_run_echo_servers
        fi
    else
        case $TARGET_TYPE in
            "static"|"--static")
                BENCH_PHASE="static HTTP"
                BENCH_CTOTAL=${#BENCH_PLAN_STATIC[@]}
                _si=0
                for container in "${BENCH_PLAN_STATIC[@]}"; do
                    _si=$((_si + 1))
                    BENCH_CIDX=$_si
                    if ! check_port_free "$HOST_PORT"; then
                        print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                        exit 1
                    fi
                    # Before starting each container:
                    if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                        print_status DETAIL "Stopping and removing dangling container: $container"
                        docker stop "$container" > /dev/null 2>&1 || true
                        docker rm "$container" > /dev/null 2>&1 || true
                        sleep 1
                    fi
                    run_docker_tests "$container" "$HOST_PORT" "static"
                    sleep 1
                done
                ;;
            "dynamic"|"--dynamic")
                BENCH_PHASE="dynamic HTTP"
                BENCH_CTOTAL=${#BENCH_PLAN_DYNAMIC[@]}
                _si=0
                for container in "${BENCH_PLAN_DYNAMIC[@]}"; do
                    _si=$((_si + 1))
                    BENCH_CIDX=$_si
                    if ! check_port_free "$HOST_PORT"; then
                        print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                        exit 1
                    fi
                    # Before starting each container:
                    if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                        print_status DETAIL "Stopping and removing dangling container: $container"
                        docker stop "$container" > /dev/null 2>&1 || true
                        docker rm "$container" > /dev/null 2>&1 || true
                        sleep 1
                    fi
                    run_docker_tests "$container" "$HOST_PORT" "dynamic"
                    sleep 1
                done
                ;;
            "websocket"|"--websocket")
                BENCH_PHASE="WebSocket burst/stream"
                BENCH_CTOTAL=${#BENCH_PLAN_WEBSOCKET[@]}
                _si=0
                for container in "${BENCH_PLAN_WEBSOCKET[@]}"; do
                    _si=$((_si + 1))
                    BENCH_CIDX=$_si
                    if ! check_port_free "$HOST_PORT"; then
                        print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                        exit 1
                    fi
                    # Before starting each container:
                    if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                        print_status DETAIL "Stopping and removing dangling container: $container"
                        docker stop "$container" > /dev/null 2>&1 || true
                        docker rm "$container" > /dev/null 2>&1 || true
                        sleep 1
                    fi
                    run_websocket_tests "$container" "$HOST_PORT"
                    sleep 1
                done
                ;;
            "concurrency")
                TARGET_TYPE="websocket"
                BENCH_PHASE="WebSocket concurrency"
                BENCH_CTOTAL=${#BENCH_PLAN_WEBSOCKET[@]}
                _si=0
                for container in "${BENCH_PLAN_WEBSOCKET[@]}"; do
                    _si=$((_si + 1))
                    BENCH_CIDX=$_si
                    if ! check_port_free "$HOST_PORT"; then
                        print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                        exit 1
                    fi
                    # Before starting each container:
                    if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                        print_status DETAIL "Stopping and removing dangling container: $container"
                        docker stop "$container" > /dev/null 2>&1 || true
                        docker rm "$container" > /dev/null 2>&1 || true
                        sleep 1
                    fi
                    run_concurrency "$container" "$HOST_PORT"
                    sleep 1
                done
                BENCH_SUCCESS_TAIL="Concurrency completed"
                ;;
            "payload")
                TARGET_TYPE="websocket"
                BENCH_PHASE="WebSocket payload"
                BENCH_CTOTAL=${#BENCH_PLAN_WEBSOCKET[@]}
                _si=0
                for container in "${BENCH_PLAN_WEBSOCKET[@]}"; do
                    _si=$((_si + 1))
                    BENCH_CIDX=$_si
                    if ! check_port_free "$HOST_PORT"; then
                        print_status DETAIL "Port $HOST_PORT is already in use; stopping."
                        exit 1
                    fi
                    # Before starting each container:
                    if docker ps -a --format '{{.Names}}' | grep -q "^$container$"; then
                        print_status DETAIL "Stopping and removing dangling container: $container"
                        docker stop "$container" > /dev/null 2>&1 || true
                        docker rm "$container" > /dev/null 2>&1 || true
                        sleep 1
                    fi
                    run_payload "$container" "$HOST_PORT"
                    sleep 1
                done
                BENCH_SUCCESS_TAIL="Payload completed"
                ;;
            "echo"|"--echo")
                bench_run_echo_servers
                ;;
            *)
                echo "Unknown target type: $TARGET_TYPE"
                echo "Valid types: static, dynamic, websocket, echo"
                exit 1
                ;;
        esac
    fi
}

bench_finish_main() {
    if [ "${BENCH_TOTAL_STEPS:-0}" -gt 0 ]; then
        print_status DETAIL "Measurement steps finished: ${BENCH_STEP}/${BENCH_TOTAL_STEPS} (total elapsed $(bench_elapsed_human))"
    fi
    print_status DETAIL "${BENCH_SUCCESS_TAIL:-Benchmarks completed} at $(date); results in $RESULTS_DIR"
}

main "$@"
print_run_summary
bench_report_failures
bench_write_summaries
"$PYTHON_PATH" ./tools/run_metadata.py end "$RESULTS_DIR" \
    || print_status WARNING "Could not complete $RESULTS_DIR/metadata.json"
BENCH_DONE=1           # the end screen (bench_on_exit) shows the results table
