import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import bpr_qa_authenticated_rehearsal as authenticated
from bpr_qa_docker_rehearsal import RehearsalError


class BprQaAuthenticatedRehearsalTests(unittest.TestCase):
    def setUp(self):
        self.release_bytes = b"the exact verified release ZIP bytes"
        self.artifact_sha256 = hashlib.sha256(self.release_bytes).hexdigest()
        self.receipt = {
            "source_commit": "a" * 40,
            "artifact_sha256": self.artifact_sha256,
            "manifest_sha256": "b" * 64,
        }
        self.files = {"bakata-release.zip": self.release_bytes}
        self.handoff = {
            "workflow": ".github/workflows/bpr-release-handoff.yml",
            "run_id": 901,
            "run_attempt": 2,
            "commit": "c" * 40,
            "package_sha256": "d" * 64,
        }
        self.repository_root = Path("repository-fixture")
        self.woocommerce_archive = Path("woocommerce-fixture.zip")
        self.api = object()

    def test_requires_explicit_local_disposable_confirmation_before_api(self):
        with patch.object(authenticated, "fetch_verified_handoff") as fetch:
            with self.assertRaisesRegex(
                RehearsalError,
                "explicit-local-disposable-confirmation-required",
            ):
                authenticated.rehearse_verified_handoff(
                    repository="donardi-1997/bakata",
                    repository_root=self.repository_root,
                    handoff_run_id=901,
                    handoff_run_attempt=2,
                    previous_commit="e" * 40,
                    woocommerce_archive=self.woocommerce_archive,
                    api=self.api,
                    confirm_local_disposable=False,
                )
        fetch.assert_not_called()

    def test_passes_exact_verified_bytes_and_digest_without_rebuilding(self):
        with patch.object(
            authenticated,
            "fetch_verified_handoff",
            return_value=(self.receipt, self.files, self.handoff),
        ), patch.object(
            authenticated,
            "rehearse",
            return_value={
                "schema": "bakata-bpr-local-docker-rehearsal-v1",
                "status": "pass",
                "candidate_artifact_sha256": self.artifact_sha256,
                "deployment_authorized": False,
                "deployment_performed": False,
            },
        ) as local_rehearse:
            result = authenticated.rehearse_verified_handoff(
                repository="donardi-1997/bakata",
                repository_root=self.repository_root,
                handoff_run_id=901,
                handoff_run_attempt=2,
                previous_commit="e" * 40,
                woocommerce_archive=self.woocommerce_archive,
                api=self.api,
                confirm_local_disposable=True,
            )

        args, kwargs = local_rehearse.call_args
        self.assertEqual(
            args,
            (
                self.repository_root,
                "e" * 40,
                self.receipt["source_commit"],
                self.woocommerce_archive,
            ),
        )
        self.assertIs(kwargs["candidate_artifact_bytes"], self.release_bytes)
        self.assertEqual(
            kwargs["candidate_artifact_sha256"], self.artifact_sha256
        )
        self.assertEqual(
            result["candidate_artifact_source"],
            "authenticated-github-handoff",
        )
        self.assertEqual(
            result["verified_handoff"],
            {
                **self.handoff,
                "source_commit": self.receipt["source_commit"],
                "artifact_sha256": self.artifact_sha256,
                "manifest_sha256": self.receipt["manifest_sha256"],
            },
        )
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["deployment_performed"])
        self.assertFalse(result["active_qa_accessed"])
        self.assertFalse(result["production_accessed"])

    def test_handoff_digest_mismatch_blocks_before_local_rehearsal(self):
        bad_receipt = dict(self.receipt, artifact_sha256="f" * 64)
        with patch.object(
            authenticated,
            "fetch_verified_handoff",
            return_value=(bad_receipt, self.files, self.handoff),
        ), patch.object(authenticated, "rehearse") as local_rehearse:
            with self.assertRaisesRegex(
                authenticated.ProvenanceError,
                "qa-release-digest-mismatch",
            ):
                authenticated.rehearse_verified_handoff(
                    repository="donardi-1997/bakata",
                    repository_root=self.repository_root,
                    handoff_run_id=901,
                    handoff_run_attempt=2,
                    previous_commit="e" * 40,
                    woocommerce_archive=self.woocommerce_archive,
                    api=self.api,
                    confirm_local_disposable=True,
                )
        local_rehearse.assert_not_called()

    def test_local_result_must_report_the_verified_artifact_digest(self):
        with patch.object(
            authenticated,
            "fetch_verified_handoff",
            return_value=(self.receipt, self.files, self.handoff),
        ), patch.object(
            authenticated,
            "rehearse",
            return_value={"candidate_artifact_sha256": "f" * 64},
        ):
            with self.assertRaisesRegex(
                RehearsalError,
                "rehearsal-candidate-artifact-identity-mismatch",
            ):
                authenticated.rehearse_verified_handoff(
                    repository="donardi-1997/bakata",
                    repository_root=self.repository_root,
                    handoff_run_id=901,
                    handoff_run_attempt=2,
                    previous_commit="e" * 40,
                    woocommerce_archive=self.woocommerce_archive,
                    api=self.api,
                    confirm_local_disposable=True,
                )

    def test_cli_blocks_without_confirmation_or_api_access(self):
        stdout = io.StringIO()
        with patch("sys.stdout", stdout), patch.object(
            authenticated, "GitHubApi"
        ) as api_factory:
            result = authenticated.main([
                "--handoff-run-id", "901",
                "--handoff-run-attempt", "2",
                "--previous-commit", "e" * 40,
                "--woocommerce-archive", "woocommerce.zip",
            ])
        self.assertEqual(result, 2)
        self.assertEqual(
            json.loads(stdout.getvalue())["reason"],
            "explicit-local-disposable-confirmation-required",
        )
        api_factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
