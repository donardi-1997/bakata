from copy import deepcopy
import json
import unittest

from bci_security import ROOT, inspect_workflow, validate_policy

POLICY = json.loads((ROOT / "infra/ci/bci-security-policy.json").read_text())
ALLOWED = POLICY["legacy_privileged_workflows"]


class SecurityTest(unittest.TestCase):
    def test_policy(self):
        validate_policy(POLICY)

    def test_policy_mutations(self):
        for key, value in (("audience", "*"), ("mode", "active"),
                           ("max_session_seconds", 3600), ("environment_subjects", {"qa": "*"}),
                           ("legacy_privileged_workflows", {"other.yml": ["any"]}),
                           ("candidate_rules", {})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_policy({**POLICY, key: value})

    def test_pins_and_local_actions(self):
        self.assertFalse(inspect_workflow("x.yml", "      - uses: actions/checkout@" + "a"*40, ALLOWED))
        self.assertFalse(inspect_workflow("x.yml", "      - uses: ./.github/actions/test", ALLOWED))
        self.assertTrue(inspect_workflow("x.yml", "      - uses: actions/checkout@v4", ALLOWED))

    def test_unexpected_write(self):
        for text in ("permissions: write-all", "permissions:\n  contents: write",
                     "jobs:\n  test:\n    permissions:\n      id-token: write",
                     "on:\n  pull_request_target:"):
            with self.subTest(text=text):
                self.assertTrue(inspect_workflow("x.yml", text, ALLOWED))

    def test_legacy_exceptions_are_narrow(self):
        source = "jobs:\n  deploy_dev:\n    permissions:\n      id-token: write"
        self.assertFalse(inspect_workflow("ci.yml", source, ALLOWED))
        self.assertTrue(inspect_workflow("other.yml", source, ALLOWED))
        self.assertTrue(inspect_workflow("ci.yml", source.replace("deploy_dev", "checks"), ALLOWED))
        self.assertFalse(inspect_workflow("research-image-publish.yml", "permissions:\n  id-token: write", ALLOWED))
        self.assertTrue(inspect_workflow("research-image-publish.yml", "permissions:\n  contents: write", ALLOWED))


if __name__ == "__main__":
    unittest.main()
