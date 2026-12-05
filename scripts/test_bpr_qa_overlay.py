import json
from pathlib import Path
import tempfile
import unittest

from bpr_qa_overlay import CANDIDATE_HEAD, ROWS, blob, match, sha, verify_preserved


class BprQaOverlayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.candidate = self.root / "candidate"
        self.backup = self.root / "backup"
        self.path = "infra/bqi-lightsail/fixture.yaml"
        self.raw = b"name: qa\n"
        self.row = (self.path, sha(self.raw), blob(self.raw), True)
        self.source = self.candidate / self.path
        self.copy = self.backup / "files" / self.path
        for p in (self.source, self.copy):
            p.parent.mkdir(parents=True)
            p.write_bytes(self.raw)
        self.manifest = self.backup / "manifest.json"

    def write_manifest(self, data):
        raw = json.dumps({"schema": "bakata-qa-overlay-backup-v1",
                          "head": CANDIDATE_HEAD,
                          "files": [{"path": self.path, "sha256": sha(data),
                                     "bytes": len(data)}]}).encode()
        self.manifest.write_bytes(raw)
        return sha(raw)

    def verify(self, digest):
        return verify_preserved(self.candidate, self.backup,
                                manifest_sha=digest, rows=(self.row,))

    def test_pinned_registry_has_eight_unique_paths(self):
        self.assertEqual(len({r[0] for r in ROWS}), 8)
        self.assertEqual(sum(r[3] for r in ROWS), 3)

    def test_exact_and_crlf_only(self):
        self.assertEqual(self.verify(self.write_manifest(self.raw)),
                         {"exact": 1, "crlf-only": 0})
        data = self.raw.replace(b"\n", b"\r\n")
        self.source.write_bytes(data)
        self.copy.write_bytes(data)
        self.assertEqual(self.verify(self.write_manifest(data)),
                         {"exact": 0, "crlf-only": 1})

    def test_only_explicit_newline_normalization(self):
        for data in (b"name: prod\n", b"name: qa", b"name: qa \n"):
            with self.assertRaises(ValueError):
                match(data, self.row, allow_normalization=True)
        with self.assertRaises(ValueError):
            match(b"name: qa\r\n", (*self.row[:3], False), allow_normalization=True)
        with self.assertRaises(ValueError):
            match(b"name: qa\r\n", self.row, allow_normalization=False)

    def test_backup_drift_and_manifest_tamper(self):
        digest = self.write_manifest(self.raw)
        self.source.write_bytes(b"name: qa\r\n")
        with self.assertRaises(ValueError):
            self.verify(digest)
        self.source.write_bytes(self.raw)
        self.manifest.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.verify(digest)

    def test_symlink_rejected(self):
        digest = self.write_manifest(self.raw)
        self.source.unlink()
        self.source.symlink_to(self.copy)
        with self.assertRaises(ValueError):
            self.verify(digest)


if __name__ == "__main__":
    unittest.main()
