#!/usr/bin/env python3
"""Confirm disk targets for a destructive storage step.

The plan lists `candidate_disk_targets` — disks the probe proved empty. They
are candidates, not approval. This CLI is the one place that turns candidates
into `approved_disk_targets`, and it requires the user to restate each target's
serial. After that, `validate_system.py --preflight` compares the live disks
against those serials before any destructive step may run.

Usage:
    python3 scripts/confirm_targets.py --state-dir state --list
    python3 scripts/confirm_targets.py --state-dir state \
        --target sdb:SERIAL1 --target sdc:SERIAL2 --note "user confirmed 2026-…"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import simplyaml  # noqa: E402
from lib.planhash import compute_plan_digest  # noqa: E402
from lib.util import atomic_write, print_json, resolve_state_dir  # noqa: E402


def _split_target(text: str) -> tuple:
    if ":" not in text:
        raise SystemExit(f"--target must be NAME:SERIAL (got {text!r})")
    name, serial = text.split(":", 1)
    name, serial = name.strip(), serial.strip()
    if not name or not serial:
        raise SystemExit(f"--target must be NAME:SERIAL (got {text!r})")
    return name, serial


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Record user-confirmed disk targets in the plan.")
    parser.add_argument("--state-dir")
    parser.add_argument("--plan", help="Plan YAML path (default <state>/deployment_plan.yaml)")
    parser.add_argument("--list", action="store_true", help="Show candidate and approved targets")
    parser.add_argument("--target", action="append", default=[],
                        help="Confirmed target as NAME:SERIAL; repeat for each disk")
    parser.add_argument("--note", help="Why these targets were approved")
    args = parser.parse_args(argv)

    state_dir = resolve_state_dir(args.state_dir)
    plan_path = Path(args.plan) if args.plan else state_dir / "deployment_plan.yaml"
    if not plan_path.exists():
        print_json({"ok": False, "error": f"{plan_path} not found. Run generate_plan.py first."})
        return 2
    plan = simplyaml.load(plan_path)
    candidates = plan.get("candidate_disk_targets") or []
    approved = plan.get("approved_disk_targets") or []

    if args.list or not args.target:
        print_json({
            "ok": True,
            "candidate_disk_targets": candidates,
            "approved_disk_targets": approved,
            "next": "Re-run with --target NAME:SERIAL for each disk the user confirmed.",
        })
        return 0

    by_name = {c.get("name"): c for c in candidates}
    confirmed = []
    problems = []
    for text in args.target:
        name, serial = _split_target(text)
        candidate = by_name.get(name)
        if candidate is None:
            problems.append({
                "code": "not-a-candidate",
                "message": f"{name} is not in candidate_disk_targets; it is not proven empty "
                           "or does not exist.",
            })
            continue
        if candidate.get("serial") != serial:
            problems.append({
                "code": "serial-mismatch",
                "message": f"{name}: serial {serial!r} does not match the probed serial "
                           f"{candidate.get('serial')!r}.",
            })
            continue
        confirmed.append({
            "name": candidate.get("name"),
            "path": candidate.get("path"),
            "serial": candidate.get("serial"),
            "model": candidate.get("model"),
            "size_bytes": candidate.get("size_bytes"),
            "wwn": candidate.get("wwn"),
            "confirmed_at": None,
        })
    if problems:
        print_json({"ok": False, "error": "targets not confirmed", "problems": problems})
        return 1

    from lib.util import now_iso  # local import keeps the top import list honest
    for target in confirmed:
        target["confirmed_at"] = now_iso()
    plan["approved_disk_targets"] = confirmed
    if args.note:
        plan["approved_disk_targets_note"] = args.note
    old_digest = plan.get("plan_digest")
    plan["plan_digest"] = compute_plan_digest(plan)
    atomic_write(plan_path, simplyaml.dump(plan))
    print_json({
        "ok": True,
        "approved_disk_targets": confirmed,
        "previous_digest": old_digest,
        "plan_digest": plan["plan_digest"],
        "next": "The plan digest changed: re-approve it before level 2+ steps "
                "(manage_state.py approve --kind plan).",
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
