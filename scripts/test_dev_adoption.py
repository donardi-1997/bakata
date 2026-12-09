import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dev_adoption


def row(**values):
    base = {"exists": True, "toolkit_files": len(dev_adoption.TOOLKIT_FILES),
            "sandboxes": [], "evidence": False}
    base.update(values)
    return base


class AdoptionLevelTest(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(dev_adoption.adoption_level(row(exists=False)), "missing-worktree")
        self.assertEqual(dev_adoption.adoption_level(row(toolkit_files=0)), "not-installed")
        self.assertEqual(dev_adoption.adoption_level(row(toolkit_files=2)), "outdated")
        self.assertEqual(dev_adoption.adoption_level(row()), "available")
        self.assertEqual(dev_adoption.adoption_level(row(sandboxes=["control"])), "active")
        self.assertEqual(dev_adoption.adoption_level(row(evidence=True)), "active")


class InspectWorktreeTest(unittest.TestCase):
    def setUp(self):
        self.patcher = mock.patch.object(dev_adoption, "_git", return_value="")
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def populate(self, root, toolkit=len(dev_adoption.TOOLKIT_FILES), sandbox=True):
        for relative in dev_adoption.TOOLKIT_FILES[:toolkit]:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# toolkit\n", encoding="utf-8")
        skill = root / ".opencode" / "skills" / "bakata-dev-toolkit" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: bakata-dev-toolkit\n---\n", encoding="utf-8")
        if sandbox:
            env = root / ".sandbox" / "control" / ".env"
            env.parent.mkdir(parents=True)
            env.write_text("A=1\n", encoding="utf-8")
            (root / ".cache" / "bakata").mkdir(parents=True)
            (root / "qa" / "reports" / "dev-toolkit").mkdir(parents=True)

    def test_full_adoption_is_active(self):
        self.populate(self.root)
        inspected = dev_adoption.inspect_worktree(self.root)
        self.assertTrue(inspected["exists"])
        self.assertEqual(inspected["toolkit_files"], len(dev_adoption.TOOLKIT_FILES))
        self.assertEqual(inspected["skills"], ["bakata-dev-toolkit"])
        self.assertEqual(inspected["sandboxes"], ["control"])
        self.assertTrue(inspected["cache"])
        self.assertTrue(inspected["evidence"])
        self.assertEqual(dev_adoption.adoption_level(inspected), "active")

    def test_partial_install_is_outdated(self):
        self.populate(self.root, toolkit=1, sandbox=False)
        inspected = dev_adoption.inspect_worktree(self.root)
        self.assertEqual(dev_adoption.adoption_level(inspected), "outdated")

    def test_missing_worktree(self):
        inspected = dev_adoption.inspect_worktree(self.root / "absent")
        self.assertFalse(inspected["exists"])
        self.assertEqual(dev_adoption.adoption_level(inspected), "missing-worktree")


class ReportTest(unittest.TestCase):
    def test_summary_and_render(self):
        rows = [row(sandboxes=["control"]), row(toolkit_files=0), row(toolkit_files=2)]
        summary = dev_adoption.summarize(rows)
        self.assertEqual(summary, {"active": 1, "not-installed": 1, "outdated": 1})
        text = dev_adoption.render({
            "worktrees": [{"path": "C:/repo/agent", "branch": "main", "behind_main": 0,
                           "skills": [], "sandboxes": [], **row(sandboxes=["control"])}],
            "summary": summary,
        })
        self.assertIn("Developer Toolkit adoption", text)
        self.assertIn("Summary:", text)
        self.assertIn("active=1", text)


if __name__ == "__main__":
    unittest.main()
