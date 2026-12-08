"""Repository-level policy contracts (not bundled into the runtime image)."""
import json
from pathlib import Path
import unittest


class PolicyDocumentsTests(unittest.TestCase):
    def test_aws_template_has_no_secret_or_iam_mutation_and_examples_unapproved(self):
        base = Path(__file__).resolve().parents[1]/"infra/research-worker"
        document = json.loads((base/"catalog-census-controller.template.json").read_text())
        role = document["Resources"]["ControllerRole"]["Properties"]
        self.assertEqual(role["RoleName"], "BakataIntelligenceCatalogCensusController")
        statements = role["Policies"][0]["PolicyDocument"]["Statement"]
        actions = [a for statement in statements for a in (statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]])]
        self.assertTrue(all(a.startswith(("rolesanywhere:", "scheduler:", "iam:PassRole")) for a in actions))
        self.assertNotIn("iam:UpdateRole", actions)
        self.assertNotIn("scheduler:UpdateSchedule", actions)
        self.assertNotIn("scheduler:CreateScheduleGroup", actions)
        pass_role = [s for s in statements if s["Action"] == "iam:PassRole"][0]
        self.assertIn("StopRole", pass_role["Resource"])
        self.assertEqual(pass_role["Condition"]["StringEquals"]["iam:PassedToService"], "scheduler.amazonaws.com")
        self.assertEqual(document["Resources"]["ControllerProfile"]["Properties"]["DurationSeconds"], 900)
        self.assertFalse(document["Resources"]["ControllerProfile"]["Properties"]["Enabled"])
        self.assertFalse(document["Resources"]["ControllerAnchor"]["Properties"]["Enabled"])
        for mode in ("initial", "maintenance"):
            data = json.loads((base/f"catalog-census-policy.{mode}.example.json").read_text())
            self.assertFalse(data["approved"])
            self.assertIsNone(data["valid_until"])
            self.assertIsNone(data["approval_ref"])
        timer = (base/"systemd/bakata-catalog-census.timer").read_text()
        self.assertIn("OnUnitInactiveSec=5min", timer)
        self.assertIn("Persistent=false", timer)
        service = (base/"systemd/bakata-catalog-census.service").read_text()
        self.assertIn("intelligence.catalog_census_runtime", service)
        self.assertIn("--close-active", service)


if __name__ == "__main__":
    unittest.main()
