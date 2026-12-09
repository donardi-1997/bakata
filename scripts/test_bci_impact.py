import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from bci_impact import SUITES, git_paths, plan_event, select


class ImpactTest(unittest.TestCase):
    def test_docs(self):
        plan = select(["docs/checkout-colombia.md"])
        self.assertEqual(plan["mode"], "affected")
        self.assertEqual(plan["modules"], ["documentation"])
        self.assertEqual(plan["suites"], ["offline_contracts"])

    def test_theme(self):
        plan = select(["wp-content/themes/bakata/style.css"])
        self.assertEqual(plan["modules"], ["theme"])
        self.assertEqual(plan["suites"], ["offline_contracts", "browser_catalog", "browser_commerce", "browser_product_account"])

    def test_browser_mapping(self):
        plan = select(["qa/checkout.mjs"])
        self.assertEqual(plan["modules"], ["browser"])
        self.assertEqual(plan["suites"], ["offline_contracts", "browser_commerce", "browser_product_account"])
        self.assertEqual(select(["qa/intelligence-admin.mjs"])["suites"],
                         ["offline_contracts", "browser_admin"])
        self.assertEqual(select(["qa/unknown.mjs"])["mode"], "full")

    def test_dependency_changes_force_full(self):
        for path in ("qa/package.json", "qa/package-lock.json"):
            with self.subTest(path=path):
                plan = select([path])
                self.assertEqual(plan["mode"], "full")
                self.assertEqual(plan["suites"], list(SUITES))
                self.assertTrue(plan["qa_dependencies"])

    def test_shared_ci_security_and_infrastructure_force_full(self):
        for path in ("scripts/bootstrap.sh", "services/intelligence/x.py", "compose.yaml",
                     ".github/workflows/ci.yml", "wp-content/plugins/bakata-core/a.php",
                     "infra/qa/template.yml", "docs/ci/security.md", "unknown"):
            with self.subTest(path=path):
                self.assertEqual(select([path])["suites"], list(SUITES))

    def test_invalid_or_empty_fail_full(self):
        for paths in ([], ["../docs/a.md"], ["/docs/a.md"], ["docs//a.md"], ["docs/a\n.md"]):
            with self.subTest(paths=paths):
                self.assertEqual(select(paths)["suites"], list(SUITES))

    def test_mixed_changes_fall_back_to_full(self):
        self.assertEqual(select(["docs/a.md", "compose.yaml"])["suites"], list(SUITES))
        self.assertEqual(select(["scripts/bci_impact.py"])["mode"], "full")

    def test_event_fallback(self):
        self.assertEqual(plan_event("workflow_dispatch", {}, ".")["suites"], list(SUITES))
        self.assertEqual(plan_event("pull_request", {}, ".")["suites"], list(SUITES))
        with patch("bci_impact.git_paths", side_effect=subprocess.TimeoutExpired("git", 30)):
            self.assertEqual(plan_event("pull_request", {"pull_request": {"base": {"sha": "a"*40},
                "head": {"sha": "b"*40}}}, ".")["suites"], list(SUITES))

    def test_real_git_rename_and_deletion(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL).decode().strip()
            git("init", "-q")
            git("config", "user.email", "fixture@example.invalid")
            git("config", "user.name", "BCI fixture")
            (root / "docs").mkdir()
            (root / "compose.yaml").write_text("synthetic")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            git("mv", "compose.yaml", "docs/a.md")
            git("commit", "-qm", "rename")
            head = git("rev-parse", "HEAD")
            paths = git_paths(base, head, root)
            self.assertEqual(set(paths), {"compose.yaml", "docs/a.md"})
            self.assertEqual(select(paths)["suites"], list(SUITES))


if __name__ == "__main__":
    unittest.main()
