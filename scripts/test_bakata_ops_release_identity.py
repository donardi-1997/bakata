import copy
import json
from pathlib import Path
import tempfile
import unittest

import bakata_ops_release_identity as identity


class IdentityTests(unittest.TestCase):
    def test_reviewed_proposal(self):
        root = Path(__file__).resolve().parents[1]
        self.assertEqual(identity.validate(root), identity.expected_contract())

    def test_only_provisioned_target_has_a_candidate_identity(self):
        prod = identity.candidate("production")
        self.assertEqual(prod["environment"], "production")
        self.assertFalse(prod["execution_authority"])
        self.assertFalse(prod["environment_protection_verified"])
        with self.assertRaisesRegex(ValueError, "target-not-provisioned"):
            identity.candidate("qa")

    def test_single_owner_policy_does_not_authorize_execution(self):
        prod = identity.candidate("production")
        approval = prod["approval_policy"]
        self.assertEqual(approval["mode"], "single-owner-explicit-dispatch")
        self.assertTrue(approval["explicit_request_required"])
        self.assertEqual(approval["required_event"], "workflow_dispatch")
        self.assertEqual(approval["requester_id"], 306037785)
        self.assertFalse(approval["manual_approval_required"])
        self.assertFalse(approval["prevent_self_review"])
        self.assertFalse(approval["administrator_bypass"])
        self.assertFalse(approval["live_protection_verified"])
        self.assertFalse(prod["execution_authority"])
        with self.assertRaisesRegex(ValueError, "target-not-provisioned"):
            identity.candidate("qa")

    def test_reject_approval_policy_drift(self):
        for key, value in (("manual_approval_required", True),
                           ("explicit_request_required", False),
                           ("required_event", "push"),
                           ("mode", "automatic"),
                           ("administrator_bypass", True),
                           ("allowed_ref", "refs/heads/feature"),
                           ("requester_id", 1), ("live_protection_verified", True)):
            proposal = identity.expected_contract()
            proposal["production_approval"][key] = value
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / identity.PATH
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(proposal))
                with self.assertRaisesRegex(ValueError, "scope-drift"):
                    identity.validate(tmp)

    def test_reject_privilege_or_trust_drift(self):
        for mutation in ("send", "wildcard", "qa-cross", "active", "region", "ref-missing", "ref-other", "environment-other"):
            proposal = copy.deepcopy(identity.expected_contract())
            prod = proposal["roles"]["production"]
            if mutation == "send":
                prod["inline_policy"]["Statement"][0]["Action"].append("ssm:SendCommand")
            elif mutation == "wildcard":
                prod["trust_policy"]["Statement"][0]["Condition"]["StringEquals"]["token.actions.githubusercontent.com:sub"] = "*"
            elif mutation == "qa-cross":
                prod["managed_instance"] = "mi-0a10430256ad6f22d"
            elif mutation == "active":
                proposal["activation"] = True
            elif mutation == "ref-missing":
                del prod["trust_policy"]["Statement"][0]["Condition"]["StringEquals"]["token.actions.githubusercontent.com:ref"]
            elif mutation == "ref-other":
                prod["trust_policy"]["Statement"][0]["Condition"]["StringEquals"]["token.actions.githubusercontent.com:ref"] = "refs/heads/feature"
            elif mutation == "environment-other":
                prod["trust_policy"]["Statement"][0]["Condition"]["StringEquals"]["token.actions.githubusercontent.com:environment"] = "qa"
            else:
                prod["inline_policy"]["Statement"][0]["Condition"]["StringEquals"]["aws:RequestedRegion"] = "*"
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / identity.PATH
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(proposal))
                with self.assertRaisesRegex(ValueError, "scope-drift"):
                    identity.validate(tmp)



    def test_reviewed_execution_proposal(self):
        root = Path(__file__).resolve().parents[1]
        row = identity.validate_execution(root)
        self.assertIsNone(row["trust_policy"])
        self.assertIsNone(row["dispatcher_actor_id"])
        self.assertFalse(row["activation"])
        self.assertFalse(row["execution_authority"])
        statement = row["inline_policy"]["Statement"][0]
        self.assertEqual(statement["Action"], "ssm:SendCommand")
        self.assertEqual(len(statement["Resource"]), 2)
        self.assertNotIn("*", "".join(statement["Resource"]))

    def test_execution_proposal_rejects_scope_drift(self):
        for mutation in ("wildcard", "wrong-node", "shell", "read-output", "trust",
                         "actor", "active", "document-version", "receipt"):
            row = identity.expected_execution_contract()
            st = row["inline_policy"]["Statement"][0]
            if mutation == "wildcard":
                st["Resource"].append("*")
            elif mutation == "wrong-node":
                st["Resource"][1] = st["Resource"][1].replace(
                    "mi-00a0a0f9c8820db5c", "mi-071156ed6317fad48")
            elif mutation == "shell":
                st["Resource"][0] = st["Resource"][0].replace(
                    "Bakata-Prod-Deploy", "AWS-RunShellScript")
            elif mutation == "read-output":
                st["Action"] = ["ssm:SendCommand", "ssm:GetCommandInvocation"]
            elif mutation == "trust":
                row["trust_policy"] = {"Statement": []}
            elif mutation == "actor":
                row["dispatcher_actor_id"] = "306037785"
            elif mutation == "active":
                row["activation"] = True
            elif mutation == "document-version":
                row["document"]["version"] = "$LATEST"
            else:
                row["receipt_channel"] = "verified"
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / identity.EXECUTION_PATH
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(row), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "scope-drift"):
                    identity.validate_execution(tmp)


if __name__ == "__main__":
    unittest.main()
