# State Files

All state lives under the resolved state directory (default `<skill>/state`, falling back
to `./.p2h-state` then `~/.local/state/pc-to-homelab`). Files are written atomically.

## inventory.json

Produced by `collect_system_info.py`. Shape: `references/schemas/inventory.schema.json`.

Key fields the agent relies on:

- `states.*.state` — one of `detected|unknown|failed|unavailable|permission|not_applicable`.
- `disks[].data_risk` — `safe_to_use|protected|unknown`.
- `disks[].serial` — required before any destructive plan.
- `warnings[]` — `{code, severity, message, remediation}`.
- `read_only: true`, `mutation_performed: false`.

## deployment_plan.yaml

Produced by `generate_plan.py`. Shape: `references/schemas/deployment_plan.schema.json`.

Each step: `id, phase, title, kind, level, approval, idempotent, commands[], verify,
abort_if, rollback, destructive_targets[], depends_on[], confirm_phrase, status`.
`plan_digest` is a sha256 prefix over the canonical plan, excluding volatile
timestamps and the digest field itself. Execution and validation recompute it
from the plan's content and compare: editing any step after approval
invalidates that approval.

`candidate_disk_targets` lists disks the probe proved empty. They are
candidates, not approval. `scripts/confirm_targets.py --target NAME:SERIAL`
re-verifies each serial against the candidate and writes
`approved_disk_targets`; the plan digest changes at that point, so the plan
must be approved again.

## execution_state.json

Written only by `manage_state.py`.

```json
{
  "schema_version": "1.0",
  "created_at": "...",
  "updated_at": "...",
  "plan": {"digest": "...", "scope": "all", "hostname": "...", "bound_at": "..."},
  "approvals": {
    "plan": {"digest": "...", "approved_at": "...", "approver": "user", "note": "..."},
    "destructive:configure-storage": {"digest": "...", "approved_at": "..."}
  },
  "steps": {
    "detect-hardware": {"status": "done", "level": 0, "attempts": 1, "updated_at": "..."}
  },
  "resume": {"last_completed": "...", "next_pending": "...", "failed_step": null},
  "history": [{"at": "...", "event": "step", "step": "...", "status": "..."}]
}
```

Approval gates:
- Level ≥2 start requires `approvals.plan.digest == current plan digest`.
- Level 3 start additionally requires `approvals["destructive:<step>"]` and
  `confirmation == "CONFIRM DESTRUCTIVE"`.

## service_registry.json

`{ "services": { "immich": { "stack_dir", "compose_path", "image", "deployed_at", "status" } } }`

## storage_map.json

`{ "mounts": [ { "disk", "serial", "mountpoint", "fstype", "uuid" } ] }`

## backup_status.json

```json
{ "jobs": { "restic-local": {
    "status", "repository", "tier", "offsite", "manifest_dir", "manifest"
} } }
```

`status` values that count as healthy: `ok`, `success`, `verified`. `configured` means
the timer exists but the job has not completed a run yet; `health_check.py` reports that
as an `info` ("not run yet"), not a failure. Anything else raises a warning.

`manifest_dir` is written by `playbooks/configure_backup.yml`. The backup script writes
`<manifest_dir>/manifest.json` after every `restic backup`; `check_backup.py
--restore-drill <dir> --manifest <that file>` hashes the restored tree against it.

## validation_report.json

Latest `validate_system.py` output (`mode: plan|preflight`, `ok`, `findings[]`).

## health_report.json

Latest `health_check.py` output: `overall`, `memory`, `filesystems`, `disks`, `docker`,
`backups`, `warnings`.

## Secrets

Never store secrets in state. `deploy.py` writes env files with mode 0600; `state.py`
masks password/token/secret/key-looking fields before persisting anything.
