#!/usr/bin/env python3
"""Network interface, link speed, gateway, DNS and used-port detection.

Read-only. Contains no interface-modifying commands.

Usage:
    python3 scripts/detect_network.py [--state-dir DIR] [--summary] [--quiet]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.probes.network import detect_storage_network  # noqa: E402
from lib.util import atomic_write_json, hostname, now_iso, print_json, resolve_state_dir, warn  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only network inventory.")
    parser.add_argument("--state-dir")
    parser.add_argument("--output")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        payload = detect_storage_network()
    except Exception as exc:  # noqa: BLE001
        warn(f"network detection failed: {type(exc).__name__}: {exc}")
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
        output = Path(args.output).expanduser() if args.output else state_dir / "network_inventory.json"
        atomic_write_json(output, result)
        result["state_dir"] = str(state_dir)
    except SystemExit:
        warn("no writable state directory; emitting to stdout only")

    if not args.quiet:
        print_json(result)
    if args.summary:
        lines = [f"{result['hostname']}: {result['wired_link_class']} wired, gateway {result['gateway']}"]
        for iface in result["interfaces"]:
            speed = f"{iface['link_speed_mbps']} Mb/s" if iface.get("link_speed_mbps") else "speed unknown"
            lines.append(
                f"  {iface['name']}: {iface.get('ipv4') or '-'} {iface['operstate']} {speed}"
                + (" (virtual)" if iface.get("virtual") else "")
            )
        if result["used_ports"]:
            lines.append(f"  used ports: {', '.join(str(p) for p in result['used_ports'][:20])}")
        sys.stderr.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
