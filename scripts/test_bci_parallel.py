import json
import unittest

from bci_parallel import (
    MANIFEST, NIGHTLY, PR_CANCEL, PR_GROUP, SERIAL_CONTROL, SOURCE, VALIDATION_JOBS,
    validate, validate_pr_cancellation, validate_serial_control,
    validate_workflow_digest,
)


class ParallelTest(unittest.TestCase):
    def setUp(self):
        self.ci = SOURCE.read_text(encoding="utf-8")
        self.serial_control = SERIAL_CONTROL.read_text(encoding="utf-8")
        self.nightly = NIGHTLY.read_text(encoding="utf-8")
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_full_ci_layout_and_coverage_manifest(self):
        result = validate(self.ci, self.nightly, self.manifest)
        self.assertEqual(set(result["validation_jobs"]), VALIDATION_JOBS)
        self.assertGreaterEqual(result["required_steps"], 50)
        self.assertEqual(result["gate"], "checks (always; exact successful needs set)")
        self.assertEqual(result["deployment"], "legacy Dev CD retired")

    def test_serial_control_replays_exact_lanes_in_a_separate_serial_chain(self):
        result = validate_serial_control(self.serial_control, self.ci)
        self.assertEqual(
            result["serial_lanes"],
            [
                "offline_contracts", "backup_restore", "store_runtime",
                "browser_admin", "browser_catalog", "browser_commerce",
            ],
        )
        self.assertIn("not a required PR check", result["serial_gate"])

    def test_serial_control_rejects_step_or_dependency_drift(self):
        changed = self.serial_control.replace(
            "python3 scripts/bci_security.py",
            "echo 'skip security'",
            1,
        )
        with self.assertRaisesRegex(ValueError, "steps drifted"):
            validate_serial_control(changed, self.ci)

        changed = self.serial_control.replace(
            "needs: [offline_contracts]",
            "needs: [store_runtime]",
            1,
        )
        with self.assertRaisesRegex(ValueError, "invalid dependency for backup_restore"):
            validate_serial_control(changed, self.ci)

    def test_serial_control_is_manual_only_and_fail_closed(self):
        changed = self.serial_control.replace(
            "permissions:\n",
            "  pull_request:\n    branches: [main]\npermissions:\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "must not run on pushes, PRs or schedules"):
            validate_serial_control(changed, self.ci)

        changed = self.serial_control.replace(
            "needs: [offline_contracts, backup_restore, store_runtime, browser_admin, browser_catalog, browser_commerce]",
            "needs: [offline_contracts, backup_restore, store_runtime, browser_admin, browser_catalog]",
            1,
        )
        with self.assertRaisesRegex(ValueError, "gate must always evaluate"):
            validate_serial_control(changed, self.ci)

    def test_missing_coverage_is_rejected(self):
        changed = self.ci.replace(
            "Browser QA — Colombian checkout before submission",
            "Browser QA — checkout renamed",
            1,
        )
        with self.assertRaisesRegex(ValueError, "required validation step missing"):
            validate(changed, self.nightly, self.manifest)

    def test_ci_workflow_digest_rejects_unreviewed_command_changes(self):
        validate_workflow_digest(self.ci, self.manifest)
        changed = self.ci.replace(
            "python3 -m unittest discover -s scripts -p 'test_bci_*.py' -v",
            "echo 'skip CI contracts'",
            1,
        )
        with self.assertRaisesRegex(ValueError, "content changed"):
            validate_workflow_digest(changed, self.manifest)

    def test_consumer_fixtures_are_regenerated_in_their_isolated_jobs(self):
        changed = self.ci.replace(
            "      - name: Capture empty-catalog homepage baseline\n",
            "      - name: Missing homepage fixture\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "regenerated in browser_catalog"):
            validate(changed, self.nightly, self.manifest)
        changed = self.ci.replace(
            "      - name: Prepare public storefront configuration\n",
            "      - name: Missing storefront configuration\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "regenerated in browser_commerce"):
            validate(changed, self.nightly, self.manifest)
        start = self.ci.index("      - name: Prepare public storefront configuration\n")
        end = self.ci.index("      - name: Prepare published shipping-policy fixture\n", start)
        changed = self.ci[:start] + self.ci[start:end].replace(
            "woocommerce_coming_soon no",
            "woocommerce_coming_soon yes",
        ) + self.ci[end:]
        with self.assertRaisesRegex(ValueError, "fixture command missing in browser_commerce"):
            validate(changed, self.nightly, self.manifest)
        changed = self.ci.replace(
            "      - name: Prepare published shipping-policy fixture\n",
            "      - name: Missing shipping-policy fixture\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "regenerated in browser_commerce"):
            validate(changed, self.nightly, self.manifest)
        start = self.ci.index("  browser_catalog:\n")
        end = self.ci.index("  browser_commerce:\n", start)
        changed = self.ci[:start] + self.ci[start:end].replace(
            "http://localhost:8080/ -o /tmp/bakata-home.html",
            "http://localhost:8080/ -o /tmp/missing-home.html",
            1,
        ) + self.ci[end:]
        with self.assertRaisesRegex(ValueError, "fixture command missing in browser_catalog"):
            validate(changed, self.nightly, self.manifest)
        start = self.ci.index("      - name: Prepare published shipping-policy fixture\n")
        end = self.ci.index("      - name: Browser QA — shop filters and pagination\n", start)
        changed = self.ci[:start] + self.ci[start:end].replace(
            "scripts/footer-fixtures-ci.php",
            "scripts/missing-fixtures-ci.php",
        ) + self.ci[end:]
        with self.assertRaisesRegex(ValueError, "fixture command missing in browser_commerce"):
            validate(changed, self.nightly, self.manifest)
        start = self.ci.index("      - name: Browser QA — cart quantities, coupon and removal\n")
        end = self.ci.index("      - name: Browser QA — Colombian checkout before submission\n", start)
        changed = self.ci[:start] + self.ci[start:end].replace(
            "scripts/cart-fixtures-ci.php",
            "scripts/missing-cart-fixtures-ci.php",
        ) + self.ci[end:]
        with self.assertRaisesRegex(ValueError, "fixture command missing in browser_commerce"):
            validate(changed, self.nightly, self.manifest)
        start = self.ci.index("      - name: Intelligence approved draft — ledger to inert WooCommerce fixture\n")
        end = self.ci.index("      - name: Intelligence Dropify — isolated read-only WooCommerce reconciliation\n", start)
        changed = self.ci[:start] + self.ci[start:end].replace(
            "scripts/fixture-bif-experiment.py --review-roundtrip",
            "scripts/fixture-bif-experiment.py",
        ) + self.ci[end:]
        with self.assertRaisesRegex(ValueError, "fixture command missing in store_runtime"):
            validate(changed, self.nightly, self.manifest)

    def test_missing_gate_dependency_is_rejected(self):
        changed = self.ci.replace(
            "needs: [offline_contracts, backup_restore, store_runtime, browser_admin, browser_catalog, browser_commerce]",
            "needs: [offline_contracts, backup_restore, store_runtime, browser_admin, browser_catalog]",
            1,
        )
        with self.assertRaisesRegex(ValueError, "every validation job"):
            validate(changed, self.nightly, self.manifest)

    def test_conditional_validation_job_is_rejected(self):
        changed = self.ci.replace(
            "  browser_admin:\n",
            "  browser_admin:\n    if: github.event_name == 'push'\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "must not be conditionally skipped"):
            validate(changed, self.nightly, self.manifest)

    def test_lighthouse_is_nightly_not_merge_gate(self):
        changed = self.ci.replace(
            "  checks:\n",
            "      - name: Lighthouse diagnostic report\n        continue-on-error: true\n  checks:\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "outside required CI"):
            validate(changed, self.nightly, self.manifest)
        changed_nightly = self.nightly.replace("Lighthouse diagnostic report", "Lighthouse renamed", 1)
        with self.assertRaisesRegex(ValueError, "must be outside required CI"):
            validate(self.ci, changed_nightly, self.manifest)

    def test_gate_requires_always_and_pr_only_cancellation(self):
        changed = self.ci.replace("if: ${{ always() }}", "if: success()", 1)
        with self.assertRaisesRegex(ValueError, "must always evaluate"):
            validate(changed, self.nightly, self.manifest)
        changed = self.ci.replace(PR_CANCEL, "cancel-in-progress: true", 1)
        with self.assertRaisesRegex(ValueError, "only obsolete pull_request validations"):
            validate(changed, self.nightly, self.manifest)

    def test_legacy_dev_deployment_must_remain_retired(self):
        changed = self.ci.replace(
            "  checks:\n",
            "  deploy_dev:\n    runs-on: ubuntu-latest\n  checks:\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "legacy Dev CD must remain retired"):
            validate(changed, self.nightly, self.manifest)

    def test_all_pr_workflows_cancel_only_superseded_runs(self):
        workflows = {
            "ci.yml": self.ci,
            "research.yml": "name: Research\nconcurrency:\n  group: research-" + PR_GROUP
            + "\n  " + PR_CANCEL + "\non:\n  pull_request:\n    branches: [main]\n"
            "jobs:\n  test:\n    runs-on: ubuntu-24.04\n",
            "nightly.yml": "name: Nightly\non:\n  schedule:\n    - cron: '0 0 * * *'\n"
            "concurrency:\n  group: nightly\n  cancel-in-progress: false\n"
            "jobs:\n  test:\n    runs-on: ubuntu-24.04\n",
        }
        self.assertEqual(validate_pr_cancellation(workflows), 2)
        with self.assertRaisesRegex(ValueError, "cancel only superseded"):
            validate_pr_cancellation({
                "bad.yml": "on:\n  pull_request:\njobs:\n  test:\n    runs-on: ubuntu-24.04\n"
            })
        with self.assertRaisesRegex(ValueError, "must not cancel"):
            validate_pr_cancellation({
                "bad.yml": "on:\n  workflow_dispatch:\nconcurrency:\n  cancel-in-progress: true\n"
                "jobs:\n  test:\n    runs-on: ubuntu-24.04\n"
            })


if __name__ == "__main__":
    unittest.main()
