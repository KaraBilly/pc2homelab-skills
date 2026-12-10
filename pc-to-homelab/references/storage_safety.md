# Storage Safety

This is the highest-priority module in the PRD. Read it before any storage step.

## The four protection tiers (never conflate them)

| Tier | Survives | Does NOT survive |
| --- | --- | --- |
| RAID / parity / ZFS redundancy | one disk failure while online | controller failure, filesystem corruption, ransomware, deletion |
| Filesystem snapshot (Btrfs/ZFS) | accidental edit/delete on the same pool | pool loss, disk failure, ransomware that hits snapshots |
| Local backup | pool loss, deletion, corruption | fire, flood, theft, surge |
| Offsite backup | site loss | unverified restores |

A plan that says "parity protects our photos" is wrong. Say "parity tolerates one
disk failure; backups are still required".

## Hard rules enforced by code

1. `detect_disks.py` marks every disk `data_risk: safe_to_use | protected | unknown`.
   Only `safe_to_use` can ever become a target. Evidence comes from lsblk signatures,
   blkid, mount table, and managed-layer detection (LUKS/LVM/ZFS/mdadm).
2. `boot_disk: true` is always excluded and never targets.
3. `validate_system.py --preflight` re-reads live disks and fails on:
   missing target, serial mismatch, protected disk, boot disk, SMART failure.
4. `playbooks/configure_storage.yml` asserts, per disk: type is `disk`, no children,
   no fstype, no mountpoints, and the serial matches the approved list. `force: false`.
5. Formatting requires `destructive_confirmation: "CONFIRM DESTRUCTIVE"` and a
   `manage_state.py approve --kind destructive:<step>` record.

## Identity, not device names

`/dev/sdb` can become `/dev/sdc` after a reboot. Every target is recorded as:

```
{ "name": "sdb", "path": "/dev/sdb", "serial": "WD-WCC4E...", "model": "WDC WD40EFRX",
  "size_bytes": 4000787030016, "wwn": "0x50014ee2..." }
```

When asking the user, present serial + model + size, not just `/dev/sdb`.

## Layout selection (see `configs/storage_profiles.yaml`)

| Disks | Equal sizes | Recommended | Notes |
| --- | --- | --- | --- |
| 1 | — | ext4 single | no redundancy; OS or scratch only |
| 2 | any | Btrfs RAID1 (or ext4+mdadm RAID1) | usable ≈ smaller disk |
| 3 | yes | ZFS RAIDZ1 or mdadm RAID5 | RAID5 has write-hole risk; prefer RAIDZ1 |
| 3+ | no | SnapRAID + mergerfs | parity disk ≥ largest data disk |
| 4+ | yes | ZFS RAIDZ2 | two-disk tolerance; needs RAM |
| any (Unraid) | no | Unraid array | parity + mixed sizes; license |

ZFS RAM guidance: about 1 GiB per TiB raw, plus a base. Below that, prefer ext4/Btrfs.
Never put ZFS on top of mdadm or hardware RAID.

## Pre-format checklist (present to the user verbatim)

1. Target device path: `/dev/sdX`
2. Serial: `...` (must match the approved list)
3. Model and size: `...`
4. Current state: partition table, filesystems, mount points, `data_risk` reasons
5. Estimated data at risk: `... GB` (0 only if `safe_to_use` was proven)
6. Rollback: **none**. Recovery requires a backup.
7. Exact command(s) to run.

Only after the user types/approves the confirmation phrase may the step proceed.

## Capacity expectations

- ext4/xfs: ~3% metadata overhead; keep 10% free.
- Btrfs RAID1 / ZFS mirror: ~50% usable.
- RAIDZ1: `(n-1)/n`; RAIDZ2: `(n-2)/n`.
- Unraid: parity consumes the largest drive.
- SnapRAID: all data drives usable minus parity drive.
- Snapshots are not free space; budget 10-20%.

## Existing data

If `existing_data_must_be_preserved: true` (the default):

- Never propose in-place OS replacement on a disk holding data.
- Propose: add a new disk, copy, verify checksums, then decommission the old one.
- The planner records an explicit reject reason for OS profiles that cannot guarantee this.
