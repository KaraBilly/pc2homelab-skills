# Risk Levels and Approval

Source of truth: `configs/risk_levels.yaml`. This page is the agent-facing summary.

## Levels

| Level | Name | Auto? | Approval | Examples |
| --- | --- | --- | --- | --- |
| 0 | readonly | yes | none | detection, SMART read, container list, logs |
| 1 | low-risk | yes | show changes | create dirs under `/srv/homelab`, render compose without starting, deploy a stateless stack, health checks |
| 2 | confirm | no | explicit | network config, firewall, packages, mounts, storage config on blank disks, core service updates |
| 3 | destructive | no | separate + phrase | mkfs/wipefs/sgdisk/parted, delete partitions, zpool create/destroy, mdadm create, OS reinstall, delete data, boot config, rebuild RAID/ZFS |

## Enforcement points

- **Plan generation**: every step carries `level` + `approval`; `validation.validate_plan`
  rejects a step whose declared level is below the level implied by its commands.
- **Execution**: `state.record_step` refuses to start a level ≥2 step without an approved
  plan digest, and a level-3 step without `destructive:<step>` approval + the phrase.
- **Storage**: `validate_system.py --preflight` re-checks serials and data risk live.
- **Playbooks**: storage asserts the phrase and serial match; package/network playbooks
  assert their `confirm_*` variable.

## Command-derived minimum levels

`classify_command()` applies `command_overrides` before any step declares its level:

| Pattern | Min level |
| --- | --- |
| `mkfs.*`, `wipefs`, `sgdisk`, `parted ... mklabel/rm`, `dd of=/dev/`, `zpool create/destroy`, `mdadm --create`, `grub-install`, `bootctl` | 3 |
| `systemctl stop/disable`, `ufw allow/deny/enable`, `netplan apply`, `apt install/remove`, `docker rm`, `docker compose down` | 2 |
| `prepare_system.yml`, `install_docker.yml`, `configure_network.yml`, `configure_backup.yml` | 2 |
| `configure_storage.yml` | 3 |

If a new playbook or command can destroy or expose data, add a rule here first.

## What a Level 3 confirmation must contain

1. Target device path
2. Serial number
3. Model and size
4. Current data state (partitions, filesystems, mounts, `data_risk` reasons)
5. Predicted effect and data at risk
6. Rollback probability (usually **none**)
7. Exact command text

Record the approval:

```bash
python3 scripts/manage_state.py --state-dir state approve \
  --kind destructive:configure-storage --digest "<targets digest>" --note "user approved 2026-..."
```

## Protected paths

Writes to `/boot`, `/etc/fstab`, `/etc/ssh`, `/etc/netplan`, `/etc/systemd`, `/etc/passwd`,
`/etc/shadow`, `/etc/sudoers`, `~/.ssh` require a named Level 2/3 step. Level 1 steps must
never touch them.

## Refusal phrases

- Missing serial: "I can't confirm this is the right disk without a serial number."
- Protected disk: "This disk has data on it (`<reasons>`). I won't format it."
- Destructive without approval: "This needs a separate confirmation. Here is exactly what
  would run."
