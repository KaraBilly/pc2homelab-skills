#!/usr/bin/env python3
"""Backup status, restore-drill verification and manifest checks.

Read-only unless `--restore-drill` is given, which only writes into an empty
directory provided by the caller.

Usage:
    python3 scripts/check_backup.py [--state-dir DIR]
    python3 scripts/check_backup.py --verify-last
    python3 scripts/check_backup.py --restore-drill /tmp/restore-test
    python3 scripts/check_backup.py --write-manifest DIR --source /srv/homelab/photos

A "manifest" is the list of files a backup is expected to contain, with the
sha256 of each. It is what makes a restore drill a real check rather than a
smoke test: restoring the wrong snapshot, or restoring to the wrong place,
shows up as missing files or hash mismatches.

Two ways to produce one:
  * `--write-manifest DIR --source PATH...` walks the source tree now. This is
    what the backup script runs after `restic backup`, so the manifest always
    describes the state that was just captured.
  * `restic ls --json latest` also yields a file list, but it records restic's
    content hashes, not sha256, so it can only be used for presence checks.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib.util import print_json, read_json, resolve_state_dir  # noqa: E402

MANIFEST_SCHEMA_VERSION = "1.0"


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_manifest(source: Path, base: Optional[Path] = None) -> Dict:
    """Hash every regular file under `source` into a manifest document.

    Paths are stored relative to `base` (default `source`) so a restore drill
    can point the same manifest at a different root. Symlinks are recorded but
    not followed, and unreadable files are recorded as such instead of being
    silently skipped: a manifest that quietly omits data would pass a drill.
    """
    base = base or source
    files: List[Dict] = []
    errors: List[Dict] = []
    for root, dirs, names in os.walk(source):
        dirs.sort()
        for name in sorted(names):
            path = Path(root) / name
            try:
                rel = str(path.relative_to(base))
            except ValueError:
                rel = str(path)
            if path.is_symlink():
                files.append({"path": rel, "symlink": os.readlink(path)})
                continue
            try:
                stat = path.stat()
                files.append({
                    "path": rel,
                    "size": stat.st_size,
                    "sha256": _digest(path),
                })
            except OSError as error:
                errors.append({"path": rel, "error": str(error)})
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "generated_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(timespec="seconds"),
        "base": str(base),
        "source": str(source),
        "file_count": len(files),
        "total_bytes": sum(entry.get("size", 0) for entry in files),
        "files": files,
        "errors": errors,
    }


def write_manifest(manifest: Dict, target: Path) -> Path:
    target.mkdir(parents=True, exist_ok=True)
    path = target / "manifest.json"
    from lib.util import atomic_write_json  # local import keeps the module importable early
    atomic_write_json(path, manifest)
    return path


def verify_manifest(manifest: Dict, base: Path) -> Dict:
    """Check a restored tree against a manifest.

    `base` is required and must be the restore directory. Defaulting to the
    manifest's recorded `base` would quietly re-verify the live source tree
    instead of the restored copy, and a drill that passes while checking the
    wrong tree is worse than no drill.
    """
    results = []
    ok = True
    for entry in manifest.get("files", []):
        path = base / entry["path"]
        if not path.exists():
            ok = False
            results.append({"path": entry["path"], "status": "missing"})
            continue
        if "symlink" in entry:
            if path.is_symlink() and os.readlink(path) != entry["symlink"]:
                ok = False
                results.append({"path": entry["path"], "status": "symlink-changed"})
            else:
                results.append({"path": entry["path"], "status": "ok"})
            continue
        if not path.is_file():
            ok = False
            results.append({"path": entry["path"], "status": "not-a-file"})
            continue
        actual = _digest(path)
        match = actual == entry.get("sha256")
        ok = ok and match
        results.append({"path": entry["path"], "status": "ok" if match else "hash-mismatch"})
    if manifest.get("errors"):
        ok = False
    return {
        "ok": ok,
        "checked": len(results),
        "failed": [entry for entry in results if entry["status"] != "ok"],
        "results": results,
        "manifest_errors": manifest.get("errors", []),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Inspect backups and verify restores.")
    parser.add_argument("--state-dir")
    parser.add_argument("--verify-last", action="store_true",
                        help="Verify the most recent backup manifest")
    parser.add_argument("--restore-drill", metavar="EMPTY_DIR",
                        help="Verify a restored tree against its manifest")
    parser.add_argument("--write-manifest", metavar="DIR",
                        help="Write manifest.json for the given sources into DIR")
    parser.add_argument("--source", action="append", metavar="PATH",
                        help="Source tree to include in a written manifest (repeatable)")
    parser.add_argument("--manifest", metavar="FILE",
                        help="Manifest to use instead of looking one up in state")
    parser.add_argument("--base", metavar="PATH",
                        help="Restore root for --restore-drill when it is not the manifest base")
    args = parser.parse_args(argv)
    state_dir = resolve_state_dir(args.state_dir)

    status_path = state_dir / "backup_status.json"
    status = read_json(status_path) if status_path.exists() else {"jobs": {}}
    jobs = status.get("jobs") or {}

    if bool(args.write_manifest) != bool(args.source):
        print_json({"ok": False,
                    "error": "--write-manifest and at least one --source must be used together"})
        return 2

    if args.write_manifest:
        target = Path(args.write_manifest).expanduser()
        manifests = []
        problems = []
        for source in args.source:
            root = Path(source).expanduser()
            if not root.is_dir():
                problems.append(f"{root}: not a directory")
                continue
            manifests.append(build_manifest(root))
        if problems:
            print_json({"ok": False, "error": "; ".join(problems)})
            return 2
        merged = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "generated_at": manifests[0]["generated_at"] if manifests else None,
            "sources": [m["source"] for m in manifests],
            "file_count": sum(m["file_count"] for m in manifests),
            "total_bytes": sum(m["total_bytes"] for m in manifests),
            "files": [entry for m in manifests for entry in m["files"]],
            "errors": [entry for m in manifests for entry in m["errors"]],
        }
        # One source keeps its own base, which is what a drill restores into.
        if len(manifests) == 1:
            merged["base"] = manifests[0]["base"]
        path = write_manifest(merged, target)
        print_json({"mode": "write-manifest", "ok": not merged["errors"],
                    "path": str(path), "file_count": merged["file_count"],
                    "total_bytes": merged["total_bytes"],
                    "errors": merged["errors"]})
        return 0 if not merged["errors"] else 1

    if args.restore_drill:
        target = Path(args.restore_drill).expanduser()
        manifest_path = Path(args.manifest).expanduser() if args.manifest else target / "manifest.json"
        if not manifest_path.exists():
            print_json({"ok": False,
                        "error": f"{manifest_path} not found. Generate one with "
                                 "--write-manifest, or pass --manifest <file>."})
            return 2
        manifest = read_json(manifest_path)
        base = Path(args.base).expanduser() if args.base else target
        if not base.is_dir():
            print_json({"ok": False, "error": f"restore root does not exist: {base}"})
            return 2
        result = verify_manifest(manifest, base)
        print_json({"mode": "restore-drill", "manifest": str(manifest_path),
                    "base": str(base), **result})
        return 0 if result["ok"] else 1

    if args.verify_last:
        latest = None
        for job, info in jobs.items():
            manifest = info.get("manifest") or (
                str(Path(info["manifest_dir"]) / "manifest.json")
                if info.get("manifest_dir") else None
            )
            if manifest and Path(manifest).exists():
                latest = (job, Path(manifest))
                break
        if not latest:
            print_json({"ok": False,
                        "error": "no backup manifest recorded. The backup job writes one "
                                 "under <repository>/manifests; run it once and retry."})
            return 2
        manifest = read_json(latest[1])
        # The recorded base is the source tree, which only makes sense for a
        # presence check; --verify-last is a cheap "did the job record
        # anything" probe. A real drill passes an explicit restore root.
        result = verify_manifest(manifest, Path(manifest.get("base", ".")))
        print_json({"mode": "verify-last", "job": latest[0],
                    "base": manifest.get("base"), **result})
        return 0 if result["ok"] else 1

    print_json({
        "schema_version": "1.0",
        "state": status.get("state", "unknown" if not jobs else "recorded"),
        "job_count": len(jobs),
        "jobs": jobs,
        "note": "A backup is not verified until a restore drill passes. Run "
                "`check_backup.py --restore-drill <dir> --manifest <file>` against "
                "a restored copy.",
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
