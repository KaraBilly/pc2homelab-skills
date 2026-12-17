"""System assessment: recommend an OS/architecture from inventory + requirements.

Design constraints from the PRD:
  * Never default to Unraid; score every profile and justify.
  * Explain why other systems were rejected.
  * Return structured risk, upgrade and cost info.
  * Pure function of (inventory, requirements, configs) so it is testable.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import simplyaml
from .util import skill_root


REQUIREMENT_KEYS = (
    "photo_management",
    "docker_apps",
    "virtual_machines",
    "files_sharing",
    "remote_access",
    "mcp_runtime",
    "existing_data_must_be_preserved",
    "budget_sensitive",
    "admin_expertise",  # novice | comfortable | expert
    "max_downtime_hours",
)

# Defaults for anything the caller leaves out. These live here rather than in
# generate_plan.py because assess() is the module that claims to be a pure,
# independently testable function: a caller that passed {} used to get None
# for every flag, so nothing was ever rejected and Unraid looked viable.
REQUIREMENT_DEFAULTS = {
    "photo_management": True,
    "files_sharing": True,
    "docker_apps": True,
    "virtual_machines": False,
    "remote_access": True,
    "mcp_runtime": False,
    "existing_data_must_be_preserved": True,
    "budget_sensitive": False,
    "admin_expertise": "comfortable",
    "max_downtime_hours": 4,
}


def _load_config(name: str) -> Dict[str, Any]:
    return simplyaml.load(skill_root() / "configs" / name)


def _bands(value: Optional[float], bands: List[Dict[str, Any]], label: str) -> Dict[str, Any]:
    """Classify a numeric value against a config band list."""
    if value is None:
        return {"id": "unknown", "score": 0, "label": label, "value": None}
    for band in bands:
        when = band.get("when", "")
        if _eval_band(when, value):
            return {
                "id": band.get("id"),
                "score": band.get("score", 0),
                "label": label,
                "value": value,
                "note": band.get("note"),
            }
    return {"id": "unknown", "score": 0, "label": label, "value": value}


def _eval_band(expr: str, value: float) -> bool:
    """Evaluate the simple comparison forms used in configs.

    Supported: "<var> < N", "<var> <= N", "N <= <var> < M", "<var> >= N".
    `threads` and `total_gb` are the only variable names.
    """
    expr = expr.replace("<=", " <= ").replace(">=", " >= ")
    expr = expr.replace("<", " < ").replace(">", " > ")
    tokens = [tok for tok in expr.split() if tok]
    variables = {"threads", "total_gb", "x"}
    try:
        if len(tokens) == 3:
            left, op, right = tokens
            if left in variables:
                return _compare(value, op, float(right))
            if right in variables:
                return _compare(float(left), op, value)
            return False
        if len(tokens) == 5:
            low, op1, mid, op2, high = tokens
            if mid not in variables:
                return False
            return _compare(float(low), op1, value) and _compare(value, op2, float(high))
        if len(tokens) == 2:
            op, right = tokens
            return _compare(value, op, float(right))
    except ValueError:
        return False
    return False


def _compare(left: float, op: str, right: float) -> bool:
    return {
        "<": left < right,
        "<=": left <= right,
        ">": left > right,
        ">=": left >= right,
        "==": left == right,
    }.get(op, False)


def _usable_data_disks(inventory: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Disks that may become data disks: not boot, not protected, not tiny.

    `data_risk: unknown` is deliberately excluded. Unknown means a signature
    probe failed or was inconclusive; the skill's first safety rule is that
    missing information is never treated as "no data". A disk only becomes a
    target after a probe positively proved it holds nothing.
    """
    disks = []
    for disk in inventory.get("disks", []):
        if disk.get("boot_disk"):
            continue
        if disk.get("data_risk") != "safe_to_use":
            continue
        size = disk.get("size_bytes") or 0
        if size < 32 * 10 ** 9:
            continue
        disks.append(disk)
    return disks


def _raw_storage_tb(disks: List[Dict[str, Any]]) -> float:
    return sum((d.get("size_bytes") or 0) for d in disks) / 1e12


