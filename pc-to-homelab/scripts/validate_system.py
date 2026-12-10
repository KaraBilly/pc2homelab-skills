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
from lib.util import print_json, resolve_state_dir  # noqa: E402
from lib.validation import preflight, validate_plan  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate a deployment plan or run preflight checks.")
    parser.add_argument("--state-dir")
    parser.add_argument("--plan", help="Plan YAML path (default: <state>/deployment_plan.yaml)")
    parser.add_argument("--execution", help="Execution state path (default: <state>/execution_state.json)")
    parser.add_argument("--mode", choices=["plan", "preflight"], default=None)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args(argv)

    state_dir = resolve_state_dir(args.state_dir)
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
