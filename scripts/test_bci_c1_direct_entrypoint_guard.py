"""Direct entrypoint guard regressions; no production paths are modified."""
import contextlib
import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_prod_release_executor as outer
import bakata_prod_boot as boot
import bakata_prod_upstream as upstream
import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "infra/c1-package-guard/check.py"
spec = importlib.util.spec_from_file_location("c1_independent_check", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class IndependentGuardTests(unittest.TestCase):
    def test_independent_bytes_pinned_and_excluded_from_package(self):
        self.assertEqual(hashlib.sha256(CHECK.read_bytes()).hexdigest(), outer.PACKAGE_GUARD_SHA256)
        self.assertNotIn(str(outer.PACKAGE_GUARD), {dest for dest, _ in package.sources().values()})
        self.assertNotIn("infra/c1-package-guard/check.py", package.sources())

    def test_unknown_suffix_and_dangling_symlink_block(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(check, "trusted_directory"):
            state = Path(tmp)
            check.require_clear(state)
            (state / "lock").touch()
            check.require_clear(state)
            for name in ("pending.json", "pending.json.bakata-c1-stage", "pending.json.foreign"):
                marker = state / name
                marker.touch()
                with self.assertRaisesRegex(ValueError, "package-guard-pending"):
                    check.require_clear(state)
                marker.unlink()
                if os.name == "posix":
                    marker.symlink_to(state / "missing")
                    with self.assertRaisesRegex(ValueError, "package-guard-pending"):
                        check.require_clear(state)
                    marker.unlink()

    def test_fixed_paths_cannot_skip_guard(self):
        with patch.object(outer, "require_package_clear") as gate:
            for kwargs in ({"current": outer.CURRENT}, {"journal": outer.JOURNAL},
                           {"marker": outer.MARKER}):
                outer.require_package_clear_for(**kwargs)
            self.assertEqual(gate.call_count, 3)
            gate.reset_mock()
            with tempfile.TemporaryDirectory() as tmp:
                outer.require_package_clear_for(current=Path(tmp) / "current")
            gate.assert_not_called()


@unittest.skipUnless(os.name == "posix", "POSIX custody and locks")
class DirectGuardTests(unittest.TestCase):
    def test_native_install_blocks_before_release_effects(self):
        with patch.object(outer, "require_package_clear", side_effect=outer.PackageGuardError("pending")), \
                patch.object(outer, "write_journal") as write, \
                patch.object(outer, "verify_backup") as backup:
            with self.assertRaisesRegex(outer.PackageGuardError, "pending"):
                outer.install(release=Path("unused"), backup=Path("unused"), smoke=Mock(),
                              lock_factory=contextlib.nullcontext)
            write.assert_not_called()
            backup.assert_not_called()

    def test_native_recovery_blocks_before_journal_read(self):
        with patch.object(outer, "require_package_clear", side_effect=outer.PackageGuardError("pending")), \
                patch.object(outer, "read_journal") as read:
            with self.assertRaisesRegex(outer.PackageGuardError, "pending"):
                outer.recover(lock_factory=contextlib.nullcontext)
            read.assert_not_called()

    def test_boot_blocks_before_start_with_default_boot_gate(self):
        with patch.object(outer, "require_package_clear", side_effect=outer.PackageGuardError("pending")), \
                patch.object(boot, "_start_locked") as start:
            with self.assertRaisesRegex(outer.PackageGuardError, "pending"):
                boot.start(lock_factory=contextlib.nullcontext)
            start.assert_not_called()

    def test_upstream_refuses_before_inspection(self):
        real_read = Path.read_text
        def read(path, *args, **kwargs):
            return upstream.HOST if str(path) == "/proc/sys/kernel/hostname" else real_read(path, *args, **kwargs)
        with patch.object(upstream.os, "geteuid", return_value=0), \
                patch.object(Path, "read_text", read), \
                patch.object(outer, "require_package_clear", side_effect=outer.PackageGuardError("pending")), \
                patch.object(upstream, "inspect") as inspect:
            with self.assertRaisesRegex(outer.PackageGuardError, "pending"):
                upstream.main()
            inspect.assert_not_called()

    def test_unavailable_guard_never_runs_interpreter(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(outer, "PACKAGE_GUARD", Path(tmp) / "missing"), \
                patch.object(outer.os, "geteuid", return_value=0), \
                patch.object(outer.os, "getegid", return_value=0), \
                patch.object(outer.subprocess, "run") as run:
            with self.assertRaises(outer.PackageGuardError):
                outer.require_package_clear()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
