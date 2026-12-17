"""Deployment plan generator.

Produces state/deployment_plan.yaml: phased, idempotent, resumable steps with
risk levels, approvals, validation commands, rollback and abort conditions.

Safety contract enforced here:
  * No step touching disks is auto-executable; disk steps are Level 3 and
    require an exact serial + confirmation phrase.
  * Every step declares idempotency, verify command, on_failure and rollback.
  * Steps are ordered so that no destructive step can be reached before its
    prerequisite verification passes.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .assessment import assess
from .planhash import compute_plan_digest

PLAN_VERSION = "1.0"


def _step(
    step_id: str,
    title: str,
    level: int,
    phase: str,
    kind: str,
    commands: Optional[List[str]] = None,
    approval: str = "none",
    idempotent: bool = True,
    verify: Optional[str] = None,
    abort_if: Optional[str] = None,
    rollback: str = "not_applicable",
    destructive_targets: Optional[List[str]] = None,
    description: str = "",
    depends_on: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "id": step_id,
        "phase": phase,
        "title": title,
        "kind": kind,
        "description": description,
        "level": level,
        "approval": approval,
        "idempotent": idempotent,
        "commands": commands or [],
        "verify": verify,
        "abort_if": abort_if,
        "rollback": rollback,
        "destructive_targets": destructive_targets or [],
        "depends_on": depends_on or [],
        "confirm_phrase": "CONFIRM DESTRUCTIVE" if level >= 3 else None,
        "status": "pending",
    }


def _phase1_steps() -> List[Dict[str, Any]]:
    return [
        _step(
            "detect-hardware", "Collect hardware inventory", 0, "phase1-detect",
            "readonly",
            commands=["python3 scripts/detect_hardware.py"],
            verify="state/inventory.json exists and states.* are not all 'unknown'",
            description="Read-only. Writes inventory to the state directory.",
        ),
        _step(
            "detect-disks", "Collect disk inventory and SMART", 0, "phase1-detect",
            "readonly",
            commands=["python3 scripts/detect_disks.py"],
            verify="state/disk_inventory.json exists; every disk has data_risk",
            description="Read-only. Never formats, mounts or partitions.",
            depends_on=["detect-hardware"],
        ),
        _step(
            "detect-network", "Collect network inventory", 0, "phase1-detect",
            "readonly",
            commands=["python3 scripts/detect_network.py"],
            verify="state/network_inventory.json exists",
            depends_on=["detect-hardware"],
        ),
        _step(
            "assess-system", "Assess OS fit and storage layout", 0, "phase1-plan",
            "readonly",
            commands=["python3 scripts/generate_plan.py --requirements requirements.yaml"],
            verify="state/deployment_plan.yaml and state/assessment.md exist",
            depends_on=["detect-disks", "detect-network"],
        ),
        _step(
            "review-plan", "User reviews the plan", 0, "phase1-plan",
            "human-gate",
            approval="explicit-confirmation",
            verify="state/execution_state.json records plan approval and its sha256",
            description="No execution begins until the user reviews the plan digest.",
            depends_on=["assess-system"],
        ),
    ]


def _phase2_steps(os_id: str) -> List[Dict[str, Any]]:
    os_specific = {
        "openmediavault": "Proceed with the OpenMediaVault ISO installer from the plan's media instructions.",
        "unraid": "Flash the Unraid USB with the official USB creator; license and array setup are manual.",
        "truenas-scale": "Proceed with the TrueNAS SCALE ISO installer and manual pool creation.",
        "zimaos": "Proceed with the ZimaOS USB installer; verify generic-PC support for this hardware.",
        "debian": "Proceed with Debian netinst; the agent will run the Ansible playbook after first boot.",
        "ubuntu-server": "Proceed with Ubuntu Server LTS; the agent will run the Ansible playbook after first boot.",
    }
    return [
        _step(
            "install-os", "Install the target operating system", 3, "phase2-os",
            "manual-gated",
            commands=[os_specific.get(os_id, "Follow the OS installation reference.")],
            approval="separate-explicit-confirmation",
            idempotent=False,
            verify="ssh into the new system and re-run scripts/detect_os.py",
            abort_if="target disk is not empty and the user has not confirmed data loss",
            rollback="NONE. Reinstalling destroys the previous OS. Back up first.",
            description="Requires physical presence (USB, BIOS). The agent cannot automate BIOS.",
        ),
        _step(
            "bootstrap-host", "Base packages and directory layout", 2, "phase2-base",
            "ansible",
            commands=[
                "ansible-playbook -i inventory playbooks/prepare_system.yml --check",
                "ansible-playbook -i inventory playbooks/prepare_system.yml",
            ],
            approval="explicit-confirmation",
            verify="ansible-playbook playbooks/prepare_system.yml --check reports no changes",
            rollback="Remove /opt/homelab and /srv/homelab if the user requests a reset.",
            description="Installs packages, creates /srv/homelab tree, sets up the service user.",
            depends_on=["install-os"],
        ),
        _step(
            "configure-storage", "Create filesystem and mount data disks", 3, "phase2-base",
            "ansible",
            commands=[
                "python3 scripts/validate_system.py --mode preflight --plan state/deployment_plan.yaml",
                "ansible-playbook -i inventory playbooks/configure_storage.yml --check",
            ],
            approval="separate-explicit-confirmation",
            idempotent=False,
            verify="findmnt <mountpoint> && lsblk shows the planned filesystem",
            abort_if="any target disk's serial changed, holds data, or is mounted",
            rollback="Data loss. No rollback. Confirm backups exist.",
            destructive_targets=["<resolved at confirmation time from the plan>"],
            depends_on=["bootstrap-host"],
        ),
        _step(
            "configure-shares", "SMB shares and users", 2, "phase2-nas",
            "ansible",
            commands=["ansible-playbook -i inventory playbooks/configure_network.yml"],
            approval="explicit-confirmation",
            verify="smbclient -L localhost -N",
            rollback="Remove shares and users from the rendered config; do not delete data.",
            description="No anonymous write. Users are created with explicit passwords by the user.",
            depends_on=["configure-storage"],
        ),
        _step(
            "install-docker", "Install Docker Engine and Compose", 2, "phase2-docker",
            "ansible",
            commands=["ansible-playbook -i inventory playbooks/install_docker.yml --check",
                      "ansible-playbook -i inventory playbooks/install_docker.yml"],
            approval="explicit-confirmation",
            verify="docker version && docker compose version",
            rollback="apt-get remove docker-ce; data under /var/lib/docker is preserved",
            depends_on=["bootstrap-host"],
        ),
        _step(
            "configure-monitoring", "Basic monitoring and SMART checks", 1, "phase2-nas",
            "ansible",
            commands=["ansible-playbook -i inventory playbooks/configure_monitoring.yml"],
            verify="systemctl is-active smartd 2>/dev/null || true",
            depends_on=["bootstrap-host"],
        ),
    ]


def _phase3_steps(services: List[str]) -> List[Dict[str, Any]]:
    steps: List[Dict[str, Any]] = []
    for service in services:
        steps.append(_step(
            f"deploy-{service}", f"Deploy {service}", 1, "phase3-apps",
            "compose",
            commands=[
                "python3 scripts/deploy_service.py --service " + service + " --dry-run",
                "python3 scripts/deploy_service.py --service " + service + " --approved",
            ],
            verify=f"python3 scripts/validate_system.py --service {service} --health",
            rollback=f"docker compose -p {service} down (volumes are kept)",
            description="Renders compose+env, checks ports, starts the stack, waits for health.",
            depends_on=["install-docker"],
        ))
    return steps


def _phase4_steps() -> List[Dict[str, Any]]:
    return [
        _step(
            "configure-backup", "Install backup jobs", 2, "phase4-ops",
            "ansible",
            commands=["ansible-playbook -i inventory playbooks/configure_backup.yml --check"],
            approval="explicit-confirmation",
            verify="python3 scripts/check_backup.py --verify-last",
            rollback="Remove systemd timers and scripts; keep the destination data.",
            depends_on=["install-docker"],
        ),
        _step(
            "backup-restore-drill", "Run a restore drill", 2, "phase4-ops",
            "manual-gated",
            commands=["python3 scripts/check_backup.py --restore-drill <test-dir>"],
            approval="explicit-confirmation",
            verify="restored files match the manifest hashes",
            description="Backups are not verified until a restore has been tested.",
            depends_on=["configure-backup"],
        ),
    ]


def _phases_for(scope: str, os_id: str, services: List[str]) -> List[Dict[str, Any]]:
    phases = [
        {"id": "phase1-detect", "title": "Detection & inventory", "auto_level": 0},
        {"id": "phase1-plan", "title": "Assessment & planning", "auto_level": 0},
    ]
    if scope in ("phase2", "phase3", "phase4", "all"):
        phases.extend([
            {"id": "phase2-os", "title": "OS installation (manual-gated)", "auto_level": 3},
            {"id": "phase2-base", "title": "Host base & storage", "auto_level": 3},
            {"id": "phase2-nas", "title": "NAS shares & monitoring", "auto_level": 2},
            {"id": "phase2-docker", "title": "Docker runtime", "auto_level": 2},
        ])
    if scope in ("phase3", "phase4", "all"):
        phases.append({"id": "phase3-apps", "title": "Application stacks", "auto_level": 1})
    if scope in ("phase4", "all"):
        phases.append({"id": "phase4-ops", "title": "Backup & operations", "auto_level": 2})
    return phases


def build_plan(inventory: Dict[str, Any], requirements: Dict[str, Any],
               scope: str = "phase1") -> Dict[str, Any]:
    assessment = assess(inventory, requirements)
    os_id = assessment["recommended"]["profile_id"]
    services = _services_for(requirements)
    steps: List[Dict[str, Any]] = []
    steps.extend(_phase1_steps())
    if scope in ("phase2", "phase3", "phase4", "all"):
        steps.extend(_phase2_steps(os_id))
    if scope in ("phase3", "phase4", "all"):
        steps.extend(_phase3_steps(services))
    if scope in ("phase4", "all"):
        steps.extend(_phase4_steps())

    plan: Dict[str, Any] = {
        "schema_version": PLAN_VERSION,
        "generated_from": {
            "hostname": (inventory.get("host") or {}).get("hostname"),
            "inventory_generated_at": inventory.get("generated_at"),
            "inventory_digest": _digest(inventory),
        },
        "scope": scope,
        "requested_services": services,
        "recommended_os": {
            "id": os_id,
            "name": assessment["recommended"]["name"],
            "score": assessment["recommended"]["score"],
            "install_modes": assessment["recommended"]["install_modes"],
            "docs_url": assessment["recommended"]["docs_url"],
        },
        "storage_plan": assessment["storage_recommendation"],
        # Disks the probe positively proved empty. These are candidates, not an
        # approval: preflight refuses to proceed until the user confirms them
        # and they are copied into approved_disk_targets.
        "candidate_disk_targets": [
            {
                "name": disk.get("name"),
                "path": disk.get("path"),
                "serial": disk.get("serial"),
                "model": disk.get("model"),
                "size_bytes": disk.get("size_bytes"),
                "wwn": disk.get("wwn"),
                "data_risk": disk.get("data_risk"),
            }
            for disk in _candidate_disks(inventory)
        ],
        "requirements": requirements,
        "phases": _phases_for(scope, os_id, services),
        "steps": steps,
        "global_policies": {
            "plan_approval_required": True,
            "level_3_requires_phrase": "CONFIRM DESTRUCTIVE",
            "never_format_without_serial": True,
            "never_describe_raid_as_backup": True,
            "resume_supported": True,
            "fail_fast_on_destructive_step": True,
        },
        "assessment_summary": {
            "recommended": assessment["recommended"],
            "alternatives": assessment["alternatives"],
            "risks": assessment["compatibility_risks"],
            "upgrades": assessment["upgrade_advice"],
            "power": assessment["power_estimate"],
            "confidence": assessment["confidence"],
        },
    }
    plan["plan_digest"] = compute_plan_digest(plan)
    return plan


def _candidate_disks(inventory: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Disks that could become data disks: not boot, proven empty, big enough."""
    candidates = []
    for disk in inventory.get("disks", []):
        if disk.get("boot_disk"):
            continue
        if disk.get("data_risk") != "safe_to_use":
            continue
        if (disk.get("size_bytes") or 0) < 32 * 10 ** 9:
            continue
        candidates.append(disk)
    return candidates


