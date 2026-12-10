"""CPU, memory, mainboard, GPU, USB and power detection (Linux first).

All functions return (data, evidence). Warnings are returned as strings so the
agent can surface them to the user instead of silently swallowing failures.
"""

from __future__ import annotations

import json
import os
import platform
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..util import (
    have,
    parse_int,
    read_text,
    run_cmd,
    run_json,
)
from . import classify_failure, evidence, probe_record


def _is_linux() -> bool:
    return platform.system() == "Linux"


def _detect_cpu() -> Tuple[Dict[str, Any], str, Optional[str], List[Dict[str, Any]]]:
    probes: List[Dict[str, Any]] = []
    data: Dict[str, Any] = {
        "model": None,
        "vendor": None,
        "architecture": None,
        "cores": None,
        "threads": None,
        "max_mhz": None,
        "cache_kb": None,
        "virtualization": None,
    }
    state = "unknown"
    error = None

    if have("lscpu"):
        result = run_cmd(["lscpu"])
        probes.append(probe_record("lscpu", "detected" if result["ok"] else classify_failure(result),
                                   error=result.get("error")))
        if result["ok"]:
            state = "detected"
            fields: Dict[str, str] = {}
            for line in result["stdout"].splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    fields[key.strip()] = value.strip()
            data["model"] = fields.get("Model name")
            data["vendor"] = fields.get("Vendor ID")
            data["architecture"] = fields.get("Architecture")
            data["cores"] = parse_int(fields.get("Core(s) per socket"))
            sockets = parse_int(fields.get("Socket(s)"))
            if data["cores"] and sockets:
                data["cores"] = data["cores"] * sockets
            data["threads"] = parse_int(fields.get("CPU(s)"))
            data["max_mhz"] = parse_int(fields.get("CPU max MHz"))
            cache = fields.get("L3 cache")
            if cache:
                data["cache_kb"] = _parse_cache_kb(cache)
            data["virtualization"] = fields.get("Virtualization")
            if fields.get("Thread(s) per core") == "1" and data["threads"] == data["cores"]:
                data["hyperthreading"] = False
            else:
                data["hyperthreading"] = None
    elif os.path.exists("/proc/cpuinfo"):
        text = read_text("/proc/cpuinfo") or ""
        processors = re.findall(r"^processor\s*:", text, re.MULTILINE)
        model = re.search(r"^model name\s*:\s*(.+)$", text, re.MULTILINE)
        if processors:
            state = "detected"
            data["threads"] = len(processors)
            data["model"] = model.group(1).strip() if model else None
            data["cores"] = _physical_cores_from_cpuinfo(text)
        probes.append(probe_record("cpuinfo", state))
    elif not _is_linux() and have("sysctl"):
        model = run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=5)
        physical = run_cmd(["sysctl", "-n", "hw.physicalcpu"], timeout=5)
        logical = run_cmd(["sysctl", "-n", "hw.logicalcpu"], timeout=5)
        if logical["ok"] and logical["stdout"].strip().isdigit():
            state = "detected"
            data["model"] = (model["stdout"].strip() or None) if model["ok"] else None
            data["cores"] = parse_int(physical["stdout"]) if physical["ok"] else None
            data["threads"] = parse_int(logical["stdout"])
            data["architecture"] = platform.machine() or None
            probes.append(probe_record("sysctl-cpu", "detected", "sysctl hw.logicalcpu"))
        else:
            probes.append(probe_record("lscpu", "unavailable", "lscpu"))
            error = "CPU probe is Linux-specific; run the skill on the target host"
            state = "not_applicable"
    else:
        probes.append(probe_record("lscpu", "unavailable", "lscpu"))
        error = "lscpu not installed and /proc/cpuinfo missing (not Linux?)"
        if not _is_linux():
            state = "not_applicable"
            error = "CPU probe is Linux-specific; run the skill on the target host"

    if state == "unknown":
        state = "failed" if error else "unknown"
    return data, state, error, probes


def _parse_cache_kb(value: str) -> Optional[int]:
    match = re.match(r"([\d.]+)\s*([KMG]?i?B)?", value.strip(), re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "K").upper()
    if unit.startswith("M"):
        number *= 1024
    elif unit.startswith("G"):
        number *= 1024 * 1024
    return int(number)


def _physical_cores_from_cpuinfo(text: str) -> Optional[int]:
    core_ids = set()
    physical = set()
    for block in text.split("\n\n"):
        core = re.search(r"^core id\s*:\s*(\d+)", block, re.MULTILINE)
        phys = re.search(r"^physical id\s*:\s*(\d+)", block, re.MULTILINE)
        if core and phys:
            core_ids.add(core.group(1))
            physical.add(phys.group(1))
    return len(core_ids) * len(physical) if core_ids and physical else None


