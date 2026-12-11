from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from intelligence import boot_receipt

COMMIT = "a"*40
PACKAGE = "b"*64
DROPIN = b"[Service]\nExecStartPost=/usr/bin/python3 -m intelligence.research_live_historical_stop\n"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def root_owned(overrides=None):
    overrides = overrides or {}
    original = Path.lstat
    def metadata(path):
        info = original(path)
        mode = overrides.get(path, info.st_mode & 0o777)
        return SimpleNamespace(st_mode=(info.st_mode & 0o170000) | mode,
            st_uid=0, st_gid=0, st_nlink=1, st_size=info.st_size,
            st_dev=info.st_dev, st_ino=info.st_ino, st_mtime_ns=info.st_mtime_ns)
    with patch.object(Path, "lstat", metadata):
        yield


class BootReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.units = self.base/"units"
        (self.units/"bakata-guarded-boot-stop.service.d").mkdir(parents=True)
        self.release_root = self.base/"releases"
        self.release = self.release_root/COMMIT
        (self.release/"services/intelligence").mkdir(parents=True)
        self.release_files = {"services/intelligence/__init__.py": b"x = 1\n"}
        for name, raw in self.release_files.items():
            path = self.release/name
            path.write_bytes(raw)
        self.unit_files = {name: ("[Service]\nExecStart=/bin/true # " + name + "\n").encode()
                           for name in boot_receipt.UNIT_NAMES}
        for name, raw in self.unit_files.items():
            (self.units/name).write_bytes(raw)
        (self.units/"bakata-guarded-boot-stop.service.d"/"10-historical-stop.conf").write_bytes(DROPIN)
        self.links = {}
        for name in boot_receipt.UNIT_NAMES:
            target = self.units/name
            link = (self.units/"docker.service.requires"/name
                    if name != boot_receipt.UNIT_NAMES[2]
                    else self.units/"multi-user.target.wants"/name)
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.exists():
                link.symlink_to(target)
            self.links[str(link)] = str(target)
        self.receipt = {
            "schema": boot_receipt.RECEIPT_SCHEMA, "state": boot_receipt.PASS,
            "commit": COMMIT, "package_sha256": PACKAGE, "release": str(self.release),
            "units": {name: sha(raw) for name, raw in self.unit_files.items()},
            "dropin": sha(DROPIN), "links": self.links,
            "docker": {"MainPID": "1"}, "commerce": {"mode": "composite"}}
        self.journal = {
            "schema": boot_receipt.JOURNAL_SCHEMA,
            "admission": {"commit": COMMIT, "package_sha256": PACKAGE},
            "release": str(self.release),
            "candidate": {"units": self.receipt["units"], "dropin": self.receipt["dropin"],
                          "release": {name: sha(raw) for name, raw in self.release_files.items()}}}
        self.write()

    def write(self):
        self.receipt_path = self.base/"accepted.json"
        self.journal_path = self.base/"transaction.json"
        self.receipt_path.write_bytes(json.dumps(self.receipt).encode())
        self.journal_path.write_bytes(json.dumps(self.journal).encode())
        self.receipt_path.chmod(0o600)
        self.journal_path.chmod(0o600)

    def verify(self):
        return boot_receipt.verify(self.receipt_path, self.journal_path,
                                   units=self.units, release_root=self.release_root)

    def overrides(self):
        modes = {self.receipt_path: 0o600, self.journal_path: 0o600}
        for name in self.unit_files:
            modes[self.units/name] = 0o644
        modes[self.units/"bakata-guarded-boot-stop.service.d"/"10-historical-stop.conf"] = 0o644
        for folder in (self.release, self.release/"services",
                       self.release/"services/intelligence"):
            modes[folder] = 0o555
        for name in self.release_files:
            modes[self.release/name] = 0o400
        return modes

    def test_receipt_is_bound_to_journal_release_units_and_links(self):
        with root_owned(self.overrides()):
            self.assertEqual(self.verify()["commit"], COMMIT)

    def test_release_and_unit_drift_rejected(self):
        with root_owned(self.overrides()):
            extra = self.release/"services/extra.py"
            extra.write_text("y = 2\n")
            extra.chmod(0o400)
            with self.assertRaisesRegex(ValueError, "release contents"):
                self.verify()
            extra.unlink()
            unit = self.units/boot_receipt.UNIT_NAMES[0]
            unit.write_bytes(b"tampered\n")
            with self.assertRaisesRegex(ValueError, "Boot unit differs"):
                self.verify()

    def test_journal_and_link_drift_rejected(self):
        with root_owned(self.overrides()):
            changed = dict(self.journal, release="/other")
            self.journal_path.write_bytes(json.dumps(changed).encode())
            with self.assertRaisesRegex(ValueError, "journal differ"):
                self.verify()
            self.journal_path.write_bytes(json.dumps(self.journal).encode())
            link = Path(next(iter(self.links)))
            link.unlink()
            link.symlink_to(self.units/boot_receipt.UNIT_NAMES[1])
            with self.assertRaisesRegex(ValueError, "enablement link"):
                self.verify()

    def test_untrusted_receipt_metadata_rejected(self):
        with root_owned({**self.overrides(), self.receipt_path: 0o644}):
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                self.verify()


if __name__ == "__main__":
    unittest.main()
