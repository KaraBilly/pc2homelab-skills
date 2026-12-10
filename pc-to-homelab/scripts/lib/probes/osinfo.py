"""Operating system, boot mode, container runtime and virtualization detection."""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path
from typing import Any, Dict, Optional

from ..util import have, read_text, run_cmd
from . import classify_failure, evidence, os_release, probe_record


_OS_PROFILES = {
    "ubuntu": ("Ubuntu", "debian-family"),
    "debian": ("Debian", "debian-family"),
    "linuxmint": ("Linux Mint", "debian-family"),
    "pop": ("Pop!_OS", "debian-family"),
    "raspbian": ("Raspberry Pi OS", "debian-family"),
    "fedora": ("Fedora", "rhel-family"),
    "rhel": ("RHEL", "rhel-family"),
    "centos": ("CentOS", "rhel-family"),
    "rocky": ("Rocky Linux", "rhel-family"),
    "almalinux": ("AlmaLinux", "rhel-family"),
    "arch": ("Arch Linux", "arch-family"),
    "opensuse-leap": ("openSUSE Leap", "suse-family"),
    "opensuse-tumbleweed": ("openSUSE Tumbleweed", "suse-family"),
    "nixos": ("NixOS", "nix-family"),
    "unraid": ("Unraid", "unraid"),
    "truenas-scale": ("TrueNAS SCALE", "truenas"),
    "truenas": ("TrueNAS", "truenas"),
    "zimaos": ("ZimaOS", "zimaos"),
    "openmediavault": ("OpenMediaVault", "omv"),
    "omv": ("OpenMediaVault", "omv"),
    "synology": ("Synology DSM", "synology"),
    "darwin": ("macOS", "darwin"),
}


def _match_os(release: Dict[str, str]) -> Dict[str, Any]:
    ids = " ".join(filter(None, [
        release.get("ID", ""),
        release.get("ID_LIKE", ""),
        (release.get("PRETTY_NAME") or "").lower().replace(" ", "-"),
    ])).lower()
    for key, (friendly, family) in _OS_PROFILES.items():
        if re.search(rf"(^|[^a-z0-9-]){re.escape(key)}([^a-z0-9-]|$)", ids):
            return {
                "name": friendly,
                "family": family,
                "profile_id": key,
                "pretty_name": release.get("PRETTY_NAME") or friendly,
                "version": release.get("VERSION_ID"),
            }
    return {
        "name": release.get("PRETTY_NAME") or release.get("NAME") or "Unknown Linux",
        "family": "generic-linux",
        "profile_id": release.get("ID") or "unknown",
        "pretty_name": release.get("PRETTY_NAME"),
        "version": release.get("VERSION_ID"),
    }


def _boot_mode() -> Dict[str, Any]:
    if platform.system() == "Darwin":
        return {
            "firmware": "efi",
            "secure_boot": {"state": "not_applicable"},
            "state": "detected",
        }
    if not Path("/sys/firmware/efi").exists():
        return {
            "firmware": "bios",
            "secure_boot": {"state": "not_applicable"},
            "state": "detected",
        }
    secure = None
    efivar = Path("/sys/firmware/efi/efivars")
    if efivar.exists():
        for entry in efivar.glob("SecureBoot-*"):
            raw = None
            try:
                raw = entry.read_bytes()
            except OSError:
                pass
            if raw and len(raw) >= 5:
                secure = raw[4] == 1
            break
    state = "detected" if secure is not None else "unknown"
    return {
        "firmware": "uefi",
        "secure_boot": {"state": state, "enabled": secure},
        "state": "detected",
    }


