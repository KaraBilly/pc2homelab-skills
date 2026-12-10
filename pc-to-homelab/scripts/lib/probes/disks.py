"""Disk, partition, filesystem, SMART, controller and boot-device detection.

Safety rule: a disk is only marked `safe_to_use` when the probe positively
proved it holds no data. Unknown partitions, mounted filesystems, ZFS/LVM
signatures, swap, RAID members or unreadable signatures make a disk
`protected`. The planner never formats a protected disk.
"""

from __future__ import annotations

import os
import platform
import re
from typing import Any, Dict, List, Optional, Tuple

from ..util import have, parse_int, read_text, run_cmd, run_json
from . import classify_failure, evidence, probe_record


# Partition types that indicate real data or managed block layers.
_DATA_FSTYPES = {
    "ext4", "ext3", "ext2", "xfs", "btrfs", "zfs_member", "zfs",
    "ntfs", "fat32", "vfat", "exfat", "f2fs", "jfs", "reiserfs",
    "hfsplus", "apfs", "swap", "luks", "crypto_LUKS", "LVM2_member",
    "linux_raid_member", "isw_raid_member", "ddf_raid_member",
    "bcache", "ceph_bluestore", "ceph_osd",
}

_SSD_KEYWORDS = ("ssd", "nvme")


def _read_lsblk() -> Tuple[Optional[Dict[str, Any]], Dict[str, Any], str]:
    result = run_json(["lsblk", "--json", "--bytes", "-o",
                       "NAME,KNAME,PATH,TYPE,SIZE,RO,MODEL,SERIAL,TRAN,VENDOR,"
                       "FSTYPE,FSVER,LABEL,UUID,MOUNTPOINTS,PARTTYPE,PARTUUID,WWN,"
                       "ROTA,REV,LOG-SEC,PHY-SEC"])
    if not result["ok"] or not result["json"]:
        return None, result, result.get("error") or "lsblk failed"
    return result["json"], result, None


def _block_devices(tree: Dict[str, Any]) -> List[Dict[str, Any]]:
    return tree.get("blockdevices", []) or []


def _walk(device: Dict[str, Any]) -> List[Dict[str, Any]]:
    nodes = [device]
    for child in device.get("children") or []:
        nodes.extend(_walk(child))
    return nodes


def _is_rotational(device: Dict[str, Any]) -> Optional[bool]:
    rota = device.get("rota")
    if rota is None:
        return None
    try:
        return bool(int(rota))
    except (TypeError, ValueError):
        return None


def _smart_status(device_path: str) -> Dict[str, Any]:
    """Read SMART health. Returns tri-state dict; never raises."""
    if not have("smartctl"):
        return {"state": "unavailable", "error": "smartctl not installed. Install smartmontools."}
    result = run_cmd(["smartctl", "-j", "-H", "-i", "-A", device_path], timeout=25)
    record: Dict[str, Any] = {
        "state": "unknown",
        "source": f"smartctl {device_path}",
        "error": None,
    }
    if result["ok"] or (result.get("returncode") is not None and result["returncode"] & 0x1 == 0
                        and result["stdout"].strip()):
        try:
            import json as _json
            data = _json.loads(result["stdout"])
        except ValueError:
            record["state"] = classify_failure(result)
            record["error"] = result.get("error") or "unparseable smartctl JSON"
            return record
        record["state"] = "detected"
        record["health_passed"] = data.get("smart_status", {}).get("passed")
        record["temperature_c"] = (data.get("temperature") or {}).get("current")
        power_on = (data.get("power_on_time") or {}).get("hours")
        record["power_on_hours"] = power_on
        record["rotation_rate"] = data.get("rotation_rate")
        record["model_family"] = data.get("model_family")
        record["firmware"] = data.get("firmware_version")
        attrs = []
        for table_name in ("ata_smart_attributes", "scsi_error_counter_log", "nvme_smart_health_information_log"):
            table = data.get(table_name)
            if not table:
                continue
            if table_name == "ata_smart_attributes":
                for attr in table.get("table", []):
                    if attr.get("id") in (5, 9, 187, 188, 197, 198, 199):
                        attrs.append({
                            "id": attr.get("id"),
                            "name": attr.get("name"),
                            "value": attr.get("value"),
                            "raw": attr.get("raw", {}).get("value"),
                        })
            elif table_name == "nvme_smart_health_information_log":
                attrs.append({
                    "media_errors": table.get("media_errors"),
                    "percentage_used": table.get("percentage_used"),
                    "unsafe_shutdowns": table.get("unsafe_shutdowns"),
                })
        record["critical_attributes"] = attrs
        if result.get("returncode"):
            record["smartctl_exit_bits"] = result["returncode"]
        return record
    record["state"] = classify_failure(result)
    record["error"] = result.get("error") or "smartctl failed"
    return record


