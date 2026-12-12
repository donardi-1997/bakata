"""Recovery bundle contract: no native writes or live services."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import build_c1_recovery_bundle as builder
import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]
contract = builder.contract


class RecoveryBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.raw, cls.manifest = builder.build(ROOT, cls.source)
        cls.digest = contract.sha(cls.raw)

    def validate(self, raw=None, **overrides):
        raw = self.raw if raw is None else raw
        kw = dict(source=self.source, digest=contract.sha(raw),
                  bootstrap_digest=self.manifest["bootstrap_sha256"])
        kw.update(overrides)
        return contract.validate_bundle(raw, **kw)

    def repack(self, *, mutate=None, extra=None, duplicate=False):
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.raw)) as old, \
                zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as new:
            for info in old.infolist():
                raw = old.read(info)
                if mutate:
                    raw = mutate(info.filename, raw)
                new.writestr(info, raw)
            if extra:
                info = zipfile.ZipInfo(extra)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                new.writestr(info, b"foreign")
            if duplicate:
                import warnings
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    new.writestr(old.infolist()[0], old.read(old.infolist()[0]))
        return output.getvalue()

    def test_deterministic_exact_git_bundle(self):
        self.assertEqual(builder.build(ROOT, self.source)[0], self.raw)
        receipt = builder.verify(ROOT, self.source, self.raw)
        self.assertEqual(receipt["modules"], 19)
        self.assertEqual(receipt["frozen_sources"], 59)
        self.assertEqual(receipt["bundle_sha256"], self.digest)
        self.assertFalse(receipt["installation_authorized"])
        self.assertEqual(set(self.validate()), set(contract.SOURCES))
        self.assertNotIn(contract.BOOTSTRAP_SOURCE, package.sources())

    def test_frozen_source_reconstructs_exact_archive_without_git(self):
        from unittest.mock import patch
        _, blobs = self.validate(with_sources=True)
        expected = package.archive_bytes(ROOT, self.source)
        with patch.object(package.subprocess, "check_output", side_effect=AssertionError("Git unavailable")):
            repository = package.FrozenSource(self.source, blobs)
            self.assertEqual(package.archive_bytes(repository, self.source), expected)
            package.verify_archive(repository, self.source, expected)
            with self.assertRaisesRegex(ValueError, "commit-drift"):
                package.archive_bytes(repository, "a"*40)
            incomplete = dict(blobs)
            incomplete.pop(next(iter(package.sources())))
            with self.assertRaisesRegex(ValueError, "frozen-source-binding"):
                package.archive_bytes(package.FrozenSource(self.source, incomplete), self.source)

    def test_altered_frozen_source_refused(self):
        member = "source/" + next(iter(package.sources()))
        def mutate(name, raw):
            return raw + b"\n# changed" if name == member else raw
        with self.assertRaisesRegex(ValueError, "source-drift"):
            self.validate(self.repack(mutate=mutate))

    def test_cold_request_never_accepts_action_or_path_override(self):
        payload, blobs = self.validate(with_sources=True)
        request = dict(schema="bakata-c1-cold-observation-request-v1",
                       source_commit=self.source, bundle_sha256=self.digest,
                       archive_sha256="a"*64, review_sha256="b"*64,
                       boundary_sha256="c"*64, original_boot_id="11111111-1111-1111-1111-111111111111",
                       cold_review_sha256="d"*64)
        for changes in (dict(action="rollback"), dict(repository="/tmp"),
                        dict(bundle_sha256="e"*64), dict(source_commit="f"*40)):
            with self.assertRaisesRegex(ValueError, "cold-request-binding"):
                contract.observe_cold(payload, blobs, source=self.source,
                                      bundle_digest=self.digest, request=dict(request, **changes))

    def test_cold_write_route_requires_fixed_action_and_fence(self):
        import contextlib
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        payload, blobs = self.validate(with_sources=True)
        archive = package.archive_bytes(ROOT, self.source)
        request = dict(schema="bakata-c1-cold-write-request-v1",
                       source_commit=self.source, bundle_sha256=self.digest,
                       archive_sha256=contract.sha(archive), review_sha256="b"*64,
                       boundary_sha256="c"*64, original_boot_id="11111111-1111-1111-1111-111111111111",
                       cold_review_sha256="d"*64, action="cold-rollback", writer_fence_sha256="e"*64)
        verify_request = Mock()
        verifier = Mock()
        held = Mock(side_effect=lambda **kw: contextlib.nullcontext(verifier))
        def execute(**kw):
            self.assertEqual(kw["action"], "rollback")
            with kw["writer_fence"]() as check:
                check()
            return {"state": "fixture"}
        cold = SimpleNamespace(execute=Mock(side_effect=execute))
        kernel = SimpleNamespace(held=held)
        modules = {"bakata_c1_cold_recovery": cold, "bakata_c1_kernel_writer_fence": kernel}
        with patch.object(contract, "verified_modules", side_effect=lambda p: contextlib.nullcontext()), \
                patch.object(contract, "frozen_inputs", return_value=(object(), archive)), \
                patch.object(contract.importlib, "import_module", side_effect=lambda name: modules[name]):
            for changes in (dict(action="cold-release-rolled-back"), dict(repository="/tmp"),
                            dict(writer_fence_sha256="invalid"), dict(schema="bakata-c1-cold-observation-request-v1")):
                with self.assertRaisesRegex(ValueError, "cold-write-request-binding"):
                    contract.execute_cold(payload, blobs, source=self.source, bundle_digest=self.digest,
                                          action="cold-rollback", request=dict(request, **changes),
                                          verify_request=verify_request)
            cold.execute.assert_not_called()
            result = contract.execute_cold(payload, blobs, source=self.source, bundle_digest=self.digest,
                                           action="cold-rollback", request=request, verify_request=verify_request)
            self.assertEqual(result, {"state": "fixture"})
            held.assert_called_once_with(source=self.source, archive_sha256=contract.sha(archive),
                                         action="cold-rollback", action_review_sha256="d"*64,
                                         policy_sha256="e"*64)
            self.assertEqual(verifier.call_count, 2)
            self.assertGreaterEqual(verify_request.call_count, 5)
            held.side_effect = ValueError("kernel not frozen")
            with self.assertRaisesRegex(ValueError, "kernel not frozen"):
                contract.execute_cold(payload, blobs, source=self.source, bundle_digest=self.digest,
                                      action="cold-rollback", request=request, verify_request=verify_request)

    def test_warm_route_requires_fresh_action_specific_review(self):
        import contextlib
        import datetime as dt
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        payload, blobs = self.validate(with_sources=True)
        archive = package.archive_bytes(ROOT, self.source)
        boot, machine = "11111111-1111-1111-1111-111111111111", "f"*64
        now = dt.datetime.now(dt.timezone.utc)
        request = dict(schema="bakata-c1-native-write-request-v1",
                       source_commit=self.source, bundle_sha256=self.digest,
                       archive_sha256=contract.sha(archive), review_sha256="b"*64,
                       boundary_sha256="c"*64, original_boot_id=boot,
                       action="install", writer_fence_sha256="e"*64)
        review = dict(schema="bakata-c1-native-action-review-v1", machine_sha256=machine,
                      source_commit=self.source, archive_sha256=request["archive_sha256"],
                      review_sha256=request["review_sha256"], boundary_sha256=request["boundary_sha256"],
                      boot_id=boot, action="install", review="isolated fixture",
                      issued_at=(now-dt.timedelta(minutes=1)).isoformat(),
                      expires_at=(now+dt.timedelta(hours=1)).isoformat())
        verify_request, verifier = Mock(), Mock()
        held = Mock(side_effect=lambda **kw: contextlib.nullcontext(verifier))
        def execute(**kw):
            self.assertEqual(kw["action"], "install")
            with kw["writer_fence"]() as check:
                check()
            return {"state": "installed"}
        native = SimpleNamespace(execute=Mock(side_effect=execute),
                                 admission=SimpleNamespace(require_identity=lambda: machine),
                                 boundary=SimpleNamespace(boot_id=lambda: boot))
        modules = {"bakata_c1_native_maintenance": native,
                   "bakata_c1_kernel_writer_fence": SimpleNamespace(held=held)}
        def invoke(action="install", **changes):
            req = dict(request, action_review_sha256=contract.sha(contract.encoded(review)), **changes)
            return contract.execute_warm(payload, blobs, source=self.source, bundle_digest=self.digest,
                                         action=action, request=req, verify_request=verify_request)
        with patch.object(contract, "verified_modules", side_effect=lambda p: contextlib.nullcontext()), \
                patch.object(contract, "frozen_inputs", return_value=(object(), archive)), \
                patch.object(contract.importlib, "import_module", side_effect=lambda name: modules[name]), \
                patch.object(contract, "read_private", side_effect=lambda *args: contract.encoded(review)):
            with self.assertRaisesRegex(ValueError, "native-write-request-binding"):
                invoke(repository="/tmp")
            with self.assertRaisesRegex(ValueError, "native-write-request-binding"):
                invoke("release-installed")
            review["action"] = "release-installed"
            with self.assertRaisesRegex(ValueError, "native-action-review-binding"):
                invoke()
            review["action"] = "install"
            review["expires_at"] = (now-dt.timedelta(seconds=1)).isoformat()
            with self.assertRaisesRegex(ValueError, "native-action-review-time"):
                invoke()
            native.execute.assert_not_called()
            review["expires_at"] = (now+dt.timedelta(hours=1)).isoformat()
            self.assertEqual(invoke(), {"state": "installed"})
            held.assert_called_once_with(source=self.source, archive_sha256=contract.sha(archive),
                                         action="install", action_review_sha256=contract.sha(contract.encoded(review)),
                                         policy_sha256="e"*64)
            self.assertEqual(verifier.call_count, 2)
            held.side_effect = ValueError("kernel not frozen")
            with self.assertRaisesRegex(ValueError, "kernel not frozen"):
                invoke()

    def test_wrong_source_digest_and_bootstrap_refused(self):
        for changes in (dict(source="a"*40), dict(digest="b"*64),
                        dict(bootstrap_digest="c"*64)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.validate(**changes)
        with self.assertRaisesRegex(ValueError, "exact-source-required"):
            builder.build(ROOT, "main")

    def test_extra_duplicate_and_altered_member_refused(self):
        for raw in (self.repack(extra="modules/evil.py"),
                    self.repack(extra="../escape"),
                    self.repack(duplicate=True)):
            with self.assertRaisesRegex(ValueError, "bundle-inventory"):
                self.validate(raw)
        def mutate(name, raw):
            return raw + b"\n# changed\n" if name == contract.member("bakata_c1_native_maintenance") else raw
        with self.assertRaisesRegex(ValueError, "module-drift"):
            self.validate(self.repack(mutate=mutate))

    def test_manifest_duplicate_key_refused(self):
        def mutate(name, raw):
            return raw.replace(b'"schema":', b'"schema":"foreign","schema":', 1) if name == "manifest.json" else raw
        with self.assertRaisesRegex(ValueError, "duplicate-json"):
            self.validate(self.repack(mutate=mutate))

    @unittest.skipUnless(os.name == "posix", "native POSIX recovery imports")
    def test_isolated_probe_loads_exact_modules_not_ambient_copies(self):
        with tempfile.TemporaryDirectory(prefix="c1-recovery-bundle-") as tmp:
            root = Path(tmp)
            archive = root / "recovery.zip"
            archive.write_bytes(self.raw)
            # Ambient modules must not be imported, even if legacy files
            # with the same names are broken or replaced.
            for name in ("bakata_c1_native_maintenance", "bakata_prod_release_executor"):
                (root / (name + ".py")).write_text("raise RuntimeError('ambient module')\n")
            program = """
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('recovery', sys.argv[1])
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
payload, blobs = r.validate_bundle(Path(sys.argv[2]).read_bytes(), source=sys.argv[3],
                                    digest=sys.argv[4], bootstrap_digest=sys.argv[5], with_sources=True)
import subprocess
def forbidden(*args, **kwargs):
    raise AssertionError("Git unavailable")
subprocess.check_output = forbidden
print(json.dumps(r.probe(payload, source=sys.argv[3], blobs=blobs)))
"""
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", program,
                 str(builder.BOOTSTRAP), str(archive), self.source, self.digest,
                 self.manifest["bootstrap_sha256"]],
                cwd=root, env={**os.environ, "PYTHONPATH": str(root)},
                capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt = json.loads(result.stdout)
            self.assertEqual(receipt["state"], "recovery-modules-verified")
            self.assertEqual(receipt["modules"], 19)
            self.assertEqual(receipt["frozen_sources"], 59)
            self.assertEqual(receipt["host_archive_sha256"],
                             contract.sha(package.archive_bytes(ROOT, self.source)))
            self.assertFalse(receipt["native_execution_performed"])
            self.assertFalse(receipt["activation_authorized"])

    def test_bootstrap_rejects_deployment_action(self):
        # No generic deployment action, even as root.
        result = subprocess.run([sys.executable, "-I", "-S", "-B",
                                 str(builder.BOOTSTRAP), "deploy"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("recovery-probe-only", result.stderr)


if __name__ == "__main__":
    unittest.main()
