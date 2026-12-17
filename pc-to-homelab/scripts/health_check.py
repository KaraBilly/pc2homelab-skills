#!/usr/bin/env python3
"""Health report for the host, disks, containers and backups.

Read-only. Natural-language maintenance requests map to this script; the agent
formats the result. Never restarts or mutates anything.

Usage:
    python3 scripts/health_check.py [--state-dir DIR] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.probes.disks import detect_disks  # noqa: E402
from lib.util import (  # noqa: E402
    atomic_write_json,
    have,
    now_iso,
    print_json,
    read_json,
    read_text,
    resolve_state_dir,
    run_cmd,
)

# Statuses that mean "this job ran and succeeded". "verified" additionally
# means a restore drill passed. Anything else is either pending ("configured",
# "running") or a failure, and callers should not have to guess which.
BACKUP_HEALTHY_STATES = frozenset({"ok", "success", "verified"})


def _memory() -> dict:
    text = read_text("/proc/meminfo") or ""
    total = available = None
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            total = int(line.split()[1]) * 1024
        elif line.startswith("MemAvailable:"):
            available = int(line.split()[1]) * 1024
    if total is None:
        # Non-Linux fallback: use the same probe as the inventory.
        from lib.probes.compute import detect_compute
        memory = detect_compute().get("memory") or {}
        total = memory.get("total_bytes")
        available = None
    used_pct = None
    if total and available is not None:
        used_pct = round(100 * (1 - available / total), 1)
    return {"total_bytes": total, "available_bytes": available, "used_percent": used_pct}


def _uptime() -> dict:
    text = read_text("/proc/uptime")
    if text:
        try:
            return {"uptime_seconds": int(float(text.split()[0]))}
        except (ValueError, IndexError):
            return {"uptime_seconds": None}
    return {"uptime_seconds": None}


def _load() -> dict:
    load1 = read_text("/proc/loadavg")
    if not load1:
        return {"load1": None}
    parts = load1.split()
    return {"load1": float(parts[0]), "load5": float(parts[1]), "load15": float(parts[2])}


def _filesystems() -> list:
    filesystems = []
    text = read_text("/proc/mounts") or ""
    seen = set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 3 or not fields[0].startswith("/dev/"):
            continue
        mount = fields[1].replace("\\040", " ")
        if mount in seen or fields[2] in ("proc", "sysfs", "tmpfs", "devtmpfs"):
            continue
        seen.add(mount)
        stat = run_cmd(["df", "-B1", "--output=size,used,avail,pcent,target", mount], timeout=5)
        if stat["ok"] and len(stat["stdout"].splitlines()) > 1:
            row = stat["stdout"].splitlines()[1].split()
            if len(row) >= 5:
                filesystems.append({
                    "device": fields[0], "mountpoint": mount, "fstype": fields[2],
                    "size_bytes": int(row[0]), "used_bytes": int(row[1]),
                    "avail_bytes": int(row[2]), "used_percent": int(row[3].rstrip("%")),
                })
    return filesystems


def _docker() -> dict:
    if not have("docker"):
        return {"installed": False, "state": "unavailable"}
    if not (run_cmd(["docker", "info"], timeout=10)["ok"]):
        return {"installed": True, "state": "daemon-not-running"}
    ps = run_cmd(["docker", "ps", "-a", "--format", "{{json .}}"], timeout=20)
    containers = []
    unhealthy = []
    if ps["ok"]:
        for line in ps["stdout"].splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            containers.append({
                "name": row.get("Names"),
                "image": row.get("Image"),
                "state": row.get("State"),
                "status": row.get("Status"),
            })
            if row.get("State") != "running" or "unhealthy" in (row.get("Status") or ""):
                unhealthy.append(row.get("Names"))
    return {
        "installed": True,
        "state": "detected",
        "containers": containers,
        "total": len(containers),
        "unhealthy": unhealthy,
        "running": sum(1 for c in containers if c["state"] == "running"),
    }


def _backups(state_dir: Path) -> dict:
    path = state_dir / "backup_status.json"
    if not path.exists():
        return {"state": "unknown", "jobs": {}}
    return read_json(path)


def _smart(disks: dict) -> list:
    findings = []
    for disk in disks.get("disks", []):
        smart = disk.get("smart") or {}
        findings.append({
            "disk": disk.get("name"),
            "state": smart.get("state"),
            "health": smart.get("health_passed"),
            "temperature_c": smart.get("temperature_c"),
            "power_on_hours": smart.get("power_on_hours"),
            "data_risk": disk.get("data_risk"),
            "boot_disk": disk.get("boot_disk"),
        })
    return findings


def _network() -> dict:
    result = run_cmd(["ip", "route", "show", "default"], timeout=5)
    gateway = None
    if result["ok"]:
        import re
        match = re.search(r"default via (\S+)", result["stdout"])
        gateway = match.group(1) if match else None
    return {"gateway": gateway}


def collect_health(state_dir: Path) -> dict:
    disks = detect_disks()
    docker = _docker()
    mem = _memory()
    fs = _filesystems()
    warnings = []

    overall = "ok"
    for disk in disks.get("disks", []):
        smart = disk.get("smart") or {}
        if smart.get("state") == "detected" and smart.get("health_passed") is False:
            warnings.append({"code": "smart-failing", "severity": "critical",
                             "message": f"{disk.get('name')} fails SMART health"})
            overall = "critical"
        temp = smart.get("temperature_c")
        if isinstance(temp, (int, float)) and temp >= 55:
            warnings.append({"code": "disk-hot", "severity": "warning",
                             "message": f"{disk.get('name')} is {temp} C"})
            if overall == "ok":
                overall = "warning"
    for entry in fs:
        if entry["used_percent"] >= 90:
            warnings.append({"code": "disk-full", "severity": "warning",
                             "message": f"{entry['mountpoint']} is {entry['used_percent']}% full"})
            if overall == "ok":
                overall = "warning"
        elif entry["used_percent"] >= 80:
            warnings.append({"code": "disk-filling", "severity": "info",
                             "message": f"{entry['mountpoint']} is {entry['used_percent']}% full"})
    if mem.get("used_percent") and mem["used_percent"] >= 90:
        warnings.append({"code": "memory-pressure", "severity": "warning",
                         "message": f"memory {mem['used_percent']}% used"})
        if overall == "ok":
            overall = "warning"
    if docker.get("state") == "daemon-not-running":
        warnings.append({"code": "docker-down", "severity": "critical",
                         "message": "Docker daemon is not running"})
        overall = "critical"
    for name in docker.get("unhealthy", []):
        warnings.append({"code": "container-unhealthy", "severity": "warning",
                         "message": f"container {name} is not healthy"})
        if overall == "ok":
            overall = "warning"
    backups = _backups(state_dir)
    for job, info in (backups.get("jobs") or {}).items():
        status = info.get("status")
        # The backup playbook records "configured" on a host that has a timer
        # but has not completed its first run yet. That is a normal state, not
        # a failure: reporting it as one made every freshly-deployed host look
        # broken. It is still worth surfacing, because a backup that has never
        # run is not a backup.
        if status == "configured":
            warnings.append({"code": "backup-not-run-yet", "severity": "info",
                             "message": f"backup job {job} is configured but has not run yet; "
                                        "run a restore drill before trusting it"})
        elif status not in BACKUP_HEALTHY_STATES:
            warnings.append({"code": "backup-failed", "severity": "warning",
                             "message": f"backup job {job} status={status}"})
            if overall == "ok":
                overall = "warning"

    return {
        "schema_version": "1.0",
        "generated_at": now_iso(),
        "hostname": __import__("socket").gethostname(),
        "read_only": True,
        "overall": overall,
        "memory": mem,
        "load": _load(),
        "uptime_seconds": _uptime()["uptime_seconds"],
        "filesystems": fs,
        "disks": _smart(disks),
        "docker": docker,
        "backups": {"state": backups.get("state", "unknown"), "job_count": len(backups.get("jobs") or {})},
        "network": _network(),
        "warnings": warnings,
    }


def render(report: dict) -> str:
    lines = [f"Health: {report['overall'].upper()} @ {report['hostname']}"]
    mem = report["memory"]
    if mem.get("used_percent") is not None:
        lines.append(f"RAM: {mem['used_percent']}% used")
    for fs in report["filesystems"]:
        lines.append(f"FS {fs['mountpoint']}: {fs['used_percent']}% of {fs['size_bytes']/1e9:.0f} GB")
    for disk in report["disks"]:
        health = disk.get("health")
        health_text = "PASS" if health is True else "FAIL" if health is False else disk.get("state")
        lines.append(f"Disk {disk['disk']}: SMART {health_text}" +
                     (f", {disk['temperature_c']} C" if disk.get("temperature_c") else ""))
    docker = report["docker"]
    if docker.get("installed"):
        lines.append(f"Docker: {docker.get('running', '?')}/{docker.get('total', '?')} running")
    for warning in report["warnings"]:
        lines.append(f"[{warning['severity']}] {warning['message']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only health report.")
    parser.add_argument("--state-dir")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    state_dir = resolve_state_dir(args.state_dir)
    report = collect_health(state_dir)
    atomic_write_json(state_dir / "health_report.json", report)
    if args.json:
        print_json(report)
    else:
        sys.stderr.write(render(report) + "\n")
        print_json(report)
    return 0 if report["overall"] != "critical" else 1


if __name__ == "__main__":
    sys.exit(main())