def _detect_memory() -> Tuple[Dict[str, Any], str, Optional[str], List[Dict[str, Any]]]:
    probes: List[Dict[str, Any]] = []
    data: Dict[str, Any] = {
        "total_gb": None,
        "total_bytes": None,
        "type": None,
        "speed_mt_s": None,
        "slots_total": None,
        "slots_used": None,
        "ecc": None,
        "modules": [],
    }
    state = "unknown"
    error = None

    # Capacity is always available on Linux from /proc/meminfo.
    text = read_text("/proc/meminfo")
    if text:
        match = re.search(r"^MemTotal:\s*(\d+)\s*kB", text, re.MULTILINE)
        if match:
            total = int(match.group(1)) * 1024
            data["total_bytes"] = total
            data["total_gb"] = round(total / (1024 ** 3), 1)
            state = "detected"
            probes.append(probe_record("meminfo", "detected", "/proc/meminfo"))
    elif not _is_linux() and have("sysctl"):
        # macOS/BSD: hw.memsize reports installed RAM in bytes.
        result = run_cmd(["sysctl", "-n", "hw.memsize"], timeout=5)
        if result["ok"] and result["stdout"].strip().isdigit():
            total = int(result["stdout"].strip())
            data["total_bytes"] = total
            data["total_gb"] = round(total / (1024 ** 3), 1)
            state = "detected"
            probes.append(probe_record("sysctl-memsize", "detected", "sysctl -n hw.memsize"))

    # DIMM details require root; report permission honestly.
    if have("dmidecode"):
        result = run_cmd(["dmidecode", "-t", "memory"], timeout=10)
        status = "detected" if result["ok"] else classify_failure(result)
        probes.append(probe_record("dmidecode-memory", status, "dmidecode -t memory",
                                   error=result.get("error")))
        if result["ok"]:
            modules = _parse_dmidecode_memory(result["stdout"])
            if modules:
                data["modules"] = modules
                data["slots_used"] = len(modules)
                types = [m["type"] for m in modules if m.get("type")]
                speeds = [m["speed_mt_s"] for m in modules if m.get("speed_mt_s")]
                data["type"] = types[0] if types else None
                data["speed_mt_s"] = max(speeds) if speeds else None
                data["slots_total"] = _count_dmidecode_slots(result["stdout"])
                data["ecc"] = any("ecc" in (m.get("type") or "").lower() for m in modules)
        else:
            if status == "permission":
                error = "dmidecode needs root: run with sudo for DIMM type/slot details"
    else:
        probes.append(probe_record("dmidecode-memory", "unavailable", "dmidecode"))

    if state == "unknown":
        state = "failed" if error and not text else "unknown"
    if state == "unknown" and not _is_linux():
        state = "not_applicable"
        error = "DIMM details require Linux + root"
    return data, state, error, probes


def _parse_dmidecode_memory(text: str) -> List[Dict[str, Any]]:
    modules: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Memory Device"):
            if current.get("size_bytes"):
                modules.append(current)
            current = {}
            continue
        if ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        key, value = key.strip(), value.strip()
        if key == "Size":
            if value.lower().startswith("no module") or value.lower().startswith("not installed"):
                current = {}
                continue
            current["size_bytes"] = _parse_size_bytes(value)
        elif key == "Type" and value not in ("Unknown", "Other"):
            current["type"] = value
        elif key == "Speed" and "MT/s" in value:
            current["speed_mt_s"] = parse_int(value.split()[0])
        elif key == "Configured Memory Speed" and "MT/s" in value:
            current["configured_speed_mt_s"] = parse_int(value.split()[0])
        elif key == "Manufacturer" and value not in ("Unknown", "Not Specified"):
            current["manufacturer"] = value
        elif key == "Part Number" and value not in ("Unknown", "Not Specified"):
            current["part_number"] = value
        elif key == "Serial Number" and value not in ("Unknown", "Not Specified"):
            current["serial"] = value
        elif key == "Locator" and value:
            current["slot"] = value
        elif key == "Total Width" and value.lower().startswith("72"):
            current["ecc"] = True
    if current.get("size_bytes"):
        modules.append(current)
    return modules


def _count_dmidecode_slots(text: str) -> Optional[int]:
    count = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("Size:"):
            continue
        if "No Module" in stripped or "MB" in stripped or "GB" in stripped:
            count += 1
    return count or None


