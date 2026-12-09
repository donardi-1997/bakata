"""Existing executor extension: simulated failures and opt-in real Docker mounts.

Docker fixture uses only a uniquely named, network-none, disposable container.
Set BAKATA_RUNTIME_DOCKER_TEST=1 and BAKATA_RUNTIME_TEST_IMAGE=sha256:<id>.
It is not a production adapter, WP migration or commercial activation test.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
import uuid

import bakata_prod_release_executor as ex
from test_bakata_prod_release_executor import NOW, backup_fixture, release_fixture


@unittest.skipUnless(os.name == "posix", "POSIX release transaction")
class RuntimeTransitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.first = release_fixture(self.root, "r1", "first")
        self.second = release_fixture(self.root, "r2", "second")
        self.backup = backup_fixture(self.root)
        self.current = self.root / "current"
        self.journal = self.root / "journal.json"
        self.marker = self.root / "installation-in-progress"
        self.lock = self.root / "ops.lock"
        ex._point(self.current, self.first)
        self.calls = []

    def tearDown(self):
        self.temp.cleanup()

    def apply(self, release):
        self.calls.append(release)

    def install(self, smoke=lambda: None, apply=None):
        return ex.install(
            release=self.second, backup=self.backup, current=self.current,
            journal=self.journal, marker=self.marker,
            lock_factory=lambda: ex.operations_lock(self.lock), now=NOW,
            runtime_apply=apply or self.apply, smoke=smoke, migration_policy="no-data-change")

    def recover(self, apply=None):
        return ex.recover(
            current=self.current, journal=self.journal, marker=self.marker,
            lock_factory=lambda: ex.operations_lock(self.lock),
            runtime_apply=apply or self.apply, smoke=lambda: None)

    def test_transition_and_rollback_are_applied_under_lock(self):
        def smoke():
            with self.assertRaisesRegex(ValueError, "operations-lock-busy"):
                with ex.operations_lock(self.lock):
                    pass
            if Path(os.readlink(self.current)) == self.second:
                raise ValueError("candidate smoke failed")
        with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
            self.install(smoke)
        self.assertEqual(self.calls, [self.second, self.first])
        self.assertEqual(ex.read_journal(self.journal)["state"], "rolled-back")
        self.assertEqual(ex.read_journal(self.journal)["recovery_scope"], "runtime-only")
        self.assertFalse(ex.read_journal(self.journal)["commercial_recovery_verified"])
        self.assertFalse(self.marker.exists())

    def test_failed_runtime_rollback_keeps_latch_and_marker(self):
        def fail(release):
            raise ValueError("runtime failure")
        with self.assertRaisesRegex(ValueError, "runtime-rollback-unverified"):
            self.install(apply=fail)
        self.assertTrue(self.marker.exists())
        self.assertEqual(ex.journal_block(self.journal), "reconciliation-required")
        with self.assertRaisesRegex(ValueError, "reconciliation-required"):
            self.install()

    def test_interruption_requires_adapter_even_if_pointer_already_restored(self):
        def crash(release):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.install(apply=crash)
        self.assertTrue(self.marker.exists())
        self.assertEqual(ex.recover(current=self.current, journal=self.journal)["reason"],
                         "runtime-adapter-required")
        # A pointer-only repair is not runtime recovery.
        ex._point(self.current, self.first)
        self.assertEqual(self.recover()["state"], "rolled-back")
        self.assertEqual(self.calls, [self.first])
        self.assertFalse(self.marker.exists())

    def test_invalid_journal_blocks_inside_lock(self):
        self.journal.write_text("{broken")
        with self.assertRaisesRegex(ValueError, "reconciliation-required"):
            self.install()
        self.assertEqual(self.calls, [])

    def test_unknown_migration_blocks_before_switch(self):
        with self.assertRaisesRegex(ValueError, "migration-compatibility-unverified"):
            ex.install(release=self.second, backup=self.backup, current=self.current,
                       journal=self.journal, marker=self.marker,
                       lock_factory=lambda: ex.operations_lock(self.lock), now=NOW,
                       runtime_apply=self.apply, smoke=lambda: None)
        self.assertEqual(self.calls, [])
        self.assertEqual(Path(os.readlink(self.current)), self.first)
        self.assertFalse(self.marker.exists())

    def test_runtime_recovery_requires_lock_smoke_and_marker(self):
        with self.assertRaisesRegex(ValueError, "runtime-recovery-lock-smoke-marker-required"):
            ex.recover(current=self.current, journal=self.journal, runtime_apply=self.apply)

    def test_missing_recovery_migration_policy_latches_without_runtime(self):
        ex.write_journal(self.journal, {
            "schema": ex.RECEIPT_SCHEMA, "state": "verifying", "runtime_required": True,
            "target": str(self.second), "previous": str(self.first)})
        result = self.recover()
        self.assertEqual(result["reason"], "migration-compatibility-unverified")
        self.assertEqual(self.calls, [])
        self.assertEqual(ex.journal_block(self.journal), "reconciliation-required")


@unittest.skipUnless(os.name == "posix" and os.getenv("BAKATA_RUNTIME_DOCKER_TEST") == "1",
                     "opt-in disposable Docker proof")
class DockerRuntimeProof(RuntimeTransitionTests):
    def setUp(self):
        super().setUp()
        self.name = "bakata-a3-runtime-proof-" + uuid.uuid4().hex
        self.image = os.environ.get("BAKATA_RUNTIME_TEST_IMAGE", "")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", self.image):
            self.fail("pinned local Python image ID required")
        self.created = False
        self.ids = []

    def tearDown(self):
        if self.created:
            self.docker("rm", "-f", self.name)
        super().tearDown()

    def docker(self, *args):
        return subprocess.check_output(["docker", *args], text=True, timeout=60).strip()

    def apply(self, release):
        # This is intentionally test-only. It cannot address a PROD container.
        assert self.name.startswith("bakata-a3-runtime-proof-")
        ex.verify_release(release)
        assert Path(os.readlink(self.current)) == release
        if self.created:
            self.docker("rm", "-f", self.name)
            self.created = False
        cid = self.docker(
            "run", "-d", "--pull=never", "--name", self.name,
            "--network", "none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=32", "--memory=64m",
            "--mount", f"type=bind,source={release},target=/release,readonly",
            "--entrypoint", "python", self.image, "-c", "import time; time.sleep(300)")
        self.created = True
        info = json.loads(self.docker("inspect", self.name))[0]
        assert info["Id"] == cid and info["Image"] == self.image
        assert info["HostConfig"]["NetworkMode"] == "none"
        mount = next(m for m in info["Mounts"] if m["Destination"] == "/release")
        assert mount["RW"] is False
        assert self.docker("exec", self.name, "cat", "/release/index.php") == (
            release / "index.php").read_text()
        self.ids.append(cid)
        self.calls.append(release)

    def test_real_container_mount_transition_and_rollback(self):
        self.apply(self.first)
        def smoke():
            actual = self.docker("exec", self.name, "cat", "/release/index.php")
            if actual == "second":
                raise ValueError("injected candidate failure")
            self.assertEqual(actual, "first")
        with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
            self.install(smoke)
        self.assertEqual(self.calls, [self.first, self.second, self.first])
        self.assertEqual(len(set(self.ids)), 3)
        self.assertEqual(ex.read_journal(self.journal)["state"], "rolled-back")
        print(json.dumps({"proof": "actual-disposable-container-rollback",
                          "network": "none", "container_ids": self.ids,
                          "executed_bytes_after_rollback": "first",
                          "production_adapter": False}))

    def test_real_container_recovery_after_interruption(self):
        self.apply(self.first)
        def crash(release):
            self.apply(release)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.install(apply=crash)
        self.assertEqual(self.docker("exec", self.name, "cat", "/release/index.php"), "second")
        self.assertTrue(self.marker.exists())
        result = self.recover()
        self.assertEqual(result["state"], "rolled-back")
        self.assertEqual(self.docker("exec", self.name, "cat", "/release/index.php"), "first")
        self.assertEqual(len(set(self.ids)), 3)
        self.assertFalse(self.marker.exists())
        print(json.dumps({"proof": "actual-disposable-container-interruption-recovery",
                          "container_ids": self.ids, "network": "none",
                          "executed_bytes_after_recovery": "first",
                          "production_adapter": False}))

    # Failure-injection tests belong to the unit fixture, not inherited Docker.
    test_transition_and_rollback_are_applied_under_lock = None
    test_failed_runtime_rollback_keeps_latch_and_marker = None
    test_interruption_requires_adapter_even_if_pointer_already_restored = None
    test_invalid_journal_blocks_inside_lock = None
    test_unknown_migration_blocks_before_switch = None
    test_runtime_recovery_requires_lock_smoke_and_marker = None
    test_missing_recovery_migration_policy_latches_without_runtime = None


if __name__ == "__main__":
    unittest.main(verbosity=2)
