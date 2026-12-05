"""System information: CPU, memory, disk, battery, temperatures, top processes."""

from __future__ import annotations

import time

import psutil

from aurora.tools.registry import tool


def _gb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB"


def _top_processes(by: str, n: int = 5) -> list[str]:
    procs = []
    for p in psutil.process_iter(["name", "memory_info", "cpu_percent"]):
        try:
            procs.append(p)
        except psutil.Error:
            continue
    if by == "cpu":
        # cpu_percent needs two samples; prime then measure.
        for p in procs:
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        time.sleep(0.5)
        rows = []
        for p in procs:
            try:
                rows.append((p.cpu_percent(None), p.info["name"]))
            except psutil.Error:
                continue
        rows.sort(reverse=True)
        return [f"{name} {pct:.0f}%" for pct, name in rows[:n]]
    rows = []
    for p in procs:
        mem = p.info.get("memory_info")
        if mem:
            rows.append((mem.rss, p.info["name"]))
    # Group same-named processes (e.g. browser tabs) so the totals are meaningful.
    totals: dict[str, int] = {}
    for rss, name in rows:
        totals[name] = totals.get(name, 0) + rss
    top = sorted(totals.items(), key=lambda x: -x[1])[:n]
    return [f"{name} {_gb(rss)}" for name, rss in top]


@tool(
    "system_stats",
    "Report system status. 'section' picks what to report: overview (default), cpu, memory, "
    "disk, battery, temperature, or processes (top CPU and memory users).",
    {"section": {"type": "string",
                 "enum": ["overview", "cpu", "memory", "disk", "battery", "temperature", "processes"]}},
)
def system_stats(section: str = "overview") -> str:
    lines: list[str] = []

    if section in ("overview", "cpu"):
        load = psutil.getloadavg()
        lines.append(f"CPU: {psutil.cpu_percent(interval=0.5):.0f}% used, {psutil.cpu_count()} threads, "
                     f"load {load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}")
    if section in ("overview", "memory"):
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        lines.append(f"Memory: {_gb(vm.used)} used of {_gb(vm.total)} ({vm.percent:.0f}%), "
                     f"{_gb(vm.available)} available; swap {_gb(sw.used)} of {_gb(sw.total)}")
    if section in ("overview", "disk"):
        for mount in ("/", "/home"):
            try:
                du = psutil.disk_usage(mount)
            except OSError:
                continue
            lines.append(f"Disk {mount}: {_gb(du.used)} used of {_gb(du.total)} ({du.percent:.0f}%), {_gb(du.free)} free")
            if section == "overview":
                break
    if section in ("overview", "battery"):
        bat = psutil.sensors_battery()
        if bat:
            state = "charging" if bat.power_plugged else "on battery"
            left = ""
            if not bat.power_plugged and bat.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
                left = f", about {bat.secsleft // 3600}h {bat.secsleft % 3600 // 60}m left"
            lines.append(f"Battery: {bat.percent:.0f}% ({state}{left})")
        elif section == "battery":
            lines.append("No battery found.")
    if section in ("overview", "temperature"):
        temps = psutil.sensors_temperatures() if hasattr(psutil, "sensors_temperatures") else {}
        cpu = temps.get("coretemp") or temps.get("k10temp") or next(iter(temps.values()), [])
        if cpu:
            hottest = max(t.current for t in cpu)
            lines.append(f"CPU temperature: {hottest:.0f}°C")
        elif section == "temperature":
            lines.append("No temperature sensors found.")
    if section == "overview":
        up = time.time() - psutil.boot_time()
        lines.append(f"Uptime: {int(up // 86400)}d {int(up % 86400 // 3600)}h {int(up % 3600 // 60)}m")
    if section in ("overview", "processes", "memory"):
        lines.append("Top memory: " + ", ".join(_top_processes("memory")))
    if section == "processes":
        lines.append("Top CPU: " + ", ".join(_top_processes("cpu")))

    return "\n".join(lines)