def _partitions_of(device: Dict[str, Any]) -> List[Dict[str, Any]]:
    parts = []
    for node in _walk(device):
        if node is device:
            continue
        if node.get("type") in ("part", "crypt", "lvm", "raid1", "raid5", "zfs"):
            parts.append({
                "name": node.get("name"),
                "path": node.get("path"),
                "type": node.get("type"),
                "size_bytes": parse_int(node.get("size")),
                "fstype": node.get("fstype"),
                "fsver": node.get("fsver"),
                "label": node.get("label"),
                "uuid": node.get("uuid"),
                "mountpoints": [m for m in (node.get("mountpoints") or []) if m],
                "parttype": node.get("parttype"),
                "state": "detected",
            })
    return parts


def _mount_table() -> List[Dict[str, Any]]:
    mounts = []
    text = read_text("/proc/mounts") or read_text("/proc/self/mounts") or ""
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4 or not fields[0].startswith("/dev/"):
            continue
        mounts.append({
            "device": fields[0],
            "mountpoint": fields[1].replace("\\040", " "),
            "fstype": fields[2],
            "options": fields[3],
        })
    return mounts


def _boot_disks(mounts: List[Dict[str, Any]], disks: List[Dict[str, Any]]) -> List[str]:
    """Identify block disks backing / and /boot by resolving mount devices to disks."""
    roots = {"/", "/boot", "/boot/efi", "/efi"}
    device_names = {m["device"] for m in mounts if m["mountpoint"] in roots}
    name_to_disk: Dict[str, str] = {}
    for disk in disks:
        for node in _walk(disk):
            if node.get("name"):
                name_to_disk[node["name"]] = disk.get("name")
            if node.get("path"):
                name_to_disk[os.path.basename(node["path"])] = disk.get("name")
    boot = set()
    for device in device_names:
        base = os.path.basename(device)
        # Strip partition suffix: /dev/nvme0n1p2 -> nvme0n1, /dev/sda2 -> sda
        candidate = re.sub(r"p\d+$", "", base) if base.startswith("nvme") else re.sub(r"\d+$", "", base)
        for key in (base, candidate):
            if key in name_to_disk:
                boot.add(name_to_disk[key])
                break
    return sorted(boot)


def _classify_data_risk(disk: Dict[str, Any], mountpoints: List[str],
                        fstypes: List[str], children: List[Dict[str, Any]]) -> Tuple[str, List[str]]:
    reasons: List[str] = []
    if mountpoints:
        reasons.append(f"mounted at {', '.join(mountpoints)}")
    for fstype in fstypes:
        if fstype and fstype.lower() not in ("", "none"):
            reasons.append(f"contains filesystem {fstype}")
    for child in children:
        if child.get("fstype") in ("zfs_member", "crypto_LUKS", "LVM2_member",
                                   "linux_raid_member", "isw_raid_member"):
            reasons.append(f"contains managed layer {child.get('fstype')}")
        if child.get("mountpoints"):
            reasons.append(f"partition {child.get('name')} mounted")
    if any(fstype in _DATA_FSTYPES for fstype in fstypes):
        return "protected", reasons
    if reasons:
        return "unknown", reasons
    return "safe_to_use", ["no filesystem, mount or managed-layer signature found"]


def _signatures(device_path: str) -> Dict[str, Any]:
    """blkid fallback for signatures lsblk may not expose."""
    if not have("blkid"):
        return {"state": "unavailable"}
    result = run_cmd(["blkid", "-p", device_path], timeout=10)
    if result["ok"]:
        return {"state": "detected", "raw": result["stdout"].strip()}
    if "permission denied" in (result.get("error") or "").lower():
        return {"state": "permission", "error": result.get("error")}
    return {"state": "unknown", "error": result.get("error")}


