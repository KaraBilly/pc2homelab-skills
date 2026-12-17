"""Plan validation and preflight safety checks.

`validate_system.py` uses this module. Two modes:
  preflight - re-verify live disk identity against the plan before any
              destructive step.
  plan      - static checks over the plan document (levels, approvals,
              dependency integrity, policy compliance).
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any, Dict, List, Optional

from . import simplyaml
from .planhash import verify_plan_digest
from .probes.disks import detect_disks
from .util import skill_root


def _risk_config() -> Dict[str, Any]:
    return simplyaml.load(skill_root() / "configs" / "risk_levels.yaml")


def classify_command(command: str) -> int:
    """Return the minimum risk level implied by a command string."""
    config = _risk_config()
    level = 0
    for rule in config.get("command_overrides", []):
        if re.search(rule["pattern"], command):
            level = max(level, int(rule.get("min_level", 0)))
    return level


# Verbs and redirections that write. A command that merely reads a protected
# path (`cat /etc/fstab`, `ls /etc/passwd`) is legitimate at level 0; only a
# command that both names a protected path and mutates something is gated.
_WRITE_HINT = re.compile(
    r"(?<![\w-])("
    r">>?|\btee\b|\bsed\s+-i\b|\bcp\b|\bmv\b|\binstall\b|\brm\b|\bchmod\b|"
    r"\bchown\b|\btruncate\b|\bdd\b|\btouch\b|\bmkdir\b|\bln\b|\bpatch\b|"
    r"\bansible\.builtin\.(copy|file|template|lineinfile|blockinfile|replace|shell|command)\b"
    r")"
)


def protected_path_hits(command: str) -> List[str]:
    """Return the protected paths a command would write to.

    `protected_paths` in risk_levels.yaml used to be documentation only. A
    command that writes to one of them must not pass as a low-risk step just
    because the write goes through a tool the override list does not know.
    Reads are ignored: inspecting /etc/fstab is part of ordinary detection.
    """
    if not _WRITE_HINT.search(command):
        return []
    config = _risk_config()
    hits: List[str] = []
    for raw in config.get("protected_paths", []):
        path = str(raw)
        if path.startswith("~/"):
            # A home-relative path appears literally as ~/.ssh, or expanded as
            # /home/<user>/.ssh. Matching only the stripped tail would miss
            # both, because the character before it is `/` or `~`.
            tail = re.escape(path[2:])
            pattern = r"(?:~|/[\w.-]+)/" + tail + r"(?![\w-])"
        else:
            # Match a whole path segment: /boot must not match /bootleg, but
            # /etc/sudoers must match /etc/sudoers.d/site.
            pattern = r"(?<![\w./-])" + re.escape(path) + r"(?![\w-])"
        if re.search(pattern, command):
            hits.append(path)
    return hits


def _is_private_bind(bind: Optional[str]) -> bool:
    """True when a compose bind address is loopback, RFC1918 or IPv6 ULA.

    The skill distinguishes three tiers (network_security.md):
      * loopback  - the default, always fine
      * LAN       - a user may bind a service to a private address on purpose
      * public    - never: 0.0.0.0/:: reach every interface, and a public
                    address is reachable from the internet

    Deliberately not `ipaddress.is_private`: it reports 0.0.0.0 and the
    TEST-NET documentation ranges as private, which would wave through exactly
    the all-interfaces bind this check exists to catch.
    """
    if not bind:
        return False  # no address given: Docker binds all interfaces
    if bind in ("127.0.0.1", "localhost", "::1", "[::1]"):
        return True
    address = bind.strip("[]")
    if address in ("", "::", "0.0.0.0"):
        return False  # the unspecified address: every interface
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False  # a hostname: cannot prove it is private
    if parsed.is_loopback:
        return True
    lan = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("fc00::/7"),   # IPv6 unique local
        ipaddress.ip_network("fe80::/10"),  # IPv6 link local
    )
    return any(parsed in network for network in lan)


def public_port_exposures(compose_text: str) -> List[int]:
    """Return forbidden ports published beyond the LAN.

    A compose mapping like `"0.0.0.0:445:445"` — or `"445:445"`, which Docker
    binds to every interface — exposes the service to the internet. A private
    address such as `"192.168.8.24:9443:9443"` is the documented LAN option
    and is allowed. Call this on rendered text, not on a template with
    `${...}` placeholders.
    """
    config = _risk_config()
    forbidden = {int(port) for port in config.get("forbidden_public_ports", [])}
    exposed: List[int] = []
    for match in re.finditer(r'"([^"$\n]+)"', compose_text):
        for bind, host in _split_port_mapping(match.group(1).strip()):
            if not host.isdigit():
                continue
            port = int(host)
            if port not in forbidden:
                continue
            if _is_private_bind(bind):
                continue
            exposed.append(port)
    return sorted(set(exposed))


def _split_port_mapping(entry: str) -> List[tuple]:
    """Split a compose port entry into (bind_address, host_port) pairs.

    Handles `445:445`, `0.0.0.0:445:445`, `[::1]:445:445` and ranges. The
    bracket form cannot be split on `:` because the address contains colons.
    """
    bind = None
    rest = entry
    if rest.startswith("["):
        close = rest.find("]")
        if close == -1:
            return []
        bind, rest = rest[: close + 1], rest[close + 1 :].lstrip(":")
    elif rest.count(":") == 2:
        bind, rest = rest.split(":", 1)
    parts = rest.split(":")
    if len(parts) != 2:
        return []
    host = parts[0].split("/", 1)[0]
    return [(bind, host)]


def validate_plan(plan: Dict[str, Any], execution: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    findings: List[Dict[str, Any]] = []
    errors = 0
    warnings = 0

    def error(code: str, message: str, step: Optional[str] = None) -> None:
        nonlocal errors
        errors += 1
        findings.append({"severity": "error", "code": code, "message": message, "step": step})

    def warn(code: str, message: str, step: Optional[str] = None) -> None:
        nonlocal warnings
        warnings += 1
        findings.append({"severity": "warning", "code": code, "message": message, "step": step})

    step_ids = {step["id"] for step in plan.get("steps", [])}
    if len(step_ids) != len(plan.get("steps", [])):
        error("duplicate-step-id", "Plan contains duplicate step ids")

    approved_plan = None
    if execution:
        approved_plan = (execution.get("approvals") or {}).get("plan")
    if not verify_plan_digest(plan):
        error(
            "plan-digest-mismatch",
            "Plan content does not match its plan_digest: the plan was edited after "
            "generation. Regenerate the plan and re-approve it.",
        )
    if approved_plan and approved_plan.get("digest") != plan.get("plan_digest"):
        error(
            "plan-digest-mismatch",
            "Execution state approved a different plan digest. Regenerate and re-approve.",
        )

    for step in plan.get("steps", []):
        sid = step.get("id")
        if not step.get("verify"):
            error("missing-verify", f"Step {sid} has no verification command", sid)
        if step.get("level", 0) >= 2 and not step.get("approval"):
            error("missing-approval", f"Step {sid} is level {step.get('level')} with no approval mode", sid)
        if step.get("level", 0) >= 2 and not step.get("rollback"):
            error("missing-rollback", f"Step {sid} has no rollback statement", sid)
        for dep in step.get("depends_on", []):
            if dep not in step_ids:
                error("unknown-dependency", f"Step {sid} depends on unknown step {dep}", sid)
        for command in step.get("commands", []):
            implied = classify_command(command)
            if implied > step.get("level", 0):
                error(
                    "understated-risk",
                    f"Step {sid} declares level {step.get('level')} but command implies "
                    f"level {implied}: {command}",
                    sid,
                )
            # A protected path is level 3 territory no matter which tool writes
            # to it. Without this, swapping `tee` for `cp` or a Python one-liner
            # would launder a boot-configuration edit down to level 1.
            hits = protected_path_hits(command)
            if hits and step.get("level", 0) < 3:
                error(
                    "protected-path",
                    f"Step {sid} touches protected path(s) {', '.join(hits)} at level "
                    f"{step.get('level')}; that requires level 3",
                    sid,
                )
        if step.get("level") == 3:
            if step.get("approval") != "separate-explicit-confirmation":
                error(
                    "level-3-approval",
                    f"Destructive step {sid} must use separate-explicit-confirmation",
                    sid,
                )
            if not step.get("abort_if"):
                error("missing-abort-condition", f"Destructive step {sid} has no abort_if", sid)
            if step.get("idempotent", True) and step.get("kind") == "ansible" \
                    and "storage" in step.get("id", ""):
                warn("destructive-idempotency", f"Step {sid} claims idempotency; verify manually", sid)

    if not _has_cycle(plan.get("steps", [])):
        pass
    else:
        error("dependency-cycle", "Plan dependency graph contains a cycle")

    # Storage step must be gated behind preflight.
    for step in plan.get("steps", []):
        if step.get("destructive_targets"):
            commands = " ".join(step.get("commands", []))
            if "validate_system.py" not in commands:
                error(
                    "missing-preflight",
                    f"Destructive step {step.get('id')} does not run validate_system.py preflight first",
                    step.get("id"),
                )

    if plan.get("storage_plan", {}).get("layout") not in (None, "none"):
        if plan["storage_plan"].get("layout") == "unraid-array":
            text = simplyaml.dump(plan)
            if "backup" not in text.lower():
                warn("backup-not-mentioned", "Plan mentions parity but no backup tier")

    return {
        "mode": "plan",
        "ok": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "findings": findings,
    }


def _has_cycle(steps: List[Dict[str, Any]]) -> bool:
    graph = {step["id"]: step.get("depends_on", []) for step in steps}
    visiting, visited = set(), set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited or node not in graph:
            return False
        visiting.add(node)
        for dep in graph[node]:
            if visit(dep):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)


def preflight(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Verify live disk identity before destructive steps.

    The plan's storage_plan names a layout, not disk paths. Disk targeting is
    resolved from the approved execution state. This function checks that every
    disk which could be targeted still matches its recorded identity and holds
    no unexpected data.
    """
    live = detect_disks()
    live_disks = {d["name"]: d for d in live.get("disks", [])}
    findings: List[Dict[str, Any]] = []
    errors = 0

    approved = plan.get("approved_disk_targets") or []
    has_destructive = any(step.get("level") == 3 for step in plan.get("steps", []))
    if not approved:
        findings.append({
            "severity": "error" if has_destructive else "warning",
            "code": "no-explicit-targets",
            "message": "Plan records no explicit disk targets. Destructive steps must not run; "
                       "resolve targets with the user first.",
        })
        if has_destructive:
            errors += 1
    for target in approved:
        name = target.get("name")
        expected_serial = target.get("serial")
        disk = live_disks.get(name)
        if not disk:
            errors += 1
            findings.append({
                "severity": "error",
                "code": "target-missing",
                "message": f"Target disk {name} is no longer present.",
            })
            continue
        if expected_serial and disk.get("serial") != expected_serial:
            errors += 1
            findings.append({
                "severity": "error",
                "code": "serial-mismatch",
                "message": f"Target disk {name} serial changed: expected {expected_serial}, "
                           f"found {disk.get('serial')}.",
            })
        if disk.get("data_risk") != "safe_to_use":
            errors += 1
            findings.append({
                "severity": "error",
                "code": "target-data-risk-unknown" if disk.get("data_risk") == "unknown"
                        else "target-has-data",
                "message": f"Target disk {name} is not proven empty "
                           f"(data_risk={disk.get('data_risk')}): {disk.get('data_risk_reasons')}",
            })
        if disk.get("boot_disk"):
            errors += 1
            findings.append({
                "severity": "error",
                "code": "target-is-boot-disk",
                "message": f"Target disk {name} is the running system disk.",
            })
        smart = disk.get("smart") or {}
        if smart.get("state") == "detected" and smart.get("health_passed") is False:
            errors += 1
            findings.append({
                "severity": "error",
                "code": "target-smart-failing",
                "message": f"Target disk {name} fails SMART health.",
            })
    return {
        "mode": "preflight",
        "ok": errors == 0,
        "errors": errors,
        "warnings": sum(1 for f in findings if f["severity"] == "warning"),
        "findings": findings,
        "live_disk_count": len(live_disks),
    }
