"""Network interface, link speed, gateway, DNS, listening service detection."""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..util import have, read_int, read_text, run_cmd, run_json
from . import classify_failure, evidence, probe_record


def _interfaces_ip_json() -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    result = run_json(["ip", "-j", "addr", "show"])
    if not result["ok"] or not result["json"]:
        return None, result.get("error") or "ip -j addr failed"
    return result["json"], None


def _link_speed(name: str) -> Dict[str, Any]:
    path = Path(f"/sys/class/net/{name}/speed")
    if not path.exists():
        return {"state": "unavailable"}
    value = read_int(str(path))
    if value is None or value < 0:
        return {"state": "unknown"}
    return {"state": "detected", "mbps": value}


def _driver(name: str) -> Optional[str]:
    link = Path(f"/sys/class/net/{name}/device/driver")
    if link.exists():
        try:
            return os.path.basename(os.readlink(link))
        except OSError:
            return None
    if platform.system() == "Darwin":
        res = run_cmd(["networksetup", "-listallhardwareports"], timeout=10)
        if res["ok"]:
            current = None
            for line in res["stdout"].splitlines():
                match = re.match(r"Hardware Port: (.+)", line)
                if match:
                    current = match.group(1).strip()
                dev = re.match(r"Device: (\S+)", line)
                if dev and dev.group(1) == name:
                    return f"macos:{current}" if current else "macos"
    return None


def _ethtool(name: str) -> Dict[str, Any]:
    if not have("ethtool"):
        return {"state": "unavailable", "error": "ethtool not installed"}
    result = run_cmd(["ethtool", name], timeout=8)
    if not result["ok"]:
        state = classify_failure(result)
        return {"state": state, "error": result.get("error")}
    data: Dict[str, Any] = {"state": "detected"}
    for line in result["stdout"].splitlines():
        line = line.strip()
        if line.startswith("Speed:"):
            match = re.search(r"([\d.]+)\s*Mb/s", line)
            if match:
                data["mbps"] = int(float(match.group(1)))
        elif line.startswith("Duplex:"):
            data["duplex"] = line.split(":", 1)[1].strip()
        elif line.startswith("Link detected:"):
            data["link_up"] = line.split(":", 1)[1].strip().lower() == "yes"
        elif line.startswith("Supported link modes:"):
            modes = re.findall(r"(\d+)base", line)
            if modes:
                data["supported_mbps"] = sorted({int(m) for m in modes})
        elif line.startswith("Wake-on:"):
            data["wake_on_lan"] = line.split(":", 1)[1].strip()
    return data


def _gateway() -> Optional[str]:
    result = run_cmd(["ip", "route", "show", "default"])
    if result["ok"]:
        match = re.search(r"default via (\S+)", result["stdout"])
        if match:
            return match.group(1)
    text = read_text("/proc/net/route") or ""
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 3 and fields[1] == "00000000":
            hex_ip = fields[2]
            octets = [str(int(hex_ip[i:i + 2], 16)) for i in (6, 4, 2, 0)]
            return ".".join(octets)
    return None


def _dns() -> Dict[str, Any]:
    servers: List[str] = []
    text = read_text("/etc/resolv.conf") or ""
    for line in text.splitlines():
        if line.strip().startswith("nameserver"):
            parts = line.split()
            if len(parts) > 1:
                servers.append(parts[1])
    return {"servers": servers, "state": "detected" if text else "unknown"}


def _listening_ports() -> Dict[str, Any]:
    used: Dict[int, str] = {}
    try:
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            text = read_text(table) or ""
            for line in text.splitlines()[1:]:
                fields = line.split()
                if len(fields) < 4 or fields[3] != "0A":
                    continue
                port = int(fields[1].split(":")[1], 16)
                used[port] = table
    except (ValueError, IndexError):
        pass
    return {"used_ports": sorted(used), "state": "detected" if used else "unknown"}


def _listen_commands() -> Dict[str, Any]:
    if have("ss"):
        result = run_cmd(["ss", "-H", "-tuln"])
        if result["ok"]:
            return {"state": "detected", "raw": result["stdout"]}
    if have("netstat"):
        result = run_cmd(["netstat", "-tuln"])
        if result["ok"]:
            return {"state": "detected", "raw": result["stdout"]}
    return {"state": "unavailable"}


def _wifi(name: str) -> Dict[str, Any]:
    if not Path(f"/sys/class/net/{name}/wireless").exists():
        if platform.system() == "Darwin" and name.startswith(("en", "ap")):
            return {"state": "unknown"}  # cannot distinguish WiFi from Ethernet reliably
        return {"state": "not_applicable"}
    result: Dict[str, Any] = {"state": "detected", "wireless": True}
    if have("iw"):
        res = run_cmd(["iw", "dev", name, "link"], timeout=8)
        if res["ok"]:
            ssid = re.search(r"SSID:\s*(.+)", res["stdout"])
            bitrate = re.search(r"bitrate:\s*([\d.]+)\s*MBit/s", res["stdout"])
            signal = re.search(r"signal:\s*(-?\d+)\s*dBm", res["stdout"])
            if ssid:
                result["ssid"] = ssid.group(1).strip()
            if bitrate:
                result["mbps"] = int(float(bitrate.group(1)))
            if signal:
                result["signal_dbm"] = int(signal.group(1))
    return result


def _is_macos() -> bool:
    return platform.system() == "Darwin"