def _parse_size_bytes(value: str) -> Optional[int]:
    match = re.match(r"([\d.]+)\s*(MB|GB|TB)", value, re.IGNORECASE)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).upper()
    factor = {"MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}[unit]
    return int(number * factor)


def _detect_board() -> Tuple[Dict[str, Any], str, Optional[str], List[Dict[str, Any]]]:
    probes: List[Dict[str, Any]] = []
    data: Dict[str, Any] = {
        "vendor": None,
        "model": None,
        "version": None,
        "bios_vendor": None,
        "bios_version": None,
        "bios_date": None,
    }
    state = "unknown"
    error = None
    sys_vendor = read_text("/sys/devices/virtual/dmi/id/sys_vendor")
    product = read_text("/sys/devices/virtual/dmi/id/product_name")
    if sys_vendor or product:
        state = "detected"
        data["vendor"] = sys_vendor
        data["model"] = product
        data["version"] = read_text("/sys/devices/virtual/dmi/id/product_version")
        data["bios_vendor"] = read_text("/sys/devices/virtual/dmi/id/bios_vendor")
        data["bios_version"] = read_text("/sys/devices/virtual/dmi/id/bios_version")
        data["bios_date"] = read_text("/sys/devices/virtual/dmi/id/bios_date")
        probes.append(probe_record("dmi-sysfs", "detected", "/sys/devices/virtual/dmi/id"))
    elif have("dmidecode"):
        result = run_cmd(["dmidecode", "-t", "baseboard", "-t", "bios"], timeout=10)
        probes.append(probe_record("dmidecode-board", classify_failure(result) if not result["ok"] else "detected"))
        if result["ok"]:
            state = "detected"
            data["model"] = _dmidecode_value(result["stdout"], "Product Name")
            data["vendor"] = _dmidecode_value(result["stdout"], "Manufacturer")
            data["bios_version"] = _dmidecode_value(result["stdout"], "Version")
            data["bios_date"] = _dmidecode_value(result["stdout"], "Release Date")
    else:
        probes.append(probe_record("dmi", "unavailable", "/sys/.../dmi and dmidecode"))
        error = "No DMI sysfs entries and dmidecode missing (non-Linux host?)"
        state = "unavailable"
    return data, state, error, probes


def _dmidecode_value(text: str, key: str) -> Optional[str]:
    match = re.search(rf"^\s*{re.escape(key)}:\s*(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else None


def _detect_gpu() -> Tuple[List[Dict[str, Any]], str, Optional[str], List[Dict[str, Any]]]:
    probes: List[Dict[str, Any]] = []
    gpus: List[Dict[str, Any]] = []
    if have("lspci"):
        result = run_cmd(["lspci", "-nn", "-m"])
        probes.append(probe_record("lspci", "detected" if result["ok"] else classify_failure(result)))
        if result["ok"]:
            for line in result["stdout"].splitlines():
                if re.search(r"(VGA compatible controller|3D controller|Display controller)", line):
                    parts = re.findall(r'"([^"]*)"', line)
                    if not parts:
                        continue
                    name = parts[1] if len(parts) > 1 else parts[0]
                    vendor_id = None
                    device_id = None
                    id_match = re.search(r"\[([0-9a-f]{4}):([0-9a-f]{4})\]", line)
                    if id_match:
                        vendor_id, device_id = id_match.groups()
                    gpus.append({
                        "vendor": _gpu_vendor(name),
                        "model": re.sub(r"^.*?:\s*", "", name).strip(),
                        "pci_id": f"{vendor_id}:{device_id}" if vendor_id else None,
                        "driver": None,
                        "kind": "integrated_or_discrete",
                        "state": "detected",
                    })
            # Attach kernel drivers from -k when available.
            drivers = _lspci_drivers()
            for gpu in gpus:
                if gpu.get("pci_id") and drivers:
                    gpu["driver"] = drivers.get("driver")
    elif have("system_profiler"):
        result = run_json(["system_profiler", "-json", "SPDisplaysDataType"])
        probes.append(probe_record("system_profiler", "detected" if result["ok"] else classify_failure(result)))
        if result["json"]:
            for item in result["json"].get("SPDisplaysDataType", []):
                gpus.append({
                    "vendor": item.get("spdisplays_vendor"),
                    "model": item.get("sppci_model") or item.get("spdisplays_chipset_model"),
                    "pci_id": None,
                    "driver": None,
                    "kind": "integrated_or_discrete",
                    "state": "detected",
                })
    else:
        probes.append(probe_record("gpu", "unavailable", "lspci"))
    state = "detected" if gpus else ("unavailable" if probes and probes[-1]["state"] == "unavailable" else "unknown")
    return gpus, state, None, probes


def _gpu_vendor(name: str) -> Optional[str]:
    lowered = name.lower()
    for vendor, needle in (("NVIDIA", "nvidia"), ("AMD", "amd"), ("AMD", "ati"),
                           ("Intel", "intel"), ("Apple", "apple")):
        if needle in lowered:
            return vendor
    return None


def _lspci_drivers() -> Dict[str, str]:
    result = run_cmd(["lspci", "-k"])
    mapping: Dict[str, str] = {}
    if not result["ok"]:
        return mapping
    current_slot = None
    for line in result["stdout"].splitlines():
        slot_match = re.match(r"^([0-9a-f:.]+)\s", line)
        if slot_match:
            current_slot = slot_match.group(1)
            continue
        driver_match = re.search(r"Kernel driver in use:\s*(\S+)", line)
        if driver_match and current_slot:
            mapping[current_slot] = driver_match.group(1)
    return mapping


def _detect_usb() -> Tuple[List[Dict[str, Any]], str, List[Dict[str, Any]]]:
    probes: List[Dict[str, Any]] = []
    devices: List[Dict[str, Any]] = []
    if have("lsusb"):
        result = run_cmd(["lsusb"])
        probes.append(probe_record("lsusb", "detected" if result["ok"] else classify_failure(result)))
        if result["ok"]:
            for line in result["stdout"].splitlines():
                match = re.match(r"Bus (\d+) Device (\d+): ID (\S+) (.+)$", line)
                if match:
                    devices.append({
                        "bus": match.group(1),
                        "device": match.group(2),
                        "id": match.group(3),
                        "name": match.group(4).strip(),
                        "state": "detected",
                    })
    else:
        probes.append(probe_record("lsusb", "unavailable", "lsusb"))
    return devices, ("detected" if devices else "unknown"), probes


def _detect_power() -> Tuple[Dict[str, Any], str, Optional[str], List[Dict[str, Any]]]:
    probes: List[Dict[str, Any]] = []
    data: Dict[str, Any] = {
        "form_factor": None,
        "battery_present": False,
        "rapl_available": False,
        "cpu_package_watts": None,
        "sensors_available": False,
    }
    if os.path.exists("/sys/class/power_supply"):
        entries = [p.name for p in Path("/sys/class/power_supply").iterdir()]
        data["battery_present"] = any(
            (read_text(str(Path("/sys/class/power_supply") / name / "type")) or "").lower() == "battery"
            for name in entries
        )
        data["form_factor"] = "laptop" if data["battery_present"] else "desktop_or_server"
        probes.append(probe_record("power_supply", "detected", "/sys/class/power_supply"))

    rapl = Path("/sys/class/powercap")
    if rapl.exists():
        for entry in rapl.iterdir():
            name_path = entry / "name"
            energy_path = entry / "energy_uj"
            if name_path.exists() and energy_path.exists():
                data["rapl_available"] = True
                break
    data["sensors_available"] = have("sensors")
    if data["sensors_available"]:
        result = run_cmd(["sensors", "-j"])
        probes.append(probe_record("sensors", "detected" if result["ok"] else classify_failure(result)))
        if result["ok"]:
            try:
                data["sensors"] = json.loads(result["stdout"])
            except ValueError:
                pass
    return data, ("detected" if data["form_factor"] else "unknown"), None, probes


def detect_compute() -> Dict[str, Any]:
    cpu, cpu_state, cpu_error, cpu_probes = _detect_cpu()
    mem, mem_state, mem_error, mem_probes = _detect_memory()
    board, board_state, board_error, board_probes = _detect_board()
    gpus, gpu_state, gpu_error, gpu_probes = _detect_gpu()
    usb, usb_state, usb_probes = _detect_usb()
    power, power_state, power_error, power_probes = _detect_power()
    return {
        "cpu": cpu,
        "memory": mem,
        "board": board,
        "gpu": gpus,
        "usb": usb,
        "power": power,
        "states": {
            "cpu": evidence(cpu_state, "lscpu/procfs", cpu_error),
            "memory": evidence(mem_state, "procfs/dmidecode", mem_error),
            "board": evidence(board_state, "dmi", board_error),
            "gpu": evidence(gpu_state, "lspci", gpu_error),
            "usb": evidence(usb_state, "lsusb"),
            "power": evidence(power_state, "power_supply/sensors", power_error),
        },
        "probes": cpu_probes + mem_probes + board_probes + gpu_probes + usb_probes + power_probes,
    }
