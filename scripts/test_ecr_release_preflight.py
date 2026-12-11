import copy
import json
from pathlib import Path
import tempfile
import unittest

import ecr_release_preflight as p

COMMIT = "a" * 40
RUN = "123"
ATTEMPT = "1"


def fixture():
    run = {"id": 123, "run_attempt": 1, "head_sha": COMMIT, "head_branch": p.REF,
           "event": "workflow_dispatch", "path": p.WORKFLOW,
           "head_repository": {"full_name": p.REPOSITORY}, "repository": {"full_name": p.REPOSITORY},
           "status": "completed", "conclusion": "failure"}
    names = sorted(p.SINGLE_JOBS) + [f"python ({t})" for t in sorted(p.PYTHON_TARGETS)]
    names += [p.alpine_name(t) for t in sorted(p.ALPINE_TARGETS)]
    jobs = [{"name": n, "status": "completed", "conclusion": "success",
             "run_id": 123, "run_attempt": 1, "head_sha": COMMIT} for n in names]
    for name in p.baseline_names():
        jobs.append({"name": name, "status": "completed", "conclusion": "failure",
                     "run_id": 123, "run_attempt": 1, "head_sha": COMMIT,
                     "steps": [{"name": "Scan pinned image for high and critical vulnerabilities", "conclusion": "failure"}]})
    jobs.append({"name": "security-gate", "status": "completed", "conclusion": "failure", "run_id": 123,
                 "run_attempt": 1, "head_sha": COMMIT,
                 "steps": [{"name": "Require successful jobs and complete, clean security evidence", "conclusion": "failure"}]})
    return run, jobs


class RunTests(unittest.TestCase):
    def test_expected_bootstrap_failures_do_not_authorize_deployment(self):
        self.assertEqual(p.check_run(*fixture(), COMMIT, RUN, ATTEMPT), 6)

    def test_clean_run(self):
        run, jobs = fixture()
        run["conclusion"] = "success"
        for job in jobs:
            job["conclusion"] = "success"
        self.assertEqual(p.check_run(run, jobs, COMMIT, RUN, ATTEMPT), 0)

    def test_exact_bootstrap_push(self):
        run, jobs = fixture()
        run.update(event="push", path=p.BOOTSTRAP_WORKFLOW)
        for job in jobs:
            job["name"] = p.BOOTSTRAP_PREFIX + job["name"]
        self.assertEqual(p.check_run(run, jobs, COMMIT, RUN, ATTEMPT), 6)
        jobs[0]["name"] = jobs[0]["name"].removeprefix(p.BOOTSTRAP_PREFIX)
        with self.assertRaises(ValueError):
            p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_reject_push_to_other_workflow_or_ref(self):
        for path, branch in ((p.WORKFLOW, p.REF), (p.BOOTSTRAP_WORKFLOW, "main")):
            run, jobs = fixture()
            run.update(event="push", path=path, head_branch=branch)
            with self.assertRaises(ValueError):
                p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_wrong_source(self):
        for key, value in [("head_sha", "b"*40), ("head_branch", "main"), ("event", "pull_request"),
                           ("path", ".github/workflows/other.yml"), ("run_attempt", 2)]:
            run, jobs = fixture()
            run[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_missing_duplicate_or_failed_candidate(self):
        for change in ("missing", "duplicate", "failure"):
            run, jobs = fixture()
            if change == "missing":
                jobs.pop(0)
            elif change == "duplicate":
                jobs.append(copy.deepcopy(jobs[0]))
            else:
                jobs[0]["conclusion"] = "failure"
            with self.subTest(change=change), self.assertRaises(ValueError):
                p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_real_truncated_label_is_exact_not_a_prefix_match(self):
        run, jobs = fixture()
        first = next(j for j in jobs if j["name"].startswith("images (image-01, "))
        self.assertTrue(first["name"].endswith("..."))
        self.assertEqual(len(first["name"]), 100)
        self.assertEqual(p.check_run(run, jobs, COMMIT, RUN, ATTEMPT), 6)
        first["name"] = first["name"].replace("sha256:", "sha256:0", 1)
        with self.assertRaises(ValueError):
            p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_wrong_alpine_recipe_or_context_is_rejected(self):
        run, jobs = fixture()
        job = next(j for j in jobs if j["name"].startswith("python-alpine-compatibility (intelligence, "))
        job["name"] = job["name"].replace("services/intelligence/Dockerfile", "other/Dockerfile")
        with self.assertRaises(ValueError):
            p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_unexpected_baseline_failure(self):
        run, jobs = fixture()
        next(j for j in jobs if j["name"].startswith("images ("))["steps"][0]["name"] = "Download scanner"
        with self.assertRaises(ValueError):
            p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)

    def test_cross_attempt_job(self):
        run, jobs = fixture()
        jobs[0]["run_attempt"] = 2
        with self.assertRaises(ValueError):
            p.check_run(run, jobs, COMMIT, RUN, ATTEMPT)


