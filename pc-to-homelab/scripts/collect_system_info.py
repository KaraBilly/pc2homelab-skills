#!/usr/bin/env python3
"""Collect a complete read-only hardware inventory.

Usage:
    python3 scripts/collect_system_info.py [--state-dir DIR] [--output FILE]
                                          [--summary] [--quiet]

Exit codes:
    0  inventory collected (some fields may be unknown/permission)
    2  no writable state directory
    3  unexpected internal error
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.collector import collect, summarize  # noqa: E402
from lib.util import atomic_write_json, now_iso, print_json, resolve_state_dir, warn  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only hardware inventory for PC-to-Homelab.")
    parser.add_argument("--state-dir", help="Directory for state files")
    parser.add_argument("--output", help="Write inventory JSON here (default: <state>/inventory.json)")
    parser.add_argument("--summary", action="store_true", help="Also print a human-readable summary")
    parser.add_argument("--quiet", action="store_true", help="Do not print JSON to stdout")
    args = parser.parse_args(argv)

    try:
        inventory = collect()
    except Exception as exc:  # noqa: BLE001 - top-level guard for agent runtime
        warn(f"inventory failed: {type(exc).__name__}: {exc}")
        return 3

    try:
        state_dir = resolve_state_dir(args.state_dir)
    except SystemExit:
        # Still emit the inventory; persistence failed but detection succeeded.
        warn("no writable state directory; emitting inventory to stdout only")
        if not args.quiet:
            print_json(inventory)
        return 2

    output = Path(args.output).expanduser() if args.output else state_dir / "inventory.json"
    inventory["state_dir"] = str(state_dir)
    inventory["persisted_at"] = now_iso()
    atomic_write_json(output, inventory)

    if not args.quiet:
        print_json(inventory)
    if args.summary:
        sys.stderr.write("\n" + summarize(inventory) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
