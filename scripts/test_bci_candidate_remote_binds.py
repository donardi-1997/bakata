"""Synthetic immutable bind reconstruction; no host release or Docker access."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import candidate_remote_bind_recovery as bind
from bpr_qa_artifact import REQUIRED, build, canonical, read_verified


@unittest.skipUnless(os.name == "posix", "POSIX bind recovery")
class BindRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.scratch = root / "bakata-remote-bind-fixture"
        self.scratch.mkdir(mode=0o700)
        self.addCleanup(self.unseal)
        repo = root / "repo"
        repo.mkdir()
        def git(*args):
            return subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                                  check=True, text=True).stdout.strip()
        git("init", "-q")
        git("config", "user.name", "fixture")
        git("config", "user.email", "fixture@example.invalid")
        for name in REQUIRED:
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic-code")
        git("add", "-A")
        git("commit", "-qm", "fixture")
        commit = git("rev-parse", "HEAD")
        self.archive = root / "fixture.zip"
        bpr = build(repo, self.archive, commit)["artifact_sha256"]
        self.assets = root / "assets"
        self.assets.mkdir()
        manifest = b"synthetic-auxiliary-manifest"
        (self.assets / "auxiliary-manifest.json").write_bytes(manifest)
        aux = hashlib.sha256(manifest).hexdigest()
        fonts = {"fixture.woff2": hashlib.sha256(b"synthetic-font").hexdigest()}
        (self.assets / "fixture.woff2").write_bytes(b"synthetic-font")
        for obj, name, value in ((bind.pins, "RECOVERY_CANDIDATE", (commit, bpr)),
                                 (bind.pins, "AUXILIARY_MANIFEST_SHA256", aux),
                                 (bind.runtime, "FONTS", fonts)):
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        _, files = read_verified(self.archive, bpr, commit)
        files["wp-content/themes/bakata/assets/fonts/fixture.woff2"] = b"synthetic-font"
        expected = hashlib.sha256(canonical(bind.runtime.manifest_for(
            files, source_commit=commit, bpr_sha256=bpr,
            auxiliary_sha256=aux))).hexdigest()
        p = patch.object(bind, "EXPECTED_RUNTIME", expected)
        p.start()
        self.addCleanup(p.stop)

    def unseal(self):
        for folder, _, _ in os.walk(self.scratch):
            Path(folder).chmod(0o700)

    def test_recovers_exact_bytes_without_activation_or_overwrite(self):
        result = bind.recover(self.scratch, self.archive, self.assets)
        self.assertFalse(result["activated"])
        self.assertFalse(result["deployment_authorized"])
        path = Path(result["destination"])
        self.assertEqual((path / "wp-content/themes/bakata/assets/fonts/fixture.woff2").read_bytes(),
                         b"synthetic-font")
        self.assertEqual(path.stat().st_mode & 0o777, 0o555)
        with self.assertRaises(ValueError):
            bind.recover(self.scratch, self.archive, self.assets)

    def test_rejects_drift_and_symlink(self):
        font = self.assets / "fixture.woff2"
        font.write_bytes(b"altered")
        with self.assertRaisesRegex(ValueError, "font mismatch"):
            bind.recover(self.scratch, self.archive, self.assets)
        font.unlink()
        font.symlink_to(self.archive)
        with self.assertRaisesRegex(ValueError, "unsafe font"):
            bind.recover(self.scratch, self.archive, self.assets)
        self.assertEqual(list(self.scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
