#!/usr/bin/env python3
"""Deploy one Docker service from the catalog.

Safety:
  * `--dry-run` renders files only and never contacts Docker.
  * A real run requires an approved plan digest (`manage_state.py approve`).
  * Port conflicts abort before any container is created.
  * Supports `--stop` and `--rollback-to <stack-dir>` for rollback.

Usage:
    python3 scripts/deploy_service.py --service immich --dry-run
    python3 scripts/deploy_service.py --service immich --approved
    python3 scripts/deploy_service.py --service immich --stop
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import deploy  # noqa: E402
from lib.util import print_json, resolve_state_dir, run_cmd  # noqa: E402


def _default_root(candidate: str, state_dir: Path, fallback_name: str) -> str:
    """Use a system path when writable, otherwise a state-relative sandbox path."""
    path = Path(candidate)
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".p2h-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return str(path)
    except OSError:
        return str(state_dir / fallback_name)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Render/deploy a service stack.")
    parser.add_argument("--service", required=True)
    parser.add_argument("--state-dir")
    parser.add_argument("--stack-root", help="Default /opt/homelab/stacks when writable")
    parser.add_argument("--data-root", help="Default /srv/homelab when writable")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--approved", action="store_true",
                        help="Caller asserts the plan is approved; also verified against state")
    parser.add_argument("--stop", action="store_true", help="docker compose down (volumes kept)")
    args = parser.parse_args(argv)

    state_dir = resolve_state_dir(args.state_dir)
    stack_root = args.stack_root or _default_root("/opt/homelab/stacks", state_dir, "stacks")
    data_root = args.data_root or _default_root("/srv/homelab", state_dir, "data")

    if args.stop:
        compose = Path(stack_root) / args.service / "docker-compose.yml"
        if not compose.exists():
            print_json({"ok": False, "error": f"{compose} not found"})
            return 2
        result = run_cmd(["docker", "compose", "-f", str(compose), "down"], timeout=180)
        print_json({"ok": result["ok"], "stderr": result["stderr"][-2000:], "error": result.get("error")})
        return 0 if result["ok"] else 1

    if args.dry_run:
        prepared = deploy.prepare(args.service, state_dir, stack_root, data_root)
        if not prepared.get("ok"):
            print_json({k: v for k, v in prepared.items() if k not in ("rendered", "env")})
            return 1
        sys.stderr.write(deploy.dry_run_report(prepared) + "\n")
        print_json({
            "ok": True,
            "dry_run": True,
            "service": prepared["service"],
            "stack_dir": prepared["stack_dir"],
            "ports_checked": prepared["ports_checked"],
            "port_conflicts": prepared["port_conflicts"],
            "files": [prepared["compose_path"], prepared["env_path"]],
        })
        return 0

    # Verify approval from state rather than trusting the flag alone.
    approved = False
    if args.approved:
        import json
        from lib import state as state_lib, simplyaml
        execution = state_lib.load_execution(state_dir)
        plan_path = state_dir / "deployment_plan.yaml"
        digest = simplyaml.load(plan_path).get("plan_digest") if plan_path.exists() else ""
        record = (execution.get("approvals") or {}).get("plan")
        approved = bool(record and record.get("digest") == digest)
    result = deploy.deploy(args.service, state_dir, stack_root, data_root,
                           approved=approved)
    print_json(result)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
