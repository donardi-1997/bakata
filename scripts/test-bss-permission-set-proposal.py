#!/usr/bin/env python3
"""Offline regression checks for the BSS permission-set design manifest."""
import configparser
import json
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]


class PermissionSetProposalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proposal = json.loads(
            (ROOT / "infra/iam/bss-permission-sets.proposed.json").read_text()
        )
        cls.template = json.loads(
            (ROOT / "infra/iam/bss-permission-sets-deny-all.template.json").read_text()
        )

    def test_manifest_is_explicitly_non_deployable(self):
        proposal = self.proposal
        self.assertEqual(proposal["status"], "design-only-not-deployable")
        self.assertFalse(proposal["scaffold_grants_permissions"])
        self.assertEqual(
            proposal["fail_closed_scaffold"],
            "infra/iam/bss-permission-sets-deny-all.template.json",
        )
        self.assertFalse(proposal["deployment"]["resource_creation_authorized"])
        self.assertFalse(proposal["deployment"]["assignment_authorized"])
        self.assertEqual(proposal["guardrails"]["managed_policy_arns"], [])

    def test_requested_roles_and_session_durations(self):
        actual = {
            item["name"]: item["session_duration_seconds"]
            for item in self.proposal["permission_sets"]
        }
        self.assertEqual(
            actual,
            {
                "BakataAdmin": 7200,
                "BakataDeveloper": 28800,
                "BakataQA": 28800,
                "BakataReadOnly": 43200,
                "BakataFinOps": 14400,
            },
        )

    def test_sensitive_boundaries_are_mandatory(self):
        guardrails = self.proposal["guardrails"]
        self.assertTrue(guardrails["deny_unapproved_regions"])
        self.assertTrue(guardrails["deny_iam_privilege_escalation"])
        self.assertTrue(guardrails["deny_unapproved_pass_role"])
        self.assertTrue(guardrails["deny_diaglob_secret_values_to_bakata"])
        self.assertTrue(guardrails["deny_backup_deletion_except_approved_recovery"])
        self.assertTrue(guardrails["requires_owner_review"])
        self.assertTrue(guardrails["requires_access_analyzer_validation"])

    def test_profiles_reuse_existing_sso_session(self):
        config = configparser.ConfigParser()
        config.read(ROOT / "infra/iam/aws-config-profiles.example")
        expected = {
            "bakata-admin": "BakataAdmin",
            "bakata-dev": "BakataDeveloper",
            "bakata-qa": "BakataQA",
            "bakata-readonly": "BakataReadOnly",
            "bakata-finops": "BakataFinOps",
        }
        for profile, role in expected.items():
            with self.subTest(profile=profile):
                section = f"profile {profile}"
                self.assertEqual(config[section]["sso_session"], "bakata")
                self.assertEqual(config[section]["sso_account_id"], "765761474007")
                self.assertEqual(config[section]["sso_role_name"], role)
                self.assertEqual(config[section]["region"], "us-east-1")

    def test_identity_center_template_is_fail_closed_and_unassigned(self):
        resources = self.template["Resources"]
        expected = {
            "BakataAdmin": "PT2H",
            "BakataDeveloper": "PT8H",
            "BakataQA": "PT8H",
            "BakataReadOnly": "PT12H",
            "BakataFinOps": "PT4H",
        }
        self.assertEqual(set(resources), set(expected))
        self.assertFalse(
            any(item["Type"] == "AWS::SSO::Assignment" for item in resources.values())
        )
        for name, duration in expected.items():
            with self.subTest(permission_set=name):
                resource = resources[name]
                self.assertEqual(resource["Type"], "AWS::SSO::PermissionSet")
                properties = resource["Properties"]
                self.assertEqual(properties["Name"], name)
                self.assertEqual(properties["SessionDuration"], duration)
                self.assertNotIn("ManagedPolicies", properties)
                statements = properties["InlinePolicy"]["Statement"]
                self.assertTrue(statements)
                self.assertTrue(all(statement["Effect"] == "Deny" for statement in statements))
                self.assertTrue(all(statement["Action"] == "*" for statement in statements))
                self.assertTrue(all(statement["Resource"] == "*" for statement in statements))


if __name__ == "__main__":
    unittest.main()
