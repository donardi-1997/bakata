import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from security_gate import (
    CANDIDATE_INDEXES,
    EXPECTED_SECURITY_JOBS,
    REPORT_COUNTS,
    evaluate_needs,
    needs_errors,
    parse_inventory,
    strict_json,
    validate_evidence,
)


class SecurityNeedsGateTests(unittest.TestCase):
    def setUp(self):
        self.needs = {
            job: {"result": "success", "outputs": {}}
            for job in EXPECTED_SECURITY_JOBS
        }

    def test_exact_complete_success_set_passes(self):
        self.assertTrue(evaluate_needs(self.needs))

    def test_every_non_success_result_fails_closed(self):
        for job in EXPECTED_SECURITY_JOBS:
            for result in ("failure", "cancelled", "skipped", "neutral", "", None):
                with self.subTest(job=job, result=result):
                    altered = {**self.needs, job: {"result": result}}
                    self.assertFalse(evaluate_needs(altered))

    def test_missing_unexpected_or_malformed_jobs_fail(self):
        for job in EXPECTED_SECURITY_JOBS:
            with self.subTest(missing=job):
                self.assertFalse(evaluate_needs({
                    name: value for name, value in self.needs.items() if name != job
                }))
        self.assertFalse(evaluate_needs({
            **self.needs, "unreviewed-job": {"result": "success"}
        }))
        self.assertFalse(evaluate_needs({
            **self.needs, "images": {"outputs": {"result": "success"}}
        }))
        self.assertFalse(evaluate_needs(None))

    def test_untrusted_outputs_cannot_override_failure_conclusion(self):
        altered = {
            **self.needs,
            "images": {
                "result": "failure",
                "outputs": {"result": "success", "conclusion": "success"},
            },
        }
        self.assertIn("security job did not succeed: images", needs_errors(altered))
        self.assertFalse(evaluate_needs(altered))

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(ValueError):
            strict_json('{"images":{"result":"failure"},"images":{"result":"success"}}')

    def test_operational_inventory_must_be_complete_and_unique(self):
        good = {"include": [
            {"name": "image-01", "image": "mariadb@sha256:" + "a" * 64},
            {"name": "image-02", "image": "wordpress@sha256:" + "b" * 64},
        ]}
        self.assertEqual(len(parse_inventory(good)), 2)
        for bad in (
            {"include": []},
            {"include": [{"name": "image-02", "image": "x"}]},
            {"include": [
                {"name": "image-01", "image": "same"},
                {"name": "image-02", "image": "same"},
            ]},
            {"include": [{"name": "image-01", "image": " x"}]},
            None,
        ):
            with self.subTest(inventory=bad):
                with self.assertRaises(ValueError):
                    parse_inventory(bad)


