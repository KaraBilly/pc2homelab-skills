#!/usr/bin/env python3
"""Read and update structured execution state. Does not deploy anything.

Subcommands:
  status                         show progress of the bound plan
  bind-plan                      bind the current plan digest to execution state
  approve --kind plan|destructive:<step> [--digest D] [--note N]
  step --id ID --status STATUS [--level N] [--command C] [--confirmation PHRASE]
  register-service --id ID --json '{"...":"..."}'
  record-storage --json '{"mountpoint":"/srv/...","disk":"sda","serial":"..."}'
  record-backup --job NAME --json '{"status":"ok"}'
  check-approval --step ID --level N   exit 0 if allowed to run

Exit codes: 0 ok, 1 denied/failed, 2 usage/state error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import simplyaml, state  # noqa: E402
from lib.util import print_json, resolve_state_dir  # noqa: E402


def _json_arg(text: str) -> dict:
    if text.startswith("@"):
        text = Path(text[1:]).read_text(encoding="utf-8")
    return json.loads(text)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Manage PC-to-Homelab execution state.")
    parser.add_argument("--state-dir")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("status")

    bind = sub.add_parser("bind-plan")
    bind.add_argument("--plan", help="Plan YAML path (default <state>/deployment_plan.yaml)")

    approve = sub.add_parser("approve")
    approve.add_argument("--kind", required=True, help="plan or destructive:<step-id>")
    approve.add_argument("--digest", help="Digest being approved (plan digest or target digest)")
    approve.add_argument("--note")
    approve.add_argument("--approver", default="user")

    step = sub.add_parser("step")
    step.add_argument("--id", required=True)
    step.add_argument("--status", required=True,
                      choices=["pending", "running", "done", "failed", "skipped", "blocked"])
    step.add_argument("--level", type=int, default=0)
    step.add_argument("--command")
    step.add_argument("--error")
    step.add_argument("--log-path")
    step.add_argument("--confirmation")

    reg = sub.add_parser("register-service")
    reg.add_argument("--id", required=True)
    reg.add_argument("--json", required=True)

    stor = sub.add_parser("record-storage")
    stor.add_argument("--json", required=True)

    backup = sub.add_parser("record-backup")
    backup.add_argument("--job", required=True)
    backup.add_argument("--json", required=True)

    check = sub.add_parser("check-approval")
    check.add_argument("--step", required=True)
    check.add_argument("--level", type=int, required=True)

    args = parser.parse_args(argv)
    state_dir = resolve_state_dir(args.state_dir)

    try:
        if args.subcommand == "status":
            print(state.render_status(state_dir))
            return 0

        if args.subcommand == "bind-plan":
            plan_path = Path(args.plan) if args.plan else state_dir / "deployment_plan.yaml"
            if not plan_path.exists():
                print_json({"ok": False, "error": f"{plan_path} not found"})
                return 2
            plan = simplyaml.load(plan_path)
            state.bind_plan(state_dir, plan)
            print_json({"ok": True, "digest": plan.get("plan_digest")})
            return 0

        if args.subcommand == "approve":
            digest = args.digest
            if not digest:
                plan_path = state_dir / "deployment_plan.yaml"
                if not plan_path.exists():
                    print_json({"ok": False, "error": "no --digest and no plan file"})
                    return 2
                digest = simplyaml.load(plan_path).get("plan_digest")
            entry = state.approve(state_dir, args.kind, digest, args.approver, args.note)
            print_json({"ok": True, "approval": entry})
            return 0

        if args.subcommand == "step":
            plan_path = state_dir / "deployment_plan.yaml"
            plan = None
            plan_digest = ""
            if plan_path.exists():
                plan = simplyaml.load(plan_path)
                plan_digest = plan.get("plan_digest", "")
            entry = state.record_step(
                state_dir, args.id, args.status, plan_digest, level=args.level,
                command=args.command, error=args.error, log_path=args.log_path,
                confirmation=args.confirmation, plan=plan,
            )
            print_json({"ok": True, "step": entry})
            return 0

        if args.subcommand == "register-service":
            state.register_service(state_dir, args.id, state.redact_payload(_json_arg(args.json)))
            print_json({"ok": True})
            return 0

        if args.subcommand == "record-storage":
            state.record_storage_map(state_dir, _json_arg(args.json))
            print_json({"ok": True})
            return 0

        if args.subcommand == "record-backup":
            state.record_backup_status(state_dir, args.job, _json_arg(args.json))
            print_json({"ok": True})
            return 0

        if args.subcommand == "check-approval":
            current = state.load_execution(state_dir)
            plan_path = state_dir / "deployment_plan.yaml"
            plan = simplyaml.load(plan_path) if plan_path.exists() else None
            digest = (plan or {}).get("plan_digest", "")
            # The plan's own level wins over the caller's claim, so a caller
            # cannot ask about a level-3 step at level 0 and be told "ok".
            level = args.level
            plan_step = state._find_step(plan, args.step) if plan else None
            if plan_step is not None:
                level = max(level, int(plan_step.get("level", 0)))
                if plan_step.get("level", 0) >= 2 and plan and not state.plan_matches_digest(plan):
                    print_json({"ok": False, "reason": "plan content does not match its digest"})
                    return 1
            if level >= 3:
                if not (current.get("approvals") or {}).get("plan"):
                    print_json({"ok": False,
                                "reason": "plan approval missing; destructive step also needs "
                                          f"destructive:{args.step}"})
                    return 1
                if not (current.get("approvals") or {}).get(f"destructive:{args.step}"):
                    print_json({"ok": False, "reason": "destructive approval missing"})
                    return 1
            if level >= 2:
                approved = (current.get("approvals") or {}).get("plan")
                if not approved or approved.get("digest") != digest:
                    print_json({"ok": False, "reason": "plan approval missing or stale"})
                    return 1
            print_json({"ok": True, "level": level})
            return 0
    except PermissionError as exc:
        print_json({"ok": False, "error": str(exc)})
        return 1
    except (ValueError, OSError) as exc:
        print_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
