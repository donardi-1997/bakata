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
        self.assertEqual(self.binding["document"]["hash_type"], "Sha256")
        self.assertEqual(self.binding["document"]["hash"],
                         "3b12b7af8c458c1fa5401626ef91df171439c8a40db4fae3934d78e804821cc9")
        self.assertTrue(self.binding["document"]["matches_source"])
        self.assertTrue(self.binding["dispatch_identity"]["configured"])
        self.assertTrue(self.binding["dispatch_identity"]["oidc_role"].startswith("arn:aws:iam::"))
        self.assertEqual(self.binding["activation"], "active")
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
        self.assertEqual(inventory["source_commit"],
                         "ed1de967ad1feb3edcf2519f9aefde922ae8462a")
        installed = inventory["installed_release"]
        self.assertEqual(installed["id"],
                         "ed1de967ad1feb3edcf2519f9aefde922ae8462a-"
                         "33f05c095a41b0c26b6880aef99971cbbf3dc838a2cbedb9cc2c98944d7bf810")
        self.assertEqual(installed["source_commit"], inventory["source_commit"])
        self.assertEqual(installed["state"], "succeeded")
        self.assertEqual(installed["journal"], "succeeded")
        self.assertEqual(installed["previous_source_commit"],
                         "6208fdd545bdccf118fac6d8af4f26dd0c843a66")
        roles = inventory["roles"]
        self.assertEqual(set(roles), {
            "BakataReleaseProductionDeploy", "BakataReleaseProductionExecution",
            "BakataControlProductionDispatcher", "BakataControlProductionCloseout",
            "bakata-control-receipt-publisher", "BakataProdSSMRole"})
        for name, row in roles.items():
            self.assertEqual(row["arn"], f"arn:aws:iam::765761474007:role/{name}")
            self.assertTrue(row["exists"])
        gen1 = inventory["dispatch_generation_1"]
        self.assertEqual(gen1["state"], "closed")
        self.assertEqual(gen1["correlation_id_prefix"], "83ee0868")
        self.assertEqual(gen1["command_id_prefix"], "4db9d2b9")
        role = inventory["dispatch_role"]
        self.assertTrue(role["exists"])
        self.assertTrue(role["assumption_verified"])
        self.assertTrue(role["effective_permissions_verified"])
        self.assertEqual(role["inline_policy_targets"]["state"], "applied-2026-12-15")
        self.assertIsNone(role["inline_policy_targets"]["ec2_instance"])
        self.assertTrue(inventory["host_wrapper_verified"])
        audit = inventory["host_package_audit"]
        self.assertEqual(audit["state"], "installed")
        self.assertEqual(audit["observed_on"], "2026-12-15")
        self.assertTrue(audit["package_integrity_verified"])
        self.assertFalse(audit["provenance_verified"])
        self.assertTrue(audit["effective_imports_verified"])
        self.assertTrue(audit["runtime_mounts_verified"])
        self.assertTrue(audit["dispatch_authorized"])
        self.assertTrue(inventory["workflow_connected"])
        self.assertTrue(inventory["activation_authorized"])
        self.assertTrue(self.binding["dispatch_identity"]["configured"])
        self.assertEqual(self.binding["activation"], "active")
        self.assertFalse(self.binding["commercial_activation_authorized"])

if __name__ == "__main__":
    unittest.main()