def _estimate_power(inventory: Dict[str, Any], hw_cfg: Dict[str, Any]) -> Dict[str, Any]:
    pw = hw_cfg.get("power_watts", {})
    cpu = inventory.get("cpu") or {}
    threads = cpu.get("threads") or 4
    hdds = sum(1 for d in inventory.get("disks", []) if d.get("media_type") == "hdd")
    ssds = sum(1 for d in inventory.get("disks", []) if d.get("media_type") == "ssd")
    watts = (
        pw.get("base_motherboard", 12)
        + threads * pw.get("idle_per_cpu_thread", 2)
        + hdds * pw.get("idle_per_hdd", 5)
        + ssds * pw.get("idle_per_ssd", 1)
    )
    kwh_month = watts * 24 * 30 / 1000
    return {
        "estimated_idle_watts": round(watts, 1),
        "kwh_per_month": round(kwh_month, 1),
        "kwh_per_year": round(kwh_month * 12, 1),
        "basis": "coarse planning estimate from CPU thread count and drive count",
        "state": "estimate",
    }


def _reject_reasons(profile: Dict[str, Any], inventory: Dict[str, Any],
                    req: Dict[str, Any], data_disks: List[Dict[str, Any]],
                    ram_gb: Optional[float]) -> List[str]:
    reasons: List[str] = []
    pid = profile.get("id")
    raw_tb = _raw_storage_tb(data_disks)
    if ram_gb is not None and ram_gb < profile.get("min_ram_gb", 0):
        reasons.append(f"needs at least {profile.get('min_ram_gb')} GB RAM, host has {ram_gb:g} GB")
    if pid == "truenas-scale":
        if ram_gb is not None and raw_tb > 0:
            needed = 2 + raw_tb * 1.0
            if ram_gb < needed:
                reasons.append(
                    f"ZFS wants ~{needed:.0f} GB RAM for {raw_tb:.1f} TB raw; host has {ram_gb:g} GB"
                )
        sizes = sorted({(d.get("size_bytes") or 0) for d in data_disks})
        if len(sizes) > 1 and len(data_disks) >= 3:
            reasons.append("mixed drive sizes waste capacity in ZFS vdevs")
        if req.get("virtual_machines"):
            pass  # TrueNAS supports VMs
    if pid == "unraid":
        if req.get("budget_sensitive"):
            reasons.append("paid license (trial available) and requires a dedicated USB boot stick")
        if len(data_disks) < 2:
            reasons.append("array needs at least a data disk plus a parity disk")
    if pid == "truenas-scale":
        if req.get("mcp_runtime"):
            reasons.append(
                "SCALE's app model is ix-applications; running arbitrary Compose/MCP "
                "stacks is not the supported deployment path"
            )
        if not req.get("zfs_priority"):
            reasons.append("ZFS-first design adds RAM cost and capacity rigidity unless ZFS is a goal")
    if pid == "zimaos":
        if req.get("admin_expertise") == "expert":
            reasons.append("less automation/CLI control than a plain Debian/Ubuntu base")
        if req.get("mcp_runtime"):
            reasons.append("small ecosystem; running custom long-lived MCP services is unproven")
    if pid in ("debian", "ubuntu-server"):
        if req.get("admin_expertise") == "novice" and req.get("files_sharing") and not req.get("docker_apps"):
            reasons.append("no built-in web UI for shares; all administration is CLI")
    if pid == "openmediavault":
        if req.get("virtual_machines"):
            reasons.append("VM support is limited; no native hypervisor")
    if profile.get("filesystems") and data_disks:
        if req.get("existing_data_must_be_preserved"):
            reasons.append(
                "cannot guarantee in-place preservation during OS replacement without a migration plan"
            )
    return reasons


