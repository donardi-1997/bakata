import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import dev_sandbox


class SandboxIdentityTest(unittest.TestCase):
    def test_ports_are_deterministic_and_distinct(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            seen = set()
            for name in ("control", "intelligence", "prod"):
                allocated = dev_sandbox.ports(name, root, port_checker=lambda port: True)
                self.assertEqual(allocated, dev_sandbox.ports(name, root, port_checker=lambda port: True))
                self.assertEqual(len(set(allocated.values())), 3)
                self.assertFalse(seen & set(allocated.values()))
                seen |= set(allocated.values())

    def test_ports_skip_occupied_blocks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            preferred = dev_sandbox.preferred_port_base(root)
            allocated = dev_sandbox.ports(
                "control", root, port_checker=lambda port: port != preferred,
            )
            self.assertNotEqual(allocated["WP_PORT"], preferred)
            self.assertGreaterEqual(allocated["WP_PORT"], preferred + 40)

    def test_names_are_strict(self):
        for bad in ("../prod", "PROD", "prod-", "x", "unknown"):
            with self.subTest(bad), self.assertRaises(ValueError):
                dev_sandbox.validate_name(bad)
        project = dev_sandbox.project("prod")
        self.assertTrue(project.startswith("bakata-sbx-"))
        self.assertTrue(project.endswith("-prod"))

    def test_worktree_instances_never_share_a_compose_project(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            one, two = Path(first), Path(second)
            self.assertNotEqual(dev_sandbox.instance_id(one), dev_sandbox.instance_id(two))
            self.assertNotEqual(dev_sandbox.project("control", one),
                                dev_sandbox.project("control", two))
            dev_sandbox.init("control", one)
            dev_sandbox.init("control", two)
            argv_one = dev_sandbox.compose_argv("control", ["ps"], root=one)
            argv_two = dev_sandbox.compose_argv("control", ["ps"], root=two)
            self.assertNotEqual(argv_one[argv_one.index("--project-name") + 1],
                                argv_two[argv_two.index("--project-name") + 1])
            self.assertNotEqual(argv_one[argv_one.index("--env-file") + 1],
                                argv_two[argv_two.index("--env-file") + 1])

    def test_relocated_credentials_cannot_target_the_original_project(self):
        import shutil
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            one, two = Path(first), Path(second)
            dev_sandbox.init("control", one)
            shutil.copytree(one / "control", two / "control")
            with self.assertRaisesRegex(ValueError, "project name"):
                dev_sandbox.load("control", two)

    def test_credentials_from_another_worktree_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "sandboxes"
            dev_sandbox.init("control", root)
            path = dev_sandbox.env_path("control", root)
            values = dev_sandbox.common.read_env_file(path)
            values["BAKATA_WORKTREE"] = str(Path(root).anchor)
            dev_sandbox.common.write_env_file(path, values)
            with self.assertRaisesRegex(ValueError, "another worktree"):
                dev_sandbox.load("control", root)


class SandboxFilesTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "sandboxes"

    def tearDown(self):
        self.temporary.cleanup()

    def test_init_is_idempotent_and_secret_free_in_metadata(self):
        values, meta = dev_sandbox.init("control", self.root)
        self.assertTrue(dev_sandbox.env_path("control", self.root).exists())
        self.assertTrue(dev_sandbox.browser_profile("control", self.root).is_dir())
        self.assertEqual(meta["project"], dev_sandbox.project("control", self.root))
        self.assertTrue(meta["url"].startswith("http://localhost:"))
        self.assertTrue(meta["local_only"])
        serialized = json.dumps(meta)
        for secret in ("WP_ADMIN_PASSWORD", "DB_PASSWORD", "DB_ROOT_PASSWORD"):
            self.assertNotIn(values[secret], serialized)

        again, meta_again = dev_sandbox.init("control", self.root)
        self.assertEqual(values, again)
        self.assertEqual(meta, meta_again)

        changed, _ = dev_sandbox.init("control", self.root, force=True)
        self.assertNotEqual(values["DB_PASSWORD"], changed["DB_PASSWORD"])

    def test_environment_contains_isolated_identities(self):
        control, _ = dev_sandbox.init("control", self.root)
        prod, _ = dev_sandbox.init("prod", self.root)
        for key in ("COMPOSE_PROJECT_NAME", "WP_PORT", "WP_URL", "DB_NAME", "DB_USER",
                    "DB_PASSWORD", "DB_ROOT_PASSWORD", "MAILPIT_HTTP_PORT",
                    "MAILPIT_SMTP_PORT", "BAKATA_BROWSER_PROFILE", "BAKATA_WORKTREE"):
            self.assertIn(key, control)
        self.assertNotEqual(control["COMPOSE_PROJECT_NAME"], prod["COMPOSE_PROJECT_NAME"])
        self.assertNotEqual(control["DB_NAME"], prod["DB_NAME"])
        self.assertNotEqual(control["WP_PORT"], prod["WP_PORT"])
        self.assertNotEqual(control["BAKATA_BROWSER_PROFILE"], prod["BAKATA_BROWSER_PROFILE"])
        self.assertNotEqual(control["DB_PASSWORD"], prod["DB_PASSWORD"])

    def test_load_rejects_missing_or_tampered_sandbox(self):
        with self.assertRaises(FileNotFoundError):
            dev_sandbox.load("prod", self.root)
        with self.assertRaises(FileNotFoundError):
            dev_sandbox.compose_argv("prod", ["down"], root=self.root)

        dev_sandbox.init("prod", self.root)
        path = dev_sandbox.env_path("prod", self.root)
        path.write_text("COMPOSE_PROJECT_NAME=bakata\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            dev_sandbox.load("prod", self.root)

    def test_compose_command_is_scoped_to_one_project(self):
        dev_sandbox.init("intelligence", self.root)
        argv = dev_sandbox.compose_argv("intelligence", ["up", "-d"], root=self.root)
        self.assertEqual(argv[:3], ["docker", "compose", "--project-name"])
        self.assertEqual(argv[3], dev_sandbox.project("intelligence", self.root))
        self.assertEqual(argv[4], "--env-file")
        self.assertIn(str(dev_sandbox.COMPOSE), argv)
        self.assertIn(str(dev_sandbox.OVERLAY), argv)
        self.assertNotIn("--profile", argv)
        mail = dev_sandbox.compose_argv("intelligence", ["up", "-d"], mail=True, root=self.root)
        self.assertEqual(mail[mail.index("--profile"):mail.index("--profile") + 2], ["--profile", "mail"])

    def test_env_exports_point_qa_at_the_sandbox(self):
        values, _ = dev_sandbox.init("prod", self.root)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            dev_sandbox.env_exports("prod", "bash", self.root)
        output = buffer.getvalue()
        self.assertIn(f"export BAKATA_QA_BASE_URL='{values['WP_URL']}/'", output)
        self.assertIn("export BAKATA_BROWSER_PROFILE=", output)
        self.assertIn(f"export MAILPIT_SMTP_URL='localhost:{values['MAILPIT_SMTP_PORT']}'", output)

    def test_list_reports_initialized_sandboxes_only(self):
        dev_sandbox.init("control", self.root)
        _, prod = dev_sandbox.init("prod", self.root)
        (self.root / "not-a-sandbox").mkdir(parents=True)
        rows = dev_sandbox.list_sandboxes(self.root)
        self.assertEqual([row["sandbox"] for row in rows], ["control", "prod"])
        self.assertEqual(rows[1]["url"], prod["url"])


class ComposePsTest(unittest.TestCase):
    ROW = {
        "Name": "bakata-sbx-control-wordpress-1",
        "Service": "wordpress",
        "State": "running",
        "Health": "healthy",
        "Publishers": [{"URL": "127.0.0.1", "PublishedPort": 18180, "TargetPort": 80}],
    }

    def test_parses_worktree_inventory(self):
        text = (
            "worktree C:/repo/main\nHEAD " + "a" * 40 + "\nbranch refs/heads/main\n\n"
            "worktree C:/repo/agent\nHEAD " + "b" * 40 + "\ndetached\n\n"
        )
        entries = dev_sandbox.parse_worktrees(text)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["branch"], "main")
        self.assertTrue(entries[1]["detached"])
        self.assertEqual(entries[1]["path"], "C:/repo/agent")

    def test_parses_array_dict_and_json_lines(self):
        for payload in (json.dumps([self.ROW]), json.dumps(self.ROW),
                        json.dumps(self.ROW) + "\n" + json.dumps(self.ROW)):
            rows = dev_sandbox.parse_ps(payload)
            self.assertTrue(rows)
            self.assertEqual(rows[0]["service"], "wordpress")
            self.assertEqual(rows[0]["health"], "healthy")
            self.assertEqual(rows[0]["ports"][0]["published"], 18180)

    def test_empty_and_invalid_payloads(self):
        self.assertEqual(dev_sandbox.parse_ps(""), [])
        self.assertEqual(dev_sandbox.parse_ps("[]"), [])
        with self.assertRaises(ValueError):
            dev_sandbox.parse_ps('"not-a-row"')


if __name__ == "__main__":
    unittest.main()
