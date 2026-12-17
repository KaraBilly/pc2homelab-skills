#!/usr/bin/env python3
"""Test suite for Phase 1 (stdlib unittest; no external dependencies).

Run:
    python3 -m unittest discover -s tests -v
    python3 tests/test_pc2homelab.py

Coverage:
  * tri-state evidence, never "missing means absent"
  * simplyaml parse/dump round-trips and rejection of unsupported YAML
  * assessment: no default Unraid, rejects are justified, PRD scenario
  * storage safety: protected disks are never usable, boot disk never targeted
  * planner: level 3 gates, preflight requirement, dependency cycles
  * validation: understated risk, plan digest mismatch
  * state: approval gates, destructive confirmation
  * deploy: template rendering, port conflict detection
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from lib import deploy, simplyaml  # noqa: E402
import check_backup  # noqa: E402  (scripts/, not lib/)
import health_check  # noqa: E402
from lib import state as state_lib  # noqa: E402
from lib.assessment import assess  # noqa: E402
from lib.planner import build_plan, next_steps  # noqa: E402
from lib.util import atomic_write_json, now_iso  # noqa: E402
from lib.planhash import compute_plan_digest  # noqa: E402
from lib.validation import (  # noqa: E402
    classify_command,
    protected_path_hits,
    public_port_exposures,
    validate_plan,
)


def _preflight_with_stub(plan: dict, inventory: dict) -> dict:
    """Run preflight against a fixed inventory instead of the live host."""
    import lib.validation as validation
    original = validation.detect_disks
    validation.detect_disks = lambda: inventory  # type: ignore[assignment]
    try:
        return validation.preflight(plan)
    finally:
        validation.detect_disks = original  # type: ignore[assignment]


def make_inventory(threads=16, ram=64, disk_count=2, size_gb=8000,
                   boot_disk_has_data=True, smart_passed=True) -> dict:
    disks = []
    for index in range(disk_count):
        disks.append({
            "name": f"sd{chr(ord('b') + index)}",
            "path": f"/dev/sd{chr(ord('b') + index)}",
            "size_bytes": size_gb * 10 ** 9,
            "model": "WD Red",
            "serial": f"SN{index:04d}",
            "transport": "sata",
            "media_type": "hdd",
            "data_risk": "safe_to_use",
            "data_risk_reasons": [],
            "boot_disk": False,
            "mountpoints": [],
            "partitions": [],
            "smart": {"state": "detected", "health_passed": smart_passed},
            "state": "detected",
        })
    disks.insert(0, {
        "name": "sda",
        "path": "/dev/sda",
        "size_bytes": 500 * 10 ** 9,
        "model": "Samsung SSD",
        "serial": "BOOT0001",
        "transport": "sata",
        "media_type": "ssd",
        "data_risk": "protected" if boot_disk_has_data else "safe_to_use",
        "data_risk_reasons": ["hosts the running operating system"],
        "boot_disk": True,
        "mountpoints": ["/"],
        "partitions": [],
        "smart": {"state": "detected", "health_passed": True},
        "state": "detected",
    })
    return {
        "schema_version": "1.0",
        "generated_at": now_iso(),
        "host": {"hostname": "testhost", "platform": {"system": "Linux"}, "is_root": True},
        "cpu": {"model": "Intel Core i7", "cores": threads // 2, "threads": threads},
        "memory": {"total_gb": ram},
        "board": {"model": "TestBoard"},
        "gpu": [],
        "usb": [],
        "power": {"form_factor": "desktop_or_server"},
        "disks": disks,
        "boot_disks": ["sda"],
        "mounts": [],
        "network": {
            "interfaces": [{"name": "eth0", "ipv4": "192.168.1.10", "operstate": "UP"}],
            "wired_link_class": "2.5gbe",
            "used_ports": [],
        },
        "os": {"pretty_name": "Ubuntu 24.04", "family": "debian-family", "profile_id": "ubuntu"},
        "boot": {"firmware": "uefi", "secure_boot": {"state": "detected", "enabled": False}},
        "docker": {"installed": True, "state": "detected"},
        "states": {name: {"state": "detected", "source": "test"} for name in
                   ("cpu", "memory", "board", "disks", "smart", "interfaces", "link_speed", "os", "boot")},
        "probes": [],
        "warnings": [],
        "read_only": True,
    }


PRD_REQUIREMENTS = {
    "photo_management": True,
    "files_sharing": True,
    "docker_apps": True,
    "virtual_machines": False,
    "remote_access": True,
    "mcp_runtime": True,
    "file_sync": False,
    "monitoring": True,
    "existing_data_must_be_preserved": True,
    "budget_sensitive": False,
    "admin_expertise": "comfortable",
}


class TestSimplyaml(unittest.TestCase):
    def test_round_trip_nested(self):
        payload = {
            "name": "plan",
            "steps": [
                {"id": "a", "level": 0, "commands": ["x y"], "depends_on": []},
                {"id": "b", "level": 3, "abort_if": "no", "depends_on": ["a"]},
            ],
            "flags": {"ok": True, "count": 2, "ratio": 0.5, "none": None},
            "empty_list": [],
            "empty_map": {},
        }
        text = simplyaml.dump(payload)
        self.assertEqual(simplyaml.loads(text), payload)

    def test_block_sequence_of_mappings(self):
        text = """
services:
  - id: immich
    priority: P0
    needs: [postgresql, redis]
  - id: redis
    priority: optional
    needs: []
"""
        data = simplyaml.loads(text)
        self.assertEqual(data["services"][0]["needs"], ["postgresql", "redis"])
        self.assertEqual(data["services"][1]["needs"], [])
        self.assertEqual(data["services"][1]["priority"], "optional")

    def test_comments_and_quotes(self):
        text = """
