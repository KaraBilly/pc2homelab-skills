#!/usr/bin/env python3
"""Host-side integration tests: run the skill inside a Linux container.

Why this exists: unit tests use fixtures, but they cannot catch real-runtime
problems such as a missing import in a rarely exercised probe path, YAML
parsing without PyYAML, file modes created by the renderer, or a CLI subcommand
dispatch bug. Those only appear when the scripts actually run on Linux.

Requirements:
  * Docker daemon reachable (`docker info`).
  * Ability to build a small Debian image (python:3.12-slim + util-linux etc).

Behaviour:
  * If Docker is unavailable the tests are SKIPPED (exit 0 with a notice) so
    `python3 -m unittest discover` stays usable on machines without Docker.
  * Set P2H_REQUIRE_DOCKER=1 to turn a missing daemon into a failure (for CI).

Run:
    python3 -m unittest tests.integration.test_linux_container -v
    P2H_REQUIRE_DOCKER=1 python3 -m unittest tests.integration.test_linux_container -v
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
IMAGE = "pc2homelab-it:local"
DOCKERFILE = SKILL_ROOT / "tests" / "integration" / "Dockerfile"
CHECKS = SKILL_ROOT / "tests" / "integration" / "linux_container_checks.py"


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, timeout=20)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _skip_or_fail(message: str) -> None:
    if os.environ.get("P2H_REQUIRE_DOCKER") == "1":
        raise AssertionError(message)
    raise unittest.SkipTest(message)


class TestLinuxContainer(unittest.TestCase):
    """The skill must work on a bare Debian container with only the stdlib."""

    @classmethod
    def setUpClass(cls):
        if not docker_available():
            _skip_or_fail("Docker daemon not reachable; skipping integration tests")
        build = subprocess.run(
            ["docker", "build", "-q", "-t", IMAGE, "-f", str(DOCKERFILE), str(SKILL_ROOT)],
            capture_output=True, text=True, timeout=900,
        )
        if build.returncode != 0:
            raise AssertionError(f"docker build failed:\n{build.stdout[-2000:]}\n{build.stderr[-2000:]}")

    def _run_checks(self, user_args) -> dict:
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{SKILL_ROOT}:/skill:ro",
            "-w", "/skill",
            "--tmpfs", "/tmp:rw,exec",
            *user_args,
            IMAGE,
            "python3", "tests/integration/linux_container_checks.py",
            "--skill", "/skill", "--state", "/tmp/p2h-it",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        raw = result.stdout
        start = raw.find("{")
        if start == -1:
            self.fail(f"no JSON from container:\nstdout={raw[-2000:]}\nstderr={result.stderr[-2000:]}")
        return json.loads(raw[start:])

    def test_full_linux_workflow_as_root(self):
        payload = self._run_checks([])
        failures = [c for c in payload["checks"] if not c["ok"]]
        self.assertEqual(
            failures, [],
            "integration failures:\n" + "\n".join(
                f"- {c['name']}: {c['detail'][:500]}" for c in failures
            ),
        )
        self.assertGreaterEqual(payload["passed"], 70,
                                f"expected a broad check set, got {payload['passed']}")

    def test_readonly_path_makes_no_writes(self):
        """Detection/planning must not write into the skill directory.

        The mount is read-only, so a write would fail loudly rather than
        silently succeed; on top of that, compare a content hash of the tree
        before and after to prove nothing was modified (e.g. via a writable
        subpath or a mounted overlay).
        """
        if not docker_available():
            _skip_or_fail("Docker not available")
        script = (
            "set -e; "
            "before=$(cd /skill && find . -type f -not -path './state/*' "
            "-not -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum | sha256sum); "
            "python3 scripts/collect_system_info.py --state-dir /tmp/s --quiet >/dev/null; "
            "python3 scripts/generate_plan.py --state-dir /tmp/s --scope all >/dev/null 2>&1 || true; "
            "after=$(cd /skill && find . -type f -not -path './state/*' "
            "-not -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum | sha256sum); "
            "echo \"before=$before\"; echo \"after=$after\"; "
            "[ \"$before\" = \"$after\" ]"
        )
        result = subprocess.run(
            ["docker", "run", "--rm",
             "-v", f"{SKILL_ROOT}:/skill:ro",
             "-w", "/skill",
             "--tmpfs", "/tmp:rw,exec",
             IMAGE,
             "sh", "-c", script],
            capture_output=True, text=True, timeout=300,
        )
        self.assertEqual(result.returncode, 0,
                         f"skill tree changed or write failed:\n{result.stdout[-1500:]}\n{result.stderr[-1500:]}")
        self.assertIn("before=", result.stdout)
        # `echo "before=$h"` may pad a leading space; compare the digest only.
        def digest(line: str) -> str:
            return line.split("=", 1)[1].split()[0]

        before = digest([l for l in result.stdout.splitlines() if l.startswith("before=")][0])
        after = digest([l for l in result.stdout.splitlines() if l.startswith("after=")][0])
        self.assertEqual(before, after)

    def test_runs_as_non_root(self):
        """Without root, probes must degrade to permission/unknown, not crash."""
        if not docker_available():
            _skip_or_fail("Docker not available")
        result = subprocess.run(
            ["docker", "run", "--rm", "--user", "65534:65534",
             "-v", f"{SKILL_ROOT}:/skill:ro",
             "-w", "/skill",
             "--tmpfs", "/tmp:rw,exec",
             IMAGE,
             "python3", "tests/integration/linux_container_checks.py",
             "--skill", "/skill", "--state", "/tmp/p2h-nobody", "--label", "nonroot"],
            capture_output=True, text=True, timeout=600,
        )
        raw = result.stdout
        start = raw.find("{")
        self.assertNotEqual(start, -1, f"container produced no JSON:\n{raw[-1500:]}\n{result.stderr[-1500:]}")
        payload = json.loads(raw[start:])
        self.assertEqual(payload["euid"], 65534)
        failures = [c for c in payload["checks"] if not c["ok"]]
        self.assertEqual(failures, [],
                         "\n".join(f"- {c['name']}: {c['detail'][:400]}" for c in failures))


if __name__ == "__main__":
    unittest.main()
