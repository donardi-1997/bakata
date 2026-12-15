import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "scripts"))
import bakata_prod_release_executor as executor  # noqa: E402

DOCUMENT = ROOT / "infra/ssm/Bakata-Prod-Deploy.json"
BINDING = ROOT / "infra/ops-control/prod-deploy-adapter-binding.json"


class ProdDeployDocumentTests(unittest.TestCase):
    def setUp(self):
        self.document = json.loads(DOCUMENT.read_text(encoding="utf-8"))
        self.binding = json.loads(BINDING.read_text(encoding="utf-8"))

    def test_parameters_are_strict_and_interpolated(self):
        parameters = self.document["parameters"]
        self.assertEqual(set(parameters), {"Sha", "CorrelationId", "CiRun", "CiAttempt",
                                          "ArtifactId", "GithubDigest", "RunId", "RunAttempt"})
        self.assertEqual(parameters["Sha"]["allowedPattern"], "^[0-9a-f]{40}$")
        self.assertEqual(parameters["CorrelationId"]["allowedPattern"], "^[0-9a-f]{64}$")
        for name in ("CiRun", "CiAttempt", "ArtifactId", "RunId", "RunAttempt"):
            self.assertEqual(parameters[name]["allowedPattern"], "^[1-9][0-9]{0,15}$")
        self.assertEqual(parameters["GithubDigest"]["allowedPattern"], "^sha256:[a-f0-9]{64}$")
        for parameter in parameters.values():
            self.assertEqual(parameter["type"], "String")
            self.assertEqual(parameter["interpolationType"], "ENV_VAR")
            self.assertNotIn("default", parameter)
            self.assertNotIn("allowedValues", parameter)
        self.assertEqual(self.document["schemaVersion"], "2.2")
        self.assertNotIn("{{", json.dumps(self.document))

    def test_single_fixed_executable(self):
        steps = self.document["mainSteps"]
        self.assertEqual(len(steps), 1)
        step = steps[0]
        self.assertEqual(step["action"], "aws:runShellScript")
        self.assertLessEqual(int(step["inputs"]["timeoutSeconds"]), 1800)
        command = step["inputs"]["runCommand"]
        execs = [line for line in command if line.startswith("exec ")]
        self.assertEqual(execs, ['exec /usr/local/sbin/bakata-prod-release "$SSM_Sha" "$SSM_CorrelationId"'])
        joined = "\n".join(command)
        for name in ("CiRun", "CiAttempt", "ArtifactId", "GithubDigest", "RunId", "RunAttempt"):
            self.assertIn('test -n "$SSM_' + name + '"', joined)
        for forbidden in ("curl", "wget", "git ", "docker", "rm ", "bash -c", "sh -c", "eval"):
            self.assertNotIn(forbidden, joined)
        self.assertNotIn("Bakata-DeployDev", joined)
        self.assertNotIn("BakataGitHubDeployDevRole", joined)

    def test_binding_matches_executor_contract(self):
        self.assertEqual(self.binding["managed_node"], "mi-00a0a0f9c8820db5c")
        self.assertEqual(self.binding["document"]["name"], "Bakata-Prod-Deploy")
        self.assertTrue(self.binding["document"]["installed"])
        self.assertEqual(self.binding["document"]["version"], "2")
        self.assertTrue(self.binding["document"]["matches_source"])
        self.assertFalse(self.binding["dispatch_identity"]["configured"])
        self.assertTrue(self.binding["dispatch_identity"]["oidc_role"].startswith("arn:aws:iam::"))
        self.assertEqual(self.binding["activation"], "blocked")
        coordination = self.binding["coordination"]
        self.assertEqual(coordination["shared_lock"], executor.LOCK.as_posix())
        self.assertEqual(coordination["installation_marker"], executor.MARKER.as_posix())
        self.assertEqual(coordination["backup_root"], executor.BACKUP_ROOT.as_posix())
        self.assertEqual(coordination["release_root"], executor.RELEASES.as_posix())
        self.assertEqual(coordination["current_pointer"], executor.CURRENT.as_posix())
        self.assertEqual(coordination["journal"], executor.JOURNAL.as_posix())
        self.assertFalse(self.binding["commercial_activation_authorized"])

    def test_cloud_inventory_is_observation_not_authority(self):
        inventory = self.binding["cloud_inventory"]
        self.assertRegex(inventory["source_commit"], r"^[a-f0-9]{40}$")
        self.assertEqual(inventory["lightsail"]["name"], self.binding["logical_instance"])
        self.assertEqual(inventory["lightsail"]["arn"], self.binding["lightsail_arn"])
        self.assertEqual(inventory["managed_node"]["id"], self.binding["managed_node"])
        self.assertEqual(inventory["managed_node"]["role"], "BakataProdSSMRole")
        self.assertEqual(inventory["managed_node"]["ping"], "Online")
        self.assertEqual(inventory["retired_ssm_nodes"], [])
        role = inventory["dispatch_role"]
        self.assertTrue(role["exists"])
        self.assertFalse(role["assumption_verified"])
        self.assertFalse(role["effective_permissions_verified"])
        self.assertEqual(role["inline_policy_targets"]["state"], "applied-2026-12-15")
        self.assertIsNone(role["inline_policy_targets"]["ec2_instance"])
        self.assertFalse(inventory["host_wrapper_verified"])
        audit = inventory["host_package_audit"]
        self.assertEqual(audit["state"], "not-installed")
        self.assertEqual(audit["observed_on"], "2026-12-15")
        for flag in ("package_integrity_verified", "provenance_verified",
                     "effective_imports_verified", "runtime_mounts_verified",
                     "dispatch_authorized"):
            self.assertFalse(audit[flag])
        self.assertFalse(inventory["workflow_connected"])
        self.assertFalse(inventory["activation_authorized"])
        self.assertFalse(self.binding["dispatch_identity"]["configured"])
        self.assertEqual(self.binding["activation"], "blocked")
        self.assertFalse(self.binding["commercial_activation_authorized"])

if __name__ == "__main__":
    unittest.main()
