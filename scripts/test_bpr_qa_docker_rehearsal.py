import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import bpr_qa_docker_rehearsal as rehearsal


class BprQaDockerRehearsalTests(unittest.TestCase):
    def test_remote_docker_endpoint_is_rejected_before_runtime_inspection(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            rehearsal, "_docker", return_value=b"tcp://remote.example:2376"
        ) as docker:
            with self.assertRaisesRegex(
                rehearsal.RehearsalError, "docker-endpoint-not-local"
            ):
                rehearsal._verify_local_docker()
        docker.assert_called_once()

    def test_local_docker_endpoint_and_linux_runtime_are_accepted(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            rehearsal,
            "_docker",
            side_effect=[b"unix:///var/run/docker.sock", b"linux"],
        ):
            rehearsal._verify_local_docker()

    def test_remote_environment_override_blocks_before_docker(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://remote.example:2376"}), patch.object(
            rehearsal, "_docker"
        ) as docker:
            with self.assertRaisesRegex(
                rehearsal.RehearsalError, "docker-environment-override"
            ):
                rehearsal._verify_local_docker()
        docker.assert_not_called()

    def test_generated_resource_names_are_scope_bound(self):
        scope = "bakata-cd-abc123def456"
        names = rehearsal._scope_names(scope)

        self.assertEqual(
            names["containers"],
            [
                scope + "-wp",
                scope + "-db",
                scope + "-restore-wp",
                scope + "-restore-db",
            ],
        )
        self.assertTrue(all(name.startswith(scope) for group in names.values() for name in group))
        self.assertEqual(len({name for group in names.values() for name in group}), 10)

    def test_existing_name_blocks_without_resource_mutation(self):
        result = subprocess.CompletedProcess(
            args=["docker"], returncode=0, stdout=b"[]", stderr=b""
        )
        with patch.object(rehearsal.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(
                rehearsal.RehearsalError, "fixture-resource-name-collision"
            ):
                rehearsal._assert_names_free(rehearsal._scope_names(
                    "bakata-cd-abc123def456"
                ))

    def test_cleanup_fails_closed_on_daemon_error(self):
        result = subprocess.CompletedProcess(
            args=["docker"], returncode=1, stdout=b"", stderr=b"Cannot connect to daemon"
        )
        with patch.object(rehearsal.subprocess, "run", return_value=result), patch.object(
            rehearsal, "_docker"
        ) as docker:
            with self.assertRaisesRegex(
                rehearsal.RehearsalError, "fixture-cleanup-inspection-failed"
            ):
                rehearsal._cleanup_owned(
                    "bakata-cd-abc123def456",
                    rehearsal._scope_names("bakata-cd-abc123def456"),
                )
        docker.assert_not_called()

    def test_cleanup_skips_only_explicit_not_found(self):
        result = subprocess.CompletedProcess(
            args=["docker"], returncode=1, stdout=b"", stderr=b"Error: No such container"
        )
        with patch.object(rehearsal.subprocess, "run", return_value=result), patch.object(
            rehearsal, "_docker"
        ) as docker:
            rehearsal._cleanup_owned(
                "bakata-cd-abc123def456",
                rehearsal._scope_names("bakata-cd-abc123def456"),
            )
        docker.assert_not_called()

    def test_cleanup_never_removes_a_foreign_scope_resource(self):
        result = subprocess.CompletedProcess(
            args=["docker"],
            returncode=0,
            stdout=(
                b'[{"Id":"foreign-container","Config":{"Labels":'
                b'{"bakata.cd.rehearsal":"bakata-cd-foreign"}}}]'
            ),
            stderr=b"",
        )
        with patch.object(rehearsal.subprocess, "run", return_value=result), patch.object(
            rehearsal, "_docker"
        ) as docker:
            with self.assertRaisesRegex(
                rehearsal.RehearsalError, "fixture-cleanup-ownership-invalid"
            ):
                rehearsal._cleanup_owned(
                    "bakata-cd-abc123def456",
                    rehearsal._scope_names("bakata-cd-abc123def456"),
                )
        docker.assert_not_called()

    def test_archive_digest_mismatch_fails_before_extracting_anything(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "not-pinned.zip"
            archive.write_bytes(b"not the pinned WooCommerce release")
            base = root / "base-runtime"
            with self.assertRaisesRegex(
                rehearsal.RehearsalError,
                "woocommerce-archive-digest-mismatch",
            ):
                rehearsal._extract_verified_woocommerce(archive, base)
            self.assertFalse(base.exists())

    def test_cli_requires_explicit_disposable_confirmation(self):
        output = io.StringIO()
        with patch("sys.stdout", output), patch.object(rehearsal, "rehearse") as run:
            result = rehearsal.main(
                [
                    "--previous-commit",
                    "a" * 40,
                    "--candidate-commit",
                    "b" * 40,
                    "--woocommerce-archive",
                    "not-used.zip",
                ]
            )
        self.assertEqual(result, 2)
        self.assertIn("explicit-local-disposable-confirmation-required", output.getvalue())
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
