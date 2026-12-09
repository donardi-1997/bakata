#!/usr/bin/env python3
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from bpr_provenance import (
    CI_WORKFLOW,
    PUBLISH_WORKFLOW,
    REQUIRED_CI_JOBS,
    REPOSITORY,
    PROVENANCE_SCHEMA,
    GitHubApi,
    ProvenanceError,
    is_main_ancestor,
    publish,
    validate_ci_run as _validate_ci_run,
    verify_bundle,
    verify_from_api,
)
from bci_security import inspect_workflow
from bpr_qa_artifact import REQUIRED, build as build_release_artifact


from test_bci_topology import EIGHT, V2, fixture_source


def validate_ci_run(runs, jobs_by_run, source_commit, *, fetch_source=None):
    # Supply synthetic immutable source evidence to existing test cases only.
    if fetch_source is None:
        fetch_source = lambda endpoint: fixture_source(endpoint, source_commit)
    return _validate_ci_run(runs, jobs_by_run, source_commit, fetch_source=fetch_source)


class FakeApi:
    def __init__(self, runs, ci_jobs, builder_run, builder_jobs, artifact, raw):
        self.runs = runs
        self.ci_jobs = ci_jobs
        self.builder_run = builder_run
        self.builder_jobs = builder_jobs
        self.artifact = artifact
        self.raw = raw

    def pages(self, endpoint, key):
        if endpoint.startswith("actions/runs?head_sha="):
            return self.runs
        if endpoint == (
            f"actions/runs/{self.builder_run['id']}/attempts/"
            f"{self.builder_run['run_attempt']}/jobs"
        ):
            return self.builder_jobs
        if endpoint == f"actions/runs/{self.builder_run['id']}/artifacts":
            return [self.artifact]
        if "/attempts/" in endpoint and endpoint.endswith("/jobs"):
            return self.ci_jobs
        raise AssertionError(f"unexpected API list endpoint: {endpoint}")

    def json(self, endpoint):
        if endpoint.startswith("contents/"):
            return fixture_source(endpoint, self.runs[0]["head_sha"])
        if endpoint == f"actions/runs/{self.builder_run['id']}":
            return self.builder_run
        raise AssertionError(f"unexpected API endpoint: {endpoint}")

    def download(self, endpoint):
        if endpoint == f"actions/artifacts/{self.artifact['id']}/zip":
            return self.raw
        raise AssertionError(f"unexpected download endpoint: {endpoint}")


class BprProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="bpr-provenance-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("checkout", "-qb", "main")
        for name in REQUIRED:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("first-party fixture\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture release source")
        self.source_commit = self.git("rev-parse", "HEAD")
        self.git("update-ref", "refs/remotes/origin/main", self.source_commit)
        self.builder_commit = self.source_commit
        self.builder_run = {
            "id": 7001,
            "run_attempt": 2,
            "path": PUBLISH_WORKFLOW + "@refs/heads/main",
            "head_branch": "main",
            "head_sha": self.builder_commit,
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
            "repository": {"full_name": REPOSITORY},
        }
        self.ci_run = {
            "id": 6001,
            "run_number": 9,
            "run_attempt": 1,
            "path": CI_WORKFLOW + "@refs/heads/main",
            "head_branch": "main",
            "head_sha": self.source_commit,
            "event": "push",
            "status": "completed",
            "conclusion": "success",
            "repository": {"full_name": REPOSITORY},
        }
        self.ci_jobs = [
            {"name": name, "status": "completed", "conclusion": "success"}
            for name in sorted(REQUIRED_CI_JOBS)
        ]
        self.builder_jobs = [
            {"name": "publish", "status": "completed", "conclusion": "success"}
        ]
        self.product_zip = self.root / "fixture-release.zip"
        self.release_report = build_release_artifact(
            self.repo, self.product_zip, self.source_commit
        )
        self.provenance = {
            "schema": PROVENANCE_SCHEMA,
            "repository": REPOSITORY,
            "builder": {
                "workflow": PUBLISH_WORKFLOW,
                "run_id": self.builder_run["id"],
                "run_attempt": self.builder_run["run_attempt"],
                "commit": self.builder_commit,
            },
            "ci": {
                "workflow": CI_WORKFLOW,
                "run_id": self.ci_run["id"],
                "run_attempt": self.ci_run["run_attempt"],
                "source_commit": self.source_commit,
            },
            "source_commit": self.source_commit,
            "artifact": {
                "name": "bakata-release.zip",
                "sha256": self.release_report["artifact_sha256"],
                "manifest_sha256": self.release_report["manifest_sha256"],
                "file_count": self.release_report["files"],
                "scope": "first-party-wordpress-code-only",
            },
        }
        self.artifact_name = (
            f"bpr-release-{self.source_commit}-"
            f"{self.builder_run['id']}-{self.builder_run['run_attempt']}"
        )
        self.bundle = self.make_bundle()
        self.remote_artifact = {
            "id": 8001,
            "name": self.artifact_name,
            "expired": False,
            "size_in_bytes": len(self.bundle),
            "workflow_run": {"id": self.builder_run["id"]},
        }

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def make_bundle(self, *, provenance=None, release_bytes=None):
        provenance = provenance or self.provenance
        release_bytes = (
            release_bytes
            if release_bytes is not None
            else self.product_zip.read_bytes()
        )
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, content in (
                ("bakata-release.zip", release_bytes),
                (
                    "provenance.json",
                    json.dumps(provenance, sort_keys=True, separators=(",", ":")).encode(),
                ),
            ):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (0o100600 << 16)
                archive.writestr(info, content)
        return output.getvalue()

    def verify(self, *, raw=None, artifact=None, ci_run=None, ci_jobs=None, main=True):
        return verify_bundle(
            self.bundle if raw is None else raw,
            repository=REPOSITORY,
            builder_run=self.builder_run,
            remote_artifact=self.remote_artifact if artifact is None else artifact,
            run_id=self.builder_run["id"],
            run_attempt=self.builder_run["run_attempt"],
            ci_runs=[self.ci_run if ci_run is None else ci_run],
            jobs_by_run=lambda _run_id, _attempt: (
                self.ci_jobs if ci_jobs is None else ci_jobs
            ),
            source_is_main_ancestor=main,
            fetch_source=lambda endpoint: fixture_source(endpoint, self.source_commit),
        )

    def test_ci_run_requires_latest_exact_main_success_and_every_required_job(self):
        older = dict(self.ci_run, id=5000, run_number=8)
        result = validate_ci_run(
            [older, self.ci_run],
            lambda _run_id, _attempt: self.ci_jobs,
            self.source_commit,
        )
        self.assertEqual(result["run_id"], self.ci_run["id"])
        self.assertEqual(result["source_commit"], self.source_commit)
        skipped = [dict(job) for job in self.ci_jobs]
        skipped[0]["conclusion"] = "skipped"
        with self.assertRaisesRegex(ProvenanceError, "required-ci-job-not-successful"):
            validate_ci_run(
                [self.ci_run], lambda _run_id, _attempt: skipped,
                self.source_commit,
            )

    def test_six_lane_topology_rejects_unknown_and_duplicate_jobs(self):
        optional = [
            {"name": "serial_store_runtime", "status": "completed", "conclusion": "skipped"},
            {"name": "serial_control_gate", "status": "completed", "conclusion": "skipped"},
        ]
        self.assertEqual(validate_ci_run(
            [self.ci_run], lambda *_: self.ci_jobs + optional, self.source_commit,
        )["run_id"], self.ci_run["id"])
        for name in ("intelligence_runtime", "browser_product_account", "unexpected"):
            with self.subTest(name=name), self.assertRaisesRegex(
                ProvenanceError, "ci-job-topology-unsupported"
            ):
                validate_ci_run([self.ci_run], lambda *_: self.ci_jobs + [
                    {"name": name, "status": "completed", "conclusion": "success"},
                ], self.source_commit)
        for duplicate in (self.ci_jobs[0], optional[0]):
            with self.subTest(duplicate=duplicate["name"]), self.assertRaisesRegex(
                ProvenanceError, "required-ci-job-not-successful"
            ):
                validate_ci_run([self.ci_run], lambda *_: self.ci_jobs + optional + [
                    dict(duplicate),
                ], self.source_commit)

    def test_exact_source_v2_requires_both_new_lanes_and_no_v1_fallback(self):
        fetch = lambda endpoint: fixture_source(endpoint, self.source_commit, EIGHT, V2)
        rows = [{"name": name, "status": "completed", "conclusion": "success"}
                for name in (*EIGHT, "checks")]
        self.assertEqual(validate_ci_run(
            [self.ci_run], lambda *_: rows, self.source_commit, fetch_source=fetch,
        )["run_id"], self.ci_run["id"])
        for missing in ("intelligence_runtime", "browser_product_account"):
            with self.subTest(missing=missing), self.assertRaisesRegex(
                ProvenanceError, "required-ci-job-not-successful"
            ):
                validate_ci_run(
                    [self.ci_run], lambda *_: [j for j in rows if j["name"] != missing],
                    self.source_commit, fetch_source=fetch,
                )
        with self.assertRaisesRegex(ProvenanceError, "required-ci-job-not-successful"):
            validate_ci_run([self.ci_run], lambda *_: self.ci_jobs,
                            self.source_commit, fetch_source=fetch)

    def test_unverified_source_blocks_before_job_lookup(self):
        def invalid_jobs(*_):
            self.fail("jobs must not be queried if source verification fails")
        for fetch in (lambda _: {}, lambda _: None):
            with self.assertRaisesRegex(ProvenanceError, "ci-source-topology-unverified"):
                _validate_ci_run([self.ci_run], invalid_jobs, self.source_commit,
                                 fetch_source=fetch)

    def test_newer_failed_ci_run_blocks_older_success(self):
        failed = dict(
            self.ci_run,
            id=6002,
            run_number=self.ci_run["run_number"] + 1,
            conclusion="failure",
        )
        with self.assertRaisesRegex(
            ProvenanceError, "workflow-run-not-authoritative-success"
        ):
            validate_ci_run(
                [self.ci_run, failed],
                lambda _run_id, _attempt: self.ci_jobs,
                self.source_commit,
            )

    def test_ci_pull_request_or_wrong_sha_is_not_a_source_run(self):
        pr_run = dict(self.ci_run, event="pull_request", head_branch="feature")
        with self.assertRaisesRegex(ProvenanceError, "required-ci-run-not-found"):
            validate_ci_run(
                [pr_run], lambda _run_id, _attempt: self.ci_jobs,
                self.source_commit,
            )
        wrong = dict(self.ci_run, head_sha="c" * 40)
        with self.assertRaisesRegex(ProvenanceError, "required-ci-run-not-found"):
            validate_ci_run(
                [wrong], lambda _run_id, _attempt: self.ci_jobs,
                self.source_commit,
            )

    def test_ci_selector_requests_jobs_for_the_selected_attempt_and_repo(self):
        attempts = []
        result = validate_ci_run(
            [self.ci_run],
            lambda run_id, attempt: attempts.append((run_id, attempt))
            or self.ci_jobs,
            self.source_commit,
        )
        self.assertEqual(attempts, [(self.ci_run["id"], self.ci_run["run_attempt"])])
        self.assertEqual(result["run_attempt"], self.ci_run["run_attempt"])
        missing_repository = dict(self.ci_run)
        missing_repository.pop("repository")
        with self.assertRaisesRegex(
            ProvenanceError, "workflow-run-repository-mismatch"
        ):
            validate_ci_run(
                [missing_repository],
                lambda _run_id, _attempt: self.ci_jobs,
                self.source_commit,
            )

    def test_publish_builds_commit_bound_zip_and_run_provenance(self):
        output = self.root / "publish"
        output.mkdir(mode=0o700)
        api = FakeApi([self.ci_run], self.ci_jobs, self.builder_run, [], {}, b"")
        result = publish(
            repository_root=self.repo,
            repository=REPOSITORY,
            source_commit=self.source_commit,
            builder_run_id=self.builder_run["id"],
            builder_run_attempt=self.builder_run["run_attempt"],
            builder_commit=self.builder_commit,
            api=api,
            output_dir=output,
        )
        self.assertEqual(result["decision"], "published")
        self.assertEqual(result["artifact_name"], self.artifact_name)
        self.assertEqual(result["artifact_sha256"], self.release_report["artifact_sha256"])
        self.assertEqual(
            json.loads((output / "provenance.json").read_text())["ci"]["run_id"],
            self.ci_run["id"],
        )
        self.assertEqual(
            set(path.name for path in output.iterdir()),
            {"bakata-release.zip", "provenance.json"},
        )

    def test_authenticated_handoff_verifies_exact_bytes_and_receipt(self):
        receipt, files = self.verify()
        self.assertEqual(receipt["decision"], "verified")
        self.assertEqual(receipt["artifact_sha256"], self.release_report["artifact_sha256"])
        self.assertEqual(receipt["github_artifact_id"], self.remote_artifact["id"])
        self.assertFalse(receipt["deployment_authorized"])
        self.assertEqual(
            hashlib.sha256(files["bakata-release.zip"]).hexdigest(),
            self.release_report["artifact_sha256"],
        )

    def test_handoff_rejects_bad_builder_identity_or_expired_artifact(self):
        run = dict(self.builder_run, head_branch="feature")
        with self.assertRaisesRegex(ProvenanceError, "workflow-run-not-authoritative-success"):
            verify_bundle(
                self.bundle,
                repository=REPOSITORY,
                builder_run=run,
                remote_artifact=self.remote_artifact,
                run_id=run["id"],
                run_attempt=run["run_attempt"],
                ci_runs=[self.ci_run],
                jobs_by_run=lambda _run_id, _attempt: self.ci_jobs,
                source_is_main_ancestor=True,
                fetch_source=lambda endpoint: fixture_source(endpoint, self.source_commit),
            )
        expired = dict(self.remote_artifact, expired=True)
        with self.assertRaisesRegex(ProvenanceError, "github-artifact-unavailable"):
            self.verify(artifact=expired)
        bad_outer_digest = dict(
            self.remote_artifact, digest="sha256:" + ("0" * 64)
        )
        with self.assertRaisesRegex(
            ProvenanceError, "github-artifact-digest-mismatch"
        ):
            self.verify(artifact=bad_outer_digest)
        missing_run_binding = dict(self.remote_artifact)
        missing_run_binding.pop("workflow_run")
        with self.assertRaisesRegex(
            ProvenanceError, "github-artifact-run-mismatch"
        ):
            self.verify(artifact=missing_run_binding)

    def test_handoff_rejects_mainline_drift_and_provenance_tamper(self):
        with self.assertRaisesRegex(ProvenanceError, "source-commit-not-on-main"):
            self.verify(main=False)
        changed = dict(self.provenance)
        changed["builder"] = dict(changed["builder"], run_id=9999)
        tampered = self.make_bundle(provenance=changed)
        with self.assertRaisesRegex(ProvenanceError, "provenance-run-binding-mismatch"):
            self.verify(raw=tampered)

    def test_handoff_rejects_corrupt_release_bytes_and_missing_ci_gate(self):
        damaged_release = self.product_zip.read_bytes() + b"tamper"
        damaged = self.make_bundle(release_bytes=damaged_release)
        with self.assertRaisesRegex(
            ProvenanceError, "release-artifact-digest-mismatch"
        ):
            self.verify(raw=damaged)
        incomplete = [job for job in self.ci_jobs if job["name"] != "checks"]
        with self.assertRaisesRegex(ProvenanceError, "required-ci-job-not-successful"):
            self.verify(ci_jobs=incomplete)

    def test_handoff_rejects_wrong_ci_attempt_and_unsafe_outer_archive(self):
        changed = dict(self.provenance)
        changed["ci"] = dict(changed["ci"], run_attempt=2)
        tampered = self.make_bundle(provenance=changed)
        with self.assertRaisesRegex(ProvenanceError, "provenance-ci-run-mismatch"):
            self.verify(raw=tampered)
        traversal = io.BytesIO()
        with zipfile.ZipFile(traversal, "w") as archive:
            archive.writestr("../escape", b"bad")
        with self.assertRaisesRegex(ProvenanceError, "github-artifact-members-invalid"):
            self.verify(raw=traversal.getvalue())

    def test_verify_from_api_downloads_only_run_scoped_artifact_and_writes_receipt(self):
        api = FakeApi(
            [self.ci_run],
            self.ci_jobs,
            self.builder_run,
            self.builder_jobs,
            self.remote_artifact,
            self.bundle,
        )
        output = self.root / "verified"
        output.mkdir(mode=0o700)
        receipt = verify_from_api(
            repository=REPOSITORY,
            run_id=self.builder_run["id"],
            run_attempt=self.builder_run["run_attempt"],
            verifier_run_id=9100,
            verifier_run_attempt=1,
            verifier_commit=self.source_commit,
            api=api,
            output_dir=output,
            repository_root=self.repo,
        )
        self.assertEqual(receipt["decision"], "verified")
        self.assertEqual(receipt["verifier"]["run_id"], 9100)
        self.assertEqual(
            (output / "bakata-release.zip").read_bytes(),
            self.product_zip.read_bytes(),
        )
        self.assertTrue((output / "verification-receipt.json").is_file())
        self.assertTrue(is_main_ancestor(self.repo, self.source_commit))

    def test_verify_from_api_rejects_download_size_drift(self):
        artifact = dict(self.remote_artifact, size_in_bytes=len(self.bundle) + 1)
        api = FakeApi(
            [self.ci_run],
            self.ci_jobs,
            self.builder_run,
            self.builder_jobs,
            artifact,
            self.bundle,
        )
        output = self.root / "size-drift"
        output.mkdir(mode=0o700)
        with self.assertRaisesRegex(
            ProvenanceError, "github-artifact-size-mismatch"
        ):
            verify_from_api(
                repository=REPOSITORY,
                run_id=self.builder_run["id"],
                run_attempt=self.builder_run["run_attempt"],
                verifier_run_id=9100,
                verifier_run_attempt=1,
                verifier_commit=self.source_commit,
                api=api,
                output_dir=output,
                repository_root=self.repo,
            )

    def test_api_authorization_is_removed_on_cross_origin_https_redirect(self):
        from urllib.request import Request
        from bpr_provenance import _HttpsRedirectHandler

        request = Request(
            "https://api.github.com/repos/donardi-1997/bakata/actions/artifacts/1/zip",
            headers={"Authorization": "Bearer synthetic-token"},
        )
        redirected = _HttpsRedirectHandler().redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://artifact-store.example.invalid/signed-url",
        )
        self.assertIsNotNone(redirected)
        self.assertNotIn("Authorization", redirected.headers)
        self.assertIsNone(
            _HttpsRedirectHandler().redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                "http://artifact-store.example.invalid/insecure",
            )
        )

    def test_api_client_restricts_token_destination(self):
        self.assertEqual(
            GitHubApi(REPOSITORY, "synthetic-token", "https://api.github.com").api_url,
            "https://api.github.com/",
        )
        for api_url in (
            "http://api.github.com",
            "https://attacker.example.invalid",
            "https://user:pass@api.github.com",
            "https://api.github.com/path",
        ):
            with self.subTest(api_url=api_url):
                with self.assertRaisesRegex(
                    ProvenanceError, "github-api-url-invalid"
                ):
                    GitHubApi(REPOSITORY, "synthetic-token", api_url)

    def test_new_bpr_workflows_are_main_only_read_only_and_fully_pinned(self):
        workflows_root = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        publish_source = (workflows_root / "bpr-release-artifact.yml").read_text()
        handoff_source = (workflows_root / "bpr-release-handoff.yml").read_text()
        self.assertIn("workflow_dispatch:", publish_source)
        self.assertIn("if: github.ref == 'refs/heads/main'", publish_source)
        self.assertIn("workflow_run:", handoff_source)
        self.assertIn("branches: [main]", handoff_source)
        self.assertIn("ref: ${{ github.sha }}", handoff_source)
        self.assertIn(
            "bpr-verified-handoff-${{ github.run_id }}-${{ github.run_attempt }}",
            handoff_source,
        )
        for name, source in (
            ("bpr-release-artifact.yml", publish_source),
            ("bpr-release-handoff.yml", handoff_source),
        ):
            self.assertIn("actions: read", source)
            self.assertIn("contents: read", source)
            self.assertNotIn("id-token: write", source)
            self.assertNotIn("contents: write", source)
            self.assertEqual(
                inspect_workflow(
                    name, source, {}
                ),
                [],
            )


if __name__ == "__main__":
    unittest.main()
