import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import release_center as rc  # noqa: E402
from test_bci_topology import EIGHT, V2, fixture_source

SHA = "a" * 40
OTHER = "b" * 40


def commit(sha=SHA, **overrides):
    row = {"sha": sha, "commit": {"message": "feat: example\n\nbody",
                                 "author": {"name": "Owner", "date": "2026-12-09T10:00:00Z"}},
           "author": {"login": "donardi-1997"}}
    row.update(overrides)
    return row


def ci_run(rid=1, attempt=1, sha=SHA, status="completed", conclusion="success",
           event="push", branch="main", path=".github/workflows/ci.yml"):
    return {"id": rid, "run_attempt": attempt, "head_sha": sha, "head_branch": branch,
            "event": event, "status": status, "conclusion": conclusion, "path": path,
            "created_at": f"2026-12-09T10:0{rid % 10}:00Z",
            "repository": {"full_name": rc.REPO}}


def jobs(conclusions=None):
    values = dict.fromkeys(sorted(rc.REQUIRED_CI_JOBS), "success")
    values.update(conclusions or {})
    return {"total_count": len(values),
            "jobs": [{"run_id": 1, "run_attempt": 1, "name": name, "status": "completed", "conclusion": value}
                     for name, value in values.items()]}


def full_ci_api(rows, *, lanes=None, marker=None, source_ok=True, ancestor=True):
    def fetch(endpoint):
        if endpoint.startswith("actions/workflows/ci.yml/runs?"):
            return {"workflow_runs": [ci_run()]}
        if endpoint == f"compare/{SHA}...main":
            return {"status": "ahead" if ancestor else "diverged",
                    "merge_base_commit": {"sha": SHA if ancestor else OTHER}}
        if endpoint.startswith("contents/"):
            if not source_ok:
                return {}
            if lanes is None:
                return fixture_source(endpoint, SHA)
            return fixture_source(endpoint, SHA, lanes, marker)
        if endpoint == "actions/runs/1/attempts/1/jobs?per_page=100":
            return {"jobs": rows, "total_count": len(rows)}
        raise AssertionError(endpoint)
    return Mock(side_effect=fetch)


