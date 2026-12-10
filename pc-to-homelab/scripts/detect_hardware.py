#!/usr/bin/env python3
"""Hardware-only detection wrapper (CPU, memory, board, GPU, USB, power).

Kept separate from collect_system_info.py so an agent can ask for just the
compute facts. Writes <state>/hardware.json.

Usage:
    python3 scripts/detect_hardware.py [--state-dir DIR] [--summary] [--quiet]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.probes.compute import detect_compute  # noqa: E402
from lib.util import atomic_write_json, hostname, now_iso, print_json, resolve_state_dir, warn  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Detect CPU/memory/board/GPU/power (read-only).")
    parser.add_argument("--state-dir")
    parser.add_argument("--output")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        payload = detect_compute()
    except Exception as exc:  # noqa: BLE001
        warn(f"hardware detection failed: {type(exc).__name__}: {exc}")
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
        output = Path(args.output).expanduser() if args.output else state_dir / "hardware.json"
        atomic_write_json(output, result)
        result["state_dir"] = str(state_dir)
    except SystemExit:
        warn("no writable state directory; emitting to stdout only")

    if not args.quiet:
        print_json(result)
    if args.summary:
        cpu = result["cpu"]
        mem = result["memory"]
        sys.stderr.write(
            f"{result['hostname']}: {cpu.get('model')} ({cpu.get('cores')}C/{cpu.get('threads')}T), "
            f"{mem.get('total_gb')} GB RAM, {len(result['gpu'])} GPU(s)\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
