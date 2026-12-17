import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab_native_trust as trust

class TrustTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.exe = self.base / "python.exe"
        self.exe.write_bytes(b"synthetic executable")
        self.checkout = self.base / "checkout"
        (self.checkout / "scripts").mkdir(parents=True)
        self.root = self.base / "bus"
        self.root.mkdir()
        self.manifest = self.base / "trust.json"
        hashes = {}
        for name in trust.FILES:
            path = self.checkout / "scripts" / name
            path.write_bytes(name.encode())
            hashes[name] = trust.digest(path)
        self.data = dict(schema="bab-native-trust-v1", interpreter=str(self.exe),
                         checkout=str(self.checkout), root=str(self.root),
                         interpreter_sha256=trust.digest(self.exe), files=hashes)

    def save(self, raw=None):
        raw = json.dumps(self.data).encode() if raw is None else raw
        self.manifest.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def snapshot(self):
        return {str(p.relative_to(self.base)):p.read_bytes() if p.is_file() else None
                for p in self.base.rglob("*")}

    def reject(self, digest):
        before = self.snapshot()
        with self.assertRaises((ValueError,OSError)):
            trust.inspect(self.manifest,digest)
        self.assertEqual(before,self.snapshot())

    def test_valid(self):
        digest = self.save()
        before = self.snapshot()
        result = trust.inspect(self.manifest,digest)
        self.assertEqual(result["status"],"manifest-verified")
        self.assertFalse(result["execution_authorized"])
        self.assertEqual(result["root"],str(self.root))
        self.assertEqual(before,self.snapshot())

    def test_wrong_manifest_digest(self):
        self.save()
        self.reject("0"*64)

    def test_interpreter_modified(self):
        digest = self.save()
        self.exe.write_bytes(b"changed")
        self.reject(digest)

    def test_source_modified(self):
        digest = self.save()
        (self.checkout/"scripts"/"bab.py").write_bytes(b"changed")
        self.reject(digest)

    def test_relative_path(self):
        self.data["root"] = "bus"
        self.reject(self.save())

    def test_missing_dependency(self):
        del self.data["files"]["bbr_fs.py"]
        self.reject(self.save())

    def test_extra_field(self):
        self.data["command"] = "synthetic"
        self.reject(self.save())

    def test_duplicate_key(self):
        self.reject(self.save(b'{"schema":"x","schema":"y"}'))

    def test_oversized_manifest(self):
        self.reject(self.save(b" "* (trust.LIMIT+1)))

    def test_hardlink(self):
        digest = self.save()
        os.link(self.exe,self.base/"alias.exe")
        self.reject(digest)

    @unittest.skipIf(os.name=="nt","POSIX symlink fixture")
    def test_symlink(self):
        digest = self.save()
        alias = self.base/"other.exe"
        self.exe.rename(alias)
        self.exe.symlink_to(alias)
        self.reject(digest)

    def test_file_identity_change(self):
        original = os.fstat
        replacement = self.base/"replacement"
        replacement.write_bytes(b"replacement")
        with patch.object(trust.os,"fstat",return_value=replacement.stat()):
            with self.assertRaises(ValueError):
                trust.digest(self.exe)
