import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from bakata_candidate_runtime_layer import verify_runtime_release
from bakata_prod_release_executor import verify_release


def build_release(parent, files=None, *, source_commit="a" * 40, bpr_sha="b" * 64, aux_sha="c" * 64):
    files = files or {"wp-content/plugins/bakata-core/bakata-core.php": b"<?php // fixture\n"}
    manifest = {
        "schema": "bakata-composite-runtime-v1", "source_commit": source_commit,
        "bpr_artifact_sha256": bpr_sha, "auxiliary_manifest_sha256": aux_sha,
        "files": [{"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                  for name, raw in sorted(files.items())]}
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    release = parent / (manifest["source_commit"] + "-" + hashlib.sha256(raw).hexdigest())
    for name, content in {**files, "runtime-manifest.json": raw}.items():
        path = release / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o444)
    for path in sorted(release.rglob("*"), reverse=True):
        if path.is_dir():
            path.chmod(0o555)
    release.chmod(0o555)
    return release


def unseal(root):
    for directory, _, _ in os.walk(root):
        Path(directory).chmod(0o700)


@unittest.skipUnless(os.name == "posix", "immutable runtime custody requires POSIX")
class RuntimeManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.release = build_release(self.root)

    def tearDown(self):
        unseal(self.root)
        self.temp.cleanup()

    def test_existing_format_is_control_compatible(self):
        result = verify_release(self.release)
        self.assertEqual(result["manifest_schema"], "bakata-composite-runtime-v1")
        self.assertEqual(self.release.name, result["source_commit"] + "-" + result["manifest_sha256"])

    def test_modified_payload_rejected(self):
        path = self.release / "wp-content/plugins/bakata-core/bakata-core.php"
        path.chmod(0o644)
        path.write_bytes(b"x" * path.stat().st_size)
        with self.assertRaises(ValueError):
            verify_runtime_release(self.release)

    def test_extra_unmanifested_file_rejected(self):
        self.release.chmod(0o755)
        (self.release / "unmanifested.php").write_bytes(b"<?php")
        self.release.chmod(0o555)
        with self.assertRaises(ValueError):
            verify_runtime_release(self.release)

    def test_wrong_release_identity_rejected(self):
        other = self.root / ("d" * 40 + "-" + "e" * 64)
        self.release.rename(other)
        with self.assertRaisesRegex(ValueError, "identity-mismatch"):
            verify_runtime_release(other)

    def test_unsafe_member_link_rejected(self):
        path = self.release / "wp-content/plugins/bakata-core/bakata-core.php"
        path.parent.chmod(0o755)
        path.unlink()
        path.symlink_to("/etc/passwd")
        with self.assertRaises(ValueError):
            verify_runtime_release(self.release)

    def test_manifest_tampering_rejected_without_legacy_fallback(self):
        path = self.release / "runtime-manifest.json"
        path.chmod(0o644)
        path.write_text('{"schema":"wrong"}')
        with self.assertRaises(ValueError):
            verify_release(self.release)


if __name__ == "__main__":
    unittest.main(verbosity=2)
