import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import ecr_solo_preflight as s
import ecr_release_preflight as p
from test_ecr_release_preflight import fixture

SHA = "a" * 40
RUN, ATTEMPT = "123", "1"


def run_fixture():
    run, jobs = fixture()
    run.update(path=s.WORKFLOW, head_branch=s.REF, event="push", run_number=12)
    for field in ("repository", "head_repository"):
        run[field]["id"] = s.REPO_ID
    jobs = [dict(job, name=s.PREFIX + job["name"], id=i) for i, job in enumerate(jobs, 1)]
    return run, jobs


def artifact_fixture():
    return [{"id": i, "size_in_bytes": 20, "digest": "sha256:" + "a"*64,
             "name": name, "expired": False,
             "workflow_run": {"id": 123, "repository_id": s.REPO_ID,
                              "head_repository_id": s.REPO_ID, "head_branch": s.REF,
                              "head_sha": SHA}}
            for i, name in enumerate(sorted(s.expected_artifacts(RUN, ATTEMPT)), 1)]


class SoloPreflightTests(unittest.TestCase):
    def test_exact_solo_source_and_red_baseline(self):
        run, jobs = run_fixture()
        s.identity(run, SHA, RUN, ATTEMPT)
        self.assertEqual(p.check_jobs(run, jobs, SHA, RUN, ATTEMPT, s.PREFIX), 6)
        normalized = s.normalize_security_job_names(jobs)
        self.assertEqual({j["name"] for j in normalized if j["name"].startswith("images (")}, set(p.baseline_names()))
        self.assertTrue(all(j["head_sha"] == SHA for j in normalized))
        with self.assertRaises(ValueError):
            s.normalize_security_job_names(normalized)
        # Existing protected path must NOT accept this source.
        with self.assertRaises(ValueError):
            p.check_run(run, jobs, SHA, RUN, ATTEMPT)

    def test_wrong_source_and_attempt(self):
        for key, value in (("event", "pull_request"), ("head_branch", p.REF),
                           ("path", p.WORKFLOW), ("run_attempt", 2), ("head_sha", "b"*40),
                           ("repository", {"full_name": s.REPOSITORY, "id": 1})):
            run, _ = run_fixture()
            run[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                s.identity(run, SHA, RUN, ATTEMPT)

    def test_newest_exact_attempt(self):
        run, jobs = run_fixture()
        def get(path, paginate=False):
            if path == s.API.rstrip("/"):
                return {"id": s.REPO_ID, "full_name": s.REPOSITORY, "owner": {"id": s.OWNER_ID}}
            if "git/ref/heads/" in path:
                return {"ref": "refs/heads/" + s.REF, "object": {"type": "commit", "sha": SHA}}
            if "/workflows/" in path:
                return [{"total_count": 1, "workflow_runs": [run]}]
            if path.endswith("/jobs?per_page=100"):
                return [{"total_count": len(jobs), "jobs": jobs}]
            return run
        self.assertEqual(s.current_run(SHA, RUN, ATTEMPT, get)[1], 6)
        run["run_attempt"] = 2
        with self.assertRaises(ValueError):
            s.current_run(SHA, RUN, ATTEMPT, get)

    def test_artifact_binding(self):
        rows = artifact_fixture()
        self.assertEqual(len(s.select_artifacts(rows, SHA, RUN, ATTEMPT)), 20)
        for key, value in (("digest", None), ("expired", True), ("id", rows[1]["id"]),
                           ("workflow_run", dict(rows[0]["workflow_run"], head_sha="b"*40))):
            changed = copy.deepcopy(rows)
            changed[0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                s.select_artifacts(changed, SHA, RUN, ATTEMPT)
        with self.assertRaises(ValueError):
            s.select_artifacts(rows[:-1], SHA, RUN, ATTEMPT)
        with self.assertRaises(ValueError):
            s.select_artifacts(rows + [rows[0]], SHA, RUN, ATTEMPT)

    def test_zip_exact_bytes_and_safe_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "a.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("image.txt", "pin")
            meta = {"size": archive.stat().st_size,
                    "digest": "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()}
            s.extract_zip(archive, root / "ok", meta, {"image.txt"})
            self.assertEqual((root / "ok/image.txt").read_text(), "pin")
            with self.assertRaises(ValueError):
                s.extract_zip(archive, root / "bad", dict(meta, digest="sha256:" + "b"*64), {"image.txt"})
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("../image.txt", "pin")
            meta = {"size": archive.stat().st_size,
                    "digest": "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()}
            with self.assertRaises(ValueError):
                s.extract_zip(archive, root / "escape", meta, {"image.txt"})

    def test_pagination_rejects_missing_pages(self):
        with self.assertRaises(ValueError):
            s.pages_list([{"total_count": 2, "jobs": [{}]}], "jobs")

    def test_role_scope_no_deployment_or_oidc(self):
        template = json.loads((s.ROOT / "infra/ecr/solo-publisher-access.json").read_text())
        props = template["Resources"]["SoloCandidatePublisher"]["Properties"]
        self.assertEqual(props["RoleName"], s.ROLE_NAME)
        self.assertEqual(props["MaxSessionDuration"], 3600)
        trust = props["AssumeRolePolicyDocument"]["Statement"]
        self.assertEqual(len(trust), 1)
        self.assertEqual(trust[0]["Principal"], {"AWS": {"Ref": "TrustedOperatorRoleArn"}})
        self.assertEqual(trust[0]["Action"], "sts:AssumeRole")
        self.assertNotIn("Default", template["Parameters"]["TrustedOperatorRoleArn"])
        self.assertNotIn("Default", template["Parameters"]["TrustedOperatorUserId"])
        self.assertEqual(trust[0]["Condition"]["StringEquals"],
                         {"aws:userid": {"Ref": "TrustedOperatorUserId"}})
        import re
        pattern = template["Parameters"]["TrustedOperatorRoleArn"]["AllowedPattern"]
        self.assertTrue(re.fullmatch(pattern, "arn:aws:iam::765761474007:role/aws-reserved/sso.amazonaws.com/us-east-2/AWSReservedSSO_CodexAdmin_417a2623f73c16e0"))
        self.assertFalse(re.fullmatch(pattern, "arn:aws:iam::765761474007:role/Other"))
        self.assertFalse(re.fullmatch(template["Parameters"]["TrustedOperatorUserId"]["AllowedPattern"], "AROAEXAMPLE:*"))
        statements = props["Policies"][0]["PolicyDocument"]["Statement"]
        allow = [row for row in statements if row["Effect"] == "Allow"]
        self.assertEqual(len(allow), 2)
        self.assertEqual(allow[0]["Action"], "ecr:GetAuthorizationToken")
        self.assertEqual(set(allow[1]["Resource"]), {
            f"arn:aws:ecr:{s.REGION}:{s.ACCOUNT}:repository/bakata/runtime/{t}" for t in s.TARGETS})
        self.assertEqual(set(allow[1]["Action"]), {
            "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer",
            "ecr:DescribeImages", "ecr:DescribeRepositories", "ecr:InitiateLayerUpload",
            "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage"})
        self.assertEqual(len([r for r in statements if r["Effect"] == "Deny"]), 3)


if __name__ == "__main__":
    unittest.main()
