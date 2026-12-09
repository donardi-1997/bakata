from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from intelligence import composite_runtime, production_host, reader_admission

NOW = 1796830000
READER_SHA = "1"*40
READER_PACKAGE = "2"*64


@contextmanager
def owned(overrides=None):
    """Present root ownership; only listed paths change their mode."""
    overrides = overrides or {}
    original = Path.lstat
    def metadata(path):
        info = original(path)
        if path in overrides:
            mode = overrides[path]
        else:
            mode = info.st_mode & 0o777
            # Shared temporary directories are writable by design; the
            # production check applies to private admission ancestors.
            if stat.S_ISDIR(info.st_mode):
                mode &= ~0o022
        return SimpleNamespace(st_mode=(info.st_mode & 0o170000) | mode,
            st_uid=0, st_gid=0, st_nlink=1, st_size=info.st_size,
            st_dev=info.st_dev, st_ino=info.st_ino, st_mtime_ns=info.st_mtime_ns)
    with patch.object(Path, "lstat", metadata):
        yield


def host_record(**changes):
    data = {"schema": production_host.SCHEMA, "hostname": "ip-172-26-0-229",
            "private_ipv4": "172.26.0.229", "instance_id": "i-0a10430256ad6f22d",
            "managed_node": "mi-071156ed6317fad48", "account": "765761474007",
            "region": "us-east-1", "approval_ref": "census-host-2026-12-09-a2",
            "approved_at": NOW-3600}
    data.update(changes)
    return data


def runtime_manifest(commit="a"*40, files=None):
    return {"schema": composite_runtime.SCHEMA, "source_commit": commit,
            "bpr_artifact_sha256": "c"*64, "auxiliary_manifest_sha256": "d"*64,
            "files": files if files is not None else
            [{"path": "wp-content/plugins/example.php", "sha256": "e"*64, "bytes": 12}]}


class CompositeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/"release/runtime-manifest.json"
        self.path.parent.mkdir()

    def write(self, value, mode=0o444):
        if self.path.exists():
            self.path.chmod(0o600)
        self.path.write_bytes(composite_runtime.canonical(value))
        self.path.chmod(mode)

    def test_identity_is_canonical_manifest_digest(self):
        self.write(runtime_manifest())
        with owned({self.path: 0o444}):
            value = composite_runtime.read(self.path)
            digest = composite_runtime.identity(value)
            self.assertEqual(composite_runtime.verify(self.path, digest), value)

    def test_manifest_drift_and_unsafe_inventory_rejected(self):
        self.write(runtime_manifest())
        with owned({self.path: 0o444}):
            with self.assertRaisesRegex(ValueError, "identity drift"):
                composite_runtime.verify(self.path, "f"*64)
        for files in ([{"path": "/etc/passwd", "sha256": "e"*64, "bytes": 1}],
                      [{"path": "../escape", "sha256": "e"*64, "bytes": 1}],
                      [{"path": "b", "sha256": "e"*64, "bytes": 1},
                       {"path": "a", "sha256": "e"*64, "bytes": 1}],
                      [{"path": "a", "sha256": "e"*64, "bytes": 1},
                       {"path": "a", "sha256": "e"*64, "bytes": 1}],
                      [{"path": "a", "sha256": "x", "bytes": 1}]):
            self.write(runtime_manifest(files=files))
            with self.subTest(files=files), owned({self.path: 0o444}):
                with self.assertRaises(ValueError):
                    composite_runtime.read(self.path)

    def test_exact_bytes_identity_accepts_producer_format(self):
        raw = json.dumps(runtime_manifest(), indent=2).encode()
        self.path.write_bytes(raw)
        self.path.chmod(0o444)
        expected = hashlib.sha256(raw).hexdigest()
        with owned({self.path: 0o444}):
            self.assertEqual(composite_runtime.digest(self.path), expected)
            self.assertEqual(composite_runtime.verify(self.path, expected)["source_commit"],
                             "a"*40)
            self.assertNotEqual(composite_runtime.identity(
                composite_runtime.read(self.path)), expected)

    def test_public_manifest_rejected(self):
        self.write(runtime_manifest(), mode=0o644)
        with owned({self.path: 0o644}):
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                composite_runtime.read(self.path)


class ReaderAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.release_root = self.root/"releases"
        self.manifest_path = self.release_root/"release-a/runtime-manifest.json"
        self.manifest_path.parent.mkdir(parents=True)
        self.host_path = self.root/"production-host.json"
        self.receipt_path = self.root/"accepted.json"
        self.record_path = self.root/"reader-admission.json"
        self.overrides = {self.host_path: 0o600, self.receipt_path: 0o600}
        self.host = host_record()
        self.write_host(self.host)
        self.manifest = runtime_manifest()
        self.write_manifest(self.manifest_path, self.manifest)
        self.receipt_path.write_bytes(production_host.canonical({
            "schema": "bakata-census-install-v1", "state": "CENSUS_INACTIVE_INSTALL_PASS",
            "commit": READER_SHA, "package_sha256": READER_PACKAGE,
            "targets": {"padding": "x"*20000}}))
        self.receipt_path.chmod(0o600)

    def write_host(self, value):
        self.host_path.write_bytes(production_host.canonical(value))
        self.host_path.chmod(0o600)

    def write_manifest(self, path, value, mode=0o444):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.chmod(0o600)
        path.write_bytes(composite_runtime.canonical(value))
        path.chmod(mode)
        self.overrides[path] = mode

    def admission(self, manifest_path=None, commit=None, **changes):
        manifest_path = manifest_path or self.manifest_path
        data = {"schema": reader_admission.SCHEMA, "state": reader_admission.STATE,
                "host_sha256": reader_admission.host_digest(self.host),
                "composite_runtime": {"manifest": str(manifest_path),
                    "sha256": composite_runtime.digest(manifest_path),
                    "source_commit": commit or composite_runtime.read(manifest_path)["source_commit"]},
                "reader_release_sha": READER_SHA,
                "reader_package_sha256": READER_PACKAGE,
                "approval_ref": "census-reader-admission-2026-12-09",
                "full_ci": 48340111014, "approved_at": NOW-60,
                "valid_until": NOW+3600}
        data.update(changes)
        return data

    def verify(self, record=None, **kwargs):
        record = record or self.admission()
        options = {"now": NOW, "host_path": self.host_path,
                   "receipt_path": self.receipt_path,
                   "release_root": self.release_root, **kwargs}
        return reader_admission._check(record, **options)

    def test_exact_host_runtime_and_release_verified(self):
        with owned(self.overrides):
            self.assertEqual(self.verify()["reader_release_sha"], READER_SHA)

    def test_no_transient_container_identity_accepted(self):
        for key in ("commerce_containers", "container_ids", "wordpress_container"):
            with self.subTest(key=key), owned(self.overrides):
                with self.assertRaises(ValueError):
                    self.verify(self.admission(**{key: ["transient"]}))
        self.assertFalse(any("container" in name for name in reader_admission.FIELDS))

    def test_host_drift_rejected(self):
        with owned(self.overrides):
            self.write_host(host_record(instance_id="i-0123456789abcdef0"))
            with self.assertRaisesRegex(ValueError, "host drift"):
                self.verify()

    def test_runtime_drift_and_outside_release_root_rejected(self):
        with owned(self.overrides):
            drifted = self.admission()
            drifted["composite_runtime"]["sha256"] = "f"*64
            with self.assertRaisesRegex(ValueError, "identity drift"):
                self.verify(drifted)
            outside = self.root/"other/runtime-manifest.json"
            self.write_manifest(outside, self.manifest)
            with self.assertRaisesRegex(ValueError, "outside the release root"):
                self.verify(self.admission(manifest_path=outside))

    def test_reader_release_package_and_expiry_rejected(self):
        with owned(self.overrides):
            with self.assertRaisesRegex(ValueError, "release or package drift"):
                self.verify(self.admission(reader_release_sha="9"*40))
            with self.assertRaisesRegex(ValueError, "expired"):
                self.verify(self.admission(approved_at=NOW-7200, valid_until=NOW-1))
            with self.assertRaises(ValueError):
                self.verify(self.admission(valid_until=NOW+31*86400))

    def test_install_idempotent_and_readmission_archives_once(self):
        with owned(self.overrides):
            options = {"now": NOW, "host_path": self.host_path,
                       "receipt_path": self.receipt_path,
                       "release_root": self.release_root}
            self.assertEqual(reader_admission.install(self.admission(),
                path=self.record_path, **options)["state"], "installed")
            self.assertEqual(reader_admission.install(self.admission(),
                path=self.record_path, **options)["state"], "unchanged")
            second_path = self.release_root/"release-b/runtime-manifest.json"
            second = runtime_manifest(commit="b"*40)
            self.write_manifest(second_path, second)
            changed = self.admission(manifest_path=second_path)
            with self.assertRaisesRegex(ValueError, "explicit migration"):
                reader_admission.install(changed, path=self.record_path, **options)
            self.assertEqual(reader_admission.install(changed, path=self.record_path,
                replace=True, **options)["state"], "installed")
            self.assertEqual(reader_admission.read(self.record_path)["composite_runtime"]["source_commit"],
                             "b"*40)
            archived = self.record_path.with_name(reader_admission.ARCHIVE)
            self.assertEqual(reader_admission.read(archived)["composite_runtime"]["source_commit"],
                             "a"*40)
            with self.assertRaisesRegex(ValueError, "already archived"):
                reader_admission.install(self.admission(), path=self.record_path,
                    replace=True, **options)

    def test_commercial_rollback_requires_reconciled_readmission(self):
        with owned(self.overrides):
            options = {"now": NOW, "host_path": self.host_path,
                       "receipt_path": self.receipt_path,
                       "release_root": self.release_root}
            old = self.admission()
            reader_admission.install(old, path=self.record_path, **options)
            rolled_back = runtime_manifest(commit="b"*40)
            self.write_manifest(self.manifest_path, rolled_back)
            with self.assertRaisesRegex(ValueError, "identity drift"):
                reader_admission.verify(self.record_path, **options)
            self.write_manifest(self.manifest_path, self.manifest)
            self.assertEqual(reader_admission.verify(self.record_path, **options)["composite_runtime"]["source_commit"],
                             "a"*40)


if __name__ == "__main__":
    unittest.main()