def _score_profile(profile: Dict[str, Any], inventory: Dict[str, Any],
                   req: Dict[str, Any], data_disks: List[Dict[str, Any]],
                   cpu_class: Dict[str, Any], ram: Optional[float],
                   rejects: List[str]) -> Dict[str, Any]:
    score = 50.0
    reasons: List[str] = []
    pid = profile.get("id")
    if rejects:
        score -= 40
    if req.get("photo_management"):
        if pid in ("unraid", "openmediavault", "debian", "ubuntu-server", "truenas-scale"):
            score += 10
            reasons.append("supports Immich via Docker")
    if req.get("docker_apps"):
        if profile.get("docker"):
            score += 10
            reasons.append("Docker supported")
        if profile.get("compose"):
            score += 5
    if req.get("virtual_machines"):
        if profile.get("vms"):
            score += 8
            reasons.append("supports VMs")
        else:
            score -= 8
    if req.get("mcp_runtime"):
        if profile.get("family") in ("debian-family", "omv"):
            score += 6
            reasons.append("easy to run local MCP/HTTP services")
        elif pid in ("truenas-scale", "zimaos"):
            score -= 6
    if req.get("files_sharing"):
        if profile.get("family") in ("unraid", "omv", "zimaos", "truenas"):
            score += 8
            reasons.append("built-in share management")
        else:
            score += 2
    if req.get("remote_access"):
        score += 3 if profile.get("docker") else 0
    expertise = req.get("admin_expertise", "comfortable")
    if expertise == "novice":
        if profile.get("family") in ("unraid", "omv", "zimaos"):
            score += 12
            reasons.append("web UI lowers operational burden")
        elif profile.get("automation_confidence") == "high":
            score -= 4
    elif expertise == "expert":
        if profile.get("automation_confidence") == "high":
            score += 12
            reasons.append("fully scriptable, best fit for automation")
        elif profile.get("automation_confidence") == "low":
            score -= 6
    if req.get("budget_sensitive"):
        if profile.get("license_cost_usd") == "0":
            score += 6
            reasons.append("no license cost")
        else:
            score -= 12
    if req.get("zfs_priority"):
        if profile.get("id") == "truenas-scale":
            score += 15
            reasons.append("best-in-class ZFS management")
        if profile.get("family") == "debian-family":
            score -= 3
    if cpu_class.get("score", 0) >= 3:
        if pid in ("truenas-scale", "unraid"):
            score += 3
    if ram is not None:
        if profile.get("id") == "truenas-scale" and ram >= 32:
            score += 4
    if len(data_disks) >= 3:
        if profile.get("mixed_disk_sizes"):
            score += 5
        if profile.get("parity"):
            score += 3
        if pid == "truenas-scale":
            score -= 2  # equal-size requirement costs capacity
    if len(data_disks) == 2:
        if pid in ("openmediavault", "debian", "ubuntu-server"):
            score += 4
        if pid == "unraid":
            score -= 2
    if profile.get("automation_confidence") == "high":
        score += 5
        reasons.append("can be automated end-to-end with Ansible")
    elif profile.get("automation_confidence") == "medium":
        score += 1
        reasons.append("partly automatable; UI steps remain")
    else:
        reasons.append("installation and configuration require manual UI steps")
    # Cost estimate
    cost = profile.get("license_cost_usd", "0")
    if profile.get("os_disk_requirement", "").startswith("dedicated"):
        reasons.append(f"requires {profile.get('os_disk_requirement')}")
    return {
        "profile_id": pid,
        "name": profile.get("name"),
        "score": round(max(0.0, min(100.0, score)), 1),
        "reasons": reasons,
        "rejects": rejects,
        "license_cost_usd": cost,
        "install_modes": profile.get("install_modes"),
        "automation_confidence": profile.get("automation_confidence"),
        "skill_adapter": profile.get("skill_adapter"),
        "caveats": profile.get("caveats", []),
        "os_disk_requirement": profile.get("os_disk_requirement"),
        "min_ram_gb": profile.get("min_ram_gb"),
        "docs_url": profile.get("docs_url"),
    }


