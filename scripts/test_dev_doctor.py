import tempfile
import unittest
from pathlib import Path

import dev_doctor
from dev_doctor import Check, ToolSpec


class VersionTest(unittest.TestCase):
    def test_parse_version_ignores_prefixes_and_suffixes(self):
        self.assertEqual(dev_doctor.parse_version("git version 2.51.0.windows.1"), (2, 51, 0))
        self.assertEqual(dev_doctor.parse_version("v20.19.4"), (20, 19, 4))
        self.assertEqual(dev_doctor.parse_version("Python 3.10.6"), (3, 10, 6))
        self.assertEqual(dev_doctor.parse_version("no digits"), ())

    def test_version_at_least_pads_short_versions(self):
        self.assertTrue(dev_doctor.version_at_least((3, 10), (3, 10)))
        self.assertTrue(dev_doctor.version_at_least((3, 10, 6), (3, 10)))
        self.assertFalse(dev_doctor.version_at_least((3, 9, 9), (3, 10)))
        self.assertFalse(dev_doctor.version_at_least((), (3, 10)))
        self.assertTrue(dev_doctor.version_at_least((), ()))


class PathTest(unittest.TestCase):
    def test_entries_and_dedupe(self):
        self.assertEqual(dev_doctor.path_entries("a;;b;"), ["a", "b"])
        self.assertEqual(dev_doctor.dedupe_paths(["C:\\A", "c:\\a", "C:\\B"], windows=True),
                         ["C:\\A", "C:\\B"])
        self.assertEqual(dev_doctor.dedupe_paths(["/a", "/A"], windows=False), ["/a", "/A"])

    def test_missing_entries_is_case_insensitive_on_windows(self):
        self.assertEqual(
            dev_doctor.missing_entries(["C:\\Tools", "C:\\Other"], ["c:\\tools"], windows=True),
            ["C:\\Other"],
        )

    def test_path_audit_separates_stale_session_from_user_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            toolkit = repo / "tools" / "bin"
            toolkit.mkdir(parents=True)
            user_dir = repo / "user-bin"
            user_dir.mkdir()
            audit = dev_doctor.path_audit(
                repo, process_path="", user_path=str(user_dir), windows=False,
            )
            self.assertIn(str(user_dir), audit["stale_in_session"])
            self.assertIn(str(toolkit), audit["missing_from_user"])


class ProbeTest(unittest.TestCase):
    def runner(self, stdout):
        return lambda command, timeout=0: {
            "command": command, "returncode": 0, "stdout": stdout, "stderr": "",
        }

    def test_probe_reports_version_and_path(self):
        spec = ToolSpec("fd", minimum=(8, 0))
        check = dev_doctor.probe_tool(
            spec, lambda name: r"C:\tools\fd.exe", self.runner("fd 10.5.2"),
        )
        self.assertEqual(check.status, "ok")
        self.assertIn("10.5.2", check.detail)

    def test_probe_warns_on_old_optional_tool(self):
        spec = ToolSpec("fd", minimum=(8, 0), install="winget install fd")
        check = dev_doctor.probe_tool(spec, lambda name: "fd", self.runner("fd 7.0.0"))
        self.assertEqual(check.status, "warn")
        self.assertIn("needs >= 8.0", check.detail)

    def test_probe_fails_on_missing_required_tool(self):
        check = dev_doctor.probe_tool(ToolSpec("git", required=True, install="install git"),
                                      lambda name: None, self.runner(""))
        self.assertEqual(check.status, "fail")
        self.assertEqual(check.hint, "install git")

    def test_probe_warns_on_missing_optional_tool(self):
        check = dev_doctor.probe_tool(ToolSpec("jq"), lambda name: None, self.runner(""))
        self.assertEqual(check.status, "warn")


class SummaryTest(unittest.TestCase):
    def test_core_worktree_posix_path_fails_on_windows(self):
        check = dev_doctor.core_worktree_check("/mnt/c/Users/x/Bakata", "win32")
        self.assertEqual(check.status, "fail")
        self.assertIn("/mnt/c", check.detail)

    def test_core_worktree_windows_path_is_informational(self):
        self.assertEqual(
            dev_doctor.core_worktree_check("C:/Users/x/Bakata", "win32").status, "info")
        self.assertEqual(dev_doctor.core_worktree_check("", "win32").status, "ok")
        self.assertEqual(dev_doctor.core_worktree_check("relative/dir", "win32").status, "warn")
        self.assertEqual(dev_doctor.core_worktree_check("/home/x", "linux").status, "info")

    def test_dotgit_mnt_path_fails_on_windows_only(self):
        text = "gitdir: /mnt/c/Users/x/Bakata/.git/worktrees/agent"
        self.assertEqual(dev_doctor.dotgit_check(text, "win32").status, "fail")
        self.assertEqual(dev_doctor.dotgit_check(text, "linux").status, "ok")
        self.assertEqual(dev_doctor.dotgit_check("", "win32").status, "ok")
        self.assertEqual(
            dev_doctor.dotgit_check("gitdir: C:/repo/.git/worktrees/a", "win32").status, "ok")

    def test_summary_exit_codes(self):
        ok = [Check("a", "ok", ""), Check("b", "info", "")]
        warn = ok + [Check("c", "warn", "")]
        fail = warn + [Check("d", "fail", "")]
        self.assertEqual(dev_doctor.summarize(ok)["exit_code"], 0)
        self.assertEqual(dev_doctor.summarize(warn)["exit_code"], 0)
        self.assertEqual(dev_doctor.summarize(warn, strict=True)["exit_code"], 2)
        self.assertEqual(dev_doctor.summarize(fail, strict=True)["exit_code"], 1)

    def test_render_orders_failures_first_and_keeps_hints(self):
        text = dev_doctor.render(
            [Check("good", "ok", "fine"), Check("bad", "fail", "broken", "fix it")],
            dev_doctor.summarize([Check("bad", "fail", "broken", "fix it")]),
        )
        self.assertLess(text.index("[fail] bad"), text.index("[ok  ] good"))
        self.assertIn("-> fix it", text)

    def test_ascii_safe_survives_utf16_and_console_code_pages(self):
        raw = "U\x00b\x00u\x00n\x00t\x00u\x00 \ufffd"
        self.assertEqual(dev_doctor.ascii_safe(raw), "Ubuntu ?")


class SandboxAndImageTest(unittest.TestCase):
    def test_sandbox_ports_are_discovered_from_env_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sandbox = root / "control"
            sandbox.mkdir()
            (sandbox / ".env").write_text(
                "WP_PORT=21180\nMAILPIT_HTTP_PORT=21181\nMAILPIT_SMTP_PORT=21182\n",
                encoding="utf-8",
            )
            (root / "ignored").mkdir()
            self.assertEqual(dev_doctor.discovered_sandbox_ports(root),
                             {"control": (21180, 21181, 21182)})

    def test_unpinned_images_flags_latest_and_implicit_latest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "compose.yaml").write_text(
                "services:\n"
                "  a:\n    image: example/tool:latest\n"
                "  b:\n    image: example/other\n"
                "  c:\n    image: example/pinned:1.2.3\n"
                "  d:\n    image: example/digest@sha256:" + "a" * 64 + "\n"
                "  e:\n    image: ${DYNAMIC_IMAGE:?set}\n",
                encoding="utf-8",
            )
            findings = dev_doctor.unpinned_images(dev_doctor.compose_files(root))
            self.assertEqual([item["image"] for item in findings],
                             ["example/tool:latest", "example/other"])


if __name__ == "__main__":
    unittest.main()
