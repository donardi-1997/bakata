#!/usr/bin/env python3
"""Sequencing and fail-safe tests for the A12 window runner (no ssh, no AWS)."""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import a12_window_run as run  # noqa: E402

T0 = dt.datetime(2026, 12, 19, 21, 0, tzinfo=dt.timezone.utc)


class FakeEnv:
    def __init__(self, evidence, *, mask_ok=True, dispatch="dispatched",
                 restore_failures=0):
        self.evidence = Path(evidence)
        self.clock = T0
        self.calls, self.host_scripts = [], []
        self.mask_ok, self.dispatch = mask_ok, dispatch
        self.restore_failures = restore_failures
        self.executor_row = {"state": "succeeded", "executed": True,
                             "reason": None, "receipt": {"version_id": "v"}}
        self.stop_state = "inactive"
        self.restore_output = ("ssm active=active enabled=enabled cred_present=yes\n"
                               "sha /root/.aws/credentials: OK")

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += dt.timedelta(seconds=seconds)

    def host(self, script, check=True):
        self.host_scripts.append(script)
        if script is run.MASK:
            return ("stopped_at=x\nssm active=inactive enabled=masked cred_present=no\n"
                    "neg-read bakata-poller PASS\nneg-read bakata-executor PASS"
                    if self.mask_ok else "ssm active=active enabled=enabled "
                    "cred_present=yes\nneg-read bakata-poller FAIL")
        if script is run.RESTORE:
            if self.restore_failures:
                self.restore_failures -= 1
                raise run.Stop("ssh down")
            return self.restore_output
        if "systemctl stop" in script and "is-active $u" in script:
            return "bakata-host-agent-x@sandbox.service=%s\n" % self.stop_state
        if "chronyc" in script:
            return ("System time     : 0.000001 seconds fast of NTP time\n"
                    "ssm=active\nfiles=ok\n")
        if "journalctl" in script and "executor" in script:
            return ("Dec 19 systemd[1]: Starting x\n"
                    "Dec 19 python3[1]: " + json.dumps(self.executor_row) + "\n"
                    "Dec 19 systemd[1]: x: Deactivated successfully.\n")
        if "journalctl" in script:
            return ('Dec 19 python3[2]: {"state": "ready", "sequence": 2, '
                    '"signaled": false, "rearmed": false}\n')
        return "active"

    def local(self, argv, *, interactive=False, check=True):
        if argv[0] == sys.executable and "-c" in argv:
            return "765761474007"
        if argv[0] == "aws":
            return "[]"
        self.calls.append(argv[1] if len(argv) > 1 else argv[0])
        if "dispatch-receipt" in " ".join(map(str, argv)) or \
                "bakata_ops_pull_entry" in " ".join(map(str, argv)):
            out = Path(argv[argv.index("--output") + 1])
            out.write_text(json.dumps({"state": self.dispatch}))
        return ""


