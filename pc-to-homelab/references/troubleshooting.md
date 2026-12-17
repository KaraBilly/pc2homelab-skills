# Troubleshooting

Diagnose in this order: **state file → probe evidence → live command → hypothesis**.
Never guess from the conversation alone.

## Detection problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `disks.state = not_applicable` | running on macOS/Windows or in a container | run on the target host |
| `disks.state = failed`, error `command not found` | `lsblk` missing | `apt install util-linux` |
| `smart.state = unavailable` | smartmontools not installed | `apt install smartmontools` |
| `smart.state = permission` | not root | re-run with `sudo` |
| `memory.type = null`, warning `dmidecode needs root` | no privilege for DMI | `sudo`; capacity still correct |
| `link_speed_mbps = null` | interface down or driver hides speed | `ethtool <iface>`; check cable |
| `os.state = unavailable` | no `/etc/os-release` (non-Linux) | target host only |
| `cpu.state = not_applicable` | macOS/Windows | target host only |
| `probes` shows repeated `timed_out` | hung tool | check `smartctl` on a dying disk; try `-d sat` |

## Planning problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| recommendation looks odd | requirements defaults | re-run with the real `requirements.yaml` |
| `no-data-disks` high risk | all disks are boot/protected/too small | exclude the OS disk; add a data disk |
| `low-ram` | < 16 GB with Immich | add RAM or drop Immich |
| validation `understated-risk` | step level below command | raise the step level or add a risk rule |
| `plan-digest-mismatch` | plan regenerated after approval | re-approve the new digest |
| `dependency-cycle` | edited `depends_on` | remove the loop |

## Preflight failures

| Code | Meaning | Action |
| --- | --- | --- |
| `no-explicit-targets` | no approved disk list | ask the user, then record targets |
| `target-missing` | disk disappeared | check cabling/controller; do not substitute |
| `serial-mismatch` | different disk at that name | abort. Never "just use sdb" |
| `target-has-data` | protected disk | stop; confirm data handling with the user |
| `target-is-boot-disk` | would format the OS | stop; re-plan |
| `target-smart-failing` | disk is dying | replace it |

## Deployment problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `port conflict` | host service on the same port | change `*_PORT` in the stack env |
| `docker not installed` | playbook not run | `install_docker.yml` |
| `docker network` error | `homelab` network missing | `docker network create homelab` |
| container `unhealthy` | bad env/creds or slow start | `docker logs <name>`; check env file mode 600 and values |
| Immich login broken after update | version mismatch server vs ML | pin both to the same tag |
| Tailscale re-registers | state dir not persisted | fix `TS_STATE_DIR_HOST`, restart |
| permission denied on `/srv` | uid/gid mismatch | set `PUID`/`PGID` or fix ownership |

## Backup problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| `backup-failed` | timer failed | `journalctl -u p2h-backup -n 100` |
| `backup-not-run-yet` | job configured, no completed run | run `systemctl start p2h-backup.service` once |
| restore drill hash mismatch | corrupt repo, or the drill checked the wrong tree | pass `--restore-drill <dir>`; it must be the restored copy, not the source |
| no manifest | backup never ran | run the job once; it writes `<repository>/manifests/manifest.json` |

## Recovery rules

1. A failed app never justifies reinstalling the OS.
2. A failed step is resumable: fix, `manage_state.py step --id X --status pending`, retry.
3. Roll back a container to the previous tag; keep volumes.
4. If data is involved, stop and ask. Do not "clean up" disks to make an error go away.
