"""The guides agents rely on must stay true: skills, the index of documents and the paths they name."""
import contextlib
import importlib.util
import io
from pathlib import Path
import re
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted((ROOT / ".opencode/skills").glob("*/SKILL.md"))
SECTIONS = ["Activation Contract", "Hard Rules", "Decision Gates", "Execution Steps", "Output Contract", "References"]
REPO_PATH = re.compile(r"`(?:[^`\n]* )?((?:docs|scripts|infra|qa|services|wp-content|\.github|\.opencode)/[\w./-]*\w)")


def missing_paths(text, base):
    """Paths in backticks and Markdown links that do not exist; qa/reports is written by the suites."""
    linked = [base / target for target in re.findall(r"\]\((?![a-z]+:|#)([^)#\s]+)", text)]
    return [str(p) for p in linked + [ROOT / name for name in REPO_PATH.findall(text)
                                               if not name.startswith("qa/reports")] if not p.exists()]


class GuideTests(unittest.TestCase):
    def test_skills_share_one_format_and_stay_short(self):
        self.assertTrue(SKILLS)
        for path in SKILLS:
            with self.subTest(path.parent.name):
                text = path.read_text(encoding="utf-8")
                self.assertRegex(text, r'\A---\nname: %s\ndescription: "Trigger: [^"\n]+"\n---\n' % path.parent.name)
                self.assertEqual(re.findall(r"^## (.+)$", text, re.M), SECTIONS)
                self.assertLessEqual(len(text.split()), 500)

    def test_skills_name_only_things_that_exist(self):
        names = {path.parent.name for path in SKILLS}
        for path in SKILLS:
            with self.subTest(path.parent.name):
                text = path.read_text(encoding="utf-8")
                own = [path.parent / name for name in re.findall(r"`((?:references|assets)/[\w.-]+)`", text)]
                self.assertEqual([str(p) for p in own if not p.exists()] + missing_paths(text, path.parent), [])
                self.assertEqual(set(re.findall(r"`(bakata-[\w-]+)` skill", text)) - names, set())

    def test_a_missing_path_is_noticed_also_inside_a_command(self):
        for text in ("`scripts/none.py`", "run `python scripts/none.py --help`", "[x](none.md)"):
            self.assertEqual(len(missing_paths(text, ROOT)), 1, text)
        self.assertEqual(missing_paths("`python scripts/bci.py fast` and [x](README.md)", ROOT), [])

    def test_entry_points_name_every_skill_and_only_real_paths(self):
        for name in ("AGENTS.md", "docs/README.md", "docs/production.md", "README.md"):
            with self.subTest(name):
                self.assertEqual(missing_paths((ROOT / name).read_text(encoding="utf-8"), (ROOT / name).parent), [])
        guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for path in SKILLS:
            self.assertIn("`%s`" % path.parent.name, guide)
        self.assertIn("docs/README.md", guide)
        self.assertIn("docs/production.md", guide)


SPEC = importlib.util.spec_from_file_location("ship", ROOT / ".opencode/skills/bakata-change/assets/ship.py")
ship = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ship)
HEAD, MERGED = "a" * 40, "b" * 40


class ShipTests(unittest.TestCase):
    def ship(self, *, state="OPEN", draft=False, base="main", ci="success", full="success", mergeable="MERGEABLE",
             event="pull_request", moved=False, accepted=True, manual=None,
             other_merged=False):
        self.commands, views = [], []

        def gh(*argv, **_):
            if argv[:2] == ("pr", "view"):
                asked = any(c[:3] == ["gh", "pr", "merge"] for c in self.commands)
                merged = asked and (accepted or other_merged)
                views.append(argv)
                return {"state": "MERGED" if merged else state, "isDraft": draft, "mergeable": mergeable,
                        "headRefOid": "c" * 40 if (moved and len(views) > 1) or (other_merged and asked) else HEAD,
                        "baseRefName": base, "mergeCommit": {"oid": MERGED}}
            if argv[:2] == ("run", "list"):
                sha = argv[3]
                rows = [{"databaseId": 7, "headSha": sha, "event": event if sha == HEAD else "push",
                         "status": "completed", "conclusion": ci if sha == HEAD else full}]
                if manual and sha == HEAD:
                    rows.insert(0, {**rows[0], "databaseId": 8, "event": "workflow_dispatch", "conclusion": manual})
                return rows
            return {"jobs": [{"name": "store_runtime", "url": "https://job", "conclusion": "failure"}]}

        def run(argv, **_):
            self.commands.append(argv)
            return types.SimpleNamespace(returncode=0 if accepted else 1, stdout=b"", stderr=b"blocked by rule")

        clock = iter(range(0, 10 ** 6, 600))
        with mock.patch.object(ship.time, "sleep", lambda _: None), \
                mock.patch.object(ship.time, "monotonic", lambda: next(clock)), mock.patch.object(ship, "gh", gh), mock.patch.object(ship.subprocess, "run", run), \
                mock.patch.object(ship.sys, "argv", ["ship.py", "12"]), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            try:
                ship.main()
                code = 0
            except SystemExit as error:
                code = error.code
        return code, output.getvalue()

    def test_it_merges_only_the_commit_that_ci_approved(self):
        code, output = self.ship()
        self.assertEqual(code, 0)
        self.assertEqual(self.commands, [["gh", "pr", "merge", "12", "--merge", "--match-head-commit", HEAD]])
        self.assertIn("Full CI after merging 7: green on " + MERGED, output)
        for case in ({"event": "workflow_dispatch"}, {"manual": "success"}):
            self.assertEqual(self.ship(**case)[0], 0)

    def test_it_never_merges_without_green_ci_or_an_open_pr_to_main(self):
        for case in ({"ci": "failure"}, {"ci": "cancelled"}, {"draft": True}, {"state": "CLOSED"}, {"base": "other"},
                     {"mergeable": "CONFLICTING"}, {"mergeable": "UNKNOWN"}, {"event": "schedule"}, {"moved": True}, {"manual": "failure"}):
            with self.subTest(case):
                code, output = self.ship(**case)
                self.assertEqual((code, self.commands), (2, []))
                self.assertIn("STOP", output)
        self.assertIn("store_runtime", self.ship(ci="failure")[1])

    def test_a_refused_merge_says_why_and_is_not_repeated(self):
        code, output = self.ship(accepted=False)
        self.assertEqual((code, len(self.commands)), (2, 1))
        self.assertIn("blocked by rule", output)
        self.assertEqual(self.ship(accepted=False, other_merged=True)[0], 2)  # Someone merged another commit.

    def test_a_broken_main_is_not_a_success(self):
        code, output = self.ship(full="failure")
        self.assertEqual(code, 2)
        self.assertIn("merged as " + MERGED, output)


if __name__ == "__main__":
    unittest.main()