def assess(inventory: Dict[str, Any], requirements: Dict[str, Any]) -> Dict[str, Any]:
    hw = _load_config("hardware_profiles.yaml")
    profiles = _load_config("os_profiles.yaml").get("profiles", [])
    req = {key: requirements.get(key, REQUIREMENT_DEFAULTS.get(key))
           for key in REQUIREMENT_KEYS}
    # Requirement files may legitimately contain `key:` with no value, which
    # parses as None; treat that as "not answered" too.
    for key in REQUIREMENT_KEYS:
        if req[key] is None:
            req[key] = REQUIREMENT_DEFAULTS.get(key)
    req["zfs_priority"] = bool(requirements.get("zfs_priority"))

    cpu = inventory.get("cpu") or {}
    ram = (inventory.get("memory") or {}).get("total_gb")
    data_disks = _usable_data_disks(inventory)
    cpu_class = _bands(cpu.get("threads"), hw.get("cpu_classes", []), "cpu")
    ram_class = _bands(ram, hw.get("ram_classes", []), "ram")
    net = inventory.get("network") or {}

    candidates: List[Dict[str, Any]] = []
    for profile in profiles:
        rejects = _reject_reasons(profile, inventory, req, data_disks, ram)
        candidates.append(_score_profile(profile, inventory, req, data_disks,
                                         cpu_class, ram, rejects))
    # Sort by (no rejects first, then score)
    candidates.sort(key=lambda c: (len(c["rejects"]) > 0, -c["score"]))
    recommended = candidates[0]
    alternatives = candidates[1:4]

    risks = _compat_risks(inventory, recommended, data_disks, ram)
    upgrades = _upgrade_advice(inventory, req, data_disks, ram, net)
    power = _estimate_power(inventory, hw)
    storage = _storage_recommendation(data_disks, recommended["profile_id"], req)

    return {
        "determined_by": {
            "requirements": req,
            "hardware_classes": {"cpu": cpu_class, "ram": ram_class},
            "usable_data_disks": [
                {
                    "name": d.get("name"),
                    "serial": d.get("serial"),
                    "size_bytes": d.get("size_bytes"),
                    "media_type": d.get("media_type"),
                    "data_risk": d.get("data_risk"),
                }
                for d in data_disks
            ],
            "raw_storage_tb": round(_raw_storage_tb(data_disks), 2),
        },
        "recommendations": candidates,
        "recommended": recommended,
        "alternatives": alternatives,
        "storage_recommendation": storage,
        "compatibility_risks": risks,
        "upgrade_advice": upgrades,
        "power_estimate": power,
        "confidence": _confidence(inventory),
        "disclaimers": [
            "Scores are planning heuristics, not benchmarks.",
            "OS installation is assisted, not unattended: the agent cannot press BIOS keys or insert USB media.",
            "RAID/parity is redundancy, not backup.",
            "Verify every image tag and price against upstream before acting.",
        ],
    }


def _compat_risks(inventory: Dict[str, Any], rec: Dict[str, Any],
                  data_disks: List[Dict[str, Any]], ram: Optional[float]) -> List[Dict[str, Any]]:
    risks: List[Dict[str, Any]] = []
    if not data_disks:
        risks.append({
            "code": "no-data-disks",
            "severity": "high",
            "message": "No non-boot disk is available as a data disk; the host can only hold an OS.",
        })
    if not inventory.get("boot", {}).get("firmware"):
        risks.append({
            "code": "boot-mode-unknown",
            "severity": "medium",
            "message": "Firmware mode (BIOS/UEFI) could not be determined.",
        })
    if inventory.get("boot", {}).get("firmware") == "bios" and rec["profile_id"] in ("truenas-scale",):
        risks.append({
            "code": "legacy-bios",
            "severity": "medium",
            "message": "Legacy BIOS boot: some modern NAS installers expect UEFI. Check firmware setup.",
        })
    secure = (inventory.get("boot", {}).get("secure_boot") or {}).get("enabled")
    if secure is True:
        risks.append({
            "code": "secure-boot-enabled",
            "severity": "low",
            "message": "Secure Boot is on; Debian/Ubuntu are signed but some bootable tools are not.",
        })
    link = (inventory.get("network") or {}).get("wired_link_class")
    if link in ("sub-1gbe", "unknown"):
        risks.append({
            "code": "slow-network",
            "severity": "medium",
            "message": f"Wired link is {link}; large backups and photo uploads will be slow.",
        })
    for disk in inventory.get("disks", []):
        smart = disk.get("smart") or {}
        if smart.get("state") == "detected" and smart.get("health_passed") is False:
            risks.append({
                "code": "smart-failing-disk",
                "severity": "critical",
                "disk": disk.get("name"),
                "message": f"{disk.get('name')} reports SMART failure; do not add it to a new pool.",
            })
        if smart.get("state") in ("unknown", "failed", "permission"):
            risks.append({
                "code": "smart-unverified",
                "severity": "medium",
                "disk": disk.get("name"),
                "message": f"SMART health for {disk.get('name')} is {smart.get('state')}; verify before trusting it.",
            })
    if ram is not None and ram < 16:
        risks.append({
            "code": "low-ram",
            "severity": "medium",
            "message": f"{ram:g} GB RAM is tight for Immich + PostgreSQL + ZFS at once.",
        })
    if not inventory.get("docker", {}).get("installed"):
        risks.append({
            "code": "docker-missing",
            "severity": "info",
            "message": "Docker is not installed on the current OS; the deployment phase installs it.",
        })
    return risks


