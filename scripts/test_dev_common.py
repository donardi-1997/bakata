import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import dev_common


ROOT = Path(__file__).resolve().parents[1]
GIT = ["git", "-c", "user.name=BCI Test", "-c", "user.email=bci@example.test"]


def git(cwd, *args):
    return subprocess.run(GIT + list(args), cwd=cwd, env=dev_common.sanitized_env(),
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class SlotSizingTest(unittest.TestCase):
    def test_default_slots_follow_ram_then_cores(self):
        self.assertEqual(dev_common.default_slots(64 * dev_common.GIB, 28), 4)
        self.assertEqual(dev_common.default_slots(32 * dev_common.GIB, 28), 3)
        self.assertEqual(dev_common.default_slots(16 * dev_common.GIB, 28), 2)
        self.assertEqual(dev_common.default_slots(8 * dev_common.GIB, 28), 1)
        self.assertEqual(dev_common.default_slots(16 * dev_common.GIB, 4), 1)
        self.assertEqual(dev_common.default_slots(0, 0), 1)

    def test_machine_resources_are_readable(self):
        total, available = dev_common.memory_bytes()
        self.assertGreaterEqual(total, 0)
        self.assertGreaterEqual(available, 0)
        self.assertGreater(dev_common.disk_free_bytes(ROOT), 0)


class FormattingTest(unittest.TestCase):
    def test_human_bytes(self):
        self.assertEqual(dev_common.human_bytes(512), "512 B")
        self.assertEqual(dev_common.human_bytes(1536), "1.5 KiB")
        self.assertEqual(dev_common.human_bytes(16 * dev_common.GIB), "16.0 GiB")

    def test_env_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "nested" / ".env"
            dev_common.write_env_file(path, {"B": "2", "A": "one two"}, "fixture")
            self.assertEqual(dev_common.read_env_file(path), {"A": "one two", "B": "2"})
            self.assertTrue(path.read_text(encoding="utf-8").startswith("# fixture\n"))

    def test_write_json_is_atomic_and_sorted(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence" / "result.json"
            dev_common.write_json(path, {"b": 2, "a": 1})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1, "b": 2})
            self.assertEqual([entry.name for entry in path.parent.iterdir()], ["result.json"])

    def test_shell_exports_quote_values(self):
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            dev_common.print_env_exports({"A": "it's"}, "bash")
            dev_common.print_env_exports({"A": "it's"}, "powershell")
        output = buffer.getvalue()
        self.assertIn("export A='it'\"'\"'s'", output)
        self.assertIn("$env:A = 'it''s'", output)

    def test_sanitized_env_drops_inherited_git_overrides(self):
        base = {"PATH": "x", "GIT_DIR": "wrong", "GIT_WORK_TREE": "wrong", "KEEP": "yes"}
        cleaned = dev_common.sanitized_env(base)
        self.assertEqual(cleaned, {"PATH": "x", "KEEP": "yes"})

    def test_lock_root_honors_an_explicit_directory(self):
        with tempfile.TemporaryDirectory() as temporary, \
                mock.patch.dict(os.environ, {dev_common.LOCK_ENV: temporary}):
            self.assertEqual(dev_common.lock_root(), Path(temporary))


class CrlfReproducibilityTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.repo = Path(self.temporary.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "core.autocrlf", "false")

    def tearDown(self):
        self.temporary.cleanup()

    def commit(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-qm", "fixture")
        return path

    def test_only_lf_index_files_are_normalized(self):
        path = self.commit("scripts/example.sh", b"one\ntwo\n")
        path.write_bytes(b"one\r\ntwo\r\n")

        self.assertEqual(dev_common.tracked_crlf_files(self.repo), ["scripts/example.sh"])
        self.assertEqual(dev_common.normalize_crlf(self.repo), ["scripts/example.sh"])
        self.assertEqual(path.read_bytes(), b"one\ntwo\n")
        self.assertEqual(dev_common.tracked_crlf_files(self.repo), [])

    def test_crlf_index_is_not_rewritten(self):
        path = self.repo / "legacy.txt"
        path.write_bytes(b"one\r\ntwo\r\n")
        git(self.repo, "add", "legacy.txt")
        git(self.repo, "commit", "-qm", "crlf fixture")
        before = path.read_bytes()

        self.assertEqual(dev_common.tracked_crlf_files(self.repo), [])
        self.assertEqual(dev_common.normalize_crlf(self.repo), [])
        self.assertEqual(path.read_bytes(), before)

    def test_binary_bytes_are_never_rewritten(self):
        path = self.commit("asset.bin", b"\x00one\ntwo\n")
        path.write_bytes(b"\x00one\r\ntwo\r\n")

        self.assertEqual(dev_common.normalize_crlf(self.repo), [])
        self.assertEqual(path.read_bytes(), b"\x00one\r\ntwo\r\n")

    def test_dry_run_reports_without_writing(self):
        path = self.commit("README.md", b"text\n")
        path.write_bytes(b"text\r\n")

        self.assertEqual(dev_common.normalize_crlf(self.repo, dry_run=True), ["README.md"])
        self.assertEqual(path.read_bytes(), b"text\r\n")


class RepositoryAttributesTest(unittest.TestCase):
    def test_attributes_lock_lf_and_binary_assets(self):
        attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("* text=auto eol=lf", attributes)
        for pattern in ("*.png binary", "*.woff2 binary", "*.phar binary", "*.duckdb binary"):
            self.assertIn(pattern, attributes)

    def test_critical_artifacts_are_stored_as_lf(self):
        raw = subprocess.check_output(
            ["git", "ls-files", "--eol", "-z", "--",
             ".github/workflows/ci.yml", "docs/ci/required-step-manifest.json", "compose.yaml"],
            cwd=ROOT,
        )
        records = [row for row in raw.split(b"\0") if row]
        self.assertEqual(len(records), 3)
        for row in records:
            self.assertTrue(row.startswith(b"i/lf "), row)

    def test_workflow_digest_matches_lf_bytes(self):
        import hashlib

        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        manifest = json.loads((ROOT / "docs/ci/required-step-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(workflow.encode("utf-8")).hexdigest(),
                         manifest["ci_workflow_sha256"])


if __name__ == "__main__":
    unittest.main()