class ReleaseCenterTests(unittest.TestCase):
    def test_commits_bounded_and_sanitized(self):
        rows = [commit(), commit(OTHER, author=None,
                                 commit={"message": "fix: x", "author": {"name": "Otro", "date": "2026-12-08T00:00:00Z"}})]
        github = Mock(return_value=rows)
        result = rc.commits(github, page=2, per_page=2)
        github.assert_called_once_with("commits?sha=main&per_page=2&page=2")
        self.assertEqual(result["commits"][0]["short"], "a" * 12)
        self.assertEqual(result["commits"][0]["author"], "donardi-1997")
        self.assertEqual(result["commits"][1]["author"], "Otro")
        self.assertEqual(result["next_page_estimate"], 3)
        self.assertIsNone(rc.commits(Mock(return_value=[commit()]), per_page=2)["next_page_estimate"])
        for bad in ({"page": 0}, {"per_page": 101}, {"page": True}):
            with self.assertRaises(ValueError):
                rc.commits(github, **bad)
        with self.assertRaises(ValueError):
            rc.commits(Mock(return_value=[commit(sha="not-a-sha")]))
        with self.assertRaises(ValueError):
            rc.commits(Mock(return_value={"message": "api error"}))

    def test_ci_newest_failure_wins_and_pr_runs_are_excluded(self):
        runs = [ci_run(2, conclusion="failure"), ci_run(1),
                ci_run(3, event="pull_request"), ci_run(4, branch="feature"),
                ci_run(5, path=".github/workflows/other.yml"), ci_run(2, attempt=2)]
        result = rc.ci_state(Mock(return_value={"workflow_runs": runs}), SHA)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["runs"][0]["run_id"], 2)
        self.assertEqual(len(result["runs"]), 2)
        self.assertEqual(rc.ci_state(Mock(return_value={"workflow_runs": []}), SHA)["state"], "none")
        self.assertEqual(rc.ci_state(Mock(return_value={"workflow_runs": [dict(ci_run(), head_sha=OTHER)]}), SHA)["state"], "none")
        with self.assertRaises(ValueError):
            rc.ci_state(Mock(return_value={"workflow_runs": [dict(ci_run(), id="x")]}), SHA)

    def test_full_ci_requires_every_job(self):
        github = full_ci_api(jobs()["jobs"])
        self.assertTrue(rc.full_ci(github, SHA)["verified"])
        github = full_ci_api(jobs({"checks": "failure"})["jobs"])
        result = rc.full_ci(github, SHA)
        self.assertFalse(result["verified"])
        self.assertEqual(result["state"], "incomplete")
        github = Mock(side_effect=[{"workflow_runs": [ci_run(conclusion="failure")]}])
        self.assertFalse(rc.full_ci(github, SHA)["verified"])
        self.assertFalse(rc.full_ci(Mock(return_value={"workflow_runs": []}), SHA)["verified"])

    def test_ci_topology_matches_foundation_and_provenance(self):
        from bci_gate import EXPECTED, SERIAL_EXPECTED
        from bci_parallel import VALIDATION_JOBS
        from bpr_provenance import CI_TOPOLOGY, REQUIRED_CI_JOBS, OPTIONAL_CI_JOBS
        self.assertEqual(rc.CI_TOPOLOGY, CI_TOPOLOGY)
        self.assertEqual(EXPECTED, VALIDATION_JOBS)
        self.assertEqual(rc.REQUIRED_CI_JOBS, REQUIRED_CI_JOBS)
        from bci_topology import SIX, EIGHT, V1
        self.assertEqual(CI_TOPOLOGY, V1)
        self.assertEqual(REQUIRED_CI_JOBS, set(SIX) | {"checks"})
        self.assertEqual(rc.OPTIONAL_CI_JOBS, OPTIONAL_CI_JOBS)
        self.assertEqual(OPTIONAL_CI_JOBS, {"serial_" + name for name in SIX} | {"serial_control_gate"})
        self.assertEqual(EXPECTED, set(EIGHT))
        self.assertEqual(SERIAL_EXPECTED, {"serial_" + name for name in EIGHT})

    def test_full_ci_rejects_unknown_duplicate_and_incomplete_jobs(self):
        def verify(rows):
            return rc.full_ci(full_ci_api(rows), SHA)
        good = jobs()["jobs"]
        optional = {"run_id": 1, "run_attempt": 1, "name": "serial_store_runtime",
                    "status": "completed", "conclusion": "skipped"}
        self.assertTrue(verify(good + [optional])["verified"])
        for name in ("intelligence_runtime", "browser_product_account", "unknown"):
            with self.subTest(name=name):
                self.assertFalse(verify(good + [dict(optional, name=name,
                                                       conclusion="success")])["verified"])
        for duplicate in (good[0], optional):
            with self.subTest(duplicate=duplicate["name"]):
                self.assertFalse(verify(good + [optional, dict(duplicate)])["verified"])
        self.assertFalse(verify([dict(good[0], status="in_progress")] + good[1:])["verified"])
        self.assertFalse(verify(good[1:])["verified"])

    def test_full_ci_source_v2_requires_new_lanes(self):
        base = jobs()["jobs"]
        rows = base + [dict(base[0], name=name)
                       for name in ("intelligence_runtime", "browser_product_account")]
        github = full_ci_api(rows, lanes=EIGHT, marker=V2)
        result = rc.full_ci(github, SHA)
        self.assertTrue(result["verified"])
        self.assertEqual(result["ci_topology"], V2)
        self.assertRegex(result["workflow_sha256"], r"^[0-9a-f]{64}$")
        for missing in ("intelligence_runtime", "browser_product_account"):
            bad = [j for j in rows if j["name"] != missing]
            result = rc.full_ci(full_ci_api(bad, lanes=EIGHT, marker=V2), SHA)
            self.assertFalse(result["verified"])
            self.assertIn(missing, result["missing_jobs"])

    def test_full_ci_blocks_missing_source_and_non_main_ancestry(self):
        for options in ({"source_ok": False}, {"ancestor": False}):
            github = full_ci_api(jobs()["jobs"], **options)
            self.assertFalse(rc.full_ci(github, SHA)["verified"])
            self.assertFalse(any("/attempts/" in call.args[0]
                                 for call in github.call_args_list))

    def test_store_artifact_exact_sha_and_expiry(self):
        run = {"id": 7, "run_attempt": 2, "head_branch": "main",
               "path": ".github/workflows/bpr-release-artifact.yml",
               "display_title": f"BPR release artifact {SHA}",
               "repository": {"full_name": rc.REPO}, "created_at": "2026-12-09T00:00:00Z"}
        artifact = {"id": 11, "name": f"bpr-release-{SHA}-7-2", "expired": False,
                    "digest": "sha256:" + "a" * 64}
        github = Mock(side_effect=[{"workflow_runs": [run]},
                                   {"total_count": 1, "artifacts": [artifact]}])
        result = rc.store_artifact(github, SHA)
        self.assertEqual((result["state"], result["artifact_id"]), ("listed", 11))
        self.assertEqual(result["github_digest"], artifact["digest"])
        github = Mock(side_effect=[{"workflow_runs": [run]},
                                   {"total_count": 1, "artifacts": [dict(artifact, expired=True)]}])
        self.assertEqual(rc.store_artifact(github, SHA)["state"], "expired")
        github = Mock(return_value={"workflow_runs": [dict(run, display_title=f"BPR release artifact {OTHER}")]})
        self.assertEqual(rc.store_artifact(github, SHA)["state"], "missing")

    def test_ancestry_never_inferred(self):
        github = Mock(return_value={"status": "ahead", "merge_base_commit": {"sha": SHA}})
        self.assertTrue(rc.ancestry(github, SHA)["on_main"])
        github = Mock(return_value={"status": "ahead", "merge_base_commit": {"sha": OTHER}})
        self.assertFalse(rc.ancestry(github, SHA)["on_main"])
        self.assertFalse(rc.ancestry(Mock(return_value={"status": "diverged"}), SHA)["on_main"])

    def test_eligibility_is_explicit_and_never_optimistic(self):
        ci = {"verified": True, "state": "success"}
        artifact = {"state": "listed"}
        base = dict(on_main=True, ci=ci, artifact=artifact, deployed_sha=OTHER)
        self.assertEqual(rc.eligibility(SHA, "production", **base)["reasons"],
                         ["operator-approval-required"])
        self.assertEqual(rc.eligibility(SHA, "qa", **base)["reasons"], ["target-not-provisioned"])
        self.assertIn("already-deployed", rc.eligibility(SHA, "qa", **dict(base, deployed_sha=SHA))["reasons"])
        self.assertIn("not-on-main", rc.eligibility(SHA, "qa", **dict(base, on_main=False))["reasons"])
        self.assertIn("full-ci-failed", rc.eligibility(SHA, "qa", **dict(base, ci={"verified": False, "state": "failed"}))["reasons"])
        self.assertIn("artifact-missing", rc.eligibility(SHA, "qa", **dict(base, artifact={"state": "missing"}))["reasons"])
        self.assertEqual(rc.eligibility("short", "qa", **base)["reasons"], ["invalid-sha"])
        self.assertFalse(rc.eligibility(SHA, "dev", **base)["eligible"])

    def test_plan_is_immutable_and_gated(self):
        ci = {"verified": True, "run_id": 5, "attempt": 2, "state": "success"}
        artifact = {"state": "listed", "artifact_id": 9, "run_id": 7, "attempt": 2,
                    "github_digest": "sha256:" + "a" * 64}
        request = rc.plan(SHA, "production", ci, artifact, now=__import__("datetime").datetime(2026, 12, 9, tzinfo=__import__("datetime").timezone.utc))
        self.assertEqual(request["sha"], SHA)
        self.assertTrue(request["immutable"])
        self.assertFalse(request["deployment_authorized"])
        self.assertEqual(len(request["correlation_id"]), 64)
        self.assertEqual(request["correlation_id"],
                         rc.correlation_id(SHA, "production", 5, 2, 9))
        with self.assertRaises(ValueError):
            rc.plan(SHA, "production", dict(ci, verified=False), artifact)
        with self.assertRaises(ValueError):
            rc.plan(SHA, "production", ci, {"state": "expired"})
        with self.assertRaises(ValueError):
            rc.plan("nope", "production", ci, artifact)

    def test_production_payload_exact_and_not_authorizing(self):
        ci = {"verified": True, "run_id": 5, "attempt": 2}
        artifact = {"state": "listed", "artifact_id": 9, "run_id": 7, "attempt": 2,
                    "github_digest": "sha256:" + "a" * 64}
        request = rc.plan(SHA, "production", ci, artifact)
        inputs = rc.workflow_inputs(request, rc.PROD_AUTHORIZATION)
        self.assertEqual(inputs, {
            "source": SHA, "target": "production", "publisher_run": "7",
            "publisher_attempt": "2", "expected_artifact_id": "9",
            "expected_github_digest": artifact["github_digest"],
            "authorization": rc.PROD_AUTHORIZATION,
        })
        self.assertFalse(request["deployment_authorized"])
        for invalid in (None, "wrong", rc.QA_AUTHORIZATION):
            with self.assertRaisesRegex(ValueError, "authorization-required"):
                rc.workflow_inputs(request, invalid)
        for key, value in (("run_id", None), ("attempt", True),
                           ("github_digest", "a" * 64)):
            with self.assertRaisesRegex(ValueError, "production-artifact-pin-required"):
                rc.plan(SHA, "production", ci, dict(artifact, **{key: value}))
        with self.assertRaisesRegex(ValueError, "production-artifact-pin-required"):
            rc.workflow_inputs(dict(request, publisher_run=0), rc.PROD_AUTHORIZATION)
        self.assertFalse(rc.same_request(request, dict(request, github_digest="sha256:" + "b" * 64)))
        self.assertEqual(rc.workflow_inputs(dict(request, target="qa"), rc.QA_AUTHORIZATION),
                         {"sha": SHA, "authorization": rc.QA_AUTHORIZATION})

    def test_idempotency_key(self):
        base = {"sha": SHA, "target": "qa", "ci_run": 5, "ci_attempt": 2, "artifact_id": 9}
        self.assertTrue(rc.same_request(base, dict(base)))
        self.assertFalse(rc.same_request(base, dict(base, artifact_id=10)))
        self.assertFalse(rc.same_request(base, dict(base, sha=OTHER)))
        self.assertFalse(rc.same_request(base, None))

    def test_state_machine_never_skips_verification(self):
        request = {"schema": rc.SCHEMA, "state": "requested"}
        request = rc.transition(request, "validating")
        request = rc.transition(request, "queued")
        with self.assertRaises(ValueError):
            rc.transition(request, "succeeded")
        request = rc.transition(request, "running")
        request = rc.transition(request, "verifying")
        self.assertEqual(rc.transition(request, "succeeded")["state"], "succeeded")
        with self.assertRaises(ValueError):
            rc.transition({"schema": rc.SCHEMA, "state": "succeeded"}, "running")

    def test_dispatch_is_closed_and_never_called(self):
        github = Mock(side_effect=AssertionError("no GitHub write allowed"))
        request = {"schema": rc.SCHEMA, "state": "queued", "target": "production", "sha": SHA}
        self.assertEqual(rc.dispatch(github, request)["reason"], "operator-approval-required")
        request["target"] = "qa"
        self.assertEqual(rc.dispatch(github, request)["reason"], "target-not-provisioned")
        self.assertEqual(rc.dispatch(github, dict(request, target="dev"))["reason"], "unsupported-target")
        github.assert_not_called()

    def test_track_maps_exact_run(self):
        run = {"id": 3, "status": "completed", "conclusion": "failure", "head_sha": SHA, "run_attempt": 1}
        self.assertEqual(rc.track(Mock(return_value=run), 3)["state"], "failed")
        self.assertEqual(rc.track(Mock(return_value=dict(run, conclusion="success")), 3)["state"], "verifying")
        self.assertEqual(rc.track(Mock(return_value=dict(run, conclusion=None, status="in_progress")), 3)["state"], "running")
        with self.assertRaises(ValueError):
            rc.track(Mock(return_value=dict(run, id=4)), 3)

    def test_rollback_only_to_verified_success(self):
        history = [{"target": "production", "state": "succeeded", "verified": True, "sha": OTHER},
                   {"target": "production", "state": "succeeded", "verified": False, "sha": "c" * 40},
                   {"target": "qa", "state": "succeeded", "verified": True, "sha": "d" * 40}]
        self.assertEqual(rc.rollback_target(history, "production", SHA), OTHER)
        self.assertIsNone(rc.rollback_target(history, "production", OTHER))
        self.assertIsNone(rc.rollback_target([], "production", SHA))

    def test_rollback_newest_verified_success_wins(self):
        # Ledger order is chronological; the newest verified success must win,
        # matching release_ledger.rollback_target (regression: forward scan
        # returned the oldest match).
        history = [{"target": "production", "state": "succeeded", "verified": True, "sha": OTHER},
                   {"target": "production", "state": "succeeded", "verified": True, "sha": "c" * 40}]
        self.assertEqual(rc.rollback_target(history, "production", "d" * 40), "c" * 40)
        self.assertEqual(rc.rollback_target(history, "production", "c" * 40), OTHER)

    def test_main_ci_groups_by_sha_without_per_commit_calls(self):
        runs = [ci_run(2, sha=SHA, conclusion="failure"), ci_run(1, sha=SHA),
                ci_run(3, sha=OTHER), ci_run(4, sha=OTHER, event="pull_request"),
                ci_run(5, sha="c" * 40, branch="feature")]
        github = Mock(return_value={"workflow_runs": runs})
        grouped = rc.main_ci(github)
        github.assert_called_once_with("actions/workflows/ci.yml/runs?branch=main&per_page=50")
        self.assertEqual(set(grouped), {SHA, OTHER})
        self.assertEqual(grouped[SHA]["run_id"], 2)
        with self.assertRaises(ValueError):
            rc.main_ci(Mock(return_value={"workflow_runs": [dict(ci_run(), id=None)]}))

    def test_release_overview_never_claims_verified(self):
        commit_rows = [commit(), commit(OTHER)]
        runs = {"workflow_runs": [ci_run(2, sha=SHA, conclusion="failure"), ci_run(3, sha=OTHER)]}
        github = Mock(side_effect=[commit_rows, runs])
        deployed = {"production": {"target": "production", "sha": OTHER, "state": "success"},
                    "qa": {"target": "qa", "sha": None, "state": "none"}}
        artifacts = [{"sha": SHA, "artifact_state": "missing"}]
        result = rc.release_overview(github, page=1, per_page=2, deployed=deployed,
                                     artifacts=artifacts)
        self.assertFalse(result["deploy_enabled"])
        self.assertEqual(result["main_sha"], SHA)
        self.assertEqual(result["deployed"]["production"]["sha"], OTHER)
        first, second = result["commits"]
        self.assertEqual(first["ci"]["state"], "failed")
        self.assertEqual(first["artifact"], "missing")
        self.assertFalse(first["full_ci_verified"])
        self.assertEqual(second["deployed_to"], ["production"])
        self.assertEqual(second["artifact"], "unknown")
        self.assertEqual(result["targets"]["production"]["activation"], "blocked")
        self.assertEqual(result["targets"]["qa"]["activation"], "not-provisioned")
        self.assertEqual(result["next_page_estimate"], 2)  # per_page rows: more may exist

    def test_release_overview_main_sha_is_head_on_later_pages(self):
        head, older, oldest = "a" * 40, "b" * 40, "c" * 40
        calls = []

        def fetch(path):
            calls.append(path)
            if path == "commits?sha=main&per_page=2&page=1":
                return [commit(head), commit(older)]
            if path == "commits?sha=main&per_page=2&page=2":
                return [commit(older), commit(oldest)]
            if path == "commits?sha=main&per_page=1&page=1":
                return [commit(head)]
            if path.startswith("actions/workflows/ci.yml/runs?branch=main"):
                return {"workflow_runs": []}
            raise AssertionError(path)

        github = Mock(side_effect=fetch)
        first = rc.release_overview(github, page=1, per_page=2)
        self.assertEqual(first["main_sha"], head)
        self.assertEqual(first["commits"][0]["sha"], head)
        # Page 1 needs no extra head lookup: its first row is the head.
        self.assertNotIn("commits?sha=main&per_page=1&page=1", calls)

        calls.clear()
        second = rc.release_overview(github, page=2, per_page=2)
        self.assertEqual(second["commits"][0]["sha"], older)
        # Regression: page 2 must not relabel its first row as main.
        self.assertEqual(second["main_sha"], head)
        self.assertIn("commits?sha=main&per_page=1&page=1", calls)

        # A supplied (cached) head is reused without another GitHub call.
        calls.clear()
        supplied = rc.release_overview(github, page=2, per_page=2, head_sha=head)
        self.assertEqual(supplied["main_sha"], head)
        self.assertNotIn("commits?sha=main&per_page=1&page=1", calls)

        # Head unavailable: report unknown, never the page's first commit.
        def failing_head(path):
            if path == "commits?sha=main&per_page=1&page=1":
                raise ValueError("head unavailable")
            if path == "commits?sha=main&per_page=2&page=2":
                return [commit(older), commit(oldest)]
            if path.startswith("actions/workflows/ci.yml/runs?branch=main"):
                return {"workflow_runs": []}
            raise AssertionError(path)

        unknown = rc.release_overview(Mock(side_effect=failing_head),
                                      page=2, per_page=2)
        self.assertIsNone(unknown["main_sha"])
        self.assertEqual(unknown["commits"][0]["sha"], older)

    def test_installed_release_is_separate_from_github_records(self):
        github = Mock(side_effect=[
            [commit()],
            {"workflow_runs": [ci_run(2, sha=SHA)]},
            {"status": "ahead", "ahead_by": 3, "behind_by": 0},
        ])
        installed = {"production": {"target": "production", "sha": OTHER,
                                    "state": "observed", "source": "host-evidence",
                                    "observed_at": "2026-12-15T00:00:00+00:00"},
                     "qa": {"target": "qa", "sha": None, "state": "not-provisioned",
                            "source": None, "observed_at": "2026-12-15T00:00:00+00:00"}}
        result = rc.release_overview(github, page=1, per_page=1, installed=installed)
        self.assertEqual(result["main_sha"], SHA)
        self.assertEqual(result["installed"]["production"]["sha"], OTHER)
        self.assertEqual(result["release_delta"]["production"],
                         {"installed_sha": OTHER, "main_sha": SHA, "relation": "different",
                          "ahead_by": 3, "behind_by": 0, "status": "ahead"})
        self.assertEqual(result["release_delta"]["qa"]["relation"], "unknown")
        self.assertEqual(result["commits"][0]["installed_to"], [])

    def test_compare_failure_still_reports_a_different_installed_release(self):
        github = Mock(side_effect=[
            [commit()],
            {"workflow_runs": [ci_run(2, sha=SHA)]},
            ValueError("compare unavailable"),
        ])
        installed = {"production": {"target": "production", "sha": OTHER,
                                    "state": "observed", "source": "host-evidence"}}
        result = rc.release_overview(github, page=1, per_page=1, installed=installed)
        self.assertEqual(result["release_delta"]["production"],
                         {"relation": "different", "installed_sha": OTHER, "main_sha": SHA,
                          "ahead_by": None, "behind_by": None, "reason": "compare-unavailable"})

    def test_deployed_state_is_sanitized(self):
        github = Mock(side_effect=[[{"environment": "production", "id": 4, "sha": SHA, "created_at": "2026-12-09T00:00:00Z"}],
                                   [{"state": "success"}]])
        self.assertEqual(rc.deployed(github, "production")["sha"], SHA)
        github = Mock(side_effect=[[{"environment": "production", "id": 4, "sha": "secret"}],
                                   [{"state": "success"}]])
        result = rc.deployed(github, "production")
        self.assertIsNone(result["sha"])
        self.assertEqual(result["state"], "success")
        with self.assertRaises(ValueError):
            rc.deployed(Mock(return_value=[]), "dev")


if __name__ == "__main__":
    unittest.main()