def _upgrade_advice(inventory: Dict[str, Any], req: Dict[str, Any],
                    data_disks: List[Dict[str, Any]], ram: Optional[float],
                    net: Dict[str, Any]) -> List[Dict[str, Any]]:
    advice: List[Dict[str, Any]] = []
    if ram is not None and ram < 32 and (req.get("photo_management") or req.get("virtual_machines")):
        advice.append({
            "item": "memory",
            "priority": "high",
            "detail": "32-64 GB makes Immich machine learning, PostgreSQL, and snapshots comfortable.",
            "estimated_cost_usd": "80-200",
        })
    if (net.get("wired_link_class") or "unknown") in ("1gbe", "sub-1gbe", "unknown"):
        advice.append({
            "item": "network",
            "priority": "medium",
            "detail": "2.5GbE NIC or switch speeds up large photo/video transfers.",
            "estimated_cost_usd": "30-120",
        })
    if len(data_disks) < 2:
        advice.append({
            "item": "storage",
            "priority": "high",
            "detail": "Add at least one more drive: real redundancy needs 2+ data disks.",
            "estimated_cost_usd": "varies",
        })
    if inventory.get("boot", {}).get("firmware") == "bios":
        advice.append({
            "item": "firmware",
            "priority": "low",
            "detail": "Update BIOS and check whether UEFI boot is available.",
            "estimated_cost_usd": "0",
        })
    hdds = [d for d in inventory.get("disks", []) if d.get("media_type") == "hdd"]
    if len(hdds) >= 2 and not any("nvme" in (d.get("transport") or "") for d in inventory.get("disks", [])):
        advice.append({
            "item": "cache",
            "priority": "low",
            "detail": "An NVMe SSD as Docker/app storage removes HDD seek latency from services.",
            "estimated_cost_usd": "50-120",
        })
    return advice


