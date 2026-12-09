import ast
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
OBSERVER = ROOT / "infra/ops-control/candidate_host_observer.py"
UNIT = ROOT / "infra/ops-control/bakata-candidate-control-host.service"
LEGACY = ROOT / "infra/ops-control/host_observer.py"


class CandidateControlHostTests(unittest.TestCase):
    def test_candidate_binding_is_separate_and_avoids_legacy_credentials(self):
        tree = ast.parse(OBSERVER.read_text(encoding="utf-8"))
        values = {node.targets[0].id: ast.literal_eval(node.value)
                  for node in tree.body if isinstance(node, ast.Assign)
                  and isinstance(node.targets[0], ast.Name)
                  and node.targets[0].id in ("ROLE", "SOURCE", "KEY")}
        self.assertEqual(values["ROLE"], "arn:aws:iam::765761474007:role/bakata-candidate-control-host-evidence")
        self.assertIn("BakataProdSSMRole/mi-071156ed6317fad48", values["SOURCE"])
        self.assertEqual(values["KEY"], "observability/host/candidate.json")
        unit = UNIT.read_text(encoding="utf-8")
        self.assertIn("ProtectHome=true", unit)
        self.assertIn("AWS_EC2_METADATA_DISABLED=true", unit)
        self.assertNotIn("/root/.aws", unit)
        self.assertNotIn("/home/ubuntu/bakata", OBSERVER.read_text())
        self.assertNotIn("BakataDevSSMRole", OBSERVER.read_text())
        self.assertIn("bakata-control-host-evidence", LEGACY.read_text())

    def test_evidence_only_exposes_aggregate_candidate_state(self):
        source = OBSERVER.read_text(encoding="utf-8")
        self.assertIn('"schema": "bakata-candidate-control-host-v1"', source)
        self.assertIn('"PortBindings"] == {}', source)
        self.assertIn('row["Config"]["Labels"].get("bakata.purpose")', source)
        self.assertNotIn("customer", source.lower())
        self.assertNotIn("get_object", source)
        self.assertNotIn("DeleteObject", source)

    def test_recurrent_binding_is_exact_candidate_only(self):
        binding = json.loads((ROOT / "infra/ops-control/candidate-host-evidence-binding.json").read_text(encoding="utf-8"))
        self.assertEqual(binding["schema"], "bakata-candidate-host-evidence-binding-v1")
        self.assertEqual(binding["candidate"], "bakata-prod-2gb")
        self.assertEqual(binding["managed_node"], "mi-071156ed6317fad48")
        self.assertEqual(binding["account"], "765761474007")
        self.assertEqual(binding["region"], "us-east-1")
        self.assertEqual(binding["association"]["targets"],
                         [{"Key": "InstanceIds", "Values": [binding["managed_node"]]}])
        self.assertEqual(binding["association"]["schedule"], "rate(30 minutes)")
        self.assertEqual(binding["association"]["max_concurrency"], "1")
        self.assertEqual(binding["association"]["max_errors"], "0")
        self.assertEqual(binding["document"]["name"], "Bakata-CandidateHostEvidence")
        self.assertEqual(binding["document"]["version"], "1")
        self.assertRegex(binding["document"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(binding["source_commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(binding["source_path"], OBSERVER.relative_to(ROOT).as_posix())
        self.assertEqual(binding["source_full_ci_run"], 48205409306)
        self.assertEqual(binding["publication"]["key"], "observability/host/candidate.json")
        tree = ast.parse(OBSERVER.read_text(encoding="utf-8"))
        literals = {node.targets[0].id: ast.literal_eval(node.value)
                    for node in tree.body if isinstance(node, ast.Assign)
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id in ("ACCOUNT", "REGION", "BUCKET", "ROLE", "KEY", "SOURCE")}
        for field, name in (("role", "ROLE"), ("bucket", "BUCKET"), ("key", "KEY")):
            self.assertEqual(binding["publication"][field], literals[name])
        self.assertEqual(binding["account"], literals["ACCOUNT"])
        self.assertEqual(binding["region"], literals["REGION"])
        self.assertTrue(literals["SOURCE"].endswith("/" + binding["managed_node"]))
        self.assertFalse(binding["local_timer_required"])
        self.assertTrue(binding["remove_before_cutover"])
        self.assertFalse(binding["commercial_activation_authorized"])


if __name__ == "__main__":
    unittest.main()
