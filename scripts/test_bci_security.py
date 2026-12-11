from copy import deepcopy
import json
import unittest

from bci_security import ROOT, inspect_workflow, validate_policy

POLICY = json.loads((ROOT / "infra/ci/bci-security-policy.json").read_text())
ALLOWED = {
    **POLICY["legacy_privileged_workflows"],
    **POLICY["candidate_oidc_workflows"],
}


class SecurityTest(unittest.TestCase):
    def test_policy(self):
        validate_policy(POLICY)

    def test_policy_mutations(self):
        for key, value in (("audience", "*"), ("mode", "active"),
                           ("max_session_seconds", 3600), ("environment_subjects", {"qa": "*"}),
                           ("legacy_privileged_workflows", {"other.yml": ["any"]}),
                           ("candidate_oidc_workflows", {"qa-backup.yml": ["deploy"]}),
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
        self.assertTrue(inspect_workflow("ci.yml", source, ALLOWED))
        self.assertTrue(inspect_workflow("other.yml", source, ALLOWED))
        self.assertTrue(inspect_workflow("ci.yml", source.replace("deploy_dev", "checks"), ALLOWED))
        self.assertTrue(inspect_workflow("research-image-publish.yml", "permissions:\n  id-token: write", ALLOWED))
        self.assertFalse(inspect_workflow("research-image-publish.yml", "jobs:\n  publish:\n    permissions:\n      id-token: write", ALLOWED))
        self.assertTrue(inspect_workflow("research-image-publish.yml", "jobs:\n  other:\n    permissions:\n      id-token: write", ALLOWED))
        self.assertTrue(inspect_workflow("research-image-publish.yml", "permissions:\n  contents: write", ALLOWED))

    def test_retired_deployment_route_cannot_return(self):
        for reference in ("BakataGitHubDeployDevRole", "Bakata-DeployDev",
                          "/usr/local/sbin/bakata-deploy-dev", "DEPLOY_DEV_ROLE",
                          "deploy_dev"):
            with self.subTest(reference=reference):
                self.assertTrue(any("retired Dev deployment route" in issue
                    for issue in inspect_workflow("x.yml", "      - run: echo " + reference, ALLOWED)))
        self.assertFalse(inspect_workflow("x.yml", "# Bakata-DeployDev retired", ALLOWED))

    def test_ecr_publisher_does_not_grant_other_writes(self):
        name = "ecr-candidate-publish.yml"
        for permission in ("contents", "actions", "packages"):
            self.assertTrue(inspect_workflow(name, f"jobs:\n  publish:\n    permissions:\n      {permission}: write", ALLOWED))
        self.assertTrue(inspect_workflow(name, "jobs:\n  unit:\n    permissions:\n      id-token: write", ALLOWED))

    def test_candidate_oidc_grants_are_exact_and_job_scoped(self):
        for name, jobs in POLICY["candidate_oidc_workflows"].items():
            job = jobs[0]
            allowed = f"jobs:\n  {job}:\n    permissions:\n      id-token: write"
            wrong_job = "jobs:\n  unexpected:\n    permissions:\n      id-token: write"
            workflow_scope = "permissions:\n  id-token: write"
            with self.subTest(name=name):
                self.assertFalse(inspect_workflow(name, allowed, ALLOWED))
                self.assertTrue(inspect_workflow(name, wrong_job, ALLOWED))
                self.assertTrue(inspect_workflow(name, workflow_scope, ALLOWED))


if __name__ == "__main__":
    unittest.main()
