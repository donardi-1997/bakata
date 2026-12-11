import json
import re
import unittest

from bci_parallel import (
    MANIFEST, NIGHTLY, PR_CANCEL, PR_GROUP, SERIAL_IF, SOURCE, VALIDATION_JOBS,
    validate, validate_pr_cancellation, validate_serial_control, validate_workflow_digest,
)


class ParallelTest(unittest.TestCase):
    def setUp(self):
        self.ci = SOURCE.read_text(encoding="utf-8")
        self.nightly = NIGHTLY.read_text(encoding="utf-8")
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

        self.security = (
            SOURCE.parents[1] / "workflows/security-supply-chain.yml"
        ).read_text(encoding="utf-8")

    def validate_with_security(self, ci=None, security=None, sources=None):
        if sources is None:
            sources = {
                "ci.yml": ci or self.ci,
                "security-supply-chain.yml": security or self.security,
            }
        return validate(
            ci or self.ci,
            self.nightly,
            self.manifest,
            sources,
        )

    def test_full_ci_layout_and_coverage_manifest(self):
        result = validate(self.ci, self.nightly, self.manifest)
        self.assertEqual(set(result["validation_jobs"]), VALIDATION_JOBS)
        self.assertGreaterEqual(result["required_steps"], 50)
        self.assertEqual(result["gate"], "checks (always; eight validation lanes plus fail-closed security workflow)")
        self.assertEqual(result["deployment"], "legacy Dev CD retired")

    def test_protected_checks_context_is_unique_across_workflows(self):
        self.validate_with_security()
        duplicate = (
            "name: Unrelated\n"
            "on: workflow_dispatch\n"
            "jobs:\n"
            "  checks:\n"
            "    runs-on: ubuntu-24.04\n"
            "    steps:\n"
            "      - run: true\n"
        )
        with self.assertRaisesRegex(ValueError, "must be unique"):
            self.validate_with_security(sources={
                "ci.yml": self.ci,
                "security-supply-chain.yml": self.security,
                "unrelated.yml": duplicate,
            })

        duplicate_named_job = duplicate.replace(
            "  checks:\n", "  unrelated:\n    name: checks\n", 1
        )
        with self.assertRaisesRegex(ValueError, "must be unique"):
            self.validate_with_security(sources={
                "ci.yml": self.ci,
                "security-supply-chain.yml": self.security,
                "unrelated.yml": duplicate_named_job,
            })

    def test_serial_control_replays_exact_lanes_in_a_separate_serial_chain(self):
        result = validate_serial_control(self.ci)
        self.assertEqual(
            result["serial_lanes"],
            [
                "offline_contracts", "backup_restore", "intelligence_runtime", "store_runtime",
                "browser_admin", "browser_catalog", "browser_commerce", "browser_product_account",
            ],
        )
        self.assertIn("checks remains the required PR gate", result["serial_gate"])

    def test_serial_control_rejects_step_or_dependency_drift(self):
        start = self.ci.index("  serial_offline_contracts:\n")
        end = self.ci.index("  serial_backup_restore:\n", start)
        changed = self.ci[:start] + self.ci[start:end].replace(
            "python3 scripts/bci_security.py",
            "echo 'skip security'",
            1,
        ) + self.ci[end:]
        with self.assertRaisesRegex(ValueError, "steps drifted"):
            validate_serial_control(changed)

        changed = self.ci.replace(
            "name: serial-browser-commerce-qa-${{ github.run_id }}",
            "name: browser-commerce-qa-${{ github.run_id }}",
            1,
        )
        with self.assertRaisesRegex(ValueError, "artifacts must have unique names"):
            validate_serial_control(changed)

        changed = self.ci.replace(
            "needs: [serial_offline_contracts]",
            "needs: [serial_store_runtime]",
            1,
        )
        with self.assertRaisesRegex(ValueError, "invalid dependency for serial_backup_restore"):
            validate_serial_control(changed)

    def test_serial_control_is_manual_only_and_fail_closed(self):
        changed = self.ci.replace(
            f"    if: {SERIAL_IF}",
            "    if: ${{ github.event_name == 'push' }}",
            1,
        )
        with self.assertRaisesRegex(ValueError, "must be opt-in to the manual serial request"):
            validate_serial_control(changed)

        changed = self.ci.replace(
            "needs: [serial_offline_contracts, serial_backup_restore, serial_intelligence_runtime, serial_store_runtime, serial_browser_admin, serial_browser_catalog, serial_browser_commerce, serial_browser_product_account]",
            "needs: [serial_offline_contracts, serial_backup_restore, serial_intelligence_runtime, serial_store_runtime, serial_browser_admin, serial_browser_catalog, serial_browser_commerce]",
            1,
        )
        with self.assertRaisesRegex(ValueError, "gate must evaluate all eight serial lane results"):
            validate_serial_control(changed)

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
        end = self.ci.index("      - name: Browser QA — cart quantities, coupon and removal\n", start)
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
            "needs: [offline_contracts, backup_restore, intelligence_runtime, store_runtime, browser_admin, browser_catalog, browser_commerce, browser_product_account, security_validation]",
            "needs: [offline_contracts, backup_restore, intelligence_runtime, store_runtime, browser_admin, browser_catalog, browser_commerce]",
            1,
        )
        with self.assertRaisesRegex(ValueError, "every validation and security job"):
            validate(changed, self.nightly, self.manifest)

    def test_security_workflow_is_reusable_not_path_filtered(self):
        filtered = self.security.replace(
            "  workflow_call:\n",
            "  pull_request:\n    paths: ['scripts/**']\n  workflow_call:\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "cannot be path-filtered"):
            self.validate_with_security(security=filtered)
        push_filtered = self.security.replace(
            "  workflow_call:\n",
            "  push:\n    paths: ['scripts/**']\n  workflow_call:\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "cannot be path-filtered"):
            self.validate_with_security(security=push_filtered)

    def test_security_aggregate_must_always_validate_every_security_job(self):
        changed = self.security.replace(
            "if: ${{ always() && github.event_name != 'schedule' }}",
            "if: ${{ github.event_name == 'pull_request' }}",
            1,
        )
        with self.assertRaisesRegex(ValueError, "complete fail-closed evidence gate"):
            self.validate_with_security(security=changed)

    def test_security_validation_cannot_be_conditionally_skipped(self):
        changed = self.ci.replace(
            "  security_validation:\n",
            "  security_validation:\n    if: github.event_name == 'push'\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "called unconditionally"):
            self.validate_with_security(ci=changed)

    def test_security_workflow_digest_rejects_unreviewed_scan_changes(self):
        changed = self.security.replace("trivy image --image-src docker", "trivy image --image-src docker --ignore-unfixed", 1)
        self.assertNotEqual(changed, self.security)
        with self.assertRaisesRegex(ValueError, "security workflow content changed"):
            self.validate_with_security(security=changed)

    def test_conditional_validation_job_is_rejected(self):
        changed = self.ci.replace(
            "  browser_admin:\n",
            "  browser_admin:\n    if: github.event_name == 'push'\n",
            1,
        )
        with self.assertRaisesRegex(ValueError, "must not be conditionally skipped"):
            validate(changed, self.nightly, self.manifest)

    def test_lighthouse_is_nightly_not_merge_gate(self):
        changed = self.ci
        extra = "      - name: Lighthouse diagnostic report\n        continue-on-error: true\n"
        for job_name in ("browser_commerce", "serial_browser_commerce"):
            start = changed.index(f"  {job_name}:\n")
            following = re.search(r"^  [A-Za-z0-9_-]+:\s*$", changed[start + 1:], re.M)
            end = start + 1 + following.start() if following else len(changed)
            block = changed[start:end].replace("      - name: Clean up\n", extra + "      - name: Clean up\n", 1)
            changed = changed[:start] + block + changed[end:]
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
