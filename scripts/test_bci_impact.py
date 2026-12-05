import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from bci_impact import SUITES, git_paths, plan_event, select


class ImpactTest(unittest.TestCase):
    def test_docs(self):
        self.assertEqual(select(["docs/checkout-colombia.md"])["suites"], ["foundation"])

    def test_theme(self):
        self.assertEqual(select(["wp-content/themes/bakata/style.css"])["suites"], ["foundation"])

    def test_browser(self):
        plan = select(["qa/package-lock.json"])
        self.assertEqual(plan["suites"], ["foundation", "research-dashboard-browser"])
        self.assertTrue(plan["qa_dependencies"])

    def test_shared_and_unknown(self):
        for path in ("scripts/bootstrap.sh", "compose.yaml", ".github/workflows/ci.yml",
                     "wp-content/plugins/bakata-core/a.php", "infra/qa/template.yml", "unknown"):
            with self.subTest(path=path):
                self.assertEqual(select([path])["suites"], list(SUITES))

    def test_invalid_or_empty(self):
        for paths in ([], ["../docs/a.md"], ["/docs/a.md"], ["docs//a.md"], ["docs/a\n.md"]):
            with self.subTest(paths=paths):
                self.assertEqual(select(paths)["suites"], list(SUITES))

    def test_mixed_and_bci(self):
        self.assertEqual(select(["docs/a.md", "compose.yaml"])["suites"], list(SUITES))
        self.assertTrue(select(["scripts/bci_impact.py"])["qa_dependencies"])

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
