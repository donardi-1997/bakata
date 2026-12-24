"""Offline tests for the attestor host provisioning plan (PA-7b)."""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra" / "host-agent"))
sys.path.insert(0, str(ROOT / "scripts"))

import bakata_hostagent_package as package  # noqa: E402
import host_agent_attest_provision as prov  # noqa: E402


class PlanTests(unittest.TestCase):
    def test_exact_directories_owners_and_modes(self):
        dirs = {argv[-1]: (argv[argv.index("-m") + 1], argv[argv.index("-o") + 1])
                for argv, _u in prov.plan() if argv[0] == "install"}
        expected = {
            "/etc/bakata-attest": ("0751", "root"),
            "/var/lib/bakata/attest-inbox": ("0751", "root"),
            "/var/lib/bakata/attest-outbox": ("0751", "root"),
        }
        for service in ("verifier", "observer"):
            user = "bakata-" + service
            expected.update({
                "/etc/bakata-attest/%s" % service: ("0755", "root"),
                "/etc/bakata-attest/%s/custody" % service: ("0700", user),
                "/var/lib/bakata/attest-inbox/%s" % service: ("0755", "root"),
                "/var/lib/bakata/attest-outbox/%s" % service: ("0700", user),
            })
        for path, value in expected.items():
            self.assertEqual(dirs[path], value, path)

    def test_users_are_distinct_system_nologin_accounts(self):
        users = [(argv[-1], u) for argv, u in prov.plan()
                 if argv[0] == "useradd"]
        self.assertEqual(sorted(name for name, _ in users),
                         ["bakata-observer", "bakata-verifier"])
        for argv, _u in prov.plan():
            if argv[0] == "useradd":
                self.assertIn("--system", argv)
                self.assertIn("/usr/sbin/nologin", argv)
                self.assertIn("--no-create-home", argv)

    def test_no_secret_or_key_handling_and_no_shell(self):
        for argv, _u in prov.plan():
            self.assertIn(argv[0], {"install", "useradd"})
            text = " ".join(argv)
            for word in ("private-key", "passphrase", "registry.json",
                         "pin-sha256", "sh -c", "ssm", "aws"):
                self.assertNotIn(word, text)

    def test_service_users_never_own_config_only_custody(self):
        for argv, _u in prov.plan():
            if argv[0] == "install" and argv[-1].count("/") == 3 \
                    and argv[-1].startswith("/etc/bakata-attest/"):
                self.assertEqual(argv[argv.index("-o") + 1], "root")


class ApplyTests(unittest.TestCase):
    def test_dry_run_prints_plan_and_runs_nothing(self):
        out = io.StringIO()
        with mock.patch.object(prov.subprocess, "run") as run, \
                contextlib.redirect_stdout(out):
            self.assertEqual(prov.main([]), 0)
        run.assert_not_called()
        self.assertIn("install -d -m 0700 -o bakata-verifier", out.getvalue())

    def test_apply_refuses_without_root(self):
        with mock.patch.object(prov.os, "geteuid", create=True,
                               return_value=1000), \
                mock.patch.object(prov.os, "name", "posix"):
            with self.assertRaises(SystemExit):
                prov.apply(prov.plan(), run=mock.Mock())

    def test_apply_skips_existing_users_and_is_checked(self):
        run = mock.Mock()
        with mock.patch.object(prov.os, "geteuid", create=True,
                               return_value=0), \
                mock.patch.object(prov.os, "name", "posix"):
            prov.apply(prov.plan(), run=run,
                       user_exists=lambda name: name == "bakata-verifier")
        calls = [c.args[0] for c in run.call_args_list]
        useradds = [c[-1] for c in calls if c[0] == "useradd"]
        self.assertEqual(useradds, ["bakata-observer"])
        for call in run.call_args_list:
            self.assertTrue(call.kwargs.get("check"))


class PackagingTests(unittest.TestCase):
    def test_script_is_packageable(self):
        self.assertTrue(package._path_allowed(
            "infra/host-agent/host_agent_attest_provision.py"))


if __name__ == "__main__":
    unittest.main()