def _running_os() -> Dict[str, Any]:
    if platform.system() == "Darwin":
        version = platform.mac_ver()[0] or None
        matched = {
            "name": "macOS",
            "family": "darwin",
            "profile_id": "darwin",
            "pretty_name": f"macOS {version}" if version else "macOS",
            "version": version,
        }
        probes = [probe_record("platform", "detected", "platform.mac_ver")]
        release: Dict[str, str] = {}
        state, error = "detected", None
    elif os.path.exists("/etc/os-release"):
        release = os_release()
        matched = _match_os(release)
        state = "detected"
        error = None
        probes = [probe_record("os-release", "detected", "/etc/os-release")]
    else:
        release = {}
        matched = {"name": os.uname().sysname if hasattr(os, "uname") else "Unknown",
                   "family": "unknown", "profile_id": "unknown"}
        state = "unavailable"
        error = "/etc/os-release not found"
        probes = [probe_record("os-release", "unavailable", "/etc/os-release")]
    if "microsoft" in (release.get("PRETTY_NAME") or "").lower() or \
            "microsoft" in (release.get("NAME") or "").lower():
        matched["wsl"] = True
    # Container detection
    in_container = False
    container_hint = None
    if Path("/.dockerenv").exists():
        in_container = True
        container_hint = "docker"
    cgroup = read_text("/proc/1/cgroup") or ""
    if "kubepods" in cgroup:
        in_container = True
        container_hint = "kubernetes"
    elif "docker" in cgroup and not container_hint:
        in_container = True
        container_hint = "docker"
    elif "lxc" in cgroup and not container_hint:
        in_container = True
        container_hint = "lxc"
    return {
        "current": {
            **matched,
            "kernel": run_cmd(["uname", "-r"]).get("stdout", "").strip() or None,
            "architecture": run_cmd(["uname", "-m"]).get("stdout", "").strip() or None,
            "in_container": in_container,
            "container_runtime": container_hint,
            "uptime_seconds": _uptime(),
            "state": state,
        },
        "release": release,
        "boot": _boot_mode(),
        "states": {"os": evidence(state, "os-release", error), "boot": evidence("detected", "efi")},
        "probes": probes,
    }


def _uptime() -> Optional[int]:
    text = read_text("/proc/uptime")
    if text:
        try:
            return int(float(text.split()[0]))
        except (ValueError, IndexError):
            return None
    if platform.system() == "Darwin":
        result = run_cmd(["sysctl", "-n", "kern.boottime"], timeout=5)
        import re as _re
        match = _re.search(r"sec = (\d+)", result.get("stdout") or "")
        if match:
            import time
            return max(0, int(time.time()) - int(match.group(1)))
    return None


def _docker() -> Dict[str, Any]:
    if not have("docker"):
        return {"installed": False, "state": "unavailable", "error": "docker not found in PATH"}
    version = run_cmd(["docker", "version", "--format", "{{json .}}"], timeout=10)
    info: Dict[str, Any] = {
        "installed": True,
        "state": "unknown",
        "client_version": None,
        "server_version": None,
        "compose_version": None,
        "rootless": None,
        "data_root": None,
        "storage_driver": None,
        "containers_running": None,
        "error": None,
    }
    if version["ok"]:
        try:
            import json as _json
            payload = _json.loads(version["stdout"])
            info["client_version"] = (payload.get("Client") or {}).get("Version")
            info["server_version"] = (payload.get("Server") or {}).get("Version")
            info["state"] = "detected"
        except ValueError:
            info["state"] = "failed"
            info["error"] = "unparseable docker version JSON"
    else:
        info["state"] = classify_failure(version)
        info["error"] = version.get("error")
    compose = run_cmd(["docker", "compose", "version", "--short"], timeout=10)
    if compose["ok"]:
        info["compose_version"] = compose["stdout"].strip() or None
    elif have("docker-compose"):
        legacy = run_cmd(["docker-compose", "--version"], timeout=10)
        if legacy["ok"]:
            info["compose_version"] = legacy["stdout"].strip()
    if info["state"] == "detected":
        di = run_cmd(["docker", "info", "--format", "{{json .}}"], timeout=15)
        if di["ok"]:
            try:
                import json as _json
                payload = _json.loads(di["stdout"])
                info["rootless"] = payload.get("SecurityOptions") and any(
                    "rootless" in opt for opt in payload.get("SecurityOptions") or []
                )
                info["data_root"] = payload.get("DockerRootDir")
                info["storage_driver"] = payload.get("Driver")
                info["containers_running"] = payload.get("ContainersRunning")
            except ValueError:
                pass
    return info


def _virtualization() -> Dict[str, Any]:
    result: Dict[str, Any] = {"hypervisor": None, "state": "unknown"}
    if have("systemd-detect-virt"):
        res = run_cmd(["systemd-detect-virt"], timeout=5)
        if res["ok"]:
            detected = res["stdout"].strip()
            result["hypervisor"] = None if detected == "none" else detected
            result["state"] = "detected"
            return result
        if res.get("returncode") == 1 and not res.get("stderr"):
            result["hypervisor"] = None
            result["state"] = "detected"
            return result
    cpuinfo = read_text("/proc/cpuinfo") or ""
    if "hypervisor" in cpuinfo:
        result["hypervisor"] = "unknown-hypervisor"
        result["state"] = "detected"
    return result


def detect_storage_os() -> Dict[str, Any]:
    data = _running_os()
    data["virtualization"] = _virtualization()
    data["docker"] = _docker()
    return data
