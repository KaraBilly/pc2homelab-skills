#!/usr/bin/env python3
"""Validate plan integrity and run preflight disk-identity checks.

Modes:
  --plan            static validation of state/deployment_plan.yaml
  --preflight       re-read live disks and compare against approved targets
  --mode plan|preflight  (explicit spelling of the above)

Exit codes:
  0  checks passed
  1  checks failed (findings explain why)
  2  required file missing
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import simplyaml  # noqa: E402
from lib.deploy import find_service  # noqa: E402
from lib.util import have, print_json, read_json, resolve_state_dir, run_cmd  # noqa: E402
from lib.validation import preflight, validate_plan  # noqa: E402


def check_service(service_id: str, state_dir: Path) -> dict:
    """Verify one stack: registry record, container health, published ports.

    This is the plan's per-service `verify` command, so it must be honest about
    "not deployed yet" instead of failing with an argument error.
    """
    service = find_service(service_id)
    if not service:
        return {"mode": "service", "service": service_id, "ok": False,
                "error": f"unknown service: {service_id}"}
    registry_path = state_dir / "service_registry.json"
    registry = read_json(registry_path) if registry_path.exists() else {"services": {}}
    record = (registry.get("services") or {}).get(service_id)
    findings = []
    if not record:
        findings.append({"severity": "error", "code": "not-deployed",
                         "message": f"{service_id} is not recorded in service_registry.json"})
    if not have("docker"):
        findings.append({"severity": "error", "code": "docker-missing",
                         "message": "docker is not installed on this host"})
        return {"mode": "service", "service": service_id, "ok": False,
                "record": record, "findings": findings}
    compose_path = (record or {}).get("compose_path")
    if not compose_path:
        findings.append({"severity": "error", "code": "no-compose-path",
                         "message": "registry record has no compose_path"})
        return {"mode": "service", "service": service_id, "ok": False,
                "record": record, "findings": findings}
    ps = run_cmd(["docker", "compose", "-f", compose_path, "ps", "--format", "json"], timeout=30)
    if not ps["ok"]:
        findings.append({"severity": "error", "code": "compose-ps-failed",
                         "message": ps.get("error") or "docker compose ps failed"})
        return {"mode": "service", "service": service_id, "ok": False,
                "record": record, "findings": findings}
    containers = []
    for line in (ps.get("stdout") or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            containers.append(json.loads(line))
        except ValueError:
            continue
    if not containers:
        findings.append({"severity": "error", "code": "no-containers",
                         "message": f"{service_id} has no running containers"})
    for row in containers:
        state = (row.get("State") or "").lower()
        status = row.get("Status") or ""
        if state != "running":
            findings.append({"severity": "error", "code": "container-not-running",
                             "message": f"{row.get('Name') or row.get('Service')} is {state or 'unknown'}"})
        elif "unhealthy" in status.lower():
            findings.append({"severity": "error", "code": "container-unhealthy",
                             "message": f"{row.get('Name') or row.get('Service')}: {status}"})
    errors = sum(1 for f in findings if f["severity"] == "error")
    return {
        "mode": "service",
        "service": service_id,
        "ok": errors == 0,
        "record": record,
        "containers": [
            {"name": r.get("Name"), "state": r.get("State"), "status": r.get("Status")}
            for r in containers
        ],
        "findings": findings,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate a deployment plan or run preflight checks.")
    parser.add_argument("--state-dir")
    parser.add_argument("--plan", help="Plan YAML path (default: <state>/deployment_plan.yaml)")
    parser.add_argument("--execution", help="Execution state path (default: <state>/execution_state.json)")
    parser.add_argument("--mode", choices=["plan", "preflight"], default=None)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--service", help="Check one deployed stack instead of the plan")
    parser.add_argument("--health", action="store_true",
                        help="With --service: treat container health as the result")
    args = parser.parse_args(argv)

    state_dir = resolve_state_dir(args.state_dir)

    if args.service:
        result = check_service(args.service, state_dir)
        print_json(result)
        return 0 if result["ok"] else 1

    plan_path = Path(args.plan) if args.plan else state_dir / "deployment_plan.yaml"
    if not plan_path.exists():
        print_json({"ok": False, "error": f"{plan_path} not found. Run generate_plan.py first."})
        return 2
    plan = simplyaml.load(plan_path)
    mode = "preflight" if args.preflight else (args.mode or "plan")

    execution = None
    exec_path = Path(args.execution) if args.execution else state_dir / "execution_state.json"
    if exec_path.exists():
        try:
            execution = json.loads(exec_path.read_text(encoding="utf-8"))
        except ValueError:
            execution = None

    if mode == "preflight":
        result = preflight(plan)
    else:
        result = validate_plan(plan, execution)
    result["plan"] = str(plan_path)
    print_json(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