def _storage_recommendation(data_disks: List[Dict[str, Any]], os_id: str,
                            req: Dict[str, Any]) -> Dict[str, Any]:
    sizes = sorted([d.get("size_bytes") or 0 for d in data_disks])
    if not data_disks:
        return {
            "layout": "none",
            "filesystem": "none",
            "disk_count": 0,
            "equal_sizes": None,
            "raw_capacity_bytes": 0,
            "theoretical_capacity_bytes": 0,
            "capacity_factor": 0,
            "parity_disks": 0,
            "snapshots": False,
            "notes": ["No data disks available."],
        }
    count = len(data_disks)
    equal = len(set(sizes)) == 1
    if count == 1:
        layout, fs, factor = "single-disk", "ext4", 0.95
    elif count == 2:
        if os_id in ("unraid",):
            layout, fs, factor = "unraid-array", "xfs", 0.85
        elif req.get("snapshots") or req.get("photo_management"):
            layout, fs, factor = "btrfs-raid1", "btrfs", 0.45
        else:
            layout, fs, factor = "mdadm-raid1", "ext4", 0.45
    else:
        if os_id in ("unraid",):
            layout, fs, factor = "unraid-array", "xfs", 0.85
        elif os_id in ("truenas-scale", "debian", "ubuntu-server") and equal:
            layout, fs = ("zfs-raidz1", "zfs") if count == 3 else ("zfs-raidz2", "zfs")
            factor = 0.72 if count == 3 else 0.62
        elif not equal:
            layout, fs, factor = "mergerfs-snapraid", "ext4", 0.90
        else:
            layout, fs, factor = "mdadm-raid5", "xfs", 0.70
    raw = sum(sizes)
    return {
        "layout": layout,
        "filesystem": fs,
        "disk_count": count,
        "equal_sizes": equal,
        "raw_capacity_bytes": raw,
        "theoretical_capacity_bytes": int(raw * factor),
        "capacity_factor": factor,
        "parity_disks": 1 if layout in ("mdadm-raid5", "zfs-raidz1", "unraid-array", "mergerfs-snapraid") else (
            2 if layout == "zfs-raidz2" else 0
        ),
        "snapshots": fs in ("btrfs", "zfs"),
        "notes": [
            "Capacity is theoretical; leave 10% free and expect parity overhead.",
            "A parity disk must be at least as large as the largest data disk.",
            "This is redundancy only. Plan a separate backup tier.",
        ],
    }


def _confidence(inventory: Dict[str, Any]) -> Dict[str, Any]:
    states = inventory.get("states") or {}
    low = [name for name, ev in states.items() if ev.get("state") in ("failed", "unknown")]
    if not low:
        return {"level": "high", "unknowns": []}
    if len(low) <= 2:
        return {"level": "medium", "unknowns": low}
    return {"level": "low", "unknowns": low}


def render_markdown(assessment: Dict[str, Any]) -> str:
    rec = assessment["recommended"]
    lines = [
        "# HomeLab System Assessment",
        "",
        f"**Recommended OS:** {rec['name']} (score {rec['score']}/100)",
        "",
        "## Why",
    ]
    for reason in rec["reasons"]:
        lines.append(f"- {reason}")
    if rec["rejects"]:
        lines.append("")
        lines.append("## Blockers")
        for reason in rec["rejects"]:
            lines.append(f"- {reason}")
    lines.append("")
    lines.append("## Alternatives")
    for alt in assessment["alternatives"]:
        verdict = "viable" if not alt["rejects"] else "; ".join(alt["rejects"])
        lines.append(f"- **{alt['name']}** ({alt['score']}/100): {verdict}")
    storage = assessment["storage_recommendation"]
    lines.append("")
    lines.append("## Storage Plan")
    lines.append(
        f"- Layout: {storage.get('layout')} on {storage.get('filesystem')} "
        f"({storage.get('disk_count')} disks, {storage.get('parity_disks')} parity)"
    )
    lines.append(
        f"- Usable capacity: {storage.get('theoretical_capacity_bytes', 0) / 1e12:.1f} TB theoretical"
    )
    for note in storage.get("notes", []):
        lines.append(f"- Note: {note}")
    risks = assessment["compatibility_risks"]
    lines.append("")
    lines.append("## Compatibility Risks")
    for risk in risks:
        lines.append(f"- [{risk['severity']}] {risk['message']}")
    advice = assessment["upgrade_advice"]
    if advice:
        lines.append("")
        lines.append("## Upgrade Advice")
        for item in advice:
            lines.append(
                f"- {item['item']} ({item['priority']}): {item['detail']} "
                f"(~${item['estimated_cost_usd']})"
            )
    power = assessment["power_estimate"]
    lines.append("")
    lines.append("## Power")
    lines.append(
        f"- ~{power['estimated_idle_watts']} W idle, {power['kwh_per_month']} kWh/month "
        f"({power['basis']})"
    )
    return "\n".join(lines)
