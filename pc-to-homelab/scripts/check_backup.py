#!/usr/bin/env python3
"""Backup status, restore-drill verification and manifest checks.

Read-only unless `--restore-drill` is given, which only writes into an empty
directory provided by the caller.

Usage:
    python3 scripts/check_backup.py [--state-dir DIR]
    python3 scripts/check_backup.py --verify-last
    python3 scripts/check_backup.py --restore-drill /tmp/restore-test
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.util import print_json, read_json, resolve_state_dir  # noqa: E402


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_manifest(manifest: Dict) -> Dict:
    base = Path(manifest.get("base", "."))
    results = []
    ok = True
    for entry in manifest.get("files", []):
        path = base / entry["path"]
        if not path.exists():
            ok = False
            results.append({"path": entry["path"], "status": "missing"})
            continue
        actual = _digest(path)
        match = actual == entry.get("sha256")
        ok = ok and match
        results.append({"path": entry["path"], "status": "ok" if match else "hash-mismatch"})
    return {"ok": ok, "checked": len(results), "results": results}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Inspect backups and verify restores.")
    parser.add_argument("--state-dir")
    parser.add_argument("--verify-last", action="store_true",
                        help="Verify the most recent backup manifest")
    parser.add_argument("--restore-drill", metavar="EMPTY_DIR",
                        help="Verify a restored tree against its manifest")
    args = parser.parse_args(argv)
    state_dir = resolve_state_dir(args.state_dir)

    status_path = state_dir / "backup_status.json"
    status = read_json(status_path) if status_path.exists() else {"jobs": {}}
    jobs = status.get("jobs") or {}

    if args.restore_drill:
        target = Path(args.restore_drill).expanduser()
        manifest_path = target / "manifest.json"
        if not manifest_path.exists():
            print_json({"ok": False, "error": f"{manifest_path} not found"})
            return 2
        result = verify_manifest(read_json(manifest_path))
        print_json({"mode": "restore-drill", **result})
        return 0 if result["ok"] else 1

    if args.verify_last:
        latest = None
        for job, info in jobs.items():
            manifest = info.get("manifest")
            if manifest and Path(manifest).exists():
                latest = (job, Path(manifest))
                break
        if not latest:
            print_json({"ok": False, "error": "no backup manifest recorded"})
            return 2
        result = verify_manifest(read_json(latest[1]))
        print_json({"mode": "verify-last", "job": latest[0], **result})
        return 0 if result["ok"] else 1

    print_json({
        "schema_version": "1.0",
        "state": status.get("state", "unknown" if not jobs else "recorded"),
        "job_count": len(jobs),
        "jobs": jobs,
        "note": "A backup is not verified until a restore drill passes.",
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
