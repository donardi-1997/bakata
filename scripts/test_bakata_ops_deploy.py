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

    def test_qa_request_is_blocked_while_paused(self):
        request = deploy.build(plan(target="qa"), deploy.AUTHORIZATION["qa"])
        self.assertEqual(request["state"], "blocked")
        self.assertEqual(request["reason"], "qa-paused-until-owner-alignment")
        self.assertEqual(request["adapter"]["workflow"], "qa-deploy.yml")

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


if __name__ == "__main__":
    unittest.main()
