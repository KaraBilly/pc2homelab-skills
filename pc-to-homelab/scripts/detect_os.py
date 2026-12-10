#!/usr/bin/env python3
"""Operating system, boot mode, Docker and virtualization detection.

Read-only.

Usage:
    python3 scripts/detect_os.py [--state-dir DIR] [--summary] [--quiet]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.probes.osinfo import detect_storage_os  # noqa: E402
from lib.util import atomic_write_json, hostname, now_iso, print_json, resolve_state_dir, warn  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only OS/boot/Docker detection.")
    parser.add_argument("--state-dir")
    parser.add_argument("--output")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        payload = detect_storage_os()
    except Exception as exc:  # noqa: BLE001
        warn(f"OS detection failed: {type(exc).__name__}: {exc}")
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
        output = Path(args.output).expanduser() if args.output else state_dir / "os_inventory.json"
        atomic_write_json(output, result)
        result["state_dir"] = str(state_dir)
    except SystemExit:
        warn("no writable state directory; emitting to stdout only")

    if not args.quiet:
        print_json(result)
    if args.summary:
        current = result["current"]
        sys.stderr.write(
            f"{result['hostname']}: {current.get('pretty_name')} "
            f"({current.get('family')}), {result['boot'].get('firmware')}, "
            f"docker={'yes' if result['docker'].get('installed') else 'no'}\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
