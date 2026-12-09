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

    def test_roles_are_distinct_and_neither_can_execute(self):
        prod, qa = [identity.candidate(t) for t in ("production", "qa")]
        self.assertNotEqual(prod["role_arn"], qa["role_arn"])
        self.assertEqual(qa["activation"], "paused")
        for row in (prod, qa):
            self.assertFalse(row["execution_authority"])
            self.assertFalse(row["environment_protection_verified"])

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
        self.assertIsNone(identity.candidate("qa")["approval_policy"])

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
                prod["managed_instance"] = proposal["roles"]["qa"]["managed_instance"]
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


if __name__ == "__main__":
    unittest.main()
