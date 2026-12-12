"""Kernel freezer contract tests; no live service or production changes."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if os.name == "posix":
    import bakata_c1_kernel_writer_fence as fence


@unittest.skipUnless(os.name == "posix", "Linux cgroup v2")
class KernelWriterFenceTests(unittest.TestCase):
    def setUp(self):
        self.maintenance = "/maintenance.slice"
        self.frozen = ["/writers.slice"]
        self.platform = {"1": {"start": "1", "group": "/init.scope", "exe": "/usr/lib/systemd/systemd",
                               "device": 1, "inode": 2}}
        self.processes = {"1": {"start": "1", "group": "/init.scope"},
                          str(os.getpid()): {"start": "2", "group": self.maintenance},
                          "12345": {"start": "3", "group": "/writers.slice/worker.service"}}

    def classify(self):
        fence.classify(self.processes, own_pid=str(os.getpid()), maintenance=self.maintenance,
                       frozen=self.frozen, platform=self.platform)

    def test_only_exact_platform_and_frozen_processes_allowed(self):
        self.classify()
        self.processes["12345"]["group"] = "/writers.slice-other"
        with self.assertRaisesRegex(ValueError, "uncontained-process"):
            self.classify()

    def test_foreign_process_in_maintenance_subtree_refused(self):
        self.processes["12345"]["group"] = self.maintenance + "/foreign"
        with self.assertRaisesRegex(ValueError, "foreign-maintenance"):
            self.classify()

    def test_platform_pid_reuse_and_group_drift_refused(self):
        for row in ({"start": "99", "group": "/init.scope"}, {"start": "1", "group": "/foreign"}):
            self.processes["1"] = row
            with self.assertRaisesRegex(ValueError, "platform-drift"):
                self.classify()

    def test_freeze_requested_without_kernel_confirmation_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "cgroup.freeze").write_text("1\n")
            (path / "cgroup.events").write_text("populated 1\nfrozen 0\n")
            with patch.object(fence, "group_path", return_value=path):
                with self.assertRaisesRegex(ValueError, "kernel-state"):
                    fence.group_identity("/writers.slice", frozen=True)
                (path / "cgroup.events").write_text("populated 1\nfrozen 1\n")
                identity = fence.group_identity("/writers.slice", frozen=True)
                self.assertEqual(identity, (path.stat().st_dev, path.stat().st_ino))
                (path / "cgroup.freeze").write_text("0\n")
                with self.assertRaisesRegex(ValueError, "kernel-state"):
                    fence.group_identity("/writers.slice", frozen=True)

    def test_cgroup_path_must_be_absolute_and_component_safe(self):
        for path in ("/", "/writers/../other", "/writers//other", "relative", "/writers/", "/a\\b"):
            self.assertFalse(fence.valid_group(path), path)
        self.assertTrue(fence.valid_group("/system.slice/worker@1.service"))

    def test_held_verifier_rejects_thaw_and_policy_substitution(self):
        source, digest, review, machine = "a"*40, "b"*64, "c"*64, "d"*64
        boot = "11111111-1111-1111-1111-111111111111"
        row = dict(schema=fence.SCHEMA, machine_sha256=machine, boot_id=boot,
                   source_commit=source, archive_sha256=digest, action="cold-rollback",
                   action_review_sha256=review, review="fixture", maintenance_group=self.maintenance,
                   frozen_groups=self.frozen, platform=self.platform)
        raw = json.dumps(row).encode()
        identities = {self.maintenance: (1, 3), self.frozen[0]: (1, 4)}
        with patch.object(fence.admission, "require_identity", return_value=machine), \
                patch.object(fence.boundary, "boot_id", return_value=boot), \
                patch.object(fence, "read_policy", return_value=raw) as policy, \
                patch.object(fence, "mount_identity", return_value=("1", 1, 2)), \
                patch.object(fence.boundary, "collect_ingress"), \
                patch.object(fence, "process_inventory", return_value=self.processes), \
                patch.object(fence, "platform_identity",
                             return_value={k: v for k, v in self.platform["1"].items() if k != "group"}), \
                patch.object(fence, "group_identity", side_effect=lambda g, frozen: identities[g]):
            with fence.held(source=source, archive_sha256=digest, action="cold-rollback",
                            action_review_sha256=review, policy_sha256=fence.admission.sha(raw)) as verify:
                verify()
                identities[self.frozen[0]] = (1, 5)
                with self.assertRaisesRegex(ValueError, "group-drift"):
                    verify()
                identities[self.frozen[0]] = (1, 4)
                policy.return_value = raw + b" "
                with self.assertRaisesRegex(ValueError, "context-drift"):
                    verify()


if __name__ == "__main__":
    unittest.main()
