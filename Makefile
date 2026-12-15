# Web Server Benchmarks Makefile
# Framework-agnostic: discovers benchmarks/static, dynamic, websocket (any language/framework).

.SHELL := /bin/bash

# --- Configuration ---
VENV_NAME ?= srv
VENV_PATH = $(VENV_NAME)/bin/activate
BENCH_DIR ?= benchmarks
# Optional benchmark config: make run CONFIG=bench.config (see bench.config.example)
CONFIG_ARG = $(if $(CONFIG),--config $(CONFIG),)
# SET="KEY=VALUE KEY2=VALUE": settings that win over the CONFIG file for this run (checked like the file)
SET_ARG = $(if $(USE),--set 'USE=$(USE)',) $(if $(SET),--set '$(SET)',)
# The project's Python (srv) when it exists: the terminal view uses its rich library (plain text without it)
PY = $(if $(wildcard $(VENV_NAME)/bin/python3),$(VENV_NAME)/bin/python3,python3)

# make help <topic> (make help ssh, make help METERS, make help oha): the words after help are the topic. Then
# help is the only rule here, so a topic named like a command (run, test, results) is never run as one.
# make help TOPIC=<topic> works as well.
HELP_WORDS := $(if $(filter help,$(firstword $(MAKECMDGOALS))),$(filter-out help,$(MAKECMDGOALS)))
ifneq ($(HELP_WORDS),)
.PHONY: help $(HELP_WORDS)
help:
	@$(PY) tools/ui.py topic "$(HELP_WORDS)"
$(HELP_WORDS):
	@:
else

.PHONY: new profiles show watch help help-all install clean-build clean-repo clean-results clean-benchmarks clean-env clean-nuclear build run setup graph validate check-health build-test-run run-single run-single-super-quick clean-all clean-build-run clean-all-build-run test tidy index

