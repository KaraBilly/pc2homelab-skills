# Architecture

## Layering

```
SKILL.md                 agent entry point: workflow, safety contract, intent routing
scripts/                 deterministic work (stdlib-only Python 3.9+)
scripts/lib/probes/      hardware / disk / network / OS probes
scripts/lib/             collector, assessment, planner, validation, state, deploy
playbooks/               Ansible: host prep, storage, shares, docker, backup, monitoring
templates/               docker-compose, smb
configs/                 OS/storage/service/risk catalogs (data, not code)
references/              long-form docs + JSON Schemas
state/                   runtime state (git-ignored)
tests/                   stdlib unittest suite
```

The agent reads `SKILL.md` and `references/*`; it *runs* `scripts/*`. No logic lives
only in prose: every claim in `SKILL.md` has a script or config behind it.

## Data flow

```
live host
  │  detect_hardware / detect_disks / detect_network / detect_os   (read-only)
  ▼
state/*.json ──► collect_system_info.py ──► state/inventory.json
                                                │
requirements.yaml ──────────────────────────────┤
                                                ▼
                                     generate_plan.py
                                       │ assessment.json/md   (recommendation + risks)
                                       │ deployment_plan.yaml (phased steps)
                                       ▼
                              validate_system.py --mode plan   (static checks)
                                                │
                          user approval (digest) ┤
                                                ▼
                     manage_state.py + playbooks/ + deploy_service.py
                                                │
                                    health_check.py / check_backup.py
```

## Why Python, Ansible and Compose together

| Layer | Use it for | Why not the others |
| --- | --- | --- |
| Python probes | Collecting facts, normalizing, scoring, planning | Ansible is for convergence, not analysis; shell is unparsable |
| Ansible | Host convergence: packages, users, dirs, services | Compose cannot install packages or manage users |
| Compose | Application stacks, one project per app | Ansible `docker_container` obscures the compose file users must edit |
| Bash | Nothing in this skill by default | Untestable, no structured errors |

## Module boundaries

- `probes/*` never mutate, never raise on tool failure, and return tri-state evidence.
- `assessment.py` is pure: `(inventory, requirements, configs) → assessment`. Testable without a host.
- `planner.py` is pure: `(inventory, requirements, scope) → plan`. Every step is data.
- `validation.py` enforces the plan contracts and re-reads live state in preflight.
- `state.py` is the only writer of `execution_state.json`; it enforces approval gates.
- `deploy.py` renders and starts exactly one stack; it never touches host networking/storage.

## Extension points

- **New OS profile**: add to `configs/os_profiles.yaml`; add an adapter note in `references/supported_os.md`.
- **New service**: add a catalog entry in `configs/services.yaml`, a compose template, and an
  `_env_for()` branch in `deploy.py`. Ports must bind to `127.0.0.1` by default.
- **New risk rule**: add a `command_overrides` pattern in `configs/risk_levels.yaml`.
- **New probe**: implement in `scripts/lib/probes/`, return `(data, state, error, probes)`.

## Non-goals (Phase 1)

- Unattended OS installation (BIOS/USB is physically out of reach).
- Automating Unraid/TrueNAS web UIs.
- MCP server as a hard dependency (optional, Phase 3+).
- Windows/macOS as *target* operating systems. They can run the detection probes
  for convenience, but every planning recommendation is Linux.
