#!/usr/bin/env python3
"""In-container integration checks for PC-to-Homelab (Linux, no PyYAML).

Executed inside a Debian container by tests/integration/test_linux_container.py:

    docker run --rm -v <skill>:/skill:ro -w /skill python:3.12-slim \
        python3 tests/integration/linux_container_checks.py --skill /skill --state /tmp/p2h-it

The skill directory is mounted READ-ONLY. Every check therefore also proves the
detection/planning path performs no writes outside the state directory.

Output: a single JSON object on stdout. Exit code 0 iff every check passed.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

RESULTS = []


def check(name: str, condition: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(condition), "detail": detail})


def run(skill: Path, args, timeout=120):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(skill),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skill", default="/skill")
    parser.add_argument("--state", default="/tmp/p2h-it")
    parser.add_argument("--label", default="root")
    args = parser.parse_args()

    skill = Path(args.skill).resolve()
    state = Path(args.state)
    state.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Environment facts this run is meant to prove
    # ------------------------------------------------------------------
    check("skill mounted read-only", not os.access(skill, os.W_OK),
          f"{skill} writable={os.access(skill, os.W_OK)}")

    sys.path.insert(0, str(skill / "scripts"))
    from lib import simplyaml  # noqa: E402
    check("runs without PyYAML (built-in parser)", not simplyaml.HAS_PYYAML,
          f"HAS_PYYAML={simplyaml.HAS_PYYAML}")

    # ------------------------------------------------------------------
    # 1. Full read-only inventory
    # ------------------------------------------------------------------
    proc = run(skill, ["scripts/collect_system_info.py", "--state-dir", str(state), "--quiet"])
    check("collect_system_info exit 0", proc.returncode == 0,
          (proc.stderr or "")[-400:])
    inventory_path = state / "inventory.json"
    check("inventory.json written", inventory_path.exists())
    inventory = load_json(inventory_path) if inventory_path.exists() else {}

    check("inventory read_only flag", inventory.get("read_only") is True)
    check("inventory mutation flag", inventory.get("mutation_performed") is False)
    check("host.is_root matches environment", inventory.get("host", {}).get("is_root") == (os.geteuid() == 0),
          f"euid={os.geteuid()} recorded={inventory.get('host', {}).get('is_root')}")

    os_bits = inventory.get("os", {})
    check("OS detected on Linux", inventory.get("states", {}).get("os", {}).get("state") == "detected",
          json.dumps(inventory.get("states", {}).get("os", {})))
    check("OS family is debian-family", os_bits.get("family") == "debian-family",
          str(os_bits.get("family")))
    check("container runtime detected", os_bits.get("in_container") is True,
          f"in_container={os_bits.get('in_container')} runtime={os_bits.get('container_runtime')}")

    cpu = inventory.get("cpu", {})
    check("CPU threads detected", (cpu.get("threads") or 0) >= 1, str(cpu.get("threads")))
    check("CPU model detected", bool(cpu.get("model")), str(cpu.get("model")))
    mem = inventory.get("memory", {})
    check("RAM detected", (mem.get("total_gb") or 0) > 0, str(mem.get("total_gb")))

    check("disk probe states recorded", inventory.get("states", {}).get("disks", {}).get("state")
          in ("detected", "failed", "unavailable"),
          json.dumps(inventory.get("states", {}).get("disks", {})))

    disks = inventory.get("disks") or []
    if disks:
        check("every disk has data_risk", all(d.get("data_risk") in
              ("safe_to_use", "protected", "unknown") for d in disks),
              json.dumps([d.get("data_risk") for d in disks]))
        check("every disk has identity fields",
              all(d.get("path") and d.get("size_bytes") is not None for d in disks))
        check("no destructive action implied by boot flags",
              all(isinstance(d.get("boot_disk"), bool) for d in disks))
    else:
        codes = {w.get("code") for w in inventory.get("warnings") or []}
        check("empty disk list is warned, not silently dropped", "no-disks" in codes,
              json.dumps(sorted(codes)))

    network = inventory.get("network", {})
    check("network probe recorded", inventory.get("states", {}).get("interfaces", {}).get("state")
          in ("detected", "unknown"))
    check("interface entries are structured",
          all(isinstance(i.get("name"), str) for i in network.get("interfaces") or []))

    # ------------------------------------------------------------------
    # 2. Individual detection CLIs
    # ------------------------------------------------------------------
    for script, out_name in (
        ("scripts/detect_hardware.py", "hardware.json"),
        ("scripts/detect_disks.py", "disk_inventory.json"),
        ("scripts/detect_network.py", "network_inventory.json"),
        ("scripts/detect_os.py", "os_inventory.json"),
    ):
        proc = run(skill, [script, "--state-dir", str(state), "--quiet"])
        path = state / out_name
        check(f"{script} exit 0", proc.returncode == 0, (proc.stderr or "")[-300:])
        check(f"{script} wrote {out_name}", path.exists())
        if path.exists():
            payload = load_json(path)
            check(f"{out_name} schema_version", payload.get("schema_version") == "1.0")
            check(f"{out_name} read_only", payload.get("read_only") is True)

    # ------------------------------------------------------------------
    # 3. Plan generation and static validation
    # ------------------------------------------------------------------
    proc = run(skill, ["scripts/generate_plan.py", "--state-dir", str(state),
                       "--requirements", str(skill / "configs" / "requirements.example.yaml"),
                       "--scope", "all", "--json"])
    check("generate_plan exit 0", proc.returncode == 0, (proc.stderr or "")[-400:])
    summary = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
    check("plan validation ok", summary.get("ok") is True, json.dumps(summary.get("validation", {}))[:400])
    check("plan does not default to Unraid",
          summary.get("recommended_os", {}).get("id") != "unraid",
          str(summary.get("recommended_os", {}).get("id")))
    check("plan has destructive steps gated", bool(summary.get("destructive_steps")),
          json.dumps(summary.get("destructive_steps")))

    plan_path = state / "deployment_plan.yaml"
    check("plan YAML written", plan_path.exists())
    plan = simplyaml.load(plan_path) if plan_path.exists() else {}
    level_three = [s for s in plan.get("steps", []) if s.get("level") == 3]
    check("all level-3 steps require separate approval",
          all(s.get("approval") == "separate-explicit-confirmation" for s in level_three))
    check("all level-3 steps carry the confirmation phrase",
          all(s.get("confirm_phrase") == "CONFIRM DESTRUCTIVE" for s in level_three))
    check("all level-3 steps have abort conditions",
          all(s.get("abort_if") for s in level_three))

    proc = run(skill, ["scripts/validate_system.py", "--state-dir", str(state)])
    check("validate_system plan mode exit 0", proc.returncode == 0, proc.stdout[-300:])

    proc = run(skill, ["scripts/validate_system.py", "--state-dir", str(state), "--preflight"])
    preflight = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
    check("preflight blocks when no disk targets are approved",
          proc.returncode == 1 and preflight.get("ok") is False,
          f"rc={proc.returncode} findings={json.dumps(preflight.get('findings'))[:300]}")

    # ------------------------------------------------------------------
    # 4. Approval gates
    # ------------------------------------------------------------------
    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state), "bind-plan"])
    check("bind-plan exit 0", proc.returncode == 0, proc.stdout[-200:])
    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state),
                       "check-approval", "--step", "install-docker", "--level", "2"])
    check("level 2 gate blocks before approval", proc.returncode == 1, proc.stdout[-200:])

    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state),
                       "approve", "--kind", "plan", "--note", "integration-test"])
    check("approve plan exit 0", proc.returncode == 0, proc.stdout[-200:])
    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state),
                       "check-approval", "--step", "install-docker", "--level", "2"])
    check("level 2 gate opens after approval", proc.returncode == 0, proc.stdout[-200:])
    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state),
                       "check-approval", "--step", "configure-storage", "--level", "3"])
    check("level 3 gate still closed without its own approval", proc.returncode == 1, proc.stdout[-200:])

    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state),
                       "step", "--id", "detect-hardware", "--status", "done"])
    check("level 0 step can be recorded", proc.returncode == 0, proc.stdout[-200:])
    proc = run(skill, ["scripts/manage_state.py", "--state-dir", str(state),
                       "step", "--id", "configure-storage", "--status", "done", "--level", "3"])
    check("cannot mark a destructive step done without approval", proc.returncode == 1, proc.stdout[-200:])

    status = run(skill, ["scripts/manage_state.py", "--state-dir", str(state), "status"])
    check("status renders", status.returncode == 0 and "Bound plan" in status.stdout,
          status.stdout[-300:])

    # ------------------------------------------------------------------
    # 5. Service rendering (dry run only; no Docker daemon in the container)
    # ------------------------------------------------------------------
    stack_root = state / "stacks"
    data_root = state / "data"
    for service in ("immich", "postgresql", "redis", "tailscale", "portainer",
                    "syncthing", "uptime-kuma", "mcp-services"):
        proc = run(skill, ["scripts/deploy_service.py", "--service", service,
                           "--dry-run", "--state-dir", str(state),
                           "--stack-root", str(stack_root),
                           "--data-root", str(data_root)])
        check(f"dry-run render {service}", proc.returncode == 0,
              (proc.stderr or proc.stdout or "")[-300:])

    immich_env = stack_root / "immich" / "immich.env"
    if immich_env.exists():
        mode = stat.S_IMODE(immich_env.stat().st_mode)
        check("immich env file is mode 600", mode == 0o600, oct(mode))
        body = immich_env.read_text(encoding="utf-8")
        check("immich env has a generated DB password",
              "DB_PASSWORD=CHANGE_ME" not in body and "DB_PASSWORD=" in body)
        check("immich env pins server+ML to the same version",
              body.count("IMMICH_VERSION=v1.129.0") == 1)
    else:
        check("immich env file exists", False, f"missing: {immich_env}")

    compose = stack_root / "immich" / "docker-compose.yml"
    check("rendered compose has no unresolved variables",
          compose.exists() and "${" not in compose.read_text(encoding="utf-8"),
          str(compose))

    # Every published UI/management port must bind to 127.0.0.1. Sync protocol
    # ports (Syncthing 22000/21027) are intentionally LAN-visible and listed
    # explicitly here so a new accidental public binding fails the check.
    # Port specs are "IP:host:container" or "host:container[/proto]".
    # Loopback-bound is fine. Anything else is LAN-visible and must be an
    # explicitly allowed sync-protocol port.
    ALLOWED_LAN_PORTS = {"22000", "21027"}
    published = []
    for path in stack_root.glob("*/docker-compose.yml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith('- "') and ":" in stripped and '"$' not in stripped:
                published.append((path.parent.name, stripped.split('"')[1]))

    violations = []
    seen_lan = set()
    for service_name, spec in published:
        if spec.startswith("127.0.0.1:"):
            continue
        host_port = spec.rsplit("/", 1)[0].split(":")[0]
        seen_lan.add(host_port)
        if host_port not in ALLOWED_LAN_PORTS:
            violations.append((service_name, spec))

    check("all UI/management ports bind to loopback", not violations,
          json.dumps(violations))
    check("only sync protocol ports are LAN-visible", seen_lan <= ALLOWED_LAN_PORTS,
          json.dumps(sorted(seen_lan)))

    proc = run(skill, ["scripts/deploy_service.py", "--service", "immich",
                       "--approved", "--state-dir", str(state),
                       "--stack-root", str(stack_root),
                       "--data-root", str(data_root)])
    check("deploy refuses inside a container without docker daemon",
          proc.returncode == 1, proc.stdout[-300:])

    # ------------------------------------------------------------------
    # 6. Health, backup, install guide
    # ------------------------------------------------------------------
    proc = run(skill, ["scripts/health_check.py", "--state-dir", str(state), "--json"])
    health = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
    check("health_check exit 0 or 1 (critical only)", proc.returncode in (0, 1),
          (proc.stderr or "")[-300:])
    check("health_check reports read_only", health.get("read_only") is True)
    check("health_check notes docker unavailable in container",
          health.get("docker", {}).get("state") in ("unavailable", "daemon-not-running"),
          json.dumps(health.get("docker", {}))[:200])

    proc = run(skill, ["scripts/check_backup.py", "--state-dir", str(state)])
    check("check_backup exit 0", proc.returncode == 0, proc.stdout[-200:])

    proc = run(skill, ["scripts/os_install_guide.py", "--os", "debian"])
    check("install guide renders", proc.returncode == 0 and "Steps" in proc.stdout,
          proc.stdout[:200])

    # ------------------------------------------------------------------
    # 7. Read-only skill mount was not modified
    # ------------------------------------------------------------------
    proc = run(skill, ["scripts/generate_plan.py", "--check", "--state-dir", str(state)])
    check("plan re-check after all runs", proc.returncode == 0, proc.stdout[-200:])

    passed = sum(1 for r in RESULTS if r["ok"])
    payload = {
        "label": args.label,
        "euid": os.geteuid(),
        "passed": passed,
        "failed": len(RESULTS) - passed,
        "checks": RESULTS,
    }
    print(json.dumps(payload, indent=2))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
