"""Execution-state manager: approval, progress, resume, change log.

State is the only source of truth for progress (PRD section 7). Nothing here
executes deployment steps; it records what happened and what was approved.

Files (all under the state directory):
  execution_state.json  approvals, step status, resume pointer, change log
  service_registry.json deployed stacks, versions, image digests
  storage_map.json      disk -> filesystem -> mountpoint mapping
  backup_status.json    last backup/restore per job
  validation_report.json latest validation output
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from . import simplyaml
from .planhash import verify_plan_digest
from .util import atomic_write_json, mask_secret, now_iso, read_json

STATE_FILE = "execution_state.json"


def load_execution(state_dir: Path) -> Dict[str, Any]:
    path = state_dir / STATE_FILE
    if path.exists():
        return read_json(path)
    return {
        "schema_version": "1.0",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "plan": None,
        "approvals": {},
        "steps": {},
        "history": [],
        "resume": {"last_completed": None, "next_pending": None},
    }


def save_execution(state_dir: Path, state: Dict[str, Any]) -> None:
    state["updated_at"] = now_iso()
    atomic_write_json(state_dir / STATE_FILE, state)


def approve(state_dir: Path, kind: str, digest: str, approver: str = "user",
            note: Optional[str] = None) -> Dict[str, Any]:
    state = load_execution(state_dir)
    state["approvals"][kind] = {
        "digest": digest,
        "approved_at": now_iso(),
        "approver": approver,
        "note": note,
    }
    _log(state, "approval", {"kind": kind, "digest": digest, "approver": approver})
    save_execution(state_dir, state)
    return state["approvals"][kind]


def record_step(state_dir: Path, step_id: str, status: str, plan_digest: str,
                level: int = 0, command: Optional[str] = None,
                error: Optional[str] = None, log_path: Optional[str] = None,
                confirmation: Optional[str] = None,
                plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Record a step transition. Enforces approval gates.

    When `plan` is given, the caller-supplied `step_id` and `level` are ignored
    in favour of the plan's own values. A caller cannot lower a step's risk
    level to slip past the gate: the plan is the only source of truth for both
    the step's declared level and its dependencies.
    """
    allowed = ("pending", "running", "done", "failed", "skipped", "blocked")
    if status not in allowed:
        raise ValueError(f"status must be one of {allowed}")
    state = load_execution(state_dir)

    plan_step = _find_step(plan, step_id) if plan else None
    if plan is not None and plan_step is None:
        raise ValueError(f"step {step_id} does not exist in the bound plan")
    if plan_step is not None:
        level = int(plan_step.get("level", level))
        command = command if command is not None else None

    if state.get("plan") and state["plan"].get("digest") != plan_digest:
        raise PermissionError(
            "plan digest changed since this execution began; re-approve the new plan"
        )

    if plan is not None and plan_digest:
        if not verify_plan_digest(plan):
            raise PermissionError(
                "plan content no longer matches its digest (the plan was edited after "
                "approval); regenerate and re-approve before recording steps"
            )

    if status in ("running", "done") and level >= 2:
        approved = state["approvals"].get("plan")
        if not approved or approved.get("digest") != plan_digest:
            raise PermissionError("plan not approved; approval is required before level 2+ steps")
    if status in ("running", "done") and level >= 3:
        approved_destructive = state["approvals"].get(f"destructive:{step_id}")
        if not approved_destructive:
            raise PermissionError(
                f"destructive step {step_id} requires its own approval "
                "(manage_state.py approve --kind destructive:<step_id> --digest <targets-digest>)"
            )
        if status == "running" and confirmation != "CONFIRM DESTRUCTIVE":
            raise PermissionError("destructive confirmation phrase missing or incorrect")

    if status in ("running", "done") and plan_step is not None:
        _require_dependencies_done(state, plan, plan_step)

    previous = state["steps"].get(step_id)
    entry = {
        "status": status,
        "level": level,
        "updated_at": now_iso(),
        "attempts": (previous or {}).get("attempts", 0) + (1 if status == "running" else 0),
        "command": command,
        "error": error,
        "log_path": log_path,
    }
    if previous:
        entry["first_started_at"] = previous.get("first_started_at") or previous.get("updated_at")
    state["steps"][step_id] = entry

    if status == "done":
        state["resume"]["last_completed"] = step_id
    if status == "failed":
        state["resume"]["failed_step"] = step_id
    _log(state, "step", {"step": step_id, "status": status, "level": level,
                         "command": command, "error": error})
    save_execution(state_dir, state)
    return entry


def _find_step(plan: Optional[Dict[str, Any]], step_id: str) -> Optional[Dict[str, Any]]:
    for step in (plan or {}).get("steps", []):
        if step.get("id") == step_id:
            return step
    return None


