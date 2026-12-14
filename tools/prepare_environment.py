#!/usr/bin/env python3
"""Apply steady-measurement settings, then restore them afterwards (needs sudo).

Two actions:
  apply    - save the current state, then set the CPU governor to performance,
             turn turbo off, and stop other running Docker containers. Optionally
             also fix the CPU speed, set the power profile, set the screen
             brightness, turn the keyboard light off, and turn Wi-Fi and Bluetooth
             off, and switch battery charging off (each 'unchanged' by default).
  restore  - read the saved state and put everything back: the governor, turbo,
             the CPU speed limits, the power profile, the containers that were
             stopped, the screen and keyboard light, the Wi-Fi and Bluetooth radios, and
             battery charging.

It records what it changed in a small state file, so restore undoes exactly what
apply did and nothing more. Read-only checking is in tools/check_environment.py;
this tool changes the system, so it needs root. Run it with sudo.

It does not touch swap or time sync, which are riskier to flip automatically; the
check tool flags those so you can decide. Standard library only.

  sudo python3 tools/prepare_environment.py apply
  ...run the measurement campaign...
  sudo python3 tools/prepare_environment.py restore
"""
import argparse
import glob
import json
import os
import pwd
import signal
import subprocess
import sys
import tempfile
import time

DEFAULT_STATE = os.path.join(tempfile.gettempdir(), "wseb_env_state.json")
GOV_GLOB = "/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"
INTEL_NO_TURBO = "/sys/devices/system/cpu/intel_pstate/no_turbo"
BOOST = "/sys/devices/system/cpu/cpufreq/boost"
BACKLIGHT_GLOB = "/sys/class/backlight/*"
KBD_LIGHT_GLOB = "/sys/class/leds/*kbd_backlight*"
RFKILL_GLOB = "/sys/class/rfkill/rfkill*"
TCP_TW_REUSE = "/proc/sys/net/ipv4/tcp_tw_reuse"
BATTERY_GLOB = "/sys/class/power_supply/BAT*"


def _selected(text):
    """'[auto] inhibit-charge force-discharge' -> 'auto' (Linux marks the current choice in brackets)."""
    m = [w[1:-1] for w in (text or "").split() if w.startswith("[")]
    return m[0] if m else (text or "").strip()


def battery_low(minimum):
    """'' or why the measurement must not start: a battery below `minimum` percent (0 = no check)."""
    for bat in sorted(glob.glob(BATTERY_GLOB)):
        cap = read(os.path.join(bat, "capacity"))
        if minimum and cap and cap.isdigit() and int(cap) < minimum:
            limit = read(os.path.join(bat, "charge_control_end_threshold"))   # the laptop's own charge limit
            if limit and limit.isdigit() and int(limit) < minimum:
                return (f"the battery is at {cap} % and this laptop stops charging at {limit} % (its battery care "
                        f"setting), below ENV_MIN_BATTERY_PERCENT={minimum}: lower the setting to {limit} or less")
            return (f"the battery is at {cap} %, below ENV_MIN_BATTERY_PERCENT={minimum}: charge the laptop first "
                    "(or lower the setting)")
    return ""


def charging_off(saved):
    """Battery charging off (inhibit-charge) where Linux offers it; the previous choice goes into `saved`."""
    bats = sorted(glob.glob(BATTERY_GLOB))
    if not bats:
        print("Battery charging: no battery, nothing to do")
        return
    for bat in bats:
        path = os.path.join(bat, "charge_behaviour")
        now = read(path)
        if now is None or "inhibit-charge" not in now.split() and "[inhibit-charge]" not in now.split():
            print(f"Battery charging: {os.path.basename(bat)} cannot be switched off on this machine, left as it is")
            continue
        prev = _selected(now)
        if write(path, "inhibit-charge"):
            saved[path] = prev                                  # restored with the other files
            print(f"Battery charging: off (was {prev}); the charger powers the laptop directly, "
                  f"battery at {read(os.path.join(bat, 'capacity')) or '?'} %")


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def write(path, value):
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(value)
        return True
    except OSError as e:
        print(f"  could not write {path}: {e}")
        return False


