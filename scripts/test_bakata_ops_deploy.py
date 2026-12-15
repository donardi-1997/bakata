import json
import tempfile
import unittest
from pathlib import Path

import bakata_ops_deploy as deploy

SHA = "a" * 40
OTHER = "b" * 40


def plan(target="production", sha=SHA, **overrides):
    binding = {"schema": deploy.BINDING_SCHEMA, "source_commit": sha, "target": target,
               "ci_run_id": 5, "ci_run_attempt": 2, "publisher_run_id": 7,
               "publisher_run_attempt": 1, "github_artifact_id": 11,
               "github_artifact_sha256": "b" * 64, "receipt_sha256": "c" * 64,
               "binding_sha256": "d" * 64, "deployment_authorized": False}
    row = {"schema": deploy.PLAN_SCHEMA, "candidate_sha": sha, "target": target,
           "ci": {"run_id": 5, "run_attempt": 2, "source_commit": sha, "workflow": "ci.yml"},
           "preparation_binding": binding,
           "deployment_authorized": False, "deployment_performed": False}
    row.update(overrides)
    return row


class DeployRequestTests(unittest.TestCase):
    def test_production_request_is_blocked_pending_approval(self):
        request = deploy.build(plan(), deploy.AUTHORIZATION["production"])
        self.assertEqual(request["state"], "blocked")
        self.assertEqual(request["reason"], "operator-approval-required")
        self.assertEqual(request["adapter"]["document"], "Bakata-Prod-Deploy")
        self.assertFalse(request["deployment_authorized"])
        self.assertTrue(request["immutable"])
        self.assertEqual(len(request["correlation_id"]), 64)
        self.assertEqual(request["correlation_id"],
                         deploy.correlation_id(SHA, "production", 5, 2, 11))

    def test_qa_request_is_blocked_as_not_provisioned(self):
        request = deploy.build(plan(target="qa"), deploy.AUTHORIZATION["qa"])
        self.assertEqual(request["state"], "blocked")
        self.assertEqual(request["reason"], "target-not-provisioned")
        self.assertIsNone(request["adapter"]["workflow"])
        self.assertIsNone(request["adapter"]["document"])

    def test_authorization_must_match_target(self):
        with self.assertRaises(ValueError):
            deploy.build(plan(), deploy.AUTHORIZATION["qa"])
        with self.assertRaises(ValueError):
            deploy.build(plan(), "deploy")

    def test_binding_is_mandatory_and_exact(self):
        with self.assertRaises(ValueError):
            deploy.build(plan(preparation_binding=None), deploy.AUTHORIZATION["production"])
        with self.assertRaises(ValueError):
            deploy.build(plan(ci={"run_id": 5, "run_attempt": 2, "source_commit": OTHER}),
                         deploy.AUTHORIZATION["production"])
        bad = plan()
        bad["preparation_binding"] = dict(bad["preparation_binding"], target="qa")
        with self.assertRaises(ValueError):
            deploy.build(bad, deploy.AUTHORIZATION["production"])
        bad = plan()
        bad["preparation_binding"] = dict(bad["preparation_binding"], ci_run_id=6)
        with self.assertRaises(ValueError):
            deploy.build(bad, deploy.AUTHORIZATION["production"])
        with self.assertRaises(ValueError):
            deploy.build(plan(deployment_authorized=True), deploy.AUTHORIZATION["production"])
        with self.assertRaises(ValueError):
            deploy.build(dict(plan(), schema="other"), deploy.AUTHORIZATION["production"])

    def test_idempotency_key_is_exact(self):
        first = deploy.build(plan(), deploy.AUTHORIZATION["production"])
        same = deploy.build(plan(), deploy.AUTHORIZATION["production"])
        self.assertEqual(deploy.idempotency_key(first), deploy.idempotency_key(same))
        changed = plan()
        changed["preparation_binding"] = dict(changed["preparation_binding"], github_artifact_id=12)
        self.assertNotEqual(deploy.idempotency_key(first),
                            deploy.idempotency_key(deploy.build(changed, deploy.AUTHORIZATION["production"])))

    def test_already_released_requires_verified_success(self):
        request = deploy.build(plan(), deploy.AUTHORIZATION["production"])
        key = request["correlation_id"]
        self.assertTrue(deploy.already_released([{"correlation_id": key, "state": "succeeded", "verified": True}], request))
        self.assertFalse(deploy.already_released([{"correlation_id": key, "state": "succeeded", "verified": False}], request))
        self.assertFalse(deploy.already_released([{"correlation_id": key, "state": "failed", "verified": True}], request))
        self.assertFalse(deploy.already_released([], request))

    def test_rollback_only_to_verified_success(self):
        ledger = [{"target": "production", "state": "succeeded", "verified": True, "sha": OTHER},
                  {"target": "production", "state": "succeeded", "verified": False, "sha": "c" * 40},
                  {"target": "qa", "state": "succeeded", "verified": True, "sha": "d" * 40}]
        self.assertEqual(deploy.rollback_target(ledger, "production", SHA), OTHER)
        self.assertIsNone(deploy.rollback_target(ledger, "production", OTHER))
        with self.assertRaises(ValueError):
            deploy.rollback_target(ledger, "dev", SHA)

    def test_state_machine_never_skips_execution(self):
        request = deploy.build(plan(), deploy.AUTHORIZATION["production"])
        self.assertEqual(deploy.transition(request, "requested")["state"], "requested")
        with self.assertRaises(ValueError):
            deploy.transition(request, "succeeded")
        queued = deploy.transition(deploy.transition(request, "requested"), "queued")
        with self.assertRaises(ValueError):
            deploy.transition(queued, "succeeded")
        verifying = deploy.transition(deploy.transition(queued, "running"), "verifying")
        self.assertEqual(deploy.transition(verifying, "succeeded")["state"], "succeeded")

    def test_cli_writes_request(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "plan.json"
            output = Path(folder) / "request.json"
            source.write_text(json.dumps(plan()), encoding="utf-8")
            self.assertEqual(deploy.main(["--plan", str(source), "--authorization",
                                          deploy.AUTHORIZATION["production"], "--output", str(output)]), 0)
            request = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(request["state"], "blocked")
            self.assertEqual(request["sha"], SHA)


class SsmRehearsalTests(unittest.TestCase):
    def fixture(self):
        p = plan()
        p.update(component="store", decision="NO-GO", artifact_receipt={
            "source_commit": SHA, "ci_run_id": 5, "ci_run_attempt": 2,
            "github_artifact_id": 11, "github_artifact_sha256": "b"*64,
            "deployment_authorized": False, "deployment_performed": False},
            selected_artifact_pin={"github_artifact_id": 11,
                                   "github_artifact_sha256": "sha256:"+"b"*64},
            checks=[{"name": name, "state": "verified"} for name in
                    ("main-ancestry", "exact-main-foundation", "immutable-artifact-and-provenance")])
        b = p["preparation_binding"]
        b.update(target_ref_sha256=deploy.target_digest("production"),
                 receipt_sha256=deploy.digest(p["artifact_receipt"]))
        b["binding_sha256"] = deploy.digest({k:v for k,v in b.items() if k!="binding_sha256"})
        return p, deploy.build(p, deploy.AUTHORIZATION["production"])

    def rehearse(self, p, r):
        return deploy.rehearsal(p, r, root=Path(__file__).resolve().parents[1])

    def test_payload_is_exact_and_blocked(self):
        p, r = self.fixture()
        result = self.rehearse(p, r)
        self.assertEqual(result["state"], "blocked")
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["deployment_performed"])
        self.assertFalse(result["oidc_verified"])
        self.assertEqual(result["ssm_payload"], {
            "DocumentName": "Bakata-Prod-Deploy", "DocumentVersion": "2",
            "DocumentHash": "3b12b7af8c458c1fa5401626ef91df171439c8a40db4fae3934d78e804821cc9",
            "DocumentHashType": "Sha256", "InstanceIds": ["mi-00a0a0f9c8820db5c"],
            "Parameters": {"Sha": [SHA], "CorrelationId": [r["correlation_id"]],
                           "CiRun": ["5"], "CiAttempt": ["2"], "ArtifactId": ["11"],
                           "GithubDigest": ["sha256:" + "b" * 64]},
            "TimeoutSeconds": 120, "MaxConcurrency": "1", "MaxErrors": "0"})

    def test_payload_with_run_context_has_all_v2_parameters(self):
        p, r = self.fixture()
        result = deploy.rehearsal(p, r, root=Path(__file__).resolve().parents[1],
                                  run_id=777, run_attempt=3)
        parameters = result["ssm_payload"]["Parameters"]
        self.assertEqual(parameters["RunId"], ["777"])
        self.assertEqual(parameters["RunAttempt"], ["3"])
        self.assertEqual(set(parameters), {"Sha", "CorrelationId", "CiRun", "CiAttempt",
                                           "ArtifactId", "GithubDigest", "RunId", "RunAttempt"})
        for run_id, run_attempt in ((777, None), (None, 3), (0, 3), ("777", 3)):
            with self.assertRaises(ValueError):
                deploy.rehearsal(p, r, root=Path(__file__).resolve().parents[1],
                                 run_id=run_id, run_attempt=run_attempt)

    def test_request_drift_and_unverified_plan_rejected(self):
        for key, value in (("target", "qa"), ("sha", OTHER), ("state", "queued"),
                           ("deployment_authorized", True), ("artifact_id", 12),
                           ("correlation_id", "f"*64), ("adapter", {})):
            p, r = self.fixture()
            r[key] = value
            with self.assertRaises(ValueError):
                self.rehearse(p, r)
        for key, value in (("decision", "GO"), ("component", "intelligence-census"),
                           ("checks", []), ("selected_artifact_pin", None),
                           ("artifact_receipt", None), ("preparation_binding", None)):
            p, r = self.fixture()
            p[key] = value
            with self.assertRaises(ValueError):
                self.rehearse(p, r)
        p, r = self.fixture()
        p["artifact_receipt"]["deployment_performed"] = True
        with self.assertRaises(ValueError):
            self.rehearse(p, r)

    def test_success_never_means_deployed(self):
        cid = "12345678-1234-1234-1234-123456789abc"
        row = {"CommandId": cid, "InstanceId": "mi-00a0a0f9c8820db5c",
               "DocumentName": "Bakata-Prod-Deploy", "DocumentVersion": "2",
               "PluginName": "installProdRelease", "Status": "Success", "ResponseCode": 0}
        for status, state in (("Pending", "running"), ("InProgress", "running"),
                              ("Success", "verifying"), ("Failed", "reconciliation-required"),
                              ("TimedOut", "reconciliation-required"),
                              ("Cancelled", "reconciliation-required"),
                              ("Unknown", "reconciliation-required")):
            result = deploy.classify_ssm_invocation(dict(row, Status=status), command_id=cid)
            self.assertEqual(result, {"state": state, "deployment_verified": False})
        for key, value in (("CommandId", "wrong"), ("InstanceId", "mi-other"),
                           ("DocumentVersion", "$LATEST"), ("PluginName", "other"),
                           ("ResponseCode", 1), ("ResponseCode", False)):
            result = deploy.classify_ssm_invocation(dict(row, **{key: value}), command_id=cid)
            self.assertEqual(result["state"], "reconciliation-required")


if __name__ == "__main__":
    unittest.main()
