"""Offline security regressions; no real GitHub or operational BAB."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import json
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab
import bbr_fs
import bbr_identity


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        if os.name == 'nt':
            guard = patch.object(bbr_identity, 'verify_windows_acl')
            guard.start()
            self.addCleanup(guard.stop)
        platform_guard = patch.object(bbr_identity, 'is_wsl', return_value=False)
        platform_guard.start()
        self.addCleanup(platform_guard.stop)
        self.policy = dict(repository="example/bus", repository_id=123,
                           author_id=456, publisher_id=789)

    def test_policy_and_account(self):
        path = self.root / "bbr-policy.json"
        path.write_text(json.dumps(self.policy), encoding="utf-8")
        path.chmod(0o600)
        policy = bbr_identity.load_policy(self.root)
        self.assertEqual(policy, self.policy)
        self.assertEqual(bbr_identity.authenticate(policy, lambda _: {
            "id": 789, "type": "User"}), 789)
        for user in (None, {"id": 456, "type": "User"},
                     {"id": 789, "type": "Bot"}):
            with self.assertRaises(ValueError):
                bbr_identity.authenticate(policy, lambda _: user)

    @unittest.skipIf(os.name == "nt", "WSL branch requires POSIX")
    def test_wsl_policy_blocked_before_read(self):
        with patch.object(bbr_identity, "is_wsl", return_value=True):
            with self.assertRaisesRegex(ValueError, "WSL identity operation unsupported"):
                bbr_identity.load_policy(self.root)
        self.assertFalse((self.root / "bbr-policy.json").exists())

    def test_policy_hardlink_rejected(self):
        path = self.root / "bbr-policy.json"
        path.write_text(json.dumps(self.policy), encoding="utf-8")
        path.chmod(0o600)
        os.link(path, self.root / "alias")
        with self.assertRaises(ValueError):
            bbr_identity.load_policy(self.root)

    def test_policy_replaced_during_open(self):
        from unittest.mock import patch
        path = self.root / "bbr-policy.json"
        path.write_text(json.dumps(self.policy), encoding="utf-8")
        path.chmod(0o600)
        replacement = self.root / "replacement"
        replacement.write_text(json.dumps(dict(self.policy, publisher_id=999)), encoding="utf-8")
        replacement.chmod(0o600)
        original = Path.open

        def substituted(instance, *args, **kwargs):
            if instance == path:
                os.replace(replacement, path)
            return original(instance, *args, **kwargs)

        with patch.object(Path, "open", substituted):
            with self.assertRaisesRegex(ValueError, "changed during open"):
                bbr_identity.load_policy(self.root)

    def test_policy_posix_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX mode test; Windows ACL requires separate validation")
        path = self.root / "bbr-policy.json"
        path.write_text(json.dumps(self.policy), encoding="utf-8")
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            bbr_identity.load_policy(self.root)

    def test_linked_custody(self):
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / "sentinel"
            target.write_text("unchanged", encoding="utf-8")
            try:
                (self.root / "bbr-receipts").symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                self.skipTest("symlink creation unavailable: " + type(exc).__name__)
            with self.assertRaises(ValueError):
                bbr_fs.check_tree(self.root)
            self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")

    def test_mutex_process_exclusion(self):
        lock = self.root / ".messages.lock"
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import bab; "
                  "exec('with bab.file_lock(sys.argv[2], timeout=0.2):\\n    pass')")
        args = [sys.executable, "-c", script,
                str(Path(bab.__file__).parent), str(lock)]
        with bab.file_lock(lock):
            result = subprocess.run(args, capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"TimeoutError", result.stderr)
        result = subprocess.run(args, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(lock.with_name(lock.name + ".mutex").exists())


if __name__ == "__main__":
    unittest.main()