def require_root():
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        sys.exit("This changes system settings, so it needs root. Run it with sudo.")


def docker_running():
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, text=True, timeout=10)
        return [n for n in out.stdout.splitlines() if n.strip()]
    except Exception:
        return []


def restart_containers(names, wait_s=3):
    """Start the containers again and check each one really runs; a failed one is tried once more after
    `wait_s` seconds. Returns (running, not_running, docker's last error message)."""
    error = ""
    for attempt in range(2):
        running = docker_running()
        todo = [n for n in names if n not in running]
        if not todo:
            break
        if attempt:
            time.sleep(wait_s)
        out = subprocess.run(["docker", "start"] + todo, capture_output=True, text=True)
        error = (out.stderr or "").strip() or error
    running = docker_running()
    return [n for n in names if n in running], [n for n in names if n not in running], error


def set_brightness(pattern, percent, label, saved):
    """Set every light matching `pattern` to `percent` of its maximum; previous values go to `saved`."""
    dirs = [d for d in sorted(glob.glob(pattern)) if (read(os.path.join(d, "max_brightness")) or "").isdigit()]
    if not dirs:
        print(f"{label}: not available, skipped")
        return
    for d in dirs:
        path = os.path.join(d, "brightness")
        saved[path] = read(path)
        write(path, str(round(int(read(os.path.join(d, "max_brightness"))) * percent / 100)))
    print(f"{label}: {percent}%")


def _radios(kind):
    return [r for r in sorted(glob.glob(RFKILL_GLOB)) if read(os.path.join(r, "type")) == kind]


def radio_off(kind, label, saved):
    """Block every radio of `kind` ('wlan' or 'bluetooth') in software, like airplane mode.

    Saved per kind, not per device: switching a radio off can remove a device (e.g. the Bluetooth
    chip behind a laptop's Bluetooth switch), and it comes back under a new rfkill number.
    """
    radios = _radios(kind)
    if not radios:
        print(f"{label}: not available, skipped")
        return
    saved[kind] = "0" if any(read(os.path.join(r, "soft")) == "0" for r in radios) else "1"
    for r in radios:
        if os.path.exists(os.path.join(r, "soft")):     # may already be gone, removed by the switch before it
            write(os.path.join(r, "soft"), "1")
    print(f"{label}: off")


def radios_restore(saved):
    """Unblock (or block) every radio of each saved kind, as it was before; devices that reappear
    when a switch is unblocked are handled in a second round."""
    for _ in range(2):
        for kind, prev in saved.items():
            for r in _radios(kind):
                if read(os.path.join(r, "soft")) != prev:
                    write(os.path.join(r, "soft"), prev)
        time.sleep(1)