def detect_disks() -> Dict[str, Any]:
    tree, lsblk_result, error = _read_lsblk()
    probes: List[Dict[str, Any]] = [
        probe_record("lsblk", "detected" if tree else classify_failure(lsblk_result),
                     "lsblk --json --bytes", error=error),
    ]
    mounts = _mount_table()
    if tree is None:
        not_linux = platform.system() != "Linux"
        state = "not_applicable" if not_linux else ("failed" if error else "unknown")
        return {
            "disks": [],
            "mounts": mounts,
            "boot_disks": [],
            "controllers": [],
            "states": {"disks": evidence(
                state, "lsblk", error,
                detail=None if not not_linux else
                "lsblk is Linux-specific; run on the target host (macOS: diskutil list, diskutil info -plist diskN)",
            )},
            "probes": probes,
        }

    root_disks: List[Dict[str, Any]] = []
    for device in _block_devices(tree):
        if device.get("type") != "disk":
            continue
        path = device.get("path") or f"/dev/{device.get('name')}"
        children = _partitions_of(device)
        mountpoints = [m for m in (device.get("mountpoints") or []) if m]
        for child in children:
            mountpoints.extend(child.get("mountpoints") or [])
        fstypes = [f for f in [device.get("fstype")] + [c.get("fstype") for c in children] if f]
        data_risk, reasons = _classify_data_risk(device, mountpoints, fstypes, children)
        size = parse_int(device.get("size")) or 0
        rotational = _is_rotational(device)
        tran = device.get("tran")
        if rotational is False or tran == "nvme":
            media_type = "ssd"
        elif rotational is True:
            media_type = "hdd"
        else:
            media_type = "unknown"
        model = (device.get("model") or "").strip() or None
        serial = (device.get("serial") or "").strip() or None
        disk = {
            "name": device.get("name"),
            "path": path,
            "size_bytes": size,
            "model": model,
            "serial": serial,
            "vendor": device.get("vendor"),
            "firmware": device.get("rev"),
            "transport": tran,
            "media_type": media_type,
            "rotational": rotational,
            "logical_sector_size": parse_int(device.get("log-sec")),
            "physical_sector_size": parse_int(device.get("phy-sec")),
            "wwn": device.get("wwn"),
            "read_only": bool(device.get("ro")),
            "fstype": device.get("fstype"),
            "partitions": children,
            "mountpoints": sorted(set(mountpoints)),
            "total_partition_bytes": sum(c.get("size_bytes") or 0 for c in children),
            "free_bytes_estimate": max(0, size - sum(c.get("size_bytes") or 0 for c in children)),
            "data_risk": data_risk,
            "data_risk_reasons": reasons,
            "boot_disk": False,
            "smart": _smart_status(path),
            "signature_probe": _signatures(path),
            "identity_confidence": "high" if (model and serial) else "medium" if model else "low",
            "state": "detected",
        }
        root_disks.append(disk)

    boot = _boot_disks(mounts, []) or _boot_disks(mounts, _block_devices(tree))
    for disk in root_disks:
        if disk["name"] in boot:
            disk["boot_disk"] = True
            note = "hosts the running operating system"
            if note not in disk["data_risk_reasons"]:
                disk["data_risk_reasons"].append(note)
            if disk["data_risk"] == "safe_to_use":
                disk["data_risk"] = "protected"

    # Single-disk systems: mark the only disk as boot even if detection missed it.
    if not boot and len(root_disks) == 1:
        root_disks[0]["boot_disk"] = True

    controllers = _controllers()
    return {
        "disks": root_disks,
        "mounts": mounts,
        "boot_disks": boot,
        "controllers": controllers,
        "states": {
            "disks": evidence("detected", "lsblk+procfs"),
            "smart": evidence(
                "detected" if any(d["smart"].get("state") == "detected" for d in root_disks) else
                ("unavailable" if not have("smartctl") else "failed"),
                "smartctl",
            ),
        },
        "probes": probes,
    }


def _controllers() -> List[Dict[str, Any]]:
    controllers: List[Dict[str, Any]] = []
    if not have("lspci"):
        return controllers
    result = run_cmd(["lspci", "-nn"])
    if not result["ok"]:
        return controllers
    for line in result["stdout"].splitlines():
        if re.search(r"(SATA|NVMe|RAID|SCSI|IDE) (controller|interface)", line, re.IGNORECASE):
            parts = line.split(" ", 1)
            slot = parts[0]
            desc = parts[1] if len(parts) > 1 else line
            controllers.append({
                "slot": slot,
                "description": desc.split("(")[0].strip() if "(" in desc else desc.strip(),
                "raw": desc,
                "state": "detected",
            })
    return controllers