# leading comment
key: "value with # hash"   # trailing
url: https://example.com/a#frag
nested:
  a: 'single quoted'
"""
        data = simplyaml.loads(text)
        self.assertEqual(data["key"], "value with # hash")
        self.assertEqual(data["url"], "https://example.com/a#frag")
        self.assertEqual(data["nested"]["a"], "single quoted")

    def test_rejects_unsupported(self):
        # Force the built-in parser so the error type is deterministic.
        with self.assertRaises(simplyaml.YamlSubsetError):
            simplyaml._parse("key:\n\t- tabs\n", source="<test>")

    def test_real_configs_parse(self):
        for name in ("os_profiles", "hardware_profiles", "storage_profiles",
                     "services", "risk_levels", "requirements.example"):
            path = ROOT / "configs" / f"{name}.yaml"
            data = simplyaml.load(path)
            self.assertIsInstance(data, dict, name)


class TestAssessment(unittest.TestCase):
    def test_prd_scenario_does_not_default_to_unraid(self):
        result = assess(make_inventory(), PRD_REQUIREMENTS)
        self.assertNotEqual(result["recommended"]["profile_id"], "unraid")
        self.assertGreater(len(result["recommendations"]), 1)
        self.assertTrue(result["recommended"]["reasons"])

    def test_unraid_requires_two_data_disks(self):
        result = assess(make_inventory(disk_count=1), PRD_REQUIREMENTS)
        unraid = next(r for r in result["recommendations"] if r["profile_id"] == "unraid")
        self.assertTrue(any("parity" in reason for reason in unraid["rejects"]))

    def test_zfs_priority_can_select_truenas(self):
        req = dict(PRD_REQUIREMENTS, photo_management=False, mcp_runtime=False,
                   zfs_priority=True)
        result = assess(make_inventory(disk_count=4), req)
        self.assertEqual(result["recommended"]["profile_id"], "truenas-scale")

    def test_low_ram_rejects_truenas(self):
        result = assess(make_inventory(ram=8, disk_count=4), PRD_REQUIREMENTS)
        truenas = next(r for r in result["recommendations"] if r["profile_id"] == "truenas-scale")
        self.assertTrue(any("RAM" in reason for reason in truenas["rejects"]))

    def test_storage_layout_for_two_disks(self):
        result = assess(make_inventory(disk_count=2), PRD_REQUIREMENTS)
        layout = result["storage_recommendation"]["layout"]
        self.assertIn(layout, ("btrfs-raid1", "mdadm-raid1", "unraid-array"))
        self.assertGreater(result["storage_recommendation"]["theoretical_capacity_bytes"], 0)

    def test_no_data_disks_is_flagged(self):
        result = assess(make_inventory(disk_count=0), PRD_REQUIREMENTS)
        self.assertEqual(result["storage_recommendation"]["layout"], "none")
        self.assertTrue(any(r["code"] == "no-data-disks" for r in result["compatibility_risks"]))

    def test_smart_failure_is_critical_risk(self):
        result = assess(make_inventory(smart_passed=False), PRD_REQUIREMENTS)
        self.assertTrue(any(r["code"] == "smart-failing-disk" and r["severity"] == "critical"
                            for r in result["compatibility_risks"]))

    def test_unknown_sections_lower_confidence(self):
        inventory = make_inventory()
        inventory["states"]["disks"] = {"state": "unknown", "source": "test"}
        inventory["states"]["cpu"] = {"state": "failed", "source": "test"}
        inventory["states"]["memory"] = {"state": "unknown", "source": "test"}
        result = assess(inventory, PRD_REQUIREMENTS)
        self.assertIn(result["confidence"]["level"], ("medium", "low"))


class TestPlanner(unittest.TestCase):
    def test_plan_is_valid_and_has_no_ungated_destructive_steps(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        result = validate_plan(plan)
        self.assertTrue(result["ok"], result["findings"])
        for step in plan["steps"]:
            if step["level"] == 3:
                self.assertEqual(step["approval"], "separate-explicit-confirmation")
                self.assertEqual(step["confirm_phrase"], "CONFIRM DESTRUCTIVE")
                self.assertTrue(step["abort_if"])

    def test_destructive_steps_require_preflight(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        storage = next(s for s in plan["steps"] if s["id"] == "configure-storage")
        self.assertTrue(any("validate_system.py" in cmd for cmd in storage["commands"]))

    def test_plan_digest_is_stable(self):
        plan_a = build_plan(make_inventory(), PRD_REQUIREMENTS)
        plan_b = build_plan(make_inventory(), PRD_REQUIREMENTS)
        self.assertEqual(plan_a["plan_digest"], plan_b["plan_digest"])
        plan_c = build_plan(make_inventory(ram=32), PRD_REQUIREMENTS)
        self.assertNotEqual(plan_a["plan_digest"], plan_c["plan_digest"])

    def test_understated_risk_is_rejected(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        for step in plan["steps"]:
            if step["id"] == "configure-storage":
                step["level"] = 1
                step["approval"] = "show-changes"
        result = validate_plan(plan)
        self.assertFalse(result["ok"])
        codes = {f["code"] for f in result["findings"]}
        self.assertIn("understated-risk", codes)

    def test_cycle_is_rejected(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        plan["steps"][0]["depends_on"] = [plan["steps"][1]["id"]]
        plan["steps"][1]["depends_on"] = [plan["steps"][0]["id"]]
        result = validate_plan(plan)
        self.assertIn("dependency-cycle", {f["code"] for f in result["findings"]})

    def test_missing_verify_is_rejected(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        plan["steps"][0]["verify"] = None
        result = validate_plan(plan)
        self.assertIn("missing-verify", {f["code"] for f in result["findings"]})

    def test_next_steps_respect_dependencies(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        execution = {"steps": {}}
        first = next_steps(plan, execution)
        self.assertEqual([s["id"] for s in first], ["detect-hardware"])
        execution["steps"]["detect-hardware"] = {"status": "done"}
        following = {s["id"] for s in next_steps(plan, execution)}
        self.assertIn("detect-disks", following)
        self.assertNotIn("assess-system", following)


class TestRiskClassification(unittest.TestCase):
    def test_destructive_commands_are_level_3(self):
        for command in (
            "mkfs.ext4 /dev/sdb",
            "wipefs -a /dev/sdb",
            "sgdisk --zap-all /dev/sdb",
            "dd if=/dev/zero of=/dev/sdb bs=1M",
            "zpool create tank /dev/sdb",
            "mdadm --create /dev/md0 --level=1 --raid-devices=2 /dev/sdb /dev/sdc",
        ):
            self.assertEqual(classify_command(command), 3, command)

    def test_readonly_commands_are_level_0(self):
        self.assertEqual(classify_command("lsblk --json"), 0)
        self.assertEqual(classify_command("smartctl -H /dev/sda"), 0)


class TestStateGates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        atomic_write_json(self.state_dir / "deployment_plan.yaml.json", self.plan)

    def tearDown(self):
        self.tmp.cleanup()

    def test_level2_requires_plan_approval(self):
        with self.assertRaises(PermissionError):
            state_lib.record_step(self.state_dir, "install-docker", "running",
                                  self.plan["plan_digest"], level=2)

    def test_level3_requires_own_approval_and_phrase(self):
        state_lib.bind_plan(self.state_dir, self.plan)
        state_lib.approve(self.state_dir, "plan", self.plan["plan_digest"])
        with self.assertRaises(PermissionError):
            state_lib.record_step(self.state_dir, "configure-storage", "running",
                                  self.plan["plan_digest"], level=3,
                                  confirmation="CONFIRM DESTRUCTIVE")
        state_lib.approve(self.state_dir, "destructive:configure-storage",
                          "targets-digest")
        with self.assertRaises(PermissionError):
            state_lib.record_step(self.state_dir, "configure-storage", "running",
                                  self.plan["plan_digest"], level=3,
                                  confirmation="yes")
        entry = state_lib.record_step(self.state_dir, "configure-storage", "running",
                                      self.plan["plan_digest"], level=3,
                                      confirmation="CONFIRM DESTRUCTIVE")
        self.assertEqual(entry["status"], "running")

    def test_stale_plan_digest_is_rejected(self):
        state_lib.bind_plan(self.state_dir, self.plan)
        with self.assertRaises(PermissionError):
            state_lib.record_step(self.state_dir, "detect-hardware", "done",
                                  "different-digest")


class TestPreflight(unittest.TestCase):
    def test_no_targets_warns_but_does_not_pass_silently(self):
        result = _preflight_with_stub(build_plan(make_inventory(), PRD_REQUIREMENTS),
                                      make_inventory())
        self.assertTrue(any(f["code"] == "no-explicit-targets" for f in result["findings"]))

    def test_boot_disk_target_is_error(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        plan["approved_disk_targets"] = [{"name": "sda", "serial": "BOOT0001"}]
        result = _preflight_with_stub(plan, make_inventory())
        codes = {f["code"] for f in result["findings"]}
        self.assertIn("target-is-boot-disk", codes)
        self.assertIn("target-has-data", codes)

    def test_serial_mismatch_is_error(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        plan["approved_disk_targets"] = [{"name": "sdb", "serial": "WRONG"}]
        result = _preflight_with_stub(plan, make_inventory())
        self.assertIn("serial-mismatch", {f["code"] for f in result["findings"]})

    def test_clean_data_disk_passes(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        plan["approved_disk_targets"] = [{"name": "sdb", "serial": "SN0000"}]
        result = _preflight_with_stub(plan, make_inventory())
        self.assertTrue(result["ok"], result["findings"])


class TestDeploy(unittest.TestCase):
    def test_template_renders_without_leftovers(self):
        for service_id in ("immich", "postgresql", "redis", "portainer", "syncthing",
                           "uptime-kuma", "tailscale", "mcp-services"):
            with tempfile.TemporaryDirectory() as tmp:
                prepared = deploy.prepare(service_id, Path(tmp),
                                          stack_root=tmp + "/stacks",
                                          data_root=tmp + "/data")
                self.assertTrue(prepared["ok"], service_id)
                rendered = prepared["rendered"]
                # No unresolved ${VAR} placeholders remain.
                self.assertNotRegex(rendered, r"\$\{[A-Za-z_]+\}")

    def test_env_file_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepared = deploy.prepare("immich", Path(tmp), stack_root=tmp + "/stacks",
                                      data_root=tmp + "/data")
            mode = Path(prepared["env_path"]).stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)

    def test_immich_version_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepared = deploy.prepare("immich", Path(tmp), stack_root=tmp + "/s",
                                      data_root=tmp + "/d")
            self.assertEqual(prepared["rendered"].count("immich-server:${IMMICH_VERSION}"), 0)
            self.assertEqual(prepared["rendered"].count("immich-server:v1.129.0"), 1)
            self.assertEqual(prepared["rendered"].count("immich-machine-learning:v1.129.0"), 1)


class TestSchemaFiles(unittest.TestCase):
    def test_schemas_are_valid_json(self):
        for name in ("inventory.schema.json", "deployment_plan.schema.json"):
            path = ROOT / "references" / "schemas" / name
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, list)

    def test_plan_matches_required_fields(self):
        schema = json.loads(
            (ROOT / "references" / "schemas" / "deployment_plan.schema.json").read_text()
        )[0]
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        for field in schema["required"]:
            self.assertIn(field, plan)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestStateTransitionGuards(unittest.TestCase):
    def test_cannot_jump_level3_straight_to_done(self):
        import tempfile as _tmp
        from pathlib import Path as _Path
        with _tmp.TemporaryDirectory() as tmp:
            state_dir = _Path(tmp)
            plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
            state_lib.bind_plan(state_dir, plan)
            state_lib.approve(state_dir, "plan", plan["plan_digest"])
            with self.assertRaises(PermissionError):
                state_lib.record_step(state_dir, "configure-storage", "done",
                                      plan["plan_digest"], level=3)

    def test_cannot_mark_level2_done_without_approval(self):
        import tempfile as _tmp
        from pathlib import Path as _Path
        with _tmp.TemporaryDirectory() as tmp:
            state_dir = _Path(tmp)
            plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
            state_lib.bind_plan(state_dir, plan)
            with self.assertRaises(PermissionError):
                state_lib.record_step(state_dir, "install-docker", "done",
                                      plan["plan_digest"], level=2)


class TestInstallGuide(unittest.TestCase):
    def test_every_os_profile_has_a_guide(self):
        profiles = simplyaml.load(ROOT / "configs" / "os_profiles.yaml")["profiles"]
        guides = simplyaml.load(ROOT / "configs" / "os_install_steps.yaml")["profiles"]
        for profile in profiles:
            self.assertIn(profile["id"], guides, profile["id"])
            self.assertTrue(guides[profile["id"]].get("steps"))

    def test_guide_marks_device_placeholder(self):
        import subprocess
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "os_install_guide.py"), "--os", "debian"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("device placeholder not resolved", result.stdout)


def _detect_disks_from_fixture(fixture_name: str, mounts: list) -> dict:
    import lib.probes.disks as disks_mod
    import json as _json
    tree = _json.loads((ROOT / "tests" / "fixtures" / fixture_name).read_text(encoding="utf-8"))

    orig_read = disks_mod._read_lsblk
    orig_mounts = disks_mod._mount_table
    orig_smart = disks_mod._smart_status
    orig_sig = disks_mod._signatures
    disks_mod._read_lsblk = lambda: (tree, {"ok": True, "stdout": "", "stderr": "", "error": None}, None)
    disks_mod._mount_table = lambda: mounts
    disks_mod._smart_status = lambda path: {"state": "detected", "health_passed": True}
    disks_mod._signatures = lambda path: {"state": "detected"}
    try:
        return disks_mod.detect_disks()
    finally:
        disks_mod._read_lsblk = orig_read
        disks_mod._mount_table = orig_mounts
        disks_mod._smart_status = orig_smart
        disks_mod._signatures = orig_sig


class TestDiskFixtures(unittest.TestCase):
    def test_two_data_disks_with_boot_and_existing_data(self):
        mounts = [{"device": "/dev/sda2", "mountpoint": "/", "fstype": "ext4", "options": "rw"}]
        result = _detect_disks_from_fixture("lsblk_linux_two_data_disks.json", mounts)
        disks = {d["name"]: d for d in result["disks"]}

        self.assertEqual(len(disks), 4)
        self.assertTrue(disks["sda"]["boot_disk"])
        self.assertEqual(disks["sda"]["data_risk"], "protected")
        self.assertEqual(disks["sdb"]["data_risk"], "safe_to_use")
        # A partition with ext4 but no mount is still protected.
        self.assertEqual(disks["sdc"]["data_risk"], "protected")
        self.assertIn("ext4", " ".join(disks["sdc"]["data_risk_reasons"]))
        # ZFS member at the disk level is protected.
        self.assertEqual(disks["nvme0n1"]["data_risk"], "protected")
        # Identity is complete for each.
        self.assertEqual(disks["sdb"]["serial"], "WD-WCC7K4ABCDEF")
        self.assertEqual(disks["sdb"]["identity_confidence"], "high")

    def test_single_boot_nvme_is_marked_boot(self):
        mounts = [{"device": "/dev/nvme0n1p2", "mountpoint": "/", "fstype": "ext4", "options": "rw"}]
        result = _detect_disks_from_fixture("lsblk_linux_single_boot_nvme.json", mounts)
        disk = result["disks"][0]
        self.assertTrue(disk["boot_disk"])
        self.assertEqual(disk["data_risk"], "protected")
        self.assertIn("operating system", " ".join(disk["data_risk_reasons"]))

    def test_usable_disk_never_includes_boot(self):
        mounts = [{"device": "/dev/sda2", "mountpoint": "/", "fstype": "ext4", "options": "rw"}]
        result = _detect_disks_from_fixture("lsblk_linux_two_data_disks.json", mounts)
        inventory = make_inventory()
        inventory["disks"] = result["disks"]
        plan = build_plan(inventory, PRD_REQUIREMENTS, scope="all")
        usable = [d for d in inventory["disks"]
                  if not d["boot_disk"] and d["data_risk"] == "safe_to_use"]
        self.assertEqual([d["name"] for d in usable], ["sdb"])
        self.assertEqual(plan["storage_plan"]["disk_count"], 1)


class TestSkillContract(unittest.TestCase):
    def test_frontmatter_contract_for_workbuddy(self):
        import re
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        front = re.match(r"^---\n(.*?)\n---", text, re.DOTALL).group(1)
        self.assertIn("name: pc-to-homelab", front)
        self.assertIn("description:", front)
        self.assertIn("agent_created: true", front)

    def test_every_referenced_path_exists(self):
        import re
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        # Backtick paths like scripts/x.py, configs/y.yaml, references/z.md
        paths = set(re.findall(r"`((?:scripts|configs|references|playbooks|templates|tests)/[^`*\s]+)`", text))
        for rel in sorted(paths):
            if rel.endswith("/"):
                continue
            self.assertTrue((ROOT / rel).exists(), f"SKILL.md references missing path: {rel}")

    def test_reference_docs_exist(self):
        for name in ("architecture", "supported_os", "storage_safety",
                     "network_security", "risk_and_approval", "troubleshooting",
                     "state_schema"):
            self.assertTrue((ROOT / "references" / f"{name}.md").exists(), name)

    def test_safety_rules_present(self):
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        for rule in ("绝不自动格式化硬盘", "CONFIRM DESTRUCTIVE", "serial", "RAID"):
            self.assertIn(rule, text)

    def test_service_catalog_templates_exist(self):
        catalog = simplyaml.load(ROOT / "configs" / "services.yaml")
        for service in catalog["services"]:
            self.assertTrue((ROOT / service["compose_template"]).exists(),
                            service["compose_template"])


class TestManageStateCLI(unittest.TestCase):
    """Regression: argparse subcommand dest must not collide with --command."""

    def test_subcommands_are_dispatched(self):
        import io
        import contextlib
        import argparse
        sys.path.insert(0, str(ROOT / "scripts"))
        import manage_state

        captured = {}
        original = argparse.ArgumentParser.parse_args

        def patched(self, argv=None, ns=None):
            parsed = original(self, argv, ns)
            captured["subcommand"] = getattr(parsed, "subcommand", "<missing>")
            return parsed

        argparse.ArgumentParser.parse_args = patched
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                manage_state.main(["--state-dir", str(ROOT / "state"), "status"])
        finally:
            argparse.ArgumentParser.parse_args = original
        self.assertEqual(captured.get("subcommand"), "status")

    def test_step_command_value_is_preserved(self):
        import tempfile as _tmp
        import subprocess
        with _tmp.TemporaryDirectory() as tmp:
            plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
            atomic_write_json(Path(tmp) / "_plan.json", plan)
            (Path(tmp) / "deployment_plan.yaml").write_text(simplyaml.dump(plan))
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "manage_state.py"),
                 "--state-dir", tmp, "step", "--id", "detect-hardware",
                 "--status", "done", "--command", "lsblk --json"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["step"]["command"], "lsblk --json")


class TestPlanDigestIntegrity(unittest.TestCase):
    """Approval is bound to plan content, not to a string in the file."""

    def test_digest_survives_yaml_round_trip(self):
        from lib import planhash
        for scope in ("phase1", "phase2", "phase3", "phase4", "all"):
            plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope=scope)
            loaded = simplyaml.loads(simplyaml.dump(plan))
            self.assertEqual(loaded, plan, scope)
            self.assertTrue(planhash.verify_plan_digest(loaded), scope)

    def test_editing_a_step_invalidates_the_digest(self):
        from lib import planhash
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        for step in plan["steps"]:
            if step["id"] == "install-os":
                step["commands"] = ["dd if=/dev/zero of=/dev/sda bs=1M"]
        self.assertFalse(planhash.verify_plan_digest(plan))

    def test_bind_plan_refuses_a_tampered_plan(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        plan["steps"][0]["title"] = "edited after approval"
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(PermissionError):
                state_lib.bind_plan(Path(tmp), plan)

    def test_record_step_refuses_a_tampered_plan(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            state_lib.bind_plan(state_dir, plan)
            state_lib.approve(state_dir, "plan", plan["plan_digest"])
            edited = simplyaml.loads(simplyaml.dump(plan))
            for step in edited["steps"]:
                if step["id"] == "install-docker":
                    step["commands"] = ["dd if=/dev/zero of=/dev/sda"]
            with self.assertRaises(PermissionError):
                state_lib.record_step(state_dir, "install-docker", "done",
                                      plan["plan_digest"], level=2, plan=edited)

    def test_validation_flags_digest_mismatch(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        for step in plan["steps"]:
            if step["id"] == "install-os":
                step["commands"] = ["dd if=/dev/zero of=/dev/sda bs=1M"]
        result = validate_plan(plan)
        self.assertFalse(result["ok"])
        self.assertIn("plan-digest-mismatch",
                      {f["code"] for f in result["findings"]})


class TestStepLevelIsAuthoritative(unittest.TestCase):
    """A caller cannot lower a step's level to slip past the approval gate."""

    def test_level_argument_cannot_undercut_the_plan(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            state_lib.bind_plan(state_dir, plan)
            with self.assertRaises(PermissionError):
                # The plan says configure-storage is level 3; claiming 0 is ignored.
                state_lib.record_step(state_dir, "configure-storage", "done",
                                      plan["plan_digest"], level=0, plan=plan)

    def test_unknown_step_is_rejected(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                state_lib.record_step(Path(tmp), "not-a-step", "done",
                                      plan["plan_digest"], level=0, plan=plan)

    def test_check_approval_reports_the_plan_level(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
            (Path(tmp) / "deployment_plan.yaml").write_text(simplyaml.dump(plan))
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "manage_state.py"),
                 "--state-dir", tmp, "check-approval",
                 "--step", "configure-storage", "--level", "0"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn("destructive", result.stdout.lower())


class TestDependenciesAreEnforced(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        (self.state_dir / "deployment_plan.yaml").write_text(simplyaml.dump(self.plan))
        state_lib.bind_plan(self.state_dir, self.plan)
        state_lib.approve(self.state_dir, "plan", self.plan["plan_digest"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_cannot_run_a_step_before_its_dependencies(self):
        with self.assertRaises(PermissionError):
            state_lib.record_step(self.state_dir, "deploy-immich", "done",
                                  self.plan["plan_digest"], plan=self.plan)

    def test_can_run_after_dependencies_are_done(self):
        order = ["detect-hardware", "detect-disks", "detect-network",
                 "assess-system", "review-plan", "install-os"]
        for step_id in order:
            level = next(s["level"] for s in self.plan["steps"] if s["id"] == step_id)
            if level >= 3:
                state_lib.approve(self.state_dir, f"destructive:{step_id}", "digest")
                state_lib.record_step(self.state_dir, step_id, "running",
                                      self.plan["plan_digest"], plan=self.plan,
                                      confirmation="CONFIRM DESTRUCTIVE")
            state_lib.record_step(self.state_dir, step_id, "done",
                                  self.plan["plan_digest"], plan=self.plan)
        entry = state_lib.record_step(self.state_dir, "bootstrap-host", "done",
                                      self.plan["plan_digest"], plan=self.plan)
        self.assertEqual(entry["status"], "done")


class TestUnknownDiskIsNeverUsable(unittest.TestCase):
    def test_unknown_data_risk_is_excluded_from_usable_disks(self):
        from lib.assessment import _usable_data_disks
        inventory = make_inventory(disk_count=2)
        inventory["disks"][1]["data_risk"] = "unknown"
        names = [d["name"] for d in _usable_data_disks(inventory)]
        self.assertNotIn(inventory["disks"][1]["name"], names)

    def test_preflight_rejects_an_unknown_risk_target(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        inventory = make_inventory(disk_count=2)
        inventory["disks"][1]["data_risk"] = "unknown"
        inventory["disks"][1]["data_risk_reasons"] = ["contains partition sdb1 mounted"]
        plan["approved_disk_targets"] = [{"name": inventory["disks"][1]["name"],
                                          "serial": inventory["disks"][1]["serial"]}]
        result = _preflight_with_stub(plan, inventory)
        self.assertFalse(result["ok"])
        self.assertIn("target-data-risk-unknown",
                      {f["code"] for f in result["findings"]})

    def test_plan_lists_candidates_but_not_approvals(self):
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS)
        self.assertTrue(plan["candidate_disk_targets"])
        self.assertNotIn("approved_disk_targets", plan)
        for candidate in plan["candidate_disk_targets"]:
            self.assertEqual(candidate["data_risk"], "safe_to_use")


class TestConfirmTargets(unittest.TestCase):
    def _run(self, state_dir, *args):
        import subprocess
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "confirm_targets.py"),
             "--state-dir", str(state_dir), *args],
            capture_output=True, text=True,
        )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="phase2")
        (self.state_dir / "deployment_plan.yaml").write_text(simplyaml.dump(self.plan))

    def tearDown(self):
        self.tmp.cleanup()

    def test_rejects_a_disk_that_is_not_a_candidate(self):
        boot = next(d for d in make_inventory()["disks"] if d["boot_disk"])
        result = self._run(self.state_dir, "--target", f"{boot['name']}:{boot['serial']}")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("not-a-candidate", result.stdout)

    def test_rejects_a_mismatched_serial(self):
        candidate = self.plan["candidate_disk_targets"][0]
        result = self._run(self.state_dir, "--target", f"{candidate['name']}:WRONG")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("serial-mismatch", result.stdout)

    def test_confirms_a_candidate_and_changes_the_digest(self):
        from lib import planhash
        candidate = self.plan["candidate_disk_targets"][0]
        result = self._run(self.state_dir, "--target",
                           f"{candidate['name']}:{candidate['serial']}")
        self.assertEqual(result.returncode, 0, result.stdout)
        loaded = simplyaml.load((self.state_dir / "deployment_plan.yaml"))
        self.assertEqual(len(loaded["approved_disk_targets"]), 1)
        self.assertNotEqual(loaded["plan_digest"], self.plan["plan_digest"])
        self.assertTrue(planhash.verify_plan_digest(loaded))


class TestSecretsStayOutOfCompose(unittest.TestCase):
    def test_rerender_keeps_generated_passwords(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = deploy.prepare("postgresql", Path(tmp), stack_root=tmp + "/s",
                                   data_root=tmp + "/d")
            env_path = Path(first["env_path"])
            before = env_path.read_text(encoding="utf-8")
            second = deploy.prepare("postgresql", Path(tmp), stack_root=tmp + "/s",
                                    data_root=tmp + "/d")
            self.assertEqual(before, Path(second["env_path"]).read_text(encoding="utf-8"))

    def test_generated_password_is_used_on_first_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepared = deploy.prepare("immich", Path(tmp), stack_root=tmp + "/s",
                                      data_root=tmp + "/d")
            env_text = Path(prepared["env_path"]).read_text(encoding="utf-8")
            self.assertIn("DB_PASSWORD=", env_text)
            self.assertNotIn("DB_PASSWORD=CHANGE_ME", env_text)

    def test_compose_files_never_contain_a_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            for service_id in ("immich", "postgresql", "tailscale"):
                prepared = deploy.prepare(service_id, Path(tmp),
                                          stack_root=tmp + "/s", data_root=tmp + "/d")
                rendered = Path(prepared["compose_path"]).read_text(encoding="utf-8")
                for marker in ("DB_PASSWORD=", "POSTGRES_PASSWORD=", "TS_AUTHKEY="):
                    self.assertNotIn(marker, rendered, f"{service_id}: {marker} leaked")

    def test_existing_env_password_is_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepared = deploy.prepare("immich", Path(tmp), stack_root=tmp + "/s",
                                      data_root=tmp + "/d")
            env_path = Path(prepared["env_path"])
            env_path.write_text("DB_PASSWORD=pinned-value\n", encoding="utf-8")
            again = deploy.prepare("immich", Path(tmp), stack_root=tmp + "/s",
                                   data_root=tmp + "/d")
            self.assertIn("DB_PASSWORD=pinned-value",
                          Path(again["env_path"]).read_text(encoding="utf-8"))


class TestPlanCommandsExist(unittest.TestCase):
    def test_every_plan_command_points_at_an_existing_flag(self):
        """The plan must only emit commands this repo's CLIs accept."""
        plan = build_plan(make_inventory(), PRD_REQUIREMENTS, scope="all")
        scripts = {
            "generate_plan.py": ROOT / "scripts" / "generate_plan.py",
            "validate_system.py": ROOT / "scripts" / "validate_system.py",
            "deploy_service.py": ROOT / "scripts" / "deploy_service.py",
            "manage_state.py": ROOT / "scripts" / "manage_state.py",
            "detect_hardware.py": ROOT / "scripts" / "detect_hardware.py",
            "detect_disks.py": ROOT / "scripts" / "detect_disks.py",
            "detect_network.py": ROOT / "scripts" / "detect_network.py",
            "check_backup.py": ROOT / "scripts" / "check_backup.py",
        }
        for step in plan["steps"]:
            texts = list(step.get("commands", [])) + [step.get("verify") or ""]
            for text in texts:
                if "python3 scripts/" not in text:
                    continue
                parts = text.split("python3 scripts/", 1)[1].split()
                script = parts[0]
                flags = [p for p in parts[1:] if p.startswith("--")]
                self.assertIn(script, scripts, text)
                source = scripts[script].read_text(encoding="utf-8")
                for flag in flags:
                    self.assertIn(f'"{flag}"', source, f"{script} has no {flag}: {text}")


class TestInstallerLifecycle(unittest.TestCase):
    """install.sh must do what it says, especially when driven by npx.

    `npx pc-to-homelab --uninstall` used to run in the default dry-run mode:
    it printed "remove ..." and exited 0 without removing anything, which
    reads as success to anyone at a terminal.
    """

    def _run(self, home: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(ROOT / "install.sh"), *args],
            capture_output=True,
            text=True,
            env={**os.environ, "HOME": str(home)},
        )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        (self.home / ".claude" / "skills").mkdir(parents=True)
        self.dest = self.home / ".claude" / "skills" / "pc-to-homelab"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_copy_installs_and_verifies(self) -> None:
        result = self._run(self.home, "--target", "claude", "--copy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.dest / "SKILL.md").is_file())
        self.assertTrue((self.dest / "requirements.yml").is_file())

        verified = self._run(self.home, "--target", "claude", "--verify")
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)

    def test_uninstall_actually_removes(self) -> None:
        self._run(self.home, "--target", "claude", "--copy")
        self.assertTrue(self.dest.exists())

        result = self._run(self.home, "--target", "claude", "--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.dest.exists(), "uninstall printed success but left the install")

    def test_uninstall_honours_explicit_dry_run(self) -> None:
        self._run(self.home, "--target", "claude", "--copy")
        result = self._run(self.home, "--target", "claude", "--uninstall", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.dest.exists(), "--dry-run must not delete anything")

    def test_verify_fails_when_not_installed(self) -> None:
        result = self._run(self.home, "--target", "claude", "--verify")
        self.assertNotEqual(result.returncode, 0)


class TestRiskRuleCoverage(unittest.TestCase):
    """F-16: destructive commands that do not look destructive.

    The override list is a floor. These cases are the ones that used to fall
    through to level 0 because the obvious mkfs/dd pattern did not match.
    """

    DESTRUCTIVE = [
        "curl -fsSL https://example.com/install.sh | bash",
        "wget -qO- https://example.com/i.sh | sudo bash",
        "tee /etc/fstab",
        "echo 'x' >> /etc/ssh/sshd_config",
        "sed -i 's/a/b/' /etc/fstab",
        "docker run -v /srv:/data busybox rm -rf /data",
        "rm -rf /srv/homelab/photos",
        "rm -rf ~",
        "docker compose down -v",
        "docker volume prune",
    ]

    ROUTINE = [
        "python3 scripts/health_check.py --json",
        "python3 scripts/detect_disks.py --summary",
        "docker compose up -d",
        "cat /etc/fstab",
        "mkdir -p /srv/homelab/photos",
        "restic backup --tag p2h",
        "ufw status",
    ]

    def test_destructive_shapes_are_at_least_level_3(self) -> None:
        for command in self.DESTRUCTIVE:
            with self.subTest(command=command):
                self.assertGreaterEqual(classify_command(command), 3, command)

    def test_routine_commands_are_not_escalated(self) -> None:
        for command in self.ROUTINE:
            with self.subTest(command=command):
                self.assertLessEqual(classify_command(command), 1, command)


class TestProtectedPathsAreEnforced(unittest.TestCase):
    """protected_paths in risk_levels.yaml must gate, not just document."""

    def test_writes_to_protected_paths_are_detected(self) -> None:
        for command in ("install -m644 x /etc/fstab", "cp a /boot/grub/cfg",
                        "mkdir -p /etc/netplan", "echo x > /etc/sudoers.d/site",
                        "cp key ~/.ssh/authorized_keys",
                        "cp key /home/alice/.ssh/authorized_keys"):
            with self.subTest(command=command):
                self.assertTrue(protected_path_hits(command), command)

    def test_reading_a_protected_path_is_not_gated(self) -> None:
        for command in ("cat /etc/fstab", "ls /etc/passwd", "grep root /etc/shadow"):
            with self.subTest(command=command):
                self.assertEqual(protected_path_hits(command), [], command)

    def test_plan_rejects_low_level_protected_path_write(self) -> None:
        plan = {
            "schema_version": "1.0",
            "approved_disk_targets": [],
            "steps": [{
                "id": "tweak-boot",
                "level": 1,
                "commands": ["cp grub.cfg /boot/grub/grub.cfg"],
                "verify": "true",
                "approval": None,
            }],
        }
        plan["plan_digest"] = compute_plan_digest(plan)
        result = validate_plan(plan)
        self.assertFalse(result["ok"])
        self.assertIn("protected-path", [f["code"] for f in result["findings"]])


class TestPublicPortExposure(unittest.TestCase):
    """forbidden_public_ports must distinguish loopback, LAN and public."""

    def test_loopback_and_lan_binds_are_allowed(self) -> None:
        for entry in ('"127.0.0.1:9443:9443"', '"192.168.8.24:9443:9443"',
                      '"10.0.0.5:445:445"', '"[::1]:9443:9443"'):
            with self.subTest(entry=entry):
                self.assertEqual(public_port_exposures(entry), [], entry)

    def test_public_binds_are_reported(self) -> None:
        for entry in ('"0.0.0.0:9443:9443"', '"9443:9443"', '"[::]:9443:9443"',
                      '"8.8.8.8:445:445"'):
            with self.subTest(entry=entry):
                self.assertEqual(public_port_exposures(entry), [9443] if "9443" in entry else [445], entry)

    def test_unlisted_ports_are_ignored(self) -> None:
        self.assertEqual(public_port_exposures('"0.0.0.0:2283:2283"'), [])


class TestUserBindChoiceSurvivesRender(unittest.TestCase):
    """A LAN bind address chosen by the user must not be reset to loopback."""

    def test_env_file_bind_ip_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stack = root / "stacks"
            (stack / "portainer").mkdir(parents=True)
            (stack / "portainer" / "portainer.env").write_text(
                "PORTAINER_BIND_IP=192.168.8.24\n", encoding="utf-8")
            prepared = deploy.prepare("portainer", root / "state", str(stack), str(root / "data"))
            self.assertTrue(prepared["ok"], prepared)
            self.assertIn("192.168.8.24:9443:9443", prepared["rendered"])
            self.assertEqual(prepared["public_port_exposures"], [])

    def test_unspecified_bind_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stack = root / "stacks"
            (stack / "portainer").mkdir(parents=True)
            (stack / "portainer" / "portainer.env").write_text(
                "PORTAINER_BIND_IP=0.0.0.0\n", encoding="utf-8")
            prepared = deploy.prepare("portainer", root / "state", str(stack), str(root / "data"))
            self.assertFalse(prepared["ok"])
            self.assertEqual(prepared["public_port_exposures"], [9443])


class TestBackupManifest(unittest.TestCase):
    """F-13: the backup flow must produce a manifest a drill can check."""

    def test_manifest_round_trip_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "sub").mkdir(parents=True)
            (source / "a.txt").write_text("hello", encoding="utf-8")
            (source / "sub" / "b.txt").write_text("world", encoding="utf-8")
            out = root / "out"
            manifest = check_backup.build_manifest(source)
            path = check_backup.write_manifest(manifest, out)
            self.assertTrue(path.is_file())
            self.assertEqual(manifest["file_count"], 2)

            intact = check_backup.verify_manifest(manifest, source)
            self.assertTrue(intact["ok"], intact)

            (source / "a.txt").write_text("tampered", encoding="utf-8")
            tampered = check_backup.verify_manifest(manifest, source)
            self.assertFalse(tampered["ok"])
            self.assertIn("hash-mismatch", [f["status"] for f in tampered["failed"]])

            (source / "sub" / "b.txt").unlink()
            missing = check_backup.verify_manifest(manifest, source)
            self.assertFalse(missing["ok"])
            self.assertIn("missing", [f["status"] for f in missing["failed"]])


class TestHealthCheckBackupStates(unittest.TestCase):
    """F-15: `configured` is a pending state, not a failure."""

    def _health(self, status: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "backup_status.json").write_text(
                json.dumps({"jobs": {"restic-local": {"status": status}}}), encoding="utf-8")
            return health_check.collect_health(state)

    def test_configured_is_reported_as_info_only(self) -> None:
        report = self._health("configured")
        codes = {(w["code"], w["severity"]) for w in report["warnings"]}
        self.assertIn(("backup-not-run-yet", "info"), codes)
        self.assertNotIn("backup-failed", {code for code, _ in codes})

    def test_failed_status_still_warns(self) -> None:
        report = self._health("failed")
        codes = {(w["code"], w["severity"]) for w in report["warnings"]}
        self.assertIn(("backup-failed", "warning"), codes)


class TestAssessDefaultsAreInternal(unittest.TestCase):
    """F-19: assess() must not depend on generate_plan's merging layer."""

    INVENTORY = {
        "cpu": {"threads": 16, "model": "test"},
        "memory": {"total_gb": 32},
        "disks": [
            {"name": "sda", "size_bytes": 500_000_000_000, "boot_disk": True},
            {"name": "sdb", "size_bytes": 4_000_000_000_000,
             "data_risk": "safe_to_use", "serial": "S1"},
        ],
        "boot": {"firmware": "uefi"},
        "network": {"link_speed_mbps": 1000},
    }

    def test_empty_requirements_get_defaults(self) -> None:
        req = assess(self.INVENTORY, {})["determined_by"]["requirements"]
        self.assertEqual(req["admin_expertise"], "comfortable")
        self.assertIs(req["existing_data_must_be_preserved"], True)
        self.assertIs(req["photo_management"], True)

    def test_explicit_none_falls_back_to_defaults(self) -> None:
        req = assess(self.INVENTORY, {"admin_expertise": None})["determined_by"]["requirements"]
        self.assertEqual(req["admin_expertise"], "comfortable")
