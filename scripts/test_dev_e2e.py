import os
import tempfile
import unittest
from pathlib import Path

import dev_e2e
import dev_sandbox


class PlanTest(unittest.TestCase):
    def test_offline_scenarios_need_no_sandbox(self):
        intelligence = dev_e2e.plan_scenario("intelligence")
        self.assertEqual([step.kind for step in intelligence], ["node", "node"])
        customer = dev_e2e.plan_scenario("customer-service")
        self.assertEqual(customer[0].args, ["scripts/test-whatsapp-foundation.php"])
        self.assertEqual(customer[0].kind, "php")
        control = dev_e2e.plan_scenario("control-portal")
        self.assertEqual(control[0].args, ["qa/ops-control-portal.mjs"])

    def test_commercial_contracts_plan_covers_the_php_matrix(self):
        steps = dev_e2e.plan_scenario("commercial-contracts")
        scripts = [step.args[0] for step in steps]
        self.assertTrue(all(step.kind == "php-docker" for step in steps))
        for expected in ("scripts/test-webhook-receipts.php",
                         "scripts/test-inventory-preview.php",
                         "scripts/test-bcc-logistics-marketing-metrics.php",
                         "scripts/test-bcc-order-lookup.php"):
            self.assertIn(expected, scripts)

    def test_sandbox_scenarios_require_a_sandbox(self):
        for name in ("catalog", "analytics", "commerce", "account"):
            with self.subTest(name), self.assertRaises(ValueError):
                dev_e2e.plan_scenario(name)

    def test_catalog_order_matches_ci_sequence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dev_sandbox.init("control", root)
            names = [step.name for step in dev_e2e.plan_scenario("catalog", "control", root)]
        self.assertLess(names.index("empty catalog baseline"), names.index("catalog fixture"))
        self.assertLess(names.index("catalog fixture"), names.index("homepage and catalog presentation"))
        self.assertIn("footer fixture", names)

    def test_commerce_ends_with_funnel_verification(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dev_sandbox.init("control", root)
            steps = dev_e2e.plan_scenario("commerce", "control", root)
        self.assertEqual(steps[-1].kind, "funnel-verify")
        self.assertEqual(steps[-2].args, ["qa/funnel-e2e.mjs"])

    def test_account_runs_the_fixture_before_the_browser_suite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dev_sandbox.init("control", root)
            names = [step.name for step in dev_e2e.plan_scenario("account", "control", root)]
        self.assertLess(names.index("account fixture"),
                        names.index("customer account and order isolation"))

    def test_recovery_and_provider_failure_plans(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dev_sandbox.init("control", root)
            recovery = dev_e2e.plan_scenario("recovery", "control", root)
            scheduler = dev_e2e.plan_scenario("scheduler", "control", root)
            http_block = dev_e2e.plan_scenario("http-block", "control", root)
        self.assertEqual(recovery[0].kind, "wp-script")
        self.assertEqual(recovery[0].script, "scripts/recovery-hpos-rollback.sh")
        self.assertEqual(scheduler[0].kind, "wp-script")
        self.assertEqual(scheduler[0].script, "scripts/scheduler-action-probe.sh")
        self.assertEqual(http_block[0].kind, "wp-script")
        self.assertEqual(http_block[0].script, "scripts/wp-http-block-probe.sh")
        provider = dev_e2e.plan_scenario("provider-failures")
        self.assertEqual(provider[0].kind, "tool-python")
        self.assertEqual(provider[0].args, ["scripts/test-research-pair-dynamo-mutations.py"])
        release = dev_e2e.plan_scenario("release-recovery")
        self.assertEqual([step.kind for step in release], ["wsl-python", "tool-python"])
        self.assertEqual(release[0].args, ["scripts/test_bakata_prod_release_executor.py"])
        rehearsal = dev_e2e.plan_scenario("runtime-rehearsal")
        self.assertEqual(rehearsal[0].kind, "wsl-python")
        self.assertEqual(rehearsal[0].env, {"BAKATA_WP_DB_REHEARSAL": "1"})

    def test_unknown_scenario_is_rejected(self):
        with self.assertRaises(ValueError):
            dev_e2e.plan_scenario("nope")


class EnvironmentTest(unittest.TestCase):
    def test_qa_environment_points_at_the_sandbox(self):
        values = {"WP_URL": "http://localhost:19740"}
        environment = dev_e2e.qa_environment(values, "run-1")
        self.assertEqual(environment["BAKATA_QA_BASE_URL"], "http://localhost:19740/")
        self.assertEqual(environment["BAKATA_CI_FIXTURES"], "1")
        self.assertEqual(environment["BAKATA_QA_RUN_ID"], "run-1")
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH", environment)
        self.assertNotIn("BAKATA_CI_ACCOUNT_PASSWORD", environment)

    def test_offline_environment_sets_playwright_but_no_store_contract(self):
        environment = dev_e2e.qa_environment({}, "run-2")
        self.assertIn("PLAYWRIGHT_BROWSERS_PATH", environment)
        self.assertNotIn("BAKATA_CI_FIXTURES", environment)
        self.assertNotIn("BAKATA_QA_BASE_URL", environment)

    def test_to_wsl_path_maps_windows_drives(self):
        if os.name != "nt":
            self.skipTest("drive mapping only applies on Windows")
        self.assertEqual(dev_e2e.to_wsl_path(Path("C:/Users/example")),
                         "/mnt/c/Users/example")

    def test_safe_step_name_is_windows_safe(self):
        self.assertEqual(
            dev_e2e.safe_step_name("WP/MariaDB: migration \\ recovery"),
            "WP-MariaDB-migration-recovery",
        )
        self.assertEqual(dev_e2e.safe_step_name("///"), "step")

    def test_account_fixture_output_is_parsed_strictly(self):
        output = ("BAKATA_CI_OWN_ORDER=12\nBAKATA_CI_OTHER_ORDER=34\n"
                  "ignored=1\nBAKATA_CI_OWN_ORDER=not-a-number\n")
        self.assertEqual(dev_e2e.parse_account_output(output),
                         {"BAKATA_CI_OWN_ORDER": "12", "BAKATA_CI_OTHER_ORDER": "34"})

    def test_php_payload_drops_the_opening_tag_line(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = Path(temporary) / "fixture.php"
            script.write_text("<?php\n// body\necho 1;\n", encoding="utf-8")
            self.assertEqual(dev_e2e.php_eval_payload(script), "// body\necho 1;")

    def test_fonts_ready_requires_every_font(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            self.assertFalse(dev_e2e.fonts_ready(directory))
            for name in dev_e2e.FONT_FILES[:-1]:
                (directory / name).write_bytes(b"font")
            self.assertFalse(dev_e2e.fonts_ready(directory))
            (directory / dev_e2e.FONT_FILES[-1]).write_bytes(b"font")
            self.assertTrue(dev_e2e.fonts_ready(directory))


class BrowserBaseUrlContractTest(unittest.TestCase):
    SCRIPTS = (
        "homepage.mjs", "shop.mjs", "product.mjs", "cart.mjs", "account.mjs",
        "performance-seo.mjs", "analytics-privacy.mjs", "product-reload.mjs",
        "product-validation.mjs", "intelligence-admin.mjs", "checkout.mjs",
        "funnel-e2e.mjs",
    )

    def test_browser_scripts_resolve_the_base_url_from_the_environment(self):
        root = Path(__file__).resolve().parents[1]
        for name in self.SCRIPTS:
            with self.subTest(name):
                text = (root / "qa" / name).read_text(encoding="utf-8")
                self.assertIn("BAKATA_QA_BASE_URL", text)
                self.assertNotIn("new URL('http://localhost:8080/')", text)


class StepCommandTest(unittest.TestCase):
    def test_node_steps_receive_fixture_orders(self):
        context = {"run_id": "r1", "BAKATA_CI_OWN_ORDER": "7", "BAKATA_CI_OTHER_ORDER": "8"}
        step = dev_e2e.Step("account", "node", ["qa/account.mjs"])
        command, environment, _cwd = dev_e2e.step_command(
            step, "control", {"WP_URL": "http://localhost:1"}, context)
        self.assertEqual(Path(command[0]).stem.lower(), "node")
        self.assertEqual(command[1:], ["qa/account.mjs"])
        self.assertEqual(environment["BAKATA_CI_OWN_ORDER"], "7")
        self.assertEqual(environment["BAKATA_CI_OTHER_ORDER"], "8")

    def test_wp_steps_are_scoped_to_the_sandbox_project(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            values, _ = dev_sandbox.init("control", root)
            step = dev_e2e.Step("option", "wp", ["option", "get", "siteurl"])
            command, _environment, _cwd = dev_e2e.step_command(
                step, "control", values, {"run_id": "r1"}, root)
            self.assertEqual(command[command.index("--project-name") + 1],
                             values["COMPOSE_PROJECT_NAME"])
            self.assertEqual(command[-5:], ["cli", "wp", "option", "get", "siteurl"])

    def test_php_docker_is_pinned_and_read_only(self):
        step = dev_e2e.Step("php", "php-docker", ["scripts/test-order-preview.php"])
        command, environment, _cwd = dev_e2e.step_command(step, None, {}, {"run_id": "r"})
        self.assertEqual(command[:5], ["docker", "run", "--rm", "-v",
                                       f"{dev_e2e.common.ROOT}:/src:ro"])
        self.assertIn(dev_e2e.PHP_IMAGE, command)
        self.assertEqual(command[-2:], ["php", "/src/scripts/test-order-preview.php"])
        self.assertEqual(environment, {})

    def test_unknown_step_kind_is_rejected(self):
        with self.assertRaises(ValueError):
            dev_e2e.step_command(dev_e2e.Step("x", "mystery"), None, {}, {"run_id": "r"})

    def test_tool_python_uses_the_shared_venv_and_service_path(self):
        step = dev_e2e.Step("moto", "tool-python", ["scripts/test-research-pair-dynamo-mutations.py"])
        command, environment, _cwd = dev_e2e.step_command(step, None, {}, {"run_id": "r"})
        self.assertEqual(command[-1], "scripts/test-research-pair-dynamo-mutations.py")
        self.assertEqual(Path(environment["PYTHONPATH"]),
                         Path(__file__).resolve().parents[1] / "services" / "intelligence")

    def test_wp_script_is_scoped_and_passed_verbatim(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            dev_sandbox.init("control", root)
            step = dev_e2e.Step("recovery", "wp-script", script="scripts/recovery-hpos-rollback.sh")
            command, environment, _cwd = dev_e2e.step_command(
                step, "control", dev_sandbox.load("control", root), {"run_id": "r"}, root)
        self.assertEqual(command[-4:-2], ["sh", "-eu"])
        self.assertIn("RECOVERY_DRILL_OK", command[-1])
        self.assertIn("BAKATA_CI_FIXTURES=1", command)
        self.assertEqual(environment, {})
        self.assertIn("--project-name", command)


if __name__ == "__main__":
    unittest.main()
