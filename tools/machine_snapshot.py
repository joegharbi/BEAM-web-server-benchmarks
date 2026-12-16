#!/usr/bin/env python3
"""A full picture of the machine, by category, taken when a measurement starts and when it ends.

    python3 tools/machine_snapshot.py          # print it (JSON)

metadata.json keeps both pictures ("machine_snapshot_start", "machine_snapshot_end") and the facts that changed in
between ("machine_snapshot_changes", e.g. a USB device plugged in during the run). Every result folder then says the
state its CSVs were measured in, so a later run can be compared against it, and a difference of a few percent can be
traced to a difference in the state.

Categories: power, cpu, power_limits, thermal, memory, devices, network, storage, system, docker. Each fact is read
without root and without changing anything; a fact this machine does not have is left out, and a category that
cannot be read says why instead of stopping the measurement.

Private by design: no host name, user name, IP or MAC address and no serial number. The snapshot stays in the
results folder, which is never published (results/ is not in git).
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

SYS = os.environ.get("SNAPSHOT_SYSROOT", "")      # tests point this at a fake /sys and /proc


def _p(path):
    return SYS + path


def _read(path):
    try:
        with open(_p(path), encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _num(text, scale=1.0, digits=1):
    try:
        v = round(int(text) / scale, digits)
        return int(v) if digits == 0 else v
    except (TypeError, ValueError):
        return None


def _run(cmd, timeout=5):
    if SYS or not shutil.which(cmd[0]):
        return ""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _clean(d):
    """Leave out what the machine does not have (None, "", empty lists and dicts)."""
    if isinstance(d, dict):
        out = {k: _clean(v) for k, v in d.items()}
        return {k: v for k, v in out.items() if v not in (None, "", [], {})}
    if isinstance(d, list):
        return [_clean(v) for v in d]
    return d


def _glob(pattern):
    return sorted(glob.glob(_p(pattern)))


def _unp(path):
    return path[len(SYS):] if SYS and path.startswith(SYS) else path


# --- categories -------------------------------------------------------------------------------------------------

def power():
    out = {"ac_power": None, "batteries": []}
    for t in _glob("/sys/class/power_supply/*/type"):
        d = os.path.dirname(_unp(t))
        kind = _read(_unp(t))
        if kind == "Mains":
            out["ac_power"] = {"1": "yes", "0": "no"}.get(_read(d + "/online"))
        elif kind == "Battery":
            full, design = _read(d + "/energy_full") or _read(d + "/charge_full"), \
                _read(d + "/energy_full_design") or _read(d + "/charge_full_design")
            behaviour = _read(d + "/charge_behaviour") or ""
            chosen = [w[1:-1] for w in behaviour.split() if w.startswith("[")]
            out["batteries"].append({
                "percent": _num(_read(d + "/capacity"), 1, 0),
                "status": _read(d + "/status"),
                "charging": chosen[0] if chosen else None,
                "charge_start_threshold": _num(_read(d + "/charge_control_start_threshold"), 1, 0),
                "charge_stop_threshold": _num(_read(d + "/charge_control_end_threshold"), 1, 0),
                "health_percent": round(100 * int(full) / int(design)) if full and design and full.isdigit()
                and design.isdigit() and int(design) else None,
                "cycle_count": _num(_read(d + "/cycle_count"), 1, 0),
                "power_now_w": _num(_read(d + "/power_now"), 1e6, 2),
            })
    out["platform_profile"] = _read("/sys/firmware/acpi/platform_profile")
    out["power_profile"] = _run(["powerprofilesctl", "get"])
    return out


def cpu():
    def unique(pattern):
        return "/".join(sorted({_read(_unp(p)) for p in _glob(pattern)} - {None})) or None
    def mhz(pattern):                                                    # kHz in sysfs
        vals = sorted({_num(_read(_unp(p)), 1000, 0) for p in _glob(pattern)} - {None})
        return "/".join(str(v) for v in vals) or None
    disabled = sorted({_read(_unp(os.path.dirname(p)) + "/name") for p in _glob("/sys/devices/system/cpu/cpu*/cpuidle/state*/disable")
                       if _read(_unp(p)) == "1"} - {None})
    vulns = {os.path.basename(p): _read(_unp(p)) for p in _glob("/sys/devices/system/cpu/vulnerabilities/*")}
    return {
        "online": _read("/sys/devices/system/cpu/online"),
        "smt": _read("/sys/devices/system/cpu/smt/control"),
        "driver": unique("/sys/devices/system/cpu/cpu*/cpufreq/scaling_driver"),
        "intel_pstate": _read("/sys/devices/system/cpu/intel_pstate/status"),
        "governor": unique("/sys/devices/system/cpu/cpu*/cpufreq/scaling_governor"),
        "energy_performance_preference": unique("/sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference"),
        "min_mhz": mhz("/sys/devices/system/cpu/cpu*/cpufreq/scaling_min_freq"),
        "max_mhz": mhz("/sys/devices/system/cpu/cpu*/cpufreq/scaling_max_freq"),
        "hardware_max_mhz": mhz("/sys/devices/system/cpu/cpu*/cpufreq/cpuinfo_max_freq"),
        "turbo": {"1": "off", "0": "on"}.get(_read("/sys/devices/system/cpu/intel_pstate/no_turbo"))
        or {"1": "on", "0": "off"}.get(_read("/sys/devices/system/cpu/cpufreq/boost")),
        "idle_driver": _read("/sys/devices/system/cpu/cpuidle/current_driver"),
        "idle_governor": _read("/sys/devices/system/cpu/cpuidle/current_governor_ro")
        or _read("/sys/devices/system/cpu/cpuidle/current_governor"),
        "idle_states_disabled": disabled,
        "vulnerability_mitigations": {
            "mitigated": sum(1 for v in vulns.values() if v and v.startswith("Mitigation")),
            "vulnerable": sorted(k for k, v in vulns.items() if v and v.startswith("Vulnerable")),
        } if vulns else None,
    }


def power_limits():
    """The power caps of every RAPL zone (package, cores, psys ...): a lower cap changes energy and speed."""
    zones = []
    for z in _glob("/sys/class/powercap/*"):
        z = _unp(z)
        name = _read(z + "/name")
        if not name:
            continue
        limits = {}
        for c in _glob(z + "/constraint_*_name"):
            c = _unp(c)
            base = c[:-len("_name")]
            limits[_read(c)] = {"watts": _num(_read(base + "_power_limit_uw"), 1e6, 2),
                                "window_s": _num(_read(base + "_time_window_us"), 1e6, 3)}
        zones.append({"zone": os.path.basename(z), "name": name,
                      "enabled": {"1": "yes", "0": "no"}.get(_read(z + "/enabled")), "limits": limits})
    return {"zones": zones}


def thermal():
    temps, fans = {}, {}
    for hw in _glob("/sys/class/hwmon/hwmon*"):
        hw = _unp(hw)
        chip = _read(hw + "/name") or os.path.basename(hw)
        for t in _glob(hw + "/temp*_input"):
            t = _unp(t)
            label = _read(t.replace("_input", "_label")) or os.path.basename(t).replace("_input", "")
            v = _num(_read(t), 1000, 1)
            if v is not None:
                temps[f"{chip} {label}"] = v
        for f in _glob(hw + "/fan*_input"):
            f = _unp(f)
            v = _num(_read(f), 1, 0)
            if v is not None:
                fans[f"{chip} {os.path.basename(f).replace('_input', '')}_rpm"] = v
    ibm = _read("/proc/acpi/ibm/fan")                               # ThinkPad: also the fan level (auto, 0-7)
    if ibm:
        for line in ibm.splitlines():
            k, _, v = line.partition(":")
            if k.strip() in ("speed", "level"):
                fans[f"thinkpad {k.strip()}"] = v.strip()
    return {"temperatures_c": temps, "fans": fans}


def memory():
    info = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        info[k] = _num(v.split()[0] if v.split() else None, 1024 * 1024, 1)    # kB -> GB
    thp = _read("/sys/kernel/mm/transparent_hugepage/enabled") or ""
    return {"total_gb": info.get("MemTotal"), "available_gb": info.get("MemAvailable"),
            "swap_total_gb": info.get("SwapTotal"),
            "swap_used_gb": round(info["SwapTotal"] - info["SwapFree"], 1)
            if info.get("SwapTotal") is not None and info.get("SwapFree") is not None else None,
            "transparent_hugepages": next((w[1:-1] for w in thp.split() if w.startswith("[")), None),
            "swappiness": _num(_read("/proc/sys/vm/swappiness"), 1, 0)}


def devices():
    """What is plugged in: USB devices (names, no serial numbers), screens, radios."""
    usb = []
    for d in _glob("/sys/bus/usb/devices/*"):
        d = _unp(d)
        if ":" in os.path.basename(d) or os.path.basename(d).startswith("usb"):
            continue                                                # interfaces and root hubs
        product = _read(d + "/product")
        ids = f"{_read(d + '/idVendor') or '?'}:{_read(d + '/idProduct') or '?'}"
        if (_read(d + "/bDeviceClass") or "") == "09":
            continue                                                # hubs
        maker = _read(d + "/manufacturer") or ""
        if re.fullmatch(r"[A-Z0-9]{12,}", maker):                   # some makers put a serial number here
            maker = ""
        usb.append(" ".join(x for x in (maker, product) if x) + f" [{ids}]" if product else f"[{ids}]")
    screens = sorted(os.path.basename(c).split("-", 1)[-1] for c in
                     (_unp(s)[:-len("/status")] for s in _glob("/sys/class/drm/card*-*/status"))
                     if _read(c + "/status") == "connected")
    radios = {}
    for r in _glob("/sys/class/rfkill/rfkill*"):
        r = _unp(r)
        kind = {"wlan": "wifi", "bluetooth": "bluetooth"}.get(_read(r + "/type"))
        if kind:
            on = _read(r + "/soft") == "0" and _read(r + "/hard") == "0"
            radios[kind] = "on" if on or radios.get(kind) == "on" else "off"
    return {"usb": sorted(usb), "screens_connected": screens, "radios": radios,
            "lid": (_read(next(iter(_glob("/proc/acpi/button/lid/*/state")), "x").replace(SYS, "", 1)) or "")
            .split(":")[-1].strip() or None}


def network():
    """Interfaces that are up (kind, speed; no addresses), SSH sessions into this machine, kernel TCP settings."""
    up = []
    for n in _glob("/sys/class/net/*"):
        n = _unp(n)
        name = os.path.basename(n)
        if name == "lo" or _read(n + "/operstate") != "up":
            continue
        kind = ("wifi" if os.path.isdir(_p(n + "/wireless")) else
                "virtual" if not os.path.exists(_p(n + "/device")) else "ethernet")
        speed = _read(n + "/speed")
        up.append({"name": name, "kind": kind, "speed_mbit": int(speed) if speed and speed.lstrip("-").isdigit()
                   and int(speed) > 0 else None})
    ssh_in = sum(1 for line in _run(["who"]).splitlines() if "(" in line and ":" not in line.split("(")[-1][:2])
    sysctl = {k: _read(f"/proc/sys/net/{v}") for k, v in (
        ("tcp_tw_reuse", "ipv4/tcp_tw_reuse"), ("tcp_congestion_control", "ipv4/tcp_congestion_control"),
        ("somaxconn", "core/somaxconn"), ("local_port_range", "ipv4/ip_local_port_range"))}
    sysctl = {k: " ".join(v.split()) if v else v for k, v in sysctl.items()}
    return {"interfaces_up": up, "ssh_sessions_in": ssh_in if not SYS else None,
            "this_session_over_ssh": "yes" if os.environ.get("SSH_CONNECTION") else "no", "tcp": sysctl}


def storage():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        free = round(shutil.disk_usage(here).free / 1e9, 1)
    except OSError:
        free = None
    disks = []
    for b in _glob("/sys/block/*"):
        b = _unp(b)
        name = os.path.basename(b)
        if name.startswith(("loop", "ram", "zram", "dm-")):
            continue
        sched = _read(b + "/queue/scheduler") or ""
        disks.append({"name": name, "model": _read(b + "/device/model"),
                      "rotational": {"1": "yes", "0": "no"}.get(_read(b + "/queue/rotational")),
                      "scheduler": next((w[1:-1] for w in sched.split() if w.startswith("[")), None)})
    return {"free_gb_here": free, "disks": disks}


def system():
    up = _read("/proc/uptime")
    cmdline = _read("/proc/cmdline") or ""
    cmdline = " ".join(w for w in cmdline.split() if not w.startswith(("root=", "BOOT_IMAGE=", "initrd=", "resume=",
                                                                       "cryptdevice=", "rd.luks")))
    procs = sum(1 for d in _glob("/proc/[0-9]*"))
    failed = _run(["systemctl", "--failed", "--no-legend", "--plain"])
    ntp = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    return {"uptime_h": round(float(up.split()[0]) / 3600, 1) if up else None,
            "kernel_options": cmdline or None,
            "processes": procs or None,
            "load1": float((_read("/proc/loadavg") or "x").split()[0]) if (_read("/proc/loadavg") or "")[:1].isdigit()
            else None,
            "failed_services": [line.split()[0] for line in failed.splitlines() if line.split()],
            "clock_synchronised": {"yes": "yes", "no": "no"}.get(ntp),
            "timezone": _run(["timedatectl", "show", "-p", "Timezone", "--value"])}


def docker():
    info = _run(["docker", "info", "--format",
                 "{{.Driver}}|{{.CgroupDriver}}|{{.CgroupVersion}}|{{.ContainersRunning}}"], timeout=10)
    if not info:
        return {}
    driver, cgroup, version, running = (info.split("|") + ["", "", "", ""])[:4]
    names = _run(["docker", "ps", "--format", "{{.Names}}"], timeout=10).split()
    return {"storage_driver": driver, "cgroup_driver": cgroup, "cgroup_version": version,
            "running_containers": sorted(names) or "none"}


CATEGORIES = {"power": power, "cpu": cpu, "power_limits": power_limits, "thermal": thermal, "memory": memory,
              "devices": devices, "network": network, "storage": storage, "system": system, "docker": docker}

# Facts that move on their own during any run: never reported as a change
VOLATILE = re.compile(r"(time_utc|cpu_package_temp_c|temperatures_c|fans|available_gb|swap_used_gb|free_gb_here|uptime_h|processes|load1|"
                      r"power_now_w|percent|running_containers|ssh_sessions_in)")


def snapshot():
    out = {}
    for name, fn in CATEGORIES.items():
        try:
            out[name] = _clean(fn())
        except Exception as e:                       # a fact we cannot read must never stop a measurement
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return out


def _flat(d, prefix=""):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _flat(v, f"{prefix}{k}.")
    else:
        yield prefix[:-1], d


def changes(start, end):
    """[{"what", "then", "now"}] of the facts that differ between two snapshots, leaving out the volatile ones."""
    a, b = dict(_flat(start)), dict(_flat(end))
    return [{"what": k, "then": a.get(k), "now": b.get(k)} for k in sorted(set(a) | set(b))
            if a.get(k) != b.get(k) and not VOLATILE.search(k)]


if __name__ == "__main__":
    json.dump(snapshot(), sys.stdout, indent=2)
    print()
