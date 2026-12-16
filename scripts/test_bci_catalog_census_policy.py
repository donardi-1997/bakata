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
        # Piece-3 retarget: reader targets are cut-window parameters only,
        # in inline policy and session policy; no retired ARN anywhere.
        raw_controller = (base/"catalog-census-controller.template.json").read_text()
        for retired in ("bab496f6-d084-4b2b-903a-4766c7f692f2",
                        "e4832a27-3259-44e5-a53d-92bd746fa470"):
            self.assertNotIn(retired, raw_controller)
        params = document["Parameters"]
        for name in ("ReaderAnchorArn", "ReaderProfileArn"):
            self.assertIn("AllowedPattern", params[name])
            self.assertNotIn("AllowedValues", params[name])
        by_sid = {s["Sid"]: s for s in statements}
        self.assertEqual(by_sid["ExactReaderProfile"]["Resource"], {"Ref": "ReaderProfileArn"})
        self.assertEqual(by_sid["ExactReaderAnchor"]["Resource"], {"Ref": "ReaderAnchorArn"})
        session = document["Resources"]["ControllerProfile"]["Properties"]["SessionPolicy"]
        self.assertEqual(set(session), {"Fn::Sub"})
        self.assertIn("${ReaderProfileArn}", session["Fn::Sub"])
        self.assertIn("${ReaderAnchorArn}", session["Fn::Sub"])
        self.assertNotIn("bab496f6", session["Fn::Sub"])
        self.assertNotIn("e4832a27", session["Fn::Sub"])
        timer = (base/"systemd/bakata-catalog-census.timer").read_text()
        self.assertIn("OnUnitInactiveSec=5min", timer)
        self.assertIn("Persistent=false", timer)
        service = (base/"systemd/bakata-catalog-census.service").read_text()
        self.assertIn("intelligence.catalog_census_runtime", service)
        self.assertIn("--close-active", service)


if __name__ == "__main__":
    unittest.main()
