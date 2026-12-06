import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bpr_qa_artifact import REQUIRED, build
from bpr_qa_overlay import blob, sha
from bpr_qa_stage import (OVERLAY_CORE, stage, stage_consolidated,
                          CONSOLIDATED_PATHS, PINNED_PATHS, ROLLBACK_KEYS, MANIFEST_PATH)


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

    def make_consolidated(self, change=None):
        for name in CONSOLIDATED_PATHS - {MANIFEST_PATH}:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("fixture " + name + "\n").encode())
        source = {key: sha((self.repo / path).read_bytes())
                  for key, path in PINNED_PATHS.items()}
        manifest = {"schema": 1, "source_sha256": source,
                    "rollback_sha256": {key: source[key] for key in ROLLBACK_KEYS}}
        if change is not None:
            change(manifest)
        (self.repo / MANIFEST_PATH).write_text(json.dumps(manifest))
        self.commit = self.save()
        self.archive = self.root / "consolidated.zip"
        self.result = build(self.repo, self.archive, self.commit)

    def run_consolidated(self):
        return stage_consolidated(self.staging, self.archive,
                                  self.result["artifact_sha256"], self.commit, self.repo)

    def test_consolidated_same_commit_and_separate_overlay(self):
        self.make_consolidated()
        (self.repo / PINNED_PATHS["qa_guard"]).write_text("dirty active tree ignored")
        receipt = self.run_consolidated()
        self.assertEqual(receipt["overlay_reference_commit"], self.commit)
        self.assertEqual(receipt["overlay_source"], "consolidated-same-commit")
        self.assertEqual(receipt["overlay_files"], len(CONSOLIDATED_PATHS))
        final = self.staging / "verified"
        self.assertEqual((final / "code" / OVERLAY_CORE).read_bytes(),
                         (final / "qa-overlay" / OVERLAY_CORE).read_bytes())
        self.assertFalse((final / "code" / PINNED_PATHS["qa_guard"]).exists())
        self.assertFalse(receipt["deployment_authorized"])
        self.assertFalse(receipt["active_service_rollback_proven"])

    def test_consolidated_stale_guard_pin_rejected(self):
        self.make_consolidated(lambda m: m["source_sha256"].update(qa_guard="0"*64))
        with self.assertRaisesRegex(ValueError, "source-hash-mismatch"):
            self.run_consolidated()
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_consolidated_stale_rollback_pin_rejected(self):
        self.make_consolidated(lambda m: m["rollback_sha256"].update(qa_guard="0"*64))
        with self.assertRaisesRegex(ValueError, "rollback-hash-mismatch"):
            self.run_consolidated()
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_consolidated_previous_compose_rollback_pin_is_accepted(self):
        self.make_consolidated(
            lambda m: m["rollback_sha256"].update(
                compose="0abaa4e2ace6b6316ed4a8633a37bfb496e87730bec77b89b664e42d27202476"
            )
        )
        receipt = self.run_consolidated()
        self.assertEqual(receipt["overlay_reference_commit"], self.commit)
        self.assertFalse(receipt["deployment_authorized"])

    def test_consolidated_unapproved_compose_rollback_pin_rejected(self):
        self.make_consolidated(
            lambda m: m["rollback_sha256"].update(
                compose=sha(b"unapproved Compose rollback\n")
            )
        )
        with self.assertRaisesRegex(ValueError, "rollback-hash-mismatch"):
            self.run_consolidated()
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_consolidated_malformed_compose_rollback_pin_rejected(self):
        self.make_consolidated(
            lambda m: m["rollback_sha256"].update(compose="not-a-sha256")
        )
        with self.assertRaisesRegex(ValueError, "invalid-overlay-rollback-hash"):
            self.run_consolidated()
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_bad_archive_fails_without_partial_release(self):
        self.archive.chmod(0o600)
        with self.archive.open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaises(ValueError):
            self.run_stage()
        self.assertEqual(list(self.staging.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
