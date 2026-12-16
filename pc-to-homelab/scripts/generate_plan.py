#!/usr/bin/env python3
"""Generate the HomeLab assessment and phased deployment plan.

Reads the inventory in the state directory (or accepts an explicit path), plus
requirements, and writes:
  <state>/assessment.md          human-readable recommendation
  <state>/assessment.json        full structured assessment
  <state>/deployment_plan.yaml   phased plan (canonical, YAML)
  <state>/deployment_plan.json   identical content as JSON for tooling

Phase 1 never mutates the system.

Usage:
    python3 scripts/generate_plan.py --requirements requirements.yaml
    python3 scripts/generate_plan.py --requirements requirements.yaml --scope all
    python3 scripts/generate_plan.py --check            # validate existing plan
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import simplyaml  # noqa: E402
from lib.assessment import assess, render_markdown  # noqa: E402
from lib.collector import collect  # noqa: E402
from lib.planner import build_plan  # noqa: E402
from lib.util import atomic_write, atomic_write_json, print_json, resolve_state_dir, warn  # noqa: E402
from lib.validation import validate_plan  # noqa: E402


DEFAULT_REQUIREMENTS = {
    "photo_management": True,
    "files_sharing": True,
    "docker_apps": True,
    "virtual_machines": False,
    "remote_access": True,
    "mcp_runtime": False,
    "file_sync": False,
    "monitoring": True,
    "existing_data_must_be_preserved": True,
    "budget_sensitive": False,
    "admin_expertise": "comfortable",
    "max_downtime_hours": 4,
}


def _load_requirements(path: str | None, state_dir: Path | None = None) -> dict:
    """Load requirements, falling back to well-known locations before defaults.

    The skill documents `requirements.yaml` at the repo root, while the plan's
    own assess step runs from the skill directory. Both work: an explicit
    path wins, then <state>/requirements.yaml, then ./requirements.yaml, then
    the documented defaults.
    """
    candidates = []
    if path:
        candidates.append(Path(path).expanduser())
    if state_dir is not None:
        candidates.append(Path(state_dir) / "requirements.yaml")
    candidates.append(Path.cwd() / "requirements.yaml")
    source = next((c for c in candidates if c.exists()), None)
    if source is None:
        if path:
            raise SystemExit(
                f"{path}: requirements file not found. Create it from "
                "configs/requirements.example.yaml."
            )
        warn("no requirements file found; using default assumptions. "
             "Ask the user to confirm them (copy configs/requirements.example.yaml).")
        return dict(DEFAULT_REQUIREMENTS)
    data = simplyaml.load(source)
    if not isinstance(data, dict):
        raise SystemExit(f"{source}: requirements must be a mapping")
    merged = dict(DEFAULT_REQUIREMENTS)
    merged.update(data)
    merged["_source"] = str(source)
    return merged


def _load_inventory(state_dir: Path, explicit: str | None) -> dict:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.exists():
            raise SystemExit(f"{path}: inventory not found")
        return json.loads(path.read_text(encoding="utf-8"))
    path = state_dir / "inventory.json"
    if not path.exists():
        warn(f"{path} not found; collecting a fresh inventory (read-only)")
        inventory = collect()
        atomic_write_json(path, inventory)
        return inventory
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Assess hardware and generate a deployment plan.")
    parser.add_argument("--state-dir")
    parser.add_argument("--inventory", help="Explicit inventory JSON path")
    parser.add_argument("--requirements", help="Requirements YAML path")
    parser.add_argument("--scope", default="phase1",
                        choices=["phase1", "phase2", "phase3", "phase4", "all"])
    parser.add_argument("--check", action="store_true", help="Validate an existing plan instead")
    parser.add_argument("--json", action="store_true", help="Print structured JSON to stdout")
    args = parser.parse_args(argv)

    state_dir = resolve_state_dir(args.state_dir)
    plan_path = state_dir / "deployment_plan.yaml"

    if args.check:
        if not plan_path.exists():
            print_json({"ok": False, "error": f"{plan_path} not found"})
            return 2
        plan = simplyaml.load(plan_path)
        result = validate_plan(plan)
        print_json(result)
        return 0 if result["ok"] else 1

    inventory = _load_inventory(state_dir, args.inventory)
    requirements = _load_requirements(args.requirements, state_dir)
    plan = build_plan(inventory, requirements, scope=args.scope)
    assessment = assess(inventory, requirements)

    atomic_write(state_dir / "assessment.md", render_markdown(assessment) + "\n")
    atomic_write_json(state_dir / "assessment.json", assessment)
    atomic_write(state_dir / "deployment_plan.yaml", simplyaml.dump(plan))
    atomic_write_json(state_dir / "deployment_plan.json", plan)

    validation = validate_plan(plan)
    summary = {
        "ok": validation["ok"],
        "state_dir": str(state_dir),
        "recommended_os": plan["recommended_os"],
        "storage_plan": {
            "layout": plan["storage_plan"]["layout"],
            "filesystem": plan["storage_plan"]["filesystem"],
            "usable_tb": round(plan["storage_plan"].get("theoretical_capacity_bytes", 0) / 1e12, 1),
        },
        "requested_services": plan["requested_services"],
        "step_count": len(plan["steps"]),
        "destructive_steps": [
            s["id"] for s in plan["steps"] if s["level"] == 3
        ],
        "plan_digest": plan["plan_digest"],
        "validation": validation,
        "artifacts": {
            "assessment_md": str(state_dir / "assessment.md"),
            "assessment_json": str(state_dir / "assessment.json"),
            "plan_yaml": str(plan_path),
            "plan_json": str(state_dir / "deployment_plan.json"),
        },
        "next_action": "Present assessment.md to the user and request plan approval before any execution.",
    }
    if args.json:
        print_json(summary)
    else:
        sys.stderr.write(render_markdown(assessment) + "\n")
        sys.stderr.write(
            f"\nPlan written to {plan_path} ({len(plan['steps'])} steps). "
            f"Validation: {'OK' if validation['ok'] else 'FAILED'}\n"
        )
        for finding in validation["findings"]:
            sys.stderr.write(f"  [{finding['severity']}] {finding['message']}\n")
    return 0 if validation["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