class WindowRunTests(unittest.TestCase):
    def window(self, **kwargs):
        directory = tempfile.mkdtemp()
        return run.Window(FakeEnv(directory, **kwargs)), directory

    def sign(self, env, signed_at):
        def sign(request, signed):
            signed_at.append(env.clock)
            signed.write_text("{}")
        return sign

    def test_happy_path_order_and_timing(self):
        window, _ = self.window()
        times = []
        window.run(sign=self.sign(window.env, times))
        names = list(window.marks)
        self.assertEqual(names[:5], ["PREFLIGHT", "IDLE_PUBLISHED", "T_MASK",
                                     "T_MASKED", "T_ARM"])
        self.assertLess(names.index("T_ARM"), names.index("T_POLL"))
        self.assertLess(names.index("SIGNED"), names.index("T_FLOW"))
        self.assertLess(names.index("T_OBS"), names.index("T_CLOSE"))
        self.assertLess(names.index("T_CLOSE"), names.index("T_RESTORE"))
        t_mask = dt.datetime.fromisoformat(window.marks["T_MASK"])
        flow = dt.datetime.fromisoformat(window.marks["T_FLOW"])
        self.assertGreaterEqual((flow - t_mask).total_seconds(), 901)
        self.assertGreaterEqual((times[0] - t_mask).total_seconds(),
                                run.SIGN_OFFSET)

    def test_blocked_executor_outcome_stops_early_and_still_restores(self):
        window, _ = self.window()
        window.env.executor_row = {"state": "blocked", "executed": False,
                                   "reason": "claim-not-owned", "receipt": None}
        with self.assertRaises(run.Stop) as ctx:
            window.run(sign=self.sign(window.env, []))
        self.assertIn("claim-not-owned", str(ctx.exception))
        self.assertNotIn("T_SECOND", window.marks)
        self.assertIn("T_RESTORE", window.marks)

    def test_succeeded_outcome_is_recorded_with_the_receipt_flag(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        marks = [json.loads(line) for line in
                 (window.env.evidence / "marks.jsonl").read_text().splitlines()]
        obs = next(m for m in marks if m["mark"] == "T_OBS")["value"]
        self.assertEqual(obs["outcome"]["state"], "succeeded")
        self.assertTrue(obs["outcome"]["receipt"])

    def test_mask_failure_still_restores_and_never_publishes(self):
        window, _ = self.window(mask_ok=False)
        with self.assertRaises(run.Stop):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("T_RESTORE", window.marks)
        self.assertNotIn("T_FLOW", window.marks)
        self.assertNotIn("bakata_ops_pull_entry.py", window.env.calls)

    def test_failed_dispatch_restores(self):
        window, _ = self.window(dispatch="blocked")
        with self.assertRaises(run.Stop):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("T_RESTORE", window.marks)

    def test_restore_is_retried_and_failure_is_reported(self):
        window, _ = self.window(restore_failures=2)
        window.run(sign=self.sign(window.env, []))
        self.assertIn("T_RESTORE", window.marks)
        window, _ = self.window(restore_failures=9)
        window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_FAILED", window.marks)

    def test_signing_failure_restores(self):
        window, _ = self.window()

        def refuse(request, signed):
            raise run.Stop("not-confirmed")
        with self.assertRaises(run.Stop):
            window.run(sign=refuse)
        self.assertIn("T_RESTORE", window.marks)

    def test_unverified_stop_or_restore_is_not_reported_as_done(self):
        window, _ = self.window()
        window.env.stop_state = "active"
        window.run(sign=self.sign(window.env, []))
        self.assertIn("CLOSE_UNVERIFIED", window.marks)
        self.assertNotIn("T_CLOSE", window.marks)
        window, _ = self.window()
        window.env.restore_output = "ssm active=failed enabled=enabled cred_present=yes"
        window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_FAILED", window.marks)
        self.assertNotIn("T_RESTORE", window.marks)
        window, _ = self.window()
        window.env.restore_output = ("ssm active=active enabled=enabled cred_present=yes\n"
                                     "sha /root/.aws/credentials: FAILED")
        window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_FAILED", window.marks)

    def test_executor_journal_is_read_only_since_flow(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        scripts = [s for s in window.env.host_scripts if "executor@" in s and "journalctl" in s]
        self.assertTrue(scripts and all("--since" in s for s in scripts))
        self.assertTrue((window.env.evidence / "s3-versions.json").exists())

    def test_host_script_is_sent_as_lf_bytes(self):
        from unittest import mock
        env = run.Env(tempfile.mkdtemp(), "t.json")
        seen = {}

        def fake(argv, **kwargs):
            seen.update(kwargs)
            return mock.Mock(returncode=0, stdout=b"ok", stderr=b"")
        with mock.patch.object(run.subprocess, "run", fake):
            self.assertEqual(env.host("set -u\r\necho x\r\n"), "ok")
        self.assertIsInstance(seen["input"], bytes)
        self.assertNotIn(b"\r", seen["input"])
        self.assertNotIn("text", seen)

    def test_unusable_aws_session_stops_before_touching_the_host(self):
        window, _ = self.window()
        window.env.local = lambda argv, **kw: ""
        with self.assertRaises(run.Stop):
            window.run(sign=self.sign(window.env, []))
        self.assertFalse(any("systemctl stop amazon-ssm-agent" in s
                             for s in window.env.host_scripts))

    def test_credentials_are_verified_before_the_agent_rotates_them(self):
        self.assertLess(run.RESTORE.index("sha256sum -c"),
                        run.RESTORE.index("systemctl start amazon-ssm-agent"))

    def test_install_unit_is_never_started(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        for script in window.env.host_scripts:
            self.assertNotIn("systemctl start bakata-host-agent-install", script)


if __name__ == "__main__":
    unittest.main()
