import unittest
from pathlib import Path

from security_candidate_bundle import ALL_TARGETS
from security_promotion_plan import DB, WP, CLI, RULES, inventory_by_path, plan


class PromotionPlanTests(unittest.TestCase):
    def setUp(self):
        self.prov = {"source_commit": "a"*40, "repository": "test/repo", "run_id": "1", "run_attempt": "1"}
        self.refs = {path: set(rule["original_refs"]) for path, rule in RULES.items()}
        self.index = {"schema": 1, **self.prov, "platform": "linux/amd64",
                      "status": "verified-ci-candidates-not-deployment-approved",
                      "candidates": {target: {"image_id": "sha256:"+"b"*64,
                                              "archive_sha256": "c"*64} for target in ALL_TARGETS},
                      "integration_receipt_sha256": "d"*64, "nginx_config_sha256": "e"*64,
                      "compose_override_sha256": "f"*64}

    def test_complete_coverage_never_authorizes_publication(self):
        result = plan(self.refs, self.index, self.prov)
        self.assertEqual(len(result["recipes"]), len(RULES))
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["registry_publication_authorized"])
        self.assertTrue(all(not r["promotion_authorized"] for r in result["recipes"]))
        self.assertTrue(all(e["registry_manifest_digest"] is None for r in result["recipes"]
                            for e in r["candidate_evidence"].values()))

    def test_actual_repository_recipes_are_covered(self):
        actual = inventory_by_path(Path(__file__).resolve().parents[1])
        result = plan(actual, self.index, self.prov)
        self.assertEqual(set(actual), set(RULES))
        row = next(r for r in result["recipes"] if r["path"] == "infra/mp-sandbox/compose.yaml")
        self.assertEqual(row["original_refs"], sorted([DB, WP, CLI]))
        self.assertEqual(set(row["candidate_evidence"]), {"mariadb", "wordpress-fpm", "nginx", "wordpress-cli"})
        self.assertEqual(row["mode"], "local-sandbox-architecture-migration")
        self.assertFalse(row["promotion_authorized"])
        self.assertIn("local sandbox only; never deploy to QA or PROD", row["required_checks"])

    def test_new_recipe_and_changed_pin_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "unmapped"):
            plan({**self.refs, "new/Dockerfile": {"unknown"}}, self.index, self.prov)
        self.refs["compose.yaml"].add("unknown")
        with self.assertRaisesRegex(ValueError, "references changed"):
            plan(self.refs, self.index, self.prov)

    def test_missing_candidate_and_wrong_run_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "provenance"):
            plan(self.refs, self.index, {**self.prov, "run_id": "2"})
        self.index["candidates"].pop("nginx")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            plan(self.refs, self.index, self.prov)
