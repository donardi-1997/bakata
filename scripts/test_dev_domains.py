import unittest

import dev_domains


class DomainsForPathsTest(unittest.TestCase):
    def test_python_changes_select_scripts(self):
        self.assertEqual(dev_domains.domains_for_paths(["scripts/dev_slot.py"]), ["scripts"])

    def test_php_changes_select_php(self):
        self.assertEqual(dev_domains.domains_for_paths(["wp-content/plugins/bakata-core/a.php"]),
                         ["php"])

    def test_compose_changes_select_compose(self):
        self.assertEqual(dev_domains.domains_for_paths(["compose.yaml"]), ["compose"])

    def test_workflow_changes_select_compose_and_security(self):
        self.assertEqual(
            dev_domains.domains_for_paths([".github/workflows/ci.yml"]),
            ["compose", "security"],
        )

    def test_docs_json_and_markdown_select_docs(self):
        self.assertEqual(dev_domains.domains_for_paths(["docs/ci/required-step-manifest.json"]),
                         ["docs"])
        self.assertEqual(dev_domains.domains_for_paths(["AGENTS.md"]), ["docs"])

    def test_browser_changes_select_qa(self):
        self.assertEqual(dev_domains.domains_for_paths(["qa/checkout.mjs"]), ["qa"])

    def test_unknown_or_empty_falls_back_to_scripts(self):
        self.assertEqual(dev_domains.domains_for_paths([]), ["scripts"])
        self.assertEqual(dev_domains.domains_for_paths(["mystery.bin"]), ["scripts"])

    def test_selection_keeps_domain_order_and_deduplicates(self):
        selected = dev_domains.domains_for_paths(
            ["qa/a.mjs", "compose.yaml", "scripts/x.py", "scripts/y.py"]
        )
        self.assertEqual(selected, ["scripts", "compose", "qa"])


if __name__ == "__main__":
    unittest.main()