# --- Colors ---
GREEN=\033[0;32m
RED=\033[0;31m
YELLOW=\033[1;33m
CYAN=\033[0;36m
BOLD=\033[1m
DIM=\033[2m
NC=\033[0m

# Detect Python venv package name for this system (e.g. python3.13-venv)
PYVENV_PKG := $(shell python3 -c "import sys; print('python3.{}-venv'.format(sys.version_info.minor))" 2>/dev/null || echo "python3-venv")

check-tools: ## Check for required tools (Python, venv, Docker, make)
	@command -v python3 >/dev/null 2>&1 || { printf "${RED}ERROR:${NC} python3 not found. Install: sudo apt install python3 python3-venv\n"; exit 1; }
	@python3 -c "import ensurepip" 2>/dev/null || { \
		printf "${RED}ERROR:${NC} python3-venv not installed. Venv creation requires pip (ensurepip).\n"; \
		printf "  On Debian/Ubuntu run: sudo apt install $(PYVENV_PKG)\n"; \
		printf "  Or try the generic: sudo apt install python3-venv\n"; \
		exit 1; }
	@command -v docker >/dev/null 2>&1 || { printf "${RED}ERROR:${NC} docker not found. Install: sudo apt install docker.io\n"; exit 1; }
	@command -v make >/dev/null 2>&1 || { printf "${RED}ERROR:${NC} make not found. Install: sudo apt install make\n"; exit 1; }
	@command -v scaphandre >/dev/null 2>&1 || { printf "${YELLOW}WARNING:${NC} scaphandre not found (energy measurements will be skipped)\n"; }
	@printf "${GREEN}Required tools found.${NC}\n"

check-env:  ## Check if Python virtual environment exists
	@if [ ! -d srv ]; then \
		echo "ERROR: Python virtual environment not found"; \
		echo "Please run: make setup"; \
		exit 1; \
	fi

install: check-env ## Install Python dependencies into srv (virtual environment)
	@printf "${YELLOW}Installing dependencies in virtual environment...${NC}\n"
	@srv/bin/python3 -m pip install -r requirements.txt -q
	@printf "${GREEN}Dependencies installed!${NC}\n"

build: ## Build all Docker images for all discovered containers (requires Docker only)
	@command -v docker >/dev/null 2>&1 || { printf "${RED}ERROR:${NC} docker not found\n"; exit 1; }
	@printf "${YELLOW}Building all Docker images...${NC}\n"
	@bash scripts/install_benchmarks.sh
	@printf "${GREEN}Docker images built!${NC}\n"

clean-build: ## Remove Docker containers and images only
	@bash scripts/install_benchmarks.sh clean

# Full clean for fresh run: remove results, Docker, and Python env (keeps benchmarks/)
clean-all: ## Remove results, Docker, and Python env (clean-results + clean-env + clean-build)
	@$(MAKE) clean-results
	@$(MAKE) clean-env
	@$(MAKE) clean-build

clean-repo: ## Clean repository to bare minimum (git clean -xfd + reset --hard; use with care)
	@bash scripts/run_benchmarks.sh clean

# Remove only generated outputs (results, logs, graphs, __pycache__). Keeps benchmarks/, srv/, and repo state.
clean-results: ## Remove only generated outputs (results/, logs/, graphs/, __pycache__) for a fresh measurement
	@printf "${YELLOW}Removing generated outputs (results, logs, graphs, __pycache__)...${NC}\n"
	@rm -rf results logs graphs graphs_compressed output results_docker results_websocket
	@find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	@printf "${GREEN}Generated outputs removed. Benchmarks and venv (srv) are unchanged.${NC}\n"

# Remove the entire benchmarks/ folder. Use when you want an empty framework ready to add new benchmarks.
# Requires CONFIRM=1 to avoid accidental deletion (e.g. make clean-benchmarks CONFIRM=1).
clean-benchmarks: ## Remove benchmarks/ folder (empty framework). Requires: make clean-benchmarks CONFIRM=1
	@if [ "$(CONFIRM)" != "1" ]; then \
		printf "${RED}ERROR:${NC} This removes the entire benchmarks/ folder. To confirm, run: make clean-benchmarks CONFIRM=1\n"; \
		exit 1; \
	fi
	@printf "${YELLOW}Removing benchmarks/ folder...${NC}\n"
	@rm -rf benchmarks
	@mkdir -p benchmarks
	@printf "${GREEN}Benchmarks folder cleared. Framework is ready to receive new benchmark definitions.${NC}\n"

# Nuclear option: clean results + Docker images + benchmarks folder. Empty BEAM framework.
# Requires CONFIRM=1 (e.g. make clean-nuclear CONFIRM=1).
clean-nuclear: ## Full reset: remove results, Docker images, and benchmarks/ (empty framework). Requires CONFIRM=1
	@if [ "$(CONFIRM)" != "1" ]; then \
		printf "${RED}ERROR:${NC} This removes all generated data and the benchmarks/ folder. To confirm: make clean-nuclear CONFIRM=1\n"; \
		exit 1; \
	fi
	@printf "${YELLOW}Nuclear clean: results, Docker, and benchmarks...${NC}\n"
	@$(MAKE) clean-results
	@$(MAKE) clean-build
	@rm -rf benchmarks
	@mkdir -p benchmarks
	@printf "${GREEN}Framework is now empty and ready for any benchmarks.${NC}\n"

# Remove Python venv (srv) and all __pycache__ directories. Run 'make setup' to recreate.
clean-env: ## Remove Python venv (srv) and __pycache__ directories
	@printf "${YELLOW}Removing Python environment (srv) and __pycache__...${NC}\n"
	@rm -rf srv
	@find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	@printf "${GREEN}Python environment cleaned. Run 'make setup' to recreate.${NC}\n"

clean-port: ## Stop containers using a port (usage: make clean-port PORT=8001)
	@if [ -z "$(PORT)" ]; then \
		printf "${RED}ERROR:${NC} PORT not specified. Usage: make clean-port PORT=8001\n"; \
		exit 1; \
	fi
	@printf "${YELLOW}Checking port $(PORT)...${NC}\n"
	@if ! ss -ltn | grep -q ":$(PORT) "; then \
		printf "${GREEN}Port $(PORT) is free.${NC}\n"; \
		exit 0; \
	fi
	@printf "${YELLOW}Port $(PORT) is in use. Stopping Docker containers using it...${NC}\n"
	@containers=$$(docker ps -q --filter "publish=$(PORT)" 2>/dev/null); \
	if [ -n "$$containers" ]; then \
		echo "$$containers" | xargs docker stop 2>/dev/null && \
		echo "$$containers" | xargs docker rm 2>/dev/null && \
		printf "${GREEN}Stopped and removed containers using port $(PORT).${NC}\n"; \
	else \
		printf "${YELLOW}No Docker containers found using port $(PORT).${NC}\n"; \
		printf "${YELLOW}If a non-Docker process is using it, stop it manually or use a different port.${NC}\n"; \
	fi

run: check-env ## Measure: CONFIG=<file> and/or USE="pieces", SET="KEY=VALUE ..." (every detail in logs/run_*.log)
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	BENCHMARKS_DIR="$(BENCH_DIR)" bash scripts/make_with_sudo_keepalive.sh bash scripts/run_benchmarks.sh $(CONFIG_ARG) $(SET_ARG)

profiles: ## The machine profiles (MACHINE=) and the ready-made pieces of settings (USE=), with what each is for
	@$(PY) tools/ui.py profiles

new: ## Build a measurement file of your own, step by step (FROM=<file> starts from a copy of it)
	@$(PY) tools/new_config.py $(if $(FROM),--from "$(FROM)",)

show: ## What a run would use and where each setting comes from (CONFIG, USE, SET; ALL=1 every one; SAVE=file keeps it)
	@if [ -n "$(SAVE)" ]; then \
		if [ -e "$(SAVE)" ]; then printf "${RED}✗${NC} $(SAVE) exists already; choose another name.\n"; exit 1; fi; \
		$(PY) tools/bench_config.py --merge "$(if $(CONFIG),$(CONFIG),campaigns/custom.config)" $(SET_ARG) > "$(SAVE)" \
			&& printf "${GREEN}✓${NC} Saved as $(SAVE); run it with: make run CONFIG=$(SAVE)\n"; \
	else \
		$(PY) tools/ui.py show "$(if $(CONFIG),$(CONFIG),campaigns/custom.config)" $(SET_ARG) $(if $(ALL),--all,); \
	fi

resume: check-env ## Continue an unfinished measurement (the newest one, or RESUME=results/<folder>)
	@R="$(RESUME)"; \
	if [ -z "$$R" ]; then \
		R=$$(python3 tools/run_metadata.py latest-unfinished results); \
		if [ -z "$$R" ]; then echo "No unfinished measurement in results/ to resume."; exit 1; fi; \
		echo "Resuming the most recent unfinished measurement: $$R"; \
	fi; \
	for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	BENCHMARKS_DIR="$(BENCH_DIR)" bash scripts/make_with_sudo_keepalive.sh bash scripts/run_benchmarks.sh --resume "$$R"

index: ## Rebuild results/index.json (every measurement folder: config, status, counts) and list the runs
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	python3 tools/results_index.py index

tidy: ## Free disk space: lists old server images, Docker build cache, stale native copies, empty/abandoned result folders; deletes after a yes per group (never results)
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	python3 tools/tidy.py $(TIDY_ARGS)

status: ## One look at the running (or newest) measurement: make status [RESULTS=results/<folder>]
	@$(PY) tools/ui.py status $(RESULTS)

watch: ## The live view of the running measurement, from any terminal or over SSH (Ctrl-C closes only the view)
	@$(PY) tools/ui.py watch $(RESULTS)

reproduce: check-env ## Measure an earlier measurement again in a new folder: make reproduce FROM=results/<folder>
	@if [ -z "$(FROM)" ]; then echo "Usage: make reproduce FROM=results/<folder>"; exit 1; fi
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	BENCHMARKS_DIR="$(BENCH_DIR)" bash scripts/make_with_sudo_keepalive.sh bash scripts/run_benchmarks.sh --reproduce "$(FROM)"

run-single: check-env ## Run a single server (e.g. make run-single SERVER=dy-erlang-pure-27)
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	BENCHMARKS_DIR="$(BENCH_DIR)" bash scripts/make_with_sudo_keepalive.sh bash scripts/run_benchmarks.sh --single $(SERVER) $(CONFIG_ARG)

# Explicit rule (not run-%): one container, one HTTP/WebSocket level preset (--super-quick).
run-single-super-quick: check-env ## Quick smoke test: one server, super-quick (requires SERVER=image)
	@if [ -z "$(SERVER)" ]; then printf "${RED}ERROR:${NC} Set SERVER (Docker image name). Example: make run-single-super-quick SERVER=dy-erlang-pure-27\n"; exit 1; fi
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	BENCHMARKS_DIR="$(BENCH_DIR)" bash scripts/make_with_sudo_keepalive.sh bash scripts/run_benchmarks.sh --super-quick --single $(SERVER) $(CONFIG_ARG)

# Pattern rule: make run-static, run-dynamic, run-websocket, run-quick, run-grpc, etc.
# Adding benchmarks/<type>/ + measure script gives you make run-<type> automatically.
run-%: check-env
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	BENCHMARKS_DIR="$(BENCH_DIR)" bash scripts/make_with_sudo_keepalive.sh bash scripts/run_benchmarks.sh --$* $(CONFIG_ARG)

check-health: check-env ## Health check only: run health check on all already-built containers (no build). Log in logs/test_*.log.
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	bash scripts/test_containers.sh --no-build

test: check-env install ## Build all images, then run health check on every container. Run before long benchmark. Logs in logs/.
	@printf "${YELLOW}Test: build then health check (logs in logs/)...${NC}\n"
	@for v in ./*/bin/activate; do \
		if [ -f "$$v" ]; then . "$$v"; break; fi; \
	done; \
	bash scripts/test_containers.sh

build-test-run: check-env ## Build all containers, check health, and run all benchmarks
	@bash scripts/make_with_sudo_keepalive.sh bash -lc '\
		set -e; \
		printf "${YELLOW}=== Building all containers ===${NC}\n"; \
		$(MAKE) build; \
		printf "\n"; \
		printf "${YELLOW}=== Checking container health ===${NC}\n"; \
		$(MAKE) check-health; \
		printf "\n"; \
		printf "${YELLOW}=== Running all benchmarks ===${NC}\n"; \
		$(MAKE) run'

clean-build-run: check-env ## Clean results, build, and run (keeps srv/ and Docker cache)
	@bash scripts/make_with_sudo_keepalive.sh bash -lc '\
		set -e; \
		printf "${YELLOW}=== Cleaning results ===${NC}\n"; \
		$(MAKE) clean-results; \
		printf "\n"; \
		$(MAKE) build; \
		printf "\n"; \
		$(MAKE) run'

# Fully clean (results + env + Docker), recreate env, build, and run.
clean-all-build-run: ## Completely clean (results, srv, Docker), then setup, build, and run
	@bash scripts/make_with_sudo_keepalive.sh bash -lc '\
		set -e; \
		printf "${YELLOW}=== Full clean (results, venv, Docker) ===${NC}\n"; \
		$(MAKE) clean-all; \
		printf "\n"; \
		printf "${YELLOW}=== Recreating environment (srv) ===${NC}\n"; \
		$(MAKE) setup; \
		printf "\n"; \
		$(MAKE) build; \
		printf "\n"; \
		$(MAKE) run'

gui: graph ## Same as make graph: open the graph window

graph:  ## Launch the GUI graph generator (uses PyQt5 from requirements.txt)
	@$(MAKE) check-env
	@# Suppress benign Qt/Wayland warnings
	@if [ "$${XDG_SESSION_TYPE}" = "wayland" ]; then export QT_QPA_PLATFORM=wayland; fi; \
	QT_LOGGING_RULES="default.warning=false" srv/bin/python3 tools/gui_graph_generator.py

validate: check-tools
	@if [ ! -d srv ]; then \
		echo "[INFO] Python virtual environment not found. Running 'make setup'..."; \
		$(MAKE) setup; \
	fi
	@$(MAKE) check-env
	@BUILT_CONTAINERS=$$(docker images --format '{{.Repository}}' | grep -E 'st-|dy-|ws-' || true); \
	if [ -z "$$BUILT_CONTAINERS" ]; then \
		echo "[INFO] No built containers found. Run 'make build' to build containers before validating health."; \
	else \
		$(MAKE) check-health; \
	fi
	@printf "${GREEN}Validation complete!${NC}\n"

run-all: run  ## Run the full benchmark suite (alias)

setup: check-tools ## Set up Python virtual environment and install dependencies
	@if [ -d srv ]; then \
		if ! srv/bin/python3 -c "import pip" 2>/dev/null; then \
			printf "${YELLOW}[INFO] Removing broken venv (./srv had no pip).${NC}\n"; \
			rm -rf srv; \
		fi; \
	fi
	@if [ ! -d srv ]; then \
		printf "${YELLOW}Creating Python virtual environment in ./srv...${NC}\n"; \
		if ! python3 -m venv srv; then \
			printf "${RED}ERROR:${NC} Failed to create venv.\n"; \
			printf "  On Debian/Ubuntu run: sudo apt install $(PYVENV_PKG)\n"; \
			printf "  Then run: make setup\n"; \
			exit 1; \
		fi; \
		printf "${GREEN}Created virtual environment in ./srv${NC}\n"; \
	else \
		printf "${GREEN}Virtual environment already exists in ./srv${NC}\n"; \
	fi
	@if [ ! -f srv/bin/python3 ]; then \
		printf "${RED}ERROR:${NC} srv/bin/python3 not found. Run: make clean-env && make setup\n"; \
		exit 1; \
	fi
	@srv/bin/python3 -m pip install --upgrade pip -q && srv/bin/python3 -m pip install -r requirements.txt -q
	@printf "${GREEN}[INFO] Python environment is ready.${NC}\n"

# Aliases for backward compatibility (not shown in help)
# Removed: setup-docker

# Set help as the default goal
.DEFAULT_GOAL := help

# Color variables
YELLOW=\033[1;33m
CYAN=\033[1;36m
GREEN=\033[1;32m
NC=\033[0m

# Removed: concise-help

help:  ## The main commands; make help <topic> explains one topic, setting or plugin (make help ssh, METERS, oha)
ifneq ($(strip $(TOPIC)),)
	@$(PY) tools/ui.py topic "$(TOPIC)"
else
	@printf "${BOLD}WSEB${NC} · energy and performance of web servers\n"
	@printf "\n${CYAN}Start here${NC}\n"
	@printf "  %-38s %s\n" "make help map" "how it all fits together (read first)"
	@printf "  %-38s %s\n" "make init" "set up once: Python, images, checks"
	@printf "  %-38s %s\n" "make run USE=size/quick SET=SERVERS=x" "a first short measurement (minutes)"
	@printf "\n${CYAN}Measure${NC}\n"
	@printf "  %-38s %s\n" "make run CONFIG=<file>" "measure a campaign (campaigns/)"
	@printf "  %-38s %s\n" "make run ... USE=\"a b\" SET=\"K=V\"" "add ready-made pieces, change settings"
	@printf "  %-38s %s\n" "make new [FROM=<file>]" "build your own file, step by step"
	@printf "  %-38s %s\n" "make show CONFIG=<file> ..." "the settings it would use, and why"
	@printf "  %-38s %s\n" "make profiles" "machine profiles and ready-made pieces"
	@printf "  %-38s %s\n" "make resume [RESUME=results/<f>]" "continue a stopped measurement"
	@printf "  %-38s %s\n" "make reproduce FROM=results/<f>" "measure an earlier one again"
	@printf "\n${CYAN}While it runs${NC}\n"
	@printf "  %-38s %s\n" "make watch" "the live view (any terminal, SSH)"
	@printf "  %-38s %s\n" "make status" "one look at the progress"
	@printf "  %-38s %s\n" "Ctrl-C" "asks first; y stops, settings put back"
	@printf "\n${CYAN}Results${NC}\n"
	@printf "  %-38s %s\n" "make index" "every measurement in results/"
	@printf "  %-38s %s\n" "python3 tools/compare_campaigns.py" "compare two results folders"
	@printf "  %-38s %s\n" "make graph" "the graph window"
	@printf "\n${CYAN}Servers and upkeep${NC}\n"
	@printf "  %-38s %s\n" "make build" "build every server image"
	@printf "  %-38s %s\n" "make test" "build, then check every server answers"
	@printf "  %-38s %s\n" "make tidy" "free disk space (asks first)"
	@printf "\n${CYAN}More help${NC}\n"
	@printf "  %-38s %s\n" "make help <topic>" "map start measure load meters ssh"
	@printf "  %-38s %s\n" "" "deploy machine pieces running results"
	@printf "  %-38s %s\n" "make help METERS" "one setting; make help oha: one plugin"
	@printf "  %-38s %s\n" "make help-all" "every command"
endif

help-all:  ## Every command, with what it does (read from this Makefile)
	@$(PY) tools/ui.py help-all

init:  ## One-step setup: venv, install, build, validate
	@$(MAKE) setup
	@$(MAKE) build
	@$(MAKE) validate
	@printf "${GREEN}[INFO] All setup complete! Your environment is ready to run benchmarks.${NC}\n"

endif  # the end of the commands (make help <topic> above has only help)
