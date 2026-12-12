"""Offline C1 package coherence checks; no live host access."""
import hashlib
import io
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
import subprocess
import unittest

import build_c1_host_package as package

ROOT = Path(__file__).resolve().parents[1]


class C1HostPackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        cls.payload = {destination: subprocess.check_output(
            ["git", "-C", str(ROOT), "show", cls.source + ":" + path])
            for path, (destination, mode) in package.sources().items()}

    def test_exact_commit_inventory_and_no_activation(self):
        first = package.build(ROOT, self.source)
        self.assertEqual(first, package.build(ROOT, self.source))
        self.assertEqual(first["source_commit"], self.source)
        self.assertFalse(first["activation_authorized"])
        self.assertFalse(first["deployment_authorized"])
        self.assertFalse(first["deployment_performed"])
        self.assertEqual(first["total_bytes"], sum(len(v) for v in self.payload.values()))
        for row in first["files"]:
            self.assertEqual(row["sha256"],
                             hashlib.sha256(self.payload[row["destination"]]).hexdigest())
        self.assertEqual(len(first["files"]), len(package.sources()))

    def test_deterministic_archive_and_exact_manifest(self):
        raw = package.archive_bytes(ROOT, self.source)
        self.assertEqual(raw, package.archive_bytes(ROOT, self.source))
        receipt = package.verify_archive(ROOT, self.source, raw)
        self.assertEqual(receipt["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertFalse(receipt["deployment_authorized"])
        self.assertFalse(receipt["deployment_performed"])
        self.assertFalse(receipt["activation_authorized"])
        with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(manifest, package.build(ROOT, self.source))
            expected = {"manifest.json"}
            for row in manifest["files"]:
                path = "payload/" + row["destination"].lstrip("/")
                expected.add(path)
                info = bundle.getinfo(path)
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertTrue(stat.S_ISREG(info.external_attr >> 16))
                self.assertEqual(stat.S_IMODE(info.external_attr >> 16), int(row["mode"], 8))
                data = bundle.read(path)
                self.assertEqual(data, self.payload[row["destination"]])
                self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"])
            self.assertEqual(len(bundle.namelist()), len(expected))
            self.assertEqual(set(bundle.namelist()), expected)

    @unittest.skipUnless(os.name == "posix", "POSIX fixture file modes required")
    def test_verified_archive_materializes_only_in_temporary_fixture(self):
        # No caller-selected root, service execution, or reusable installer.
        raw = package.archive_bytes(ROOT, self.source)
        package.verify_archive(ROOT, self.source, raw)
        manifest = package.build(ROOT, self.source)
        self.assertEqual(len(manifest["files"]), 48)
        with tempfile.TemporaryDirectory(prefix="bakata-c1-layout-test-") as tmp:
            root = Path(tmp).resolve()
            expected = {}
            with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
                for row in manifest["files"]:
                    relative = PurePosixPath(row["destination"].lstrip("/"))
                    self.assertFalse(relative.is_absolute())
                    self.assertNotIn("..", relative.parts)
                    self.assertTrue(relative.parts)
                    target = root.joinpath(*relative.parts)
                    self.assertTrue(target.resolve().is_relative_to(root))
                    self.assertFalse(target.exists())
                    target.parent.mkdir(parents=True, exist_ok=True)
                    data = bundle.read("payload/" + relative.as_posix())
                    with target.open("xb") as stream:
                        stream.write(data)
                    target.chmod(int(row["mode"], 8))
                    expected[target.relative_to(root)] = row
            actual = {p.relative_to(root) for p in root.rglob("*") if p.is_file()}
            self.assertEqual(actual, set(expected))
            for relative, row in expected.items():
                target = root / relative
                self.assertTrue(stat.S_ISREG(target.lstat().st_mode))
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), int(row["mode"], 8))
                self.assertEqual(target.read_bytes(), self.payload[row["destination"]])
                self.assertEqual(target.stat().st_size, row["bytes"])
                self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), row["sha256"])

    @unittest.skipUnless(os.name == "posix", "POSIX fixture file modes required")
    def test_synthetic_file_restore_after_partial_materialization(self):
        # Exercise a test-only file restoration scenario, not a live installer.
        # The restoration below belongs to the fixture, not production code.
        raw = package.archive_bytes(ROOT, self.source)
        package.verify_archive(ROOT, self.source, raw)
        rows = package.build(ROOT, self.source)["files"]
        self.assertEqual(len(rows), 48)
        for cutoff in (1, len(rows) // 2, len(rows)):
            with self.subTest(interrupt_after=cutoff), tempfile.TemporaryDirectory(
                    prefix="bakata-c1-restore-test-") as tmp:
                root = Path(tmp).resolve()
                entries = []
                for row in rows:
                    relative = PurePosixPath(row["destination"].lstrip("/"))
                    self.assertFalse(relative.is_absolute())
                    self.assertNotIn("..", relative.parts)
                    target = root.joinpath(*relative.parts)
                    self.assertTrue(target.resolve().is_relative_to(root))
                    entries.append((row, relative, target))
                for index, (_, _, target) in enumerate(entries):
                    if index % 2 == 0:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(("synthetic prior file %d" % index).encode())
                        target.chmod(0o600 if index % 4 == 0 else 0o640)
                unrelated = root / "unrelated-synthetic.txt"
                unrelated.write_bytes(b"preserve unrelated fixture")
                unrelated.chmod(0o600)

                def snapshot():
                    return {p.relative_to(root): (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
                            for p in root.rglob("*") if p.is_file()}

                before = snapshot()
                touched = []
                try:
                    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
                        for row, relative, target in entries[:cutoff]:
                            target.parent.mkdir(parents=True, exist_ok=True)
                            data = bundle.read("payload/" + relative.as_posix())
                            target.write_bytes(data)
                            target.chmod(int(row["mode"], 8))
                            touched.append(target)
                            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(),
                                             row["sha256"])
                    self.assertEqual(len(touched), cutoff)
                    self.assertNotEqual(snapshot(), before)
                    self.assertEqual(unrelated.read_bytes(), before[unrelated.relative_to(root)][0])
                finally:
                    # Restore only synthetic files that this fixture touched.
                    for target in reversed(touched):
                        relative = target.relative_to(root)
                        if relative in before:
                            data, mode = before[relative]
                            target.write_bytes(data)
                            target.chmod(mode)
                        else:
                            target.unlink()
                self.assertEqual(snapshot(), before)

    def test_bridge_code_included_without_live_policy_or_enrollment_files(self):
        sources = package.sources()
        for name in ("bridge_enrollment", "bridge_evidence", "bridge_maintenance",
                     "bridge_release", "writer_containment"):
            module = "bakata_c1_" + name + ".py"
            self.assertEqual(sources["scripts/" + module],
                             (package.ROOT + "/scripts/" + module, "0644"))
        self.assertEqual(len(sources), 48)
        self.assertFalse(any(path.startswith(("/etc/bakata-commerce/", "/var/lib/docker/",
                                             "/usr/local/lib/bakata-c1-recovery/"))
                             for path, _ in sources.values()))

    def test_changed_archive_rejected_without_extraction(self):
        raw = package.archive_bytes(ROOT, self.source)
        for changed in (raw[:-1], raw + b"extra", raw[:100] + bytes([raw[100] ^ 1]) + raw[101:]):
            with self.subTest(length=len(changed)):
                with self.assertRaisesRegex(ValueError, "archive-mismatch"):
                    package.verify_archive(ROOT, self.source, changed)

    def test_missing_c1_dependency_rejected(self):
        payload = dict(self.payload)
        del payload[package.ROOT + "/scripts/bakata_c1_descriptor.py"]
        with self.assertRaisesRegex(ValueError, "inventory-mismatch"):
            package.validate_layout(payload)
        payload = dict(self.payload)
        path = package.ROOT + "/release_executor.py"
        payload[path] += b"\nimport bakata_unreviewed_dependency\n"
        with self.assertRaisesRegex(ValueError, "missing-import"):
            package.validate_layout(payload)

    def test_wrong_unit_target_rejected(self):
        payload = dict(self.payload)
        path = "/etc/systemd/system/bakata-prod-runtime.service"
        payload[path] = payload[path].replace(b"/bakata/scripts/bakata_prod_boot.py",
                                              b"/bakata/bakata_prod_boot.py")
        with self.assertRaisesRegex(ValueError, "unit-target-missing"):
            package.validate_layout(payload)

    def test_unpinned_source_rejected(self):
        with self.assertRaisesRegex(ValueError, "exact-source"):
            package.build(ROOT, "main")


if __name__ == "__main__":
    unittest.main()