def _require_dependencies_done(state: Dict[str, Any], plan: Dict[str, Any],
                               plan_step: Dict[str, Any]) -> None:
    """Refuse to start or finish a step whose prerequisites are not done.

    Dependency order is what keeps a destructive step from being reached before
    its verification. `next_steps()` reports the same order, but reporting is
    not enforcement.
    """
    done = {"done", "skipped"}
    missing = [
        dep for dep in plan_step.get("depends_on", [])
        if (state["steps"].get(dep) or {}).get("status") not in done
    ]
    if missing:
        raise PermissionError(
            f"step {plan_step.get('id')} depends on steps that are not done yet: "
            f"{', '.join(missing)}"
        )


def _log(state: Dict[str, Any], event: str, payload: Dict[str, Any]) -> None:
    state.setdefault("history", []).append({
        "at": now_iso(),
        "event": event,
        **payload,
    })
    # Keep the log bounded; full logs live in files.
    if len(state["history"]) > 500:
        state["history"] = state["history"][-500:]


def plan_digest_of(plan: Dict[str, Any]) -> str:
    return plan.get("plan_digest") or ""


def plan_matches_digest(plan: Dict[str, Any]) -> bool:
    """Public wrapper: does this plan's content still match its digest?"""
    return verify_plan_digest(plan)


def bind_plan(state_dir: Path, plan: Dict[str, Any]) -> Dict[str, Any]:
    if not verify_plan_digest(plan):
        raise PermissionError(
            "plan content does not match its plan_digest; regenerate the plan "
            "before binding it"
        )
    digest = plan_digest_of(plan)
    state = load_execution(state_dir)
    state["plan"] = {
        "digest": digest,
        "scope": plan.get("scope"),
        "hostname": (plan.get("generated_from") or {}).get("hostname"),
        "bound_at": now_iso(),
    }
    state["resume"]["next_pending"] = (plan.get("steps") or [{}])[0].get("id")
    _log(state, "plan-bound", {"digest": digest, "scope": plan.get("scope")})
    save_execution(state_dir, state)
    return state


def register_service(state_dir: Path, service_id: str, payload: Dict[str, Any]) -> None:
    path = state_dir / "service_registry.json"
    registry = read_json(path) if path.exists() else {"schema_version": "1.0", "services": {}}
    registry.setdefault("services", {})[service_id] = {
        **payload,
        "updated_at": now_iso(),
    }
    atomic_write_json(path, registry)


def record_storage_map(state_dir: Path, mapping: Dict[str, Any]) -> None:
    path = state_dir / "storage_map.json"
    existing = read_json(path) if path.exists() else {"schema_version": "1.0", "mounts": []}
    existing["mounts"] = [m for m in existing.get("mounts", [])
                          if m.get("mountpoint") != mapping.get("mountpoint")]
    existing["mounts"].append(mapping)
    atomic_write_json(path, existing)


def record_backup_status(state_dir: Path, job: str, payload: Dict[str, Any]) -> None:
    path = state_dir / "backup_status.json"
    status = read_json(path) if path.exists() else {"schema_version": "1.0", "jobs": {}}
    status.setdefault("jobs", {})[job] = {**payload, "updated_at": now_iso()}
    atomic_write_json(path, status)


def record_validation(state_dir: Path, payload: Dict[str, Any]) -> None:
    atomic_write_json(state_dir / "validation_report.json", payload)


def render_status(state_dir: Path) -> str:
    state = load_execution(state_dir)
    plan_path = state_dir / "deployment_plan.yaml"
    plan = simplyaml.load(plan_path) if plan_path.exists() else None
    lines = [f"Execution state: {state_dir / STATE_FILE}"]
    if state.get("plan"):
        lines.append(f"Bound plan: {state['plan'].get('digest')} (scope {state['plan'].get('scope')})")
    approvals = state.get("approvals") or {}
    lines.append("Approvals: " + (", ".join(sorted(approvals)) or "none"))
    if plan:
        totals = {"done": 0, "failed": 0, "blocked": 0, "pending": 0, "running": 0, "skipped": 0}
        for step in plan.get("steps", []):
            status = (state["steps"].get(step["id"]) or {}).get("status", "pending")
            totals[status] = totals.get(status, 0) + 1
            marker = {"done": "x", "failed": "!", "running": ">", "blocked": "~",
                      "skipped": "-", "pending": " "}.get(status, " ")
            lines.append(f"  [{marker}] {step['id']} (L{step['level']}) - {step['title']} [{status}]")
        lines.append("Totals: " + ", ".join(f"{k}={v}" for k, v in totals.items() if v))
    failed = (state.get("resume") or {}).get("failed_step")
    if failed:
        lines.append(f"Resume from failed step: {failed}")
    return "\n".join(lines)


def redact_payload(payload: Any) -> Any:
    """Defensively mask secret-looking values before persisting to state."""
    if isinstance(payload, dict):
        cleaned = {}
        for key, value in payload.items():
            if any(token in key.lower() for token in ("password", "token", "secret", "key")):
                cleaned[key] = mask_secret(str(value)) if value else value
            else:
                cleaned[key] = redact_payload(value)
        return cleaned
    if isinstance(payload, list):
        return [redact_payload(item) for item in payload]
    return payload
