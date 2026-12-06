#!/usr/bin/env python3
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from bpr_qa_rehearsal import (
    COMMIT_MEMBER,
    PACKAGE_FILES,
    SMOKE_FILES,
    build_package,
    exercise_release_pointer,
    inspect_package,
)


COMMIT = "a" * 40


def fixture_repository(root: Path) -> str:
    subprocess.run(["git", "init", "--quiet", str(root)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "config", "user.name", "BPR fixture"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "bpr-fixture@example.invalid"],
        check=True,
        capture_output=True,
    )
    for relative in PACKAGE_FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<?php // isolated BPR fixture\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(root), "add", *PACKAGE_FILES],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "commit", "--quiet", "-m", "fixture"],
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class BprQaRehearsalTests(unittest.TestCase):
    def test_package_bytes_are_reproducible_and_commit_bound(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            commit = fixture_repository(root)
            first = Path(temporary) / "first.zip"
            second = Path(temporary) / "second.zip"
            first_sha = build_package(root, first, commit)
            second_sha = build_package(root, second, commit)
            self.assertEqual(first_sha, second_sha)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            package = inspect_package(first, first_sha)
            self.assertEqual(package[COMMIT_MEMBER], (commit + "\n").encode("ascii"))
            self.assertEqual(set(package), set((*SMOKE_FILES, COMMIT_MEMBER)))
            self.assertEqual(set(PACKAGE_FILES), set(SMOKE_FILES))
            self.assertTrue(
                {
                    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceipt.php",
                    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookReceiver.php",
                    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookRuntime.php",
                    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookWorkQueue.php",
                    "wp-content/plugins/bakata-core/src/Payments/MercadoPagoWebhookWorker.php",
                    "wp-content/plugins/bakata-core/src/Payments/PreferenceRecovery.php",
                    "wp-content/plugins/bakata-core/src/Webhooks/ReceiptLedger.php",
                    "scripts/test-mp-preference-recovery.php",
                    "scripts/test-mp-webhook-runtime.php",
                }.issubset(package)
            )
            self.assertNotIn("scripts/test-mp-webhook-queue-ci.php", package)

    def test_package_rejects_overwrite_and_changed_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repo"
            root.mkdir()
            commit = fixture_repository(root)
            output = Path(temporary) / "artifact.zip"
            digest = build_package(root, output, commit)
            with self.assertRaisesRegex(ValueError, "artifact-output-already-exists"):
                build_package(root, output, commit)
            changed = Path(temporary) / "changed.zip"
            changed.write_bytes(output.read_bytes() + b"tamper")
            with self.assertRaisesRegex(ValueError, "artifact-sha256-mismatch"):
                inspect_package(changed, digest)

    def test_package_rejects_unexpected_and_path_traversal_members(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "bad.zip"
            with zipfile.ZipFile(path, "w") as archive:
                for name in PACKAGE_FILES:
                    archive.writestr(name, b"fixture")
                archive.writestr(COMMIT_MEMBER, (COMMIT + "\n").encode("ascii"))
                archive.writestr("../escape", b"no")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "unexpected-package-members"):
                inspect_package(path, digest)

    def test_injected_smoke_failure_restores_exact_prior_pointer_then_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            calls = []

            def smoke():
                calls.append("smoke")

            result = exercise_release_pointer(
                Path(temporary) / "state",
                "bpr-qa-" + "b" * 12,
                "c" * 64,
                smoke,
            )
            self.assertEqual(calls, ["smoke", "smoke"])
            self.assertTrue(result["injected_failure_rollback_verified"])
            self.assertTrue(result["successful_smoke_promoted_exact_artifact"])
            current = Path(temporary) / "state" / "current.json"
            self.assertIn('"artifact_sha256":"'
                          + "c" * 64
                          + '"', current.read_text(encoding="ascii"))

    def test_actual_smoke_failure_rolls_back_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            def smoke():
                raise RuntimeError("fixture failure")

            with self.assertRaisesRegex(
                RuntimeError, "smoke-failed-and-rolled-back"
            ):
                exercise_release_pointer(
                    Path(temporary) / "state",
                    "bpr-qa-" + "b" * 12,
                    "c" * 64,
                    smoke,
                )
            current = Path(temporary) / "state" / "current.json"
            self.assertIn('"release_ref":"baseline"', current.read_text(encoding="ascii"))


if __name__ == "__main__":
    unittest.main()
