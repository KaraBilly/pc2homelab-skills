"""Inventory collection: merges probe output into the canonical inventory schema."""

from __future__ import annotations

import platform
from typing import Any, Dict, List

from .util import (
    SCHEMA_VERSION,
    SKILL_NAME,
    hostname,
    is_root,
    now_iso,
    platform_info,
)
from .probes.compute import detect_compute
from .probes.disks import detect_disks
from .probes.network import detect_storage_network
from .probes.osinfo import detect_storage_os

SKILL_VERSION = "1.0.0"


def _dedupe_probes(probes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    unique = []
    for probe in probes:
        key = (probe.get("probe"), probe.get("state"), probe.get("command"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(probe)
    return unique


def _collect_warnings(inventory: Dict[str, Any]) -> List[Dict[str, Any]]:
    warnings: List[Dict[str, Any]] = []
    states = inventory.get("states", {})

    def add(code: str, severity: str, message: str, remediation: str = "") -> None:
        warnings.append({
            "code": code,
            "severity": severity,
            "message": message,
            "remediation": remediation or None,
        })

    if not is_root():
        add(
            "not-root",
            "warning",
            "Running without root privileges: dmidecode, some SMART data, and "
            "efivar reads will be incomplete or marked 'permission'.",
            "Re-run with sudo for a complete inventory: sudo python3 scripts/collect_system_info.py",
        )
    if states.get("smart", {}).get("state") == "unavailable":
        add(
            "smartctl-missing",
            "warning",
            "smartctl is not installed, so disk health cannot be assessed.",
            "Install smartmontools (Debian/Ubuntu: sudo apt install smartmontools).",
        )
    for disk in inventory.get("disks", []):
        smart = disk.get("smart") or {}
        if smart.get("state") == "permission":
            add(
                "smart-permission",
                "warning",
                f"SMART data for {disk.get('name')} requires root.",
                "Re-run the inventory with sudo.",
            )
        if disk.get("serial") is None:
            add(
                "disk-serial-missing",
                "warning",
                f"Serial number for {disk.get('name')} is unknown; destructive "
                "planning must not proceed on this disk until identity is confirmed.",
                "Run with sudo, or confirm the serial from the drive label.",
            )
        if disk.get("data_risk") == "protected" and disk.get("boot_disk"):
            # Expected, not a warning.
            pass
    if not inventory.get("disks"):
        add(
            "no-disks",
            "error",
            "No block disks were detected. The host may be a container/VM or lsblk failed.",
            "Run on the physical host with sudo.",
        )
    if inventory.get("network", {}).get("wired_link_class") == "unknown":
        add(
            "link-speed-unknown",
            "info",
            "Wired link speed could not be measured (interface down or driver hides it).",
            "Check cable/switch or run ethtool <iface>.",
        )
    if inventory.get("os", {}).get("current", {}).get("in_container"):
        add(
            "running-in-container",
            "warning",
            "The agent is running inside a container, so hardware and disk data reflect the container's view.",
            "Run the skill on the target host directly.",
        )
    return warnings


def collect() -> Dict[str, Any]:
    compute = detect_compute()
    disks = detect_disks()
    network = detect_storage_network()
    osinfo = detect_storage_os()

    states: Dict[str, Any] = {}
    for section in (compute, disks, network, osinfo):
        states.update(section.get("states") or {})

    probes = []
    for section in (compute, disks, network, osinfo):
        probes.extend(section.get("probes") or [])

    inventory: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "generated_at": now_iso(),
        "host": {
            "hostname": hostname(),
            "platform": platform_info(),
            "is_root": is_root(),
            "python": platform.python_version(),
        },
        "cpu": compute["cpu"],
        "memory": compute["memory"],
        "board": compute["board"],
        "gpu": compute["gpu"],
        "usb": compute["usb"],
        "power": compute["power"],
        "disks": disks["disks"],
        "mounts": disks["mounts"],
        "boot_disks": disks["boot_disks"],
        "disk_controllers": disks.get("controllers", []),
        "network": {
            "interfaces": network["interfaces"],
            "gateway": network["gateway"],
            "dns": network["dns"],
            "wired_link_class": network["wired_link_class"],
            "wired_max_mbps": network["wired_max_mbps"],
            "used_ports": network["used_ports"],
            "listen_snapshot": network.get("listen_snapshot"),
        },
        "os": osinfo["current"],
        "os_release": osinfo["release"],
        "boot": osinfo["boot"],
        "virtualization": osinfo["virtualization"],
        "docker": osinfo["docker"],
        "states": states,
    }
    inventory["probes"] = _dedupe_probes(probes)
    inventory["warnings"] = _collect_warnings(inventory)
    inventory["read_only"] = True
    inventory["mutation_performed"] = False
    return inventory


def summarize(inventory: Dict[str, Any]) -> str:
    """Human-readable one-screen summary for the agent to relay."""
    lines: List[str] = []
    host = inventory.get("host", {})
    cpu = inventory.get("cpu") or {}
    mem = inventory.get("memory") or {}
    osinfo = inventory.get("os") or {}
    lines.append(f"Host: {host.get('hostname')} ({osinfo.get('pretty_name') or osinfo.get('name')})")
    lines.append(
        f"CPU: {cpu.get('model') or 'unknown'} "
        f"({cpu.get('cores') or '?'}C/{cpu.get('threads') or '?'}T)"
    )
    gb = mem.get("total_gb")
    lines.append(
        f"RAM: {gb} GB" if gb else "RAM: unknown"
    )
    board = inventory.get("board") or {}
    if board.get("model"):
        lines.append(f"Board: {board.get('vendor') or ''} {board.get('model')}".strip())
    net = inventory.get("network") or {}
    ipv4 = next((i.get("ipv4") for i in net.get("interfaces", []) if i.get("ipv4")), None)
    lines.append(
        f"Network: {net.get('wired_link_class', 'unknown')}"
        + (f", {ipv4}" if ipv4 else "")
    )
    disks = inventory.get("disks", [])
    lines.append(f"Disks: {len(disks)}")
    for disk in disks:
        size_gb = round((disk.get("size_bytes") or 0) / 1e9, 1)
        smart = disk.get("smart") or {}
        health = "?"
        if smart.get("state") == "detected":
            health = "PASS" if smart.get("health_passed") else "FAIL"
        elif smart.get("state") == "permission":
            health = "needs root"
        elif smart.get("state") == "unavailable":
            health = "no smartctl"
        lines.append(
            f"  - {disk.get('name')}: {disk.get('model') or 'unknown model'} "
            f"{size_gb} GB [{disk.get('media_type')}] "
            f"SN={disk.get('serial') or '?'} "
            f"risk={disk.get('data_risk')} smart={health}"
            + (" [BOOT]" if disk.get("boot_disk") else "")
        )
    warnings = inventory.get("warnings") or []
    if warnings:
        lines.append(f"Warnings: {len(warnings)}")
        for warning in warnings[:8]:
            lines.append(f"  - [{warning.get('severity')}] {warning.get('message')}")
    return "\n".join(lines)
