import ast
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


if __name__ == "__main__":
    unittest.main()
