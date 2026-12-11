from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".opencode" / "skills"


class SkillContractTest(unittest.TestCase):
    def skill_files(self):
        return sorted(SKILLS.glob("*/SKILL.md"))

    def test_skills_exist(self):
        names = {path.parent.name for path in self.skill_files()}
        self.assertIn("bakata-dev-toolkit", names)
        self.assertIn("bakata-sandbox", names)

    def test_frontmatter_is_discoverable(self):
        for path in self.skill_files():
            with self.subTest(path.parent.name):
                text = path.read_text(encoding="utf-8")
                match = re.match(r"^---\n(.*?)\n---\n(.+)$", text, re.S)
                self.assertIsNotNone(match, "SKILL.md needs name/description frontmatter")
                fields = {}
                for line in match.group(1).splitlines():
                    key, _, value = line.partition(":")
                    fields[key.strip()] = value.strip()
                self.assertEqual(fields.get("name"), path.parent.name)
                description = fields.get("description", "")
                self.assertTrue(description)
                self.assertLessEqual(len(description), 1024)
                self.assertTrue(match.group(2).strip(), "skill body must not be empty")

    def test_names_are_unique(self):
        names = [path.parent.name for path in self.skill_files()]
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
