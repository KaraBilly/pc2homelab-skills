#!/usr/bin/env python3
"""Disk inventory and SMART detection. Strictly read-only.

Guarantees:
  * Never formats, partitions, mounts, wipes or writes to any block device.
  * Marks each disk `safe_to_use` only when no data signature was found.
  * Reports unknown/failed/permission states instead of guessing.

Usage:
    python3 scripts/detect_disks.py [--state-dir DIR] [--summary] [--quiet]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.probes.disks import detect_disks  # noqa: E402
from lib.util import atomic_write_json, hostname, human_bytes, now_iso, print_json, resolve_state_dir, warn  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only disk/SMART inventory.")
    parser.add_argument("--state-dir")
    parser.add_argument("--output")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        payload = detect_disks()
    except Exception as exc:  # noqa: BLE001
        warn(f"disk detection failed: {type(exc).__name__}: {exc}")
        return 3

    result = {
        "schema_version": "1.0",
        "generated_at": now_iso(),
        "hostname": hostname(),
        "read_only": True,
        "mutation_performed": False,
        **payload,
    }
    try:
        state_dir = resolve_state_dir(args.state_dir)
        output = Path(args.output).expanduser() if args.output else state_dir / "disk_inventory.json"
        atomic_write_json(output, result)
        result["state_dir"] = str(state_dir)
    except SystemExit:
        warn("no writable state directory; emitting to stdout only")

    if not args.quiet:
        print_json(result)
    if args.summary:
        lines = [f"{result['hostname']}: {len(result['disks'])} disk(s)"]
        for disk in result["disks"]:
            smart = disk.get("smart") or {}
            health = "?"
            if smart.get("state") == "detected":
                health = "PASS" if smart.get("health_passed") else "FAIL"
            else:
                health = smart.get("state")
            lines.append(
                f"  {disk['path']} {human_bytes(disk.get('size_bytes'))} "
                f"[{disk.get('media_type')}] SN={disk.get('serial') or '?'} "
                f"risk={disk.get('data_risk')} smart={health}"
                + (" BOOT" if disk.get("boot_disk") else "")
            )
        sys.stderr.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