def _ip_json_macos() -> Optional[List[Dict[str, Any]]]:
    """Enumerate interfaces via networksetup/ifconfig on macOS (read-only)."""
    names: List[str] = []
    listed = run_cmd(["networksetup", "-listallhardwareports"], timeout=10)
    if listed["ok"]:
        names = re.findall(r"Device: (\S+)", listed["stdout"])
    if not names:
        ifc = run_cmd(["ifconfig", "-a"], timeout=10)
        if not ifc["ok"]:
            return None
        return _parse_ifconfig(ifc["stdout"])
    items: List[Dict[str, Any]] = []
    for name in names:
        info = run_cmd(["ifconfig", name], timeout=5)
        if not info["ok"]:
            continue
        item: Dict[str, Any] = {"ifname": name, "addr_info": []}
        operstate = "UP"
        for line in info["stdout"].splitlines():
            stripped = line.strip()
            if stripped.startswith("status:"):
                operstate = "UP" if stripped.split(":", 1)[1].strip() == "active" else "DOWN"
            inet = re.match(r"inet (\d+\.\d+\.\d+\.\d+)", stripped)
            if inet:
                item["addr_info"].append({
                    "family": "inet", "local": inet.group(1),
                    "scope": "global", "dynamic": False,
                })
            ether = re.match(r"ether ([0-9a-f:]+)", stripped)
            if ether:
                item["address"] = ether.group(1)
        item["operstate"] = operstate
        items.append(item)
    return items


def detect_storage_network() -> Dict[str, Any]:
    probes: List[Dict[str, Any]] = []
    interfaces: List[Dict[str, Any]] = []
    raw, error = _interfaces_ip_json()
    if raw is None and _is_macos():
        raw = _ip_json_macos()
        probes.append(probe_record("ifconfig", "detected" if raw else "failed",
                                   "networksetup/ifconfig", error=error))
    elif raw is None:
        probes.append(probe_record("ip-addr", "failed", "ip -j addr", error=error))
        if have("ifconfig"):
            res = run_cmd(["ifconfig", "-a"])
            probes.append(probe_record("ifconfig", "detected" if res["ok"] else classify_failure(res)))
            if res["ok"]:
                raw = _parse_ifconfig(res["stdout"])
    else:
        probes.append(probe_record("ip-addr", "detected", "ip -j addr"))

    for item in raw or []:
        name = item.get("ifname")
        if not name or name == "lo":
            continue
        addrs = []
        for addr in item.get("addr_info") or []:
            addrs.append({
                "family": addr.get("family"),
                "address": addr.get("local"),
                "prefixlen": addr.get("prefixlen"),
                "scope": addr.get("scope"),
                "dynamic": addr.get("dynamic", False),
            })
        mac = (item.get("address") or "").lower() or None
        operstate = item.get("operstate")
        speed = _link_speed(name)
        eth = _ethtool(name) if operstate != "DOWN" or True else {"state": "unknown"}
        wifi = _wifi(name)
        ipv4 = next((a["address"] for a in addrs if a["family"] == "inet"), None)
        mbps = speed.get("mbps") or eth.get("mbps")
        interfaces.append({
            "name": name,
            "mac": mac,
            "operstate": operstate,
            "mtu": item.get("mtu"),
            "addresses": addrs,
            "ipv4": ipv4,
            "dhcp": any(a.get("dynamic") for a in addrs),
            "link_speed_mbps": mbps,
            "link_speed_state": speed.get("state") if mbps is None else "detected",
            "supported_speeds_mbps": eth.get("supported_mbps"),
            "duplex": eth.get("duplex"),
            "driver": _driver(name),
            "virtual": _is_virtual(name, item),
            "wifi": wifi,
            "ethtool": eth,
            "state": "detected",
        })

    gateway = _gateway()
    dns = _dns()
    listening = _listening_ports()
    listen_cmd = _listen_commands()

    wired = [i for i in interfaces if not i.get("virtual") and not i["wifi"].get("wireless")]
    max_speed = max([i["link_speed_mbps"] or 0 for i in wired] + [0])
    link_class = _link_class(max_speed)

    return {
        "interfaces": interfaces,
        "gateway": gateway,
        "dns": dns,
        "wired_link_class": link_class,
        "wired_max_mbps": max_speed or None,
        "used_ports": listening.get("used_ports", []),
        "listen_snapshot": listen_cmd,
        "states": {
            "interfaces": evidence("detected" if interfaces else "unknown", "ip"),
            "link_speed": evidence(
                "detected" if max_speed else "unknown",
                "sysfs/ethtool",
            ),
            "ports": evidence(listening.get("state", "unknown"), "procfs"),
        },
        "probes": probes,
    }


def _is_virtual(name: str, item: Dict[str, Any]) -> bool:
    if name.startswith(("docker", "veth", "br-", "virbr", "vmnet", "tun", "tap", "wg", "tailscale",
                        "gif", "stf", "awdl", "llw", "utun", "vmenet", "bridge", "anpi", "ap1")):
        return True
    link = Path(f"/sys/class/net/{name}")
    if (link / "device").exists():
        return False
    if (link / "wireless").exists():
        return False
    return platform.system() == "Linux"


def _link_class(mbps: int) -> str:
    if mbps >= 10000:
        return "10gbe"
    if mbps >= 2500:
        return "2.5gbe"
    if mbps >= 1000:
        return "1gbe"
    if mbps > 0:
        return "sub-1gbe"
    return "unknown"


def _parse_ifconfig(text: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in text.splitlines():
        match = re.match(r"^(\S+): flags=", line)
        if match:
            current = {"ifname": match.group(1), "addr_info": [], "operstate": "UP"}
            items.append(current)
            continue
        if current is None:
            continue
        inet = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", line)
        if inet:
            current["addr_info"].append({"family": "inet", "local": inet.group(1)})
        mac = re.search(r"ether ([0-9a-f:]+)", line)
        if mac:
            current["address"] = mac.group(1)
    return items
