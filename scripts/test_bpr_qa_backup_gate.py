import base64
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from bpr_qa_backup_gate import (archive_candidate, blockers, inventory_tree, main, sha,
                               verify_candidate_archive)


class BackupGateTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(wp_running=False, db_healthy=True, timer="inactive",
                          service="inactive", other_volume_writers=0, network_db_only=True,
                          db_connections=0, event_scheduler="OFF", non_innodb=0)

    def test_quiesced(self):
        self.assertEqual(blockers(self.state), [])

    def test_each_writer_and_integrity_gate(self):
        changes = dict(wp_running=True, db_healthy=False, timer="active",
                       service="activating", other_volume_writers=1,
                       network_db_only=False, db_connections=1, event_scheduler="ON",
                       non_innodb=1)
        for key, value in changes.items():
            with self.subTest(key=key):
                self.assertEqual(len(blockers({**self.state, key: value})), 1)

    def test_missing_and_wrong_types_fail(self):
        self.assertEqual(len(blockers({})), 9)
        self.assertIn("database-client-not-drained", blockers({**self.state, "db_connections": False}))
        self.assertIn("wordpress-writer-not-stopped", blockers({**self.state, "wp_running": 0}))

    def test_capture_without_explicit_approval_never_touches_host(self):
        with patch("bpr_qa_backup_gate.guard_host") as host:
            self.assertEqual(main(["--capture"]), 2)
            host.assert_not_called()

    def test_unsupported_platform_fails_closed_before_host_access(self):
        with patch("bpr_qa_backup_gate.fcntl", None), \
                patch("bpr_qa_backup_gate.guard_host") as host:
            self.assertEqual(main([]), 2)
            host.assert_not_called()

    def test_sha_works_without_python_311_file_digest(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sample"
            path.write_bytes(b"bakata")
            self.assertEqual(
                sha(path),
                "5a11204af2a92eb98e0752ad446a55eedaf8f1b68cc1760f5445dbee144b9eca",
            )

    def require_tree_inventory_support(self):
        if (not getattr(os, "O_NOFOLLOW", 0) or not getattr(os, "O_DIRECTORY", 0)
                or not getattr(os, "O_PATH", 0)
                or not Path("/proc/self/fdinfo").is_dir()
                or os.stat not in os.supports_dir_fd
                or os.open not in os.supports_dir_fd
                or os.scandir not in os.supports_fd):
            self.skipTest("platform lacks no-follow directory-relative file APIs")

    def test_inventory_rejects_same_device_nested_mount_id(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            mounted = root / "mounted"
            mounted.mkdir(parents=True)
            self.assertEqual(root.stat().st_dev, mounted.stat().st_dev)

            with patch("bpr_qa_backup_gate._mount_id", side_effect=[41, 42]):
                with self.assertRaisesRegex(ValueError, "candidate-nested-mount"):
                    inventory_tree(root)

    def test_inventory_rejects_same_device_file_mount_id(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            root.mkdir()
            mounted_file = root / "mounted-file"
            mounted_file.write_bytes(b"fixture")
            self.assertEqual(root.stat().st_dev, mounted_file.stat().st_dev)

            with patch("bpr_qa_backup_gate._mount_id", side_effect=[41, 42]):
                with self.assertRaisesRegex(ValueError, "candidate-nested-mount"):
                    inventory_tree(root)

    def test_inventory_fails_closed_without_mount_id_evidence(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            root.mkdir()

            with patch("bpr_qa_backup_gate._mount_id",
                       side_effect=ValueError("candidate-mount-id-unavailable")):
                with self.assertRaisesRegex(ValueError, "candidate-mount-id-unavailable"):
                    inventory_tree(root)

    def test_inventory_is_deterministic_and_excludes_root_git_metadata(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            (root / "nested").mkdir(parents=True)
            (root / ".git").mkdir()
            (root / ".git" / "private").write_text("not archived")
            (root / "nested" / "theme.php").write_text("<?php\n")

            first = inventory_tree(root)
            second = inventory_tree(root)

            self.assertEqual(first, second)
            self.assertEqual(first["schema"], "bakata-candidate-tree-sha256-v1")
            self.assertEqual(first["file_count"], 1)
            paths = {
                base64.b64decode(row["path_b64"]).decode("ascii")
                for row in first["entries"]
            }
            self.assertIn("nested/theme.php", paths)
            self.assertNotIn(".git", paths)
            self.assertFalse(any(path.startswith(".git/") for path in paths))

    def test_inventory_rejects_cross_device_mount(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            (root / "mounted").mkdir(parents=True)
            (root / "mounted" / "file").write_text("not crossed")
            real_stat = os.stat

            def report_other_device(path, *args, **kwargs):
                result = real_stat(path, *args, **kwargs)
                if path == b"mounted" and kwargs.get("dir_fd") is not None:
                    fields = list(result)
                    fields[2] += 1
                    return os.stat_result(fields)
                return result

            with patch("bpr_qa_backup_gate.os.stat", side_effect=report_other_device):
                with self.assertRaisesRegex(ValueError, "candidate-cross-device"):
                    inventory_tree(root)

    def test_inventory_detects_ignored_content_change_with_same_git_status(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            root.mkdir()

            def git(*args):
                return subprocess.run(
                    ["git", "-C", str(root), *args],
                    check=True, capture_output=True,
                ).stdout

            git("init", "-q")
            git("config", "user.name", "fixture")
            git("config", "user.email", "fixture@example.invalid")
            (root / ".gitignore").write_text("ignored.bin\n")
            git("add", ".gitignore")
            git("commit", "-qm", "fixture")
            ignored = root / "ignored.bin"
            ignored.write_bytes(b"first")
            status_before = git("status", "--porcelain=v1", "-z")
            inventory_before = inventory_tree(root)

            ignored.write_bytes(b"other")
            status_after = git("status", "--porcelain=v1", "-z")
            inventory_after = inventory_tree(root)

            self.assertEqual(status_before, status_after)
            self.assertEqual(len(status_after), 0)
            self.assertNotEqual(inventory_before["tree_sha256"],
                                inventory_after["tree_sha256"])

    def test_symlink_is_hashed_without_traversing_its_target(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            outside = Path(temp) / "outside"
            root.mkdir()
            outside.mkdir()
            (outside / "secret.txt").write_text("not part of candidate")
            link = root / "external"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as error:
                self.skipTest(f"symlinks unavailable: {error}")

            report = inventory_tree(root)
            paths = {
                base64.b64decode(row["path_b64"]).decode("ascii"): row
                for row in report["entries"]
            }

            self.assertEqual(paths["external"]["type"], "symlink")
            self.assertNotIn("external/secret.txt", paths)

    def test_archive_candidate_rejects_content_drift_during_archive(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            root.mkdir()
            file = root / "theme.php"
            file.write_bytes(b"before")

            def mutate_after_archive(*_args):
                file.write_bytes(b"after!")

            with patch("bpr_qa_backup_gate.archive", side_effect=mutate_after_archive):
                with self.assertRaisesRegex(ValueError, "candidate-content-drift"):
                    archive_candidate(root, Path(temp) / "candidate.tar.gz")

    def test_archive_candidate_verifies_archive_entries_and_contents(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            (root / "nested").mkdir(parents=True)
            (root / "nested" / "theme.php").write_bytes(b"<?php\n")
            (root / "link").symlink_to("nested/theme.php")
            expected = inventory_tree(root)

            result = archive_candidate(root, Path(temp) / "candidate.tar.gz")

            self.assertEqual(result["inventory"], expected)
            self.assertEqual(result["archive_tree_sha256"], expected["tree_sha256"])

    def test_archive_candidate_rejects_missing_archive_entries(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            (root / "nested").mkdir(parents=True)
            (root / "nested" / "theme.php").write_bytes(b"<?php\n")
            destination = Path(temp) / "candidate.tar.gz"
            from bpr_qa_backup_gate import archive as real_archive

            def omit_nested_archive_file(path, *args):
                return real_archive(path, "--exclude=./nested", *args)

            with patch("bpr_qa_backup_gate.archive", side_effect=omit_nested_archive_file):
                with self.assertRaisesRegex(ValueError, "candidate-archive-content-mismatch"):
                    archive_candidate(root, destination)

    def test_archive_verifier_rejects_absolute_root_name(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            root.mkdir()
            inventory = inventory_tree(root)
            archive_path = Path(temp) / "absolute-root.tar.gz"
            root_mode = stat.S_IMODE(root.stat().st_mode)
            with tarfile.open(archive_path, mode="w:gz") as archive:
                member = tarfile.TarInfo("/")
                member.type = tarfile.DIRTYPE
                member.mode = root_mode
                archive.addfile(member)

            with self.assertRaisesRegex(ValueError, "candidate-archive-path-invalid"):
                verify_candidate_archive(archive_path, inventory)

    def test_archive_candidate_rejects_changed_then_restored_content(self):
        self.require_tree_inventory_support()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "candidate"
            root.mkdir()
            file = root / "theme.php"
            file.write_bytes(b"before")
            original = inventory_tree(root)

            def mutate_and_restore(*_args):
                metadata = file.stat()
                file.write_bytes(b"after!")
                os.utime(file, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
                file.write_bytes(b"before")
                os.utime(file, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))

            with patch("bpr_qa_backup_gate.archive", side_effect=mutate_and_restore):
                with self.assertRaisesRegex(ValueError, "candidate-content-drift"):
                    archive_candidate(root, Path(temp) / "candidate.tar.gz")

            restored = inventory_tree(root)
            self.assertEqual(original["tree_sha256"], restored["tree_sha256"])
            self.assertNotEqual(original["observation_sha256"],
                                restored["observation_sha256"])


if __name__ == "__main__":
    unittest.main()