class BaselineTests(unittest.TestCase):
    def test_requires_real_findings_and_exact_reports(self):
        from security_promotion_plan import QA_DB, DB, PY, WP, RESEARCH_WP, CLI
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, pin in enumerate((QA_DB, DB, PY, WP, RESEARCH_WP, CLI), 1):
                directory = root / f"supply-image-0{i}-{RUN}-{ATTEMPT}"
                directory.mkdir()
                (directory / "image.txt").write_text(pin + "\n")
                (directory / "sbom.cdx.json").write_text(json.dumps(
                    {"bomFormat": "CycloneDX", "specVersion": "1.6", "components": []}))
                report = {"SchemaVersion": 2, "ArtifactName": pin, "Results": [
                    {"Vulnerabilities": [{"VulnerabilityID": "CVE-TEST", "Severity": "HIGH"}]}]}
                (directory / "vulnerabilities.json").write_text(json.dumps(report))
            _, jobs = fixture()
            self.assertEqual(len(p.verify_baseline(root, jobs, RUN, ATTEMPT)), 6)
            bootstrap_jobs = [dict(job, name=p.BOOTSTRAP_PREFIX + job["name"]) for job in jobs]
            self.assertEqual(len(p.verify_baseline(root, bootstrap_jobs, RUN, ATTEMPT)), 6)
            bad = copy.deepcopy(bootstrap_jobs)
            job = next(j for j in bad if "images (image-01, " in j["name"])
            job["name"] += "x"
            with self.assertRaises(ValueError):
                p.verify_baseline(root, bad, RUN, ATTEMPT)
            target = root / f"supply-image-01-{RUN}-{ATTEMPT}" / "vulnerabilities.json"
            clean = json.loads(target.read_text())
            clean["Results"] = []
            target.write_text(json.dumps(clean))
            with self.assertRaises(ValueError):
                p.verify_baseline(root, jobs, RUN, ATTEMPT)
            target.unlink()
            with self.assertRaises(ValueError):
                p.verify_baseline(root, jobs, RUN, ATTEMPT)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "bundles"
        self.evidence = Path(self.temp.name) / "release"
        self.root.mkdir()
        self.evidence.mkdir()
        prov = {"schema": 1, "source_commit": COMMIT, "repository": p.REPOSITORY,
                "run_id": RUN, "run_attempt": ATTEMPT, "platform": "linux/amd64"}
        entries = {}
        for prefix, targets in p.GROUPS.items():
            for t in targets:
                name = f"{prefix}-{t}-{RUN}-{ATTEMPT}"
                directory = self.root / name
                directory.mkdir()
                m = {"target": t, "image_id": "sha256:"+"b"*64, "sha256": {"image.tar.gz": "c"*64}}
                (directory / "manifest.json").write_text(json.dumps(m))
                entries[t] = {"artifact": name, "image_id": m["image_id"], "archive_sha256": "c"*64,
                              "manifest_sha256": p.sha256(directory / "manifest.json")}
        self.index = {**prov, "status": "verified-ci-candidates-not-deployment-approved", "candidates": entries}
        (self.evidence / "index.json").write_text(json.dumps(self.index))
        self.plan = {**prov, "status": "blocked-pending-reviewed-promotion", "registry_publication_authorized": False,
                     "deployment_authorized": False, "release_index_sha256": p.sha256(self.evidence / "index.json")}
        (self.evidence / "promotion-plan.json").write_text(json.dumps(self.plan))

    def verify(self):
        # The full archive verifier is supplied by #246; isolate the preflight's own contract here.
        return p.verify_evidence(self.root, self.evidence, COMMIT, RUN, ATTEMPT,
                                 lambda directory, *_: p.read(directory / "manifest.json"))

    def test_complete_set(self):
        result = self.verify()
        self.assertEqual(len(result["images"]), 13)
        self.assertFalse(result["publication_authorized"])
        self.assertFalse(result["deployment_authorized"])

    def test_forged_authorization(self):
        self.plan["deployment_authorized"] = True
        (self.evidence / "promotion-plan.json").write_text(json.dumps(self.plan))
        with self.assertRaises(ValueError):
            self.verify()

    def test_tampered_bundle(self):
        path = next(self.root.iterdir()) / "manifest.json"
        path.write_text("{}")
        with self.assertRaises(ValueError):
            self.verify()

    def test_duplicate_json(self):
        path = self.evidence / "index.json"
        path.write_text('{"schema": 1, "schema": 1}')
        with self.assertRaises(ValueError):
            self.verify()

    def test_extra_bundle(self):
        (self.root / "extra").mkdir()
        with self.assertRaises(ValueError):
            self.verify()


if __name__ == "__main__":
    unittest.main()
