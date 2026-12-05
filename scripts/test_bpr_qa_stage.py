import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bpr_qa_artifact import REQUIRED, build
from bpr_qa_overlay import blob, sha
from bpr_qa_stage import OVERLAY_CORE, stage


class BprQaStageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in REQUIRED:
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"fixture\n")
        self.commit = self.save()
        self.overlay = {
            OVERLAY_CORE: b"<?php // QA fixture\n",
            "infra/bqi-lightsail/mu-plugins/qa-guard.php": b"<?php // guard fixture\n",
        }
        self.rows = tuple((p, sha(b), blob(b), False)
                          for p, b in self.overlay.items())
        self.staging = self.root / "bakata-stage-fixture"
        self.staging.mkdir(mode=0o700)
        self.archive = self.root / "release.zip"
        self.result = build(self.repo, self.archive, self.commit)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def save(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def run_stage(self):
        with patch("bpr_qa_stage.ROWS", self.rows), \
             patch("bpr_qa_stage._git_blob", side_effect=lambda repo, commit, p: self.overlay[p]):
            return stage(self.staging, self.archive,
                         self.result["artifact_sha256"], self.commit, self.repo)

    def test_stages_exact_code_separate_overlay_and_pointer_rollback(self):
        receipt = self.run_stage()
        final = self.staging / "verified"
        for name in REQUIRED:
            self.assertEqual((final / "code" / name).read_bytes(), b"fixture\n")
        for name, data in self.overlay.items():
            self.assertEqual((final / "qa-overlay" / name).read_bytes(), data)
            self.assertFalse((final / "code" / name).exists())
        self.assertTrue(receipt["sandbox_transaction"]["injected_failure_rollback_verified"])
        self.assertFalse(receipt["deployment_authorized"])
        self.assertFalse(receipt["active_service_rollback_proven"])
        with self.assertRaises(ValueError):
            self.run_stage()

    def test_bad_overlay_digest_fails_before_staging(self):
        self.overlay[OVERLAY_CORE] = b"tamper"
        with self.assertRaises(ValueError):
            self.run_stage()
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_conflicting_core_overlay_never_overwrites_release(self):
        path = self.repo / OVERLAY_CORE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"new upstream implementation\n")
        self.commit = self.save()
        self.archive = self.root / "new.zip"
        self.result = build(self.repo, self.archive, self.commit)
        with self.assertRaisesRegex(ValueError, "qa-overlay-conflicts-with-release"):
            self.run_stage()
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_unsafe_staging_mode_fails(self):
        self.staging.chmod(0o755)
        with self.assertRaises(ValueError):
            self.run_stage()

    def test_bad_archive_fails_without_partial_release(self):
        self.archive.chmod(0o600)
        with self.archive.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaises(ValueError):
            self.run_stage()
        self.assertEqual(list(self.staging.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