class SecurityEvidenceGateTests(unittest.TestCase):
    run_id = "123456"
    attempt = "2"
    source_commit = "a" * 40
    repository = "example/bakata"
    inventory = {
        "include": [
            {"name": "image-01", "image": "mariadb@sha256:" + "1" * 64},
        ]
    }

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self._write_valid_evidence()

    def tearDown(self):
        self.temp.cleanup()

    def _write_json(self, path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    def _report(self, artifact_name, vulnerabilities=None):
        return {
            "SchemaVersion": 2,
            "ArtifactName": artifact_name,
            "Results": [{
                "Target": "fixture",
                "Vulnerabilities": vulnerabilities or [],
            }],
        }

    def _sbom(self):
        return {
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "components": [],
        }

    def _write_index(self, directory, candidate_names, prefix):
        artifact_prefix = {
            "consolidated-candidate-index": "candidate-bundle",
            "consolidated-next-index": "next-candidate-bundle",
            "consolidated-derived-candidate-index": "derived-candidate-bundle",
        }[prefix]
        candidates = {}
        for target in sorted(candidate_names):
            candidates[target] = {
                "archive_sha256": hashlib.sha256((prefix + target).encode()).hexdigest(),
                "manifest_sha256": hashlib.sha256((target + prefix).encode()).hexdigest(),
                "image_id": "sha256:" + hashlib.sha256(target.encode()).hexdigest(),
                "artifact": (
                    f"{artifact_prefix}-{target}-{self.run_id}-{self.attempt}"
                ),
            }
        path = directory / "index.json"
        self._write_json(path, {
            "schema": 1,
            "source_commit": self.source_commit,
            "repository": self.repository,
            "run_id": self.run_id,
            "run_attempt": self.attempt,
            "platform": "linux/amd64",
            "candidates": candidates,
            "status": "verified-ci-candidates-not-deployment-approved",
        })
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        (directory / "SHA256SUMS").write_text(
            f"{digest}  index.json\n", encoding="utf-8"
        )
        return candidates, digest

    def _write_valid_evidence(self):
        suffix = f"{self.run_id}-{self.attempt}"
        expected = dict(REPORT_COUNTS)
        expected["supply-image-01"] = 1
        for artifact, report_count in expected.items():
            directory = self.root / "supply" / f"{artifact}-{suffix}"
            directory.mkdir(parents=True, exist_ok=True)
            for index in range(report_count):
                report_dir = (
                    directory / f"target-{index + 1}"
                    if artifact == "supply-derived-images" else directory
                )
                report_dir.mkdir(parents=True, exist_ok=True)
                name = "vulnerabilities.json" if index == 0 else "cli-vulnerabilities.json"
                image = self.inventory["include"][0]["image"] if artifact == "supply-image-01" else "fixture"
                self._write_json(report_dir / name, self._report(image))
                sbom_name = "sbom.cdx.json" if index == 0 else f"cli-{index}.cdx.json"
                self._write_json(report_dir / sbom_name, self._sbom())

        index_root = self.root / "consolidated"
        verified = {}
        index_hashes = {}
        for prefix, targets in CANDIDATE_INDEXES.items():
            name = f"{prefix}-{suffix}"
            found, digest = self._write_index(
                index_root / name, targets, prefix
            )
            verified.update(found)
            index_hashes[prefix] = digest

        release_name = f"consolidated-release-evidence-{suffix}"
        release_dir = index_root / release_name
        release_dir.mkdir(parents=True)
        release_index = {
            "schema": 1,
            "candidates": verified,
            "input_index_sha256": {
                "base": index_hashes["consolidated-candidate-index"],
                "next": index_hashes["consolidated-next-index"],
                "derived": index_hashes["consolidated-derived-candidate-index"],
            },
            "run_id": self.run_id,
            "run_attempt": self.attempt,
            "source_commit": self.source_commit,
            "repository": self.repository,
            "platform": "linux/amd64",
            "status": "verified-ci-candidates-not-deployment-approved",
        }
        self._write_json(release_dir / "index.json", release_index)
        release_hash = hashlib.sha256((release_dir / "index.json").read_bytes()).hexdigest()
        self._write_json(release_dir / "promotion-plan.json", {
            "schema": 1,
            "run_id": self.run_id,
            "run_attempt": self.attempt,
            "source_commit": self.source_commit,
            "repository": self.repository,
            "platform": "linux/amd64",
            "status": "blocked-pending-reviewed-promotion",
            "release_index_sha256": release_hash,
            "recipes": [{"path": "compose.yaml"}],
            "registry_publication_authorized": False,
            "deployment_authorized": False,
        })
        sums = []
        for filename in ("index.json", "promotion-plan.json"):
            digest = hashlib.sha256((release_dir / filename).read_bytes()).hexdigest()
            sums.append(f"{digest}  {filename}")
        (release_dir / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")

        for name in ("browser", "restore"):
            directory = self.root / name
            directory.mkdir(parents=True)
            (directory / "evidence.txt").write_text("verified fixture\n", encoding="utf-8")

    def _validate(self):
        return validate_evidence(
            self.root,
            run_id=self.run_id,
            attempt=self.attempt,
            source_commit=self.source_commit,
            repository=self.repository,
            inventory_matrix=self.inventory,
        )

    def test_complete_bound_evidence_passes(self):
        ok, errors, totals = self._validate()
        self.assertTrue(ok, errors)
        self.assertEqual((totals["high"], totals["critical"]), (0, 0))
        self.assertGreater(totals["reports"], 0)

    def test_missing_operational_scan_artifact_is_rejected(self):
        path = self.root / "supply" / f"supply-image-01-{self.run_id}-{self.attempt}"
        for child in path.iterdir():
            child.unlink()
        path.rmdir()
        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("missing or unexpected" in error for error in errors))

    def test_vulnerability_report_finding_rejects_forged_green_job_result(self):
        report = self.root / "supply" / f"supply-image-01-{self.run_id}-{self.attempt}" / "vulnerabilities.json"
        payload = json.loads(report.read_text(encoding="utf-8"))
        payload["Results"][0]["Vulnerabilities"] = [{
            "Severity": "CRITICAL",
            "PkgName": "fixture",
            "FixedVersion": "",
        }]
        self._write_json(report, payload)
        ok, errors, totals = self._validate()
        self.assertFalse(ok)
        self.assertEqual(totals["critical"], 1)
        self.assertTrue(any("HIGH/CRITICAL findings" in error for error in errors))

    def test_report_for_another_operational_pin_is_rejected(self):
        report = self.root / "supply" / f"supply-image-01-{self.run_id}-{self.attempt}" / "vulnerabilities.json"
        payload = self._report("wordpress@sha256:" + "f" * 64)
        self._write_json(report, payload)
        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("does not match" in error for error in errors))

    def test_missing_sbom_and_malformed_scan_report_are_rejected(self):
        directory = self.root / "supply" / f"supply-image-01-{self.run_id}-{self.attempt}"
        (directory / "sbom.cdx.json").unlink()
        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("report/SBOM count" in error for error in errors))

        (directory / "sbom.cdx.json").write_text(
            '{"bomFormat":"CycloneDX","specVersion":"1.6","components":[]}',
            encoding="utf-8",
        )
        (directory / "vulnerabilities.json").write_text(
            '{"SchemaVersion":2,"ArtifactName":"x","Results":[],"Results":[]}',
            encoding="utf-8",
        )
        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("duplicate" in error for error in errors))

    def test_modified_release_index_or_wrong_run_binding_is_rejected(self):
        directory = self.root / "consolidated" / f"consolidated-release-evidence-{self.run_id}-{self.attempt}"
        index_path = directory / "index.json"
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        payload["source_commit"] = "b" * 40
        self._write_json(index_path, payload)
        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("checksum mismatch" in error for error in errors))

    def _reseal_index(self, directory):
        index_path = directory / "index.json"
        digest = hashlib.sha256(index_path.read_bytes()).hexdigest()
        (directory / "SHA256SUMS").write_text(
            f"{digest}  index.json\n", encoding="utf-8"
        )

    def _reseal_release_evidence(self, directory):
        index_path = directory / "index.json"
        plan_path = directory / "promotion-plan.json"
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        plan["release_index_sha256"] = hashlib.sha256(index_path.read_bytes()).hexdigest()
        self._write_json(plan_path, plan)
        entries = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
            for path in (index_path, plan_path)
        ]
        (directory / "SHA256SUMS").write_text(
            "\n".join(entries) + "\n", encoding="utf-8"
        )

    def test_candidate_index_from_another_sha_is_rejected_with_valid_checksum(self):
        directory = self.root / "consolidated" / f"consolidated-candidate-index-{self.run_id}-{self.attempt}"
        path = directory / "index.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["source_commit"] = "b" * 40
        self._write_json(path, payload)
        self._reseal_index(directory)

        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("run identity or status mismatch" in error for error in errors))

    def test_release_index_cannot_diverge_from_inputs_after_resealing(self):
        directory = self.root / "consolidated" / f"consolidated-release-evidence-{self.run_id}-{self.attempt}"
        path = directory / "index.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["candidates"]["mariadb"]["archive_sha256"] = "f" * 64
        self._write_json(path, payload)
        self._reseal_release_evidence(directory)

        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("entries differ" in error for error in errors))

    def test_promotion_plan_cannot_authorize_registry_or_deployment(self):
        directory = self.root / "consolidated" / f"consolidated-release-evidence-{self.run_id}-{self.attempt}"
        path = directory / "promotion-plan.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["registry_publication_authorized"] = True
        self._write_json(path, payload)
        self._reseal_release_evidence(directory)

        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("promotion plan" in error for error in errors))

    def test_missing_browser_or_restore_evidence_is_rejected(self):
        for kind in ("browser", "restore"):
            path = self.root / kind / "evidence.txt"
            path.unlink()
            ok, errors, _ = self._validate()
            self.assertFalse(ok)
            self.assertTrue(any(kind in error for error in errors))
            path.write_text("restored\n", encoding="utf-8")

    def test_extra_report_artifact_is_rejected(self):
        extra = self.root / "supply" / f"unexpected-{self.run_id}-{self.attempt}"
        extra.mkdir()
        ok, errors, _ = self._validate()
        self.assertFalse(ok)
        self.assertTrue(any("missing or unexpected" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