def _route_dev(ip):
    """Network interface the machine uses to reach `ip` (e.g. wlp0s20f3), or ""."""
    try:
        out = subprocess.run(["ip", "-o", "route", "get", ip], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    parts = out.split()
    return parts[parts.index("dev") + 1] if "dev" in parts else ""


def _is_wireless(dev):
    return bool(dev) and os.path.isdir(f"/sys/class/net/{dev}/wireless")


def remote_over_wifi(env=None):
    """True when this session came in over SSH through a Wi-Fi interface (switching Wi-Fi off would cut it)."""
    conn = (env if env is not None else os.environ).get("SSH_CONNECTION", "").split()
    return bool(conn) and _is_wireless(_route_dev(conn[0]))


def do_apply(args):
    require_root()
    low = battery_low(int(getattr(args, "min_battery", 0) or 0))
    if low:                                   # before anything is changed
        sys.exit(f"Not starting: {low}.")
    state = {"governors": {}, "turbo": None, "stopped_containers": [], "files": {}, "radios": {}}
    # The CPU speed limits as they are now, read before turbo or the governor change: turning turbo
    # off makes the kernel report the highest speed as the base speed, and saving that would restore
    # it as a permanent limit (the laptop then stays at its base speed with turbo on)
    limits_before = {path: read(path) for folder in glob.glob(CPUFREQ_GLOB)
                     for path in (os.path.join(folder, "scaling_max_freq"), os.path.join(folder, "scaling_min_freq"))}

    gov_files = sorted(glob.glob(GOV_GLOB))
    if args.governor == "unchanged":
        print("CPU governor: unchanged")
    elif gov_files:
        for p in gov_files:
            state["governors"][p] = read(p)
        changed = sum(1 for p in gov_files if write(p, args.governor))
        print(f"CPU governor: set {changed}/{len(gov_files)} cores to '{args.governor}'")
    else:
        print("CPU governor: not available, skipped")

    if args.turbo == "unchanged":
        print("Turbo: unchanged")
    elif read(INTEL_NO_TURBO) is not None:
        # intel_pstate: no_turbo=1 means turbo off
        state["turbo"] = {"path": INTEL_NO_TURBO, "prev": read(INTEL_NO_TURBO)}
        write(INTEL_NO_TURBO, "1" if args.turbo == "off" else "0")
        print(f"Turbo (Intel): {args.turbo}")
    elif read(BOOST) is not None:
        # cpufreq boost: boost=1 means turbo on
        state["turbo"] = {"path": BOOST, "prev": read(BOOST)}
        write(BOOST, "0" if args.turbo == "off" else "1")
        print(f"Turbo (boost): {args.turbo}")
    else:
        print("Turbo: not available, skipped")

    if args.cpu_speed != "unchanged":
        # max = the speed every run then expects (with turbo off the rated speed from the CPU's name), never the
        # limit of this moment: a firmware cap (lap sensor) lowers that for minutes, and fixing the CPU there
        # would keep it capped after the cap is gone (14 Dec 2026: fixed at 800 MHz, the runs waited for 1800)
        set_cpu_speed(cpu_speed_target(args.cpu_speed), state["files"], before=limits_before)

    if args.power_profile != "unchanged":
        set_power_profile(args.power_profile, state)

    if args.screen_brightness != "unchanged":
        set_brightness(BACKLIGHT_GLOB, int(args.screen_brightness), "Screen brightness", state["files"])
    if args.keyboard_light == "off":
        set_brightness(KBD_LIGHT_GLOB, 0, "Keyboard light", state["files"])
    if args.wifi == "off":
        radio_off("wlan", "Wi-Fi", state["radios"])
    if args.bluetooth == "off":
        radio_off("bluetooth", "Bluetooth", state["radios"])
    if _text(args, "battery_charging", "unchanged") == "off":
        charging_off(state["files"])
    if _text(args, "tcp_tw_reuse", "unchanged") != "unchanged":
        prev = read(TCP_TW_REUSE)
        if prev is not None and write(TCP_TW_REUSE, args.tcp_tw_reuse):
            state["files"][TCP_TW_REUSE] = prev                # restored with the other files
            print(f"TCP port reuse (tcp_tw_reuse): {prev} -> {args.tcp_tw_reuse}")
        else:
            print("TCP port reuse: not available, skipped")

    timers = units_from(_text(args, "pause_timers", "none"), _profiles().MAINTENANCE_TIMERS)
    services = service_names(_text(args, "pause_services", ""))
    if timers:
        pause_units("Maintenance timers", timers, state)
    if services:
        pause_units("Services", services, state)
    named = user_services(_text(args, "pause_services", ""))
    pause_user_units(named + [n for n in _profiles().KNOWN_USER_SERVICES if n not in named], state, quiet=not named)

    keep = {n.strip() for n in (args.keep or "").split(",") if n.strip()}
    to_stop = [n for n in docker_running() if n not in keep] if args.stop_containers else []
    if not args.stop_containers:
        print("Containers: left running (--no-stop-containers)")
    elif to_stop:
        subprocess.run(["docker", "stop"] + to_stop, capture_output=True, text=True)
        state["stopped_containers"] = to_stop
        print(f"Stopped containers: {', '.join(to_stop)}")
    else:
        print("Containers: none to stop")

    with open(args.state, "w", encoding="utf-8") as f:
        json.dump(state, f)
    print(f"\nSaved previous state to {args.state}")
    print("Run 'restore' after your measurements to put everything back.")


CPUFREQ_GLOB = "/sys/devices/system/cpu/cpu*/cpufreq"


def cpu_speed_target(value):
    """ENV_CPU_SPEED as MHz to fix: a number as given; max = the speed the runs expect (run_metadata
    expected_cpu_speed: with turbo off the rated speed from the CPU's name). None: the hardware maximum of now
    (only when no expected speed is known)."""
    if value != "max":
        return int(value)
    return _profiles().expected_cpu_speed()[0] or None


def set_cpu_speed(mhz, saved, glob_pattern=CPUFREQ_GLOB, before=None):
    """Fix every core at one speed: lowest = highest = `mhz`, or the hardware maximum when None (with
    turbo off the CPU allows only up to its base speed, so that is where it lands). Both limits are
    saved like the other files and restored afterwards. Lowering below the current minimum writes the
    minimum first, raising writes the maximum first, so each write stays valid. `before`: the limits
    read before anything changed (saved for the restore instead of the current ones)."""
    before = before or {}
    fixed = total = 0
    speeds = set()
    for folder in sorted(glob.glob(glob_pattern)):
        max_path, min_path = os.path.join(folder, "scaling_max_freq"), os.path.join(folder, "scaling_min_freq")
        top, low = read(max_path), read(min_path)
        if not top or low is None:
            continue
        total += 1
        saved[max_path], saved[min_path] = before.get(max_path) or top, before.get(min_path) or low
        target = str(mhz * 1000) if mhz else read(os.path.join(folder, "cpuinfo_max_freq")) or top
        order = (min_path, max_path) if int(target) < int(low) else (max_path, min_path)
        if all(write(path, target) for path in order):
            fixed += 1
        speeds.add(read(max_path))
    if total:
        now = "/".join(str(int(v) // 1000) for v in sorted(speeds - {None}, key=int))
        wanted = str(mhz) if mhz else now
        if now == wanted:
            print(f"CPU speed: fixed on {fixed}/{total} cores (lowest = highest = {now} MHz)")
        else:
            # The kernel keeps the requested limit but reports what the firmware allows right now
            # (lap sensor, a power profile still switching); every run waits until the speed is reached.
            print(f"CPU speed: set to {wanted} MHz on {fixed}/{total} cores; the firmware holds it at {now} MHz "
                  f"for now (each run waits until {wanted} MHz is reached)")


def _profiles():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import run_metadata
    return run_metadata


def write_power_profile(profile, manager):
    """Set the power profile the way the machine manages it; True when it worked."""
    if manager == "daemon":
        name = {"low-power": "power-saver"}.get(profile, profile)
        return subprocess.run(["powerprofilesctl", "set", name], capture_output=True, text=True).returncode == 0
    return write(_profiles().PLATFORM_PROFILE, profile)


def set_power_profile(wanted, state):
    """ENV_POWER_PROFILE: the standard power profile (low-power / balanced / performance), through
    power-profiles-daemon where it runs, else the kernel's platform profile; skipped on a machine
    without power profiles. The previous profile is saved for the restore."""
    m = _profiles()
    now, manager = m.power_profile()
    if not manager:
        print("Power profile: not available on this machine, skipped")
        return
    choices = m.power_profile_choices()
    if choices and wanted not in choices:
        print(f"Power profile: '{wanted}' is not offered here ({', '.join(choices)}); left at '{now}'")
        return
    state["power_profile"] = {"prev": now, "manager": manager}
    ok = write_power_profile(wanted, manager)
    how = "power-profiles-daemon" if manager == "daemon" else "platform profile"
    print(f"Power profile: {wanted} (through {how})" if ok else f"Power profile: could not set '{wanted}'")


def pause_units(kind, names, state):
    """Stop the active ones of these systemd units (timers or services) for the measurement: stop
    only, never disable, so a restart or reboot brings them back in any case. Saved for the restore."""
    m = _profiles()
    active = m.active_units(names)
    if not active:
        print(f"{kind}: none active to pause")
        return
    r = subprocess.run(["systemctl", "stop", *active], capture_output=True, text=True)
    paused = [n for n in active if n not in m.active_units(active)]
    state.setdefault("paused_units", []).extend(paused)
    print(f"{kind} paused: {', '.join(paused)}" + ("" if r.returncode == 0 else f" (systemctl: {r.stderr.strip()})"))


def _text(args, name, default):
    """An option's value, or `default` when the caller has no such option (older callers)."""
    v = getattr(args, name, default)
    return v if isinstance(v, str) else default


def units_from(value, default):
    """'maintenance' -> the default list, 'none' -> [], else the names given (comma or space separated)."""
    if value in ("", "none"):
        return []
    if value == "maintenance":
        return list(default)
    return [n for n in value.replace(",", " ").split() if n]


def service_names(value):
    names = [n if n.endswith(".service") else n + ".service" for n in units_from(value, ()) if not n.startswith("user:")]
    refused = [n for n in names if _profiles().protected_service(n)]
    if refused:
        sys.exit(f"ENV_PAUSE_SERVICES: never paused, the machine or the measurement needs them: {', '.join(refused)}")
    return names


def user_services(value):
    """The 'user:<name>' entries of ENV_PAUSE_SERVICES: services of the person who started the measurement
    (systemd --user), e.g. user:claude-remote-control (a Claude Code session reachable from the phone)."""
    return [n[5:] if n.endswith(".service") else n[5:] + ".service"
            for n in units_from(value, ()) if n.startswith("user:")]


def _user_systemctl(*args):
    """systemctl --user of the person who started the measurement, also when this runs under sudo."""
    cmd = ["systemctl", "--user", *args]
    user = os.environ.get("SUDO_USER") if os.geteuid() == 0 else None
    if user:
        uid = pwd.getpwnam(user).pw_uid
        cmd = ["runuser", "-u", user, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{uid}",
               f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus", *cmd]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)


def user_active(names):
    """The given user units that are active now."""
    names = list(names)
    if not names:
        return []
    try:
        out = _user_systemctl("is-active", *names).stdout
    except (OSError, subprocess.SubprocessError, KeyError):
        return []
    return [n for n, s in zip(names, out.split()) if s == "active"]


def runs_inside(unit, pid=None):
    """True when this process or one of its parents runs in `unit`'s cgroup: the measurement was started
    from that service (e.g. from the phone through Remote Control), so stopping it would stop the measurement."""
    pid = pid or os.getpid()
    while pid > 1:
        try:
            with open(f"/proc/{pid}/cgroup", encoding="utf-8") as fh:
                if any(f"/{unit}/" in line.rstrip("\n") + "/" for line in fh):
                    return True
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                pid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return False
    return False


def pause_user_units(names, state, quiet=False):
    """Stop the active ones of these user services for the measurement and save them for the restore; a service
    this measurement was started from is left running (stopping it would stop the measurement too). quiet: say
    nothing when none is running (the built-in list alone, which most machines do not have)."""
    active = user_active(names)
    inside = [n for n in active if runs_inside(n)]
    for n in inside:
        print(f"User service {n}: left running (this measurement was started from it)")
    to_stop = [n for n in active if n not in inside]
    if not to_stop:
        if not inside and not quiet:
            print("User services: none active to pause")
        return
    r = _user_systemctl("stop", *to_stop)
    paused = [n for n in to_stop if n not in user_active(to_stop)]
    state.setdefault("paused_user_units", []).extend(paused)
    print(f"User services paused: {', '.join(paused) or 'none'}" + ("" if r.returncode == 0 else f" (systemctl: {r.stderr.strip()})"))


def cpu_speed_arg(v):
    if v in ("max", "unchanged") or (v.isdigit() and int(v) >= 100):
        return v
    raise argparse.ArgumentTypeError("max, unchanged, or a speed in MHz (100 or more)")


def do_restore(args):
    require_root()
    # Finish the restore even if Ctrl-C is pressed again: a cut-short restore leaves the machine
    # half changed (e.g. containers not restarted). The old handlers come back afterwards, so a
    # caller that goes on (and the processes it starts later) does not keep ignoring Ctrl-C.
    previous = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        _restore(args)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _restore(args):
    if not os.path.isfile(args.state):
        sys.exit(f"No saved state at {args.state}; nothing to restore.")
    with open(args.state, encoding="utf-8") as f:
        state = json.load(f)

    restored = sum(1 for p, prev in (state.get("governors") or {}).items() if prev and write(p, prev))
    print(f"CPU governor: restored {restored} core(s)")

    t = state.get("turbo")
    if t and t.get("prev") is not None:
        write(t["path"], t["prev"])
        print("Turbo: restored")

    pp = state.get("power_profile")
    pp_failed = bool(pp and pp.get("prev") and not write_power_profile(pp["prev"], pp["manager"]))
    if pp and pp.get("prev"):
        print(f"Power profile: {'NOT ' if pp_failed else ''}restored ({pp['prev']})")

    files = state.get("files") or {}
    # Two passes: a CPU speed limit can only be restored once its partner (lowest/highest) allows it
    failed = [(path, prev) for path, prev in files.items() if prev is not None and not write(path, prev)]
    failed = [(path, prev) for path, prev in failed if not write(path, prev)]
    restored = sum(1 for prev in files.values() if prev is not None) - len(failed)
    if files:
        print(f"Screen, keyboard light, CPU speed, TCP port reuse, battery charging: restored {restored} setting(s)")
    radios = state.get("radios") or {}
    if radios:
        radios_restore(radios)
        print(f"Radios restored: {', '.join({'wlan': 'Wi-Fi', 'bluetooth': 'Bluetooth'}[k] for k in radios)}")

    stopped = state.get("stopped_containers") or []
    # A setting whose file is gone (the device disappeared) cannot be restored and must not block runs
    not_restored = [f"{os.path.basename(os.path.dirname(p))}/{os.path.basename(p)}" for p, _ in failed
                    if os.path.exists(p)]
    if pp_failed:
        not_restored.append(f"power profile {pp['prev']}")
    paused = state.get("paused_units") or []
    if paused:
        subprocess.run(["systemctl", "start", *paused], capture_output=True, text=True)
        back = _profiles().active_units(paused)
        down_units = [n for n in paused if n not in back]
        print(f"Timers and services started again: {', '.join(back) or 'none'}")
        if down_units:
            print(f"NOT started again: {', '.join(down_units)} (sudo systemctl start {' '.join(down_units)})")
            not_restored += down_units
    user_paused = state.get("paused_user_units") or []
    if user_paused:
        _user_systemctl("start", *user_paused)
        back = user_active(user_paused)
        down_units = [n for n in user_paused if n not in back]
        print(f"User services started again: {', '.join(back) or 'none'}")
        if down_units:
            print(f"NOT started again: {', '.join(down_units)} (systemctl --user start {' '.join(down_units)})")
            not_restored += down_units
    if stopped:
        up, down, error = restart_containers(stopped)
        if up:
            print(f"Restarted containers: {', '.join(up)}")
        if down:
            print(f"NOT restarted: {', '.join(down)}" + (f" (docker: {error})" if error else ""))
            print(f"  Start them yourself: docker start {' '.join(down)}")
            not_restored += down

    if not_restored:
        # Keep the saved state: the next run refuses to start until the restore is done again
        print(f"\nNot everything was restored ({', '.join(not_restored)}); kept {args.state}.")
        print(f"Run the restore again: sudo python3 tools/prepare_environment.py restore --state {args.state}")
        sys.exit(1)
    os.remove(args.state)
    print(f"\nRestored. Removed {args.state}.")


def brightness_percent(pattern):
    for d in sorted(glob.glob(pattern)):
        b, m = read(os.path.join(d, "brightness")), read(os.path.join(d, "max_brightness"))
        if (b or "").isdigit() and (m or "").isdigit() and int(m) > 0:
            return round(100 * int(b) / int(m))
    return ""


def brightness_arg(v):
    if v == "unchanged":
        return v
    if v.isdigit() and 0 <= int(v) <= 100:
        return v
    raise argparse.ArgumentTypeError("must be 'unchanged' or a percentage 0-100")


def do_verify(args):
    """Check the machine is in the requested state; exit 1 if not. Needs no root."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import run_metadata
    problems = []
    gov = run_metadata.cpu_governor()
    if args.governor != "unchanged" and gov and gov != args.governor:
        problems.append(f"CPU governor is '{gov}', expected '{args.governor}'")
    turbo = run_metadata.turbo_state()
    if args.turbo != "unchanged" and turbo and turbo != args.turbo:
        problems.append(f"turbo is '{turbo}', expected '{args.turbo}'")
    if args.cpu_speed not in ("unchanged", "max"):
        now = run_metadata.cpu_max_freq_mhz()
        if now and now != args.cpu_speed:
            problems.append(f"CPU speed is {now} MHz, expected {args.cpu_speed} MHz (outside what this CPU allows now?)")
    if args.power_profile != "unchanged":
        now, manager = run_metadata.power_profile()
        # Only where the machine offers it (else apply said so and left it)
        if manager and args.power_profile in run_metadata.power_profile_choices() and now != args.power_profile:
            problems.append(f"power profile is '{now}', expected '{args.power_profile}'")
    for kind, names in (("maintenance timer", units_from(_text(args, "pause_timers", "none"), run_metadata.MAINTENANCE_TIMERS)),
                        ("service", [n if n.endswith(".service") else n + ".service"
                                                     for n in units_from(_text(args, "pause_services", ""), ())
                                     if not n.startswith("user:")])):
        still = run_metadata.active_units(names)
        if still:
            problems.append(f"{kind}s still active: {', '.join(still)}")
    still = [n for n in user_active(user_services(_text(args, "pause_services", ""))) if not runs_inside(n)]
    if still:
        problems.append(f"user services still active: {', '.join(still)}")
    if args.screen_brightness != "unchanged":
        now = brightness_percent(BACKLIGHT_GLOB)
        # The steps of a backlight are coarse, so a difference of 2% is still the requested level
        if now != "" and abs(now - int(args.screen_brightness)) > 2:
            problems.append(f"screen brightness is {now}%, expected {args.screen_brightness}%")
    if args.keyboard_light == "off" and brightness_percent(KBD_LIGHT_GLOB) not in ("", 0):
        problems.append("keyboard light is on, expected off")
    for kind, label, wanted in (("wlan", "Wi-Fi", args.wifi), ("bluetooth", "Bluetooth", args.bluetooth)):
        if wanted == "off" and any(read(os.path.join(r, "type")) == kind and read(os.path.join(r, "soft")) == "0"
                                   for r in glob.glob(RFKILL_GLOB)):
            problems.append(f"{label} is on, expected off")
    now = read(TCP_TW_REUSE)
    if _text(args, "tcp_tw_reuse", "unchanged") != "unchanged" and now is not None and now != args.tcp_tw_reuse:
        problems.append(f"tcp_tw_reuse is {now}, expected {args.tcp_tw_reuse}")
    if _text(args, "battery_charging", "unchanged") == "off":
        for bat in sorted(glob.glob(BATTERY_GLOB)):
            now = read(os.path.join(bat, "charge_behaviour"))
            if now and "inhibit-charge" in now and _selected(now) != "inhibit-charge":
                problems.append(f"battery charging is '{_selected(now)}', expected off (inhibit-charge)")
    if args.stop_containers:
        keep = {n.strip() for n in (args.keep or "").split(",") if n.strip()}
        others = [n for n in docker_running() if n not in keep]
        if others:
            problems.append(f"other containers are running: {', '.join(others)}")
    print(f"Environment: governor={gov or '?'} turbo={turbo or '?'}")
    for p in problems:
        print(f"  NOT AS REQUESTED: {p}")
    sys.exit(1 if problems else 0)


def main():
    ap = argparse.ArgumentParser(description="Apply/restore/verify steady-measurement settings (apply/restore need sudo).")
    ap.add_argument("action", choices=["apply", "restore", "verify"])
    ap.add_argument("--governor", default="performance",
                    help="CPU governor to set on apply, or 'unchanged' (default: performance)")
    ap.add_argument("--turbo", choices=["off", "on", "unchanged"], default="off",
                    help="Turbo/boost on apply (default: off)")
    ap.add_argument("--cpu-speed", type=cpu_speed_arg, default="max",
                    help="fix every core at this speed: max (the highest allowed), a speed in MHz, or unchanged")
    ap.add_argument("--power-profile", choices=["performance", "balanced", "low-power", "unchanged"],
                    default="unchanged", help="Power profile on apply (default: unchanged)")
    ap.add_argument("--pause-timers", default="none",
                    help="maintenance timers to stop during the measurement: maintenance (the known list), none, or names")
    ap.add_argument("--pause-services", default="",
                    help="services to stop during the measurement (names; protected ones are refused); "
                         "user:<name> = a service of the person running it (systemctl --user), e.g. user:claude-remote-control")
    ap.add_argument("--no-stop-containers", dest="stop_containers", action="store_false",
                    help="Leave other running containers alone on apply")
    ap.add_argument("--keep", default="",
                    help="Comma-separated container names to keep running on apply")
    ap.add_argument("--screen-brightness", type=brightness_arg, default="unchanged",
                    help="Screen brightness in percent on apply, or 'unchanged' (default)")
    ap.add_argument("--keyboard-light", choices=["off", "unchanged"], default="unchanged",
                    help="Keyboard backlight on apply (default: unchanged)")
    ap.add_argument("--wifi", choices=["off", "unchanged"], default="unchanged",
                    help="Wi-Fi radio on apply (default: unchanged)")
    ap.add_argument("--bluetooth", choices=["off", "unchanged"], default="unchanged",
                    help="Bluetooth radio on apply (default: unchanged)")
    ap.add_argument("--tcp-tw-reuse", choices=["unchanged", "0", "1", "2"], default="unchanged",
                    help="Linux net.ipv4.tcp_tw_reuse on apply (default: unchanged)")
    ap.add_argument("--battery-charging", choices=["off", "unchanged"], default="unchanged",
                    help="Battery charging on apply: off = the charger powers the laptop, restored after (default: unchanged)")
    ap.add_argument("--min-battery", type=int, default=0,
                    help="apply refuses (changing nothing) while the battery is below this percent (default: 0 = no check)")
    ap.add_argument("--state", default=DEFAULT_STATE,
                    help=f"State file path (default: {DEFAULT_STATE})")
    args = ap.parse_args()
    {"apply": do_apply, "restore": do_restore, "verify": do_verify}[args.action](args)


if __name__ == "__main__":
    main()
