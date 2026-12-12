import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import bakata_prod_release_executor as executor
from test_bakata_prod_release_executor import backup_fixture, release_fixture

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "infra/ops-control/release_executor.py"


def fresh_backup(root):
    """The entrypoint uses the real clock: a fixed stamp expires after 24 h."""
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return backup_fixture(root, stamp)


def load_entrypoint():
    # The deployed layout has release_executor.py at the package root; in the
    # repository it lives under infra/ops-control, so supply the real scripts path.
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("control_release_entrypoint", ENTRYPOINT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        self.entrypoint = load_entrypoint()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.release = self.root / ("a" * 40 + "-" + "b" * 64)
        self.release.mkdir()
        self.manifest = self.release / "runtime-manifest.json"
        self.manifest.write_bytes(b'{"schema":"bakata-composite-runtime-v1"}')
        self.digest = hashlib.sha256(self.manifest.read_bytes()).hexdigest()

    def tearDown(self):
        self.temp.cleanup()

    def policy(self, data):
        path = self.root / "policy.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        if os.name == "posix":
            path.chmod(0o600)
        return patch.object(self.entrypoint, "POLICY", path)

    @unittest.skipUnless(os.name == "posix", "POSIX custody")
    def test_policy_custody_rejects_symlink_and_writable_mode(self):
        valid = {"schema": "bakata-migration-policy-v1", "release_digest": self.digest,
                 "policy": "backward-compatible", "evidence": "reviewed"}
        with self.policy(valid):
            self.entrypoint.release_policy(self.release)
            path = self.root / "policy.json"
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                self.entrypoint.release_policy(self.release)
            path.chmod(0o600)
            link = self.root / "link.json"
            link.symlink_to(path)
            with patch.object(self.entrypoint, "POLICY", link):
                with self.assertRaises(ValueError):
                    self.entrypoint.release_policy(self.release)

    def test_policy_is_bound_to_exact_release_digest(self):
        valid = {"schema": "bakata-migration-policy-v1", "release_digest": self.digest,
                 "policy": "backward-compatible", "evidence": "reviewed additive DDL"}
        with self.policy(valid):
            self.assertEqual(self.entrypoint.release_policy(self.release), "backward-compatible")
        for change in ({"release_digest": "0" * 64}, {"policy": "unknown"},
                       {"schema": "other"}, {"evidence": ""}):
            with self.subTest(change=change):
                with self.policy({**valid, **change}):
                    with self.assertRaises(ValueError):
                        self.entrypoint.release_policy(self.release)

    def test_entrypoint_wires_adapter_and_has_no_runpy_bypass(self):
        source = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertNotIn("runpy", source)
        argv = ["--sha", "a" * 40, "--correlation-id", "c" * 64]
        with patch.object(self.entrypoint, "RuntimeAdapter") as factory, \
             patch.object(self.entrypoint, "main", return_value=2) as main:
            instance = factory.return_value
            self.assertEqual(self.entrypoint.entrypoint(argv), 2)
            factory.assert_called_once_with()
            preflight = main.call_args.kwargs["runtime_preflight"]
            main.assert_called_once_with(
                argv, runtime_apply=instance.apply,
                runtime_preflight=preflight,
                migration_policy=self.entrypoint.release_policy, smoke=None)
            import bakata_c1_descriptor as descriptor
            order = []
            with patch.object(descriptor, "require_boot_clear",
                              side_effect=lambda: order.append("boot")) as boot, \
                 patch.object(self.entrypoint.os.path, "lexists",
                              side_effect=lambda p: order.append("fence") or False) as fence:
                instance.release_preflight.side_effect = lambda: order.append("legacy")
                preflight()
                self.assertEqual(order, ["boot", "fence", "legacy"])
                fence.assert_called_once_with("/var/lib/bakata-c1-swap/access-fence")
                instance.release_preflight.assert_called_once_with()

                # A boot hold prevents even the fence check or legacy adapter.
                boot.side_effect = ValueError("c1-boot-blocked")
                fence.reset_mock()
                instance.release_preflight.reset_mock()
                with self.assertRaisesRegex(ValueError, "c1-boot-blocked"):
                    preflight()
                fence.assert_not_called()
                instance.release_preflight.assert_not_called()

                # A present or dangling-symlink fence is rejected via lexists.
                boot.side_effect = None
                fence.side_effect = None
                fence.return_value = True
                with self.assertRaisesRegex(ValueError, "c1-access-fence-present"):
                    preflight()
                instance.release_preflight.assert_not_called()

                # Never swallow the legacy adapter's commercial topology guard.
                fence.return_value = False
                instance.release_preflight.side_effect = ValueError("commerce-runtime-swap-not-supported")
                with self.assertRaisesRegex(ValueError, "commerce-runtime-swap-not-supported"):
                    preflight()

    def test_injected_runtime_does_not_construct_production_adapter(self):
        callback = lambda release: None
        policy = lambda release: "backward-compatible"
        with patch.object(self.entrypoint, "RuntimeAdapter") as factory, \
             patch.object(self.entrypoint, "main", return_value=0) as main:
            self.assertEqual(self.entrypoint.entrypoint([], runtime_apply=callback,
                                                       migration_policy=policy), 0)
            factory.assert_not_called()
            main.assert_called_once_with([], runtime_apply=callback,
                                         migration_policy=policy, smoke=None)

    @unittest.skipUnless(os.name == "posix", "POSIX durable release pointer and directory fsync")
    def test_real_entrypoint_executor_success(self):
        target = release_fixture(self.root / "releases", "a" * 40 + "-digest")
        fresh_backup(self.root / "backups")
        executor._point(self.root / "current", target)
        calls = []
        code = self.entrypoint.entrypoint(
            ["--sha", "a" * 40, "--correlation-id", "c" * 64, "--base", str(self.root)],
            runtime_apply=lambda value: calls.append(value),
            migration_policy=lambda value: "backward-compatible", smoke=lambda: None)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [target])
        self.assertTrue((self.root / "runtime-consumes-current").is_file())

    @unittest.skipUnless(os.name == "posix", "POSIX durable release pointer and directory fsync")
    def test_real_entrypoint_executor_rolls_back_runtime(self):
        releases = self.root / "releases"
        previous = release_fixture(releases, "b" * 40 + "-digest")
        target = release_fixture(releases, "a" * 40 + "-digest")
        fresh_backup(self.root / "backups")
        executor._point(self.root / "current", previous)
        calls = []
        def runtime(value):
            calls.append(value)
            if value == target:
                raise RuntimeError("injected")
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = self.entrypoint.entrypoint(
                ["--sha", "a" * 40, "--correlation-id", "c" * 64, "--base", str(self.root)],
                runtime_apply=runtime,
                migration_policy=lambda value: "backward-compatible", smoke=lambda: None)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.getvalue())["reason"], "smoke-failed-rolled-back")
        self.assertEqual(Path(os.readlink(self.root / "current")), previous)
        self.assertEqual(calls, [target, previous])
        self.assertFalse((self.root / "runtime-consumes-current").exists())

    def test_real_entrypoint_fails_closed_without_current(self):
        process = subprocess.run(
            [sys.executable, str(ENTRYPOINT), "--sha", "a" * 40,
             "--correlation-id", "c" * 64, "--base", str(self.root)],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(ROOT / "scripts")})
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(json.loads(process.stdout)["reason"], "runtime-current-unverified")


if __name__ == "__main__":
    unittest.main(verbosity=2)