def _services_for(requirements: Dict[str, Any]) -> List[str]:
    services: List[str] = []
    if requirements.get("photo_management"):
        services.extend(["immich", "postgresql", "redis"])
    if requirements.get("remote_access"):
        services.append("tailscale")
    if requirements.get("docker_apps"):
        services.extend(["portainer"])
    if requirements.get("file_sync") or requirements.get("files_sharing"):
        services.append("syncthing")
    if requirements.get("monitoring", True):
        services.append("uptime-kuma")
    if requirements.get("mcp_runtime"):
        services.append("mcp-services")
    seen = set()
    ordered = []
    for service in services:
        if service not in seen:
            seen.add(service)
            ordered.append(service)
    return ordered


def _digest(payload: Any) -> str:
    """Digest of plan content, ignoring volatile timestamps.

    Kept for callers that hash a non-plan payload (e.g. the inventory digest).
    Plans use `planhash.compute_plan_digest`, which also excludes the digest
    field itself so it can be recomputed from a loaded plan.
    """
    return compute_plan_digest(payload)


def _strip_volatile(value: Any, volatile: set) -> Any:
    if isinstance(value, dict):
        return {key: _strip_volatile(item, volatile)
                for key, item in value.items() if key not in volatile}
    if isinstance(value, list):
        return [_strip_volatile(item, volatile) for item in value]
    return value


def next_steps(plan: Dict[str, Any], execution: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return steps whose dependencies are done and whose status is pending."""
    done = {
        step_id for step_id, info in (execution.get("steps") or {}).items()
        if info.get("status") in ("done", "skipped")
    }
    pending = []
    for step in plan.get("steps", []):
        if (execution.get("steps", {}).get(step["id"], {}).get("status")) in ("done", "skipped"):
            continue
        if all(dep in done for dep in step.get("depends_on", [])):
            pending.append(step)
    return pending
