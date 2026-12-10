#!/usr/bin/env python3
"""Render the installation guide for a target OS. Never executes the steps.

This satisfies PRD Module 5: the agent produces media/BIOS/installer guidance
and hands physical actions to the user.

Usage:
    python3 scripts/os_install_guide.py --os debian [--device /dev/sdX] [--iso PATH]
    python3 scripts/os_install_guide.py --list
    python3 scripts/os_install_guide.py --os ubuntu-server --json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import simplyaml  # noqa: E402
from lib.util import hostname, print_json, skill_root  # noqa: E402


def load_profiles() -> dict:
    return simplyaml.load(skill_root() / "configs" / "os_install_steps.yaml").get("profiles", {})


def render(profile_id: str, profile: dict, device: str, iso: str, host: str) -> str:
    def subst(text: str) -> str:
        return text.replace("{device}", device).replace("{iso}", iso).replace("{host}", host)

    lines = [
        f"# Installation guide: {profile.get('display_name', profile_id)}",
        "",
        f"ISO: {profile.get('iso_url')}",
        f"Media tool: {profile.get('media_tool')}",
        "",
        "## Steps",
    ]
    for index, step in enumerate(profile.get("steps", []), 1):
        lines.append(f"{index}. {subst(step)}")
    checks = profile.get("bios_checks", [])
    if checks:
        lines.append("")
        lines.append("## Firmware / BIOS checks")
        for check in checks:
            lines.append(f"- {check}")
    lines.append("")
    lines.append("## Rollback")
    lines.append(profile.get("rollback", "Unknown."))
    if "<device>" in device or device in ("", "/dev/sdX"):
        lines.append("")
        lines.append(
            "NOTE: device placeholder not resolved. Confirm the USB device path with "
            "`lsblk -o NAME,SIZE,MODEL,TRAN` before showing a write command."
        )
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Print OS installation guidance (no execution).")
    parser.add_argument("--os", help="Profile id: debian, ubuntu-server, openmediavault, ...")
    parser.add_argument("--device", default="/dev/sdX", help="USB device path (for the dd command)")
    parser.add_argument("--iso", default="<iso-path>", help="ISO file path")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    profiles = load_profiles()
    if args.list:
        print_json({"profiles": [
            {"id": key, "name": value.get("display_name"), "iso_url": value.get("iso_url")}
            for key, value in profiles.items()
        ]})
        return 0
    if not args.os:
        parser.error("--os is required (or use --list)")
    if args.os not in profiles:
        print_json({"ok": False, "error": f"unknown OS profile {args.os}", "available": list(profiles)})
        return 2

    profile = profiles[args.os]
    if args.json:
        print_json({
            "ok": True,
            "os": args.os,
            "profile": profile,
            "resolved": {
                "device": args.device,
                "iso": args.iso,
                "hostname": hostname(),
            },
            "executes_mutating_commands": False,
        })
        return 0
    sys.stdout.write(render(args.os, profile, args.device, args.iso, hostname()) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
