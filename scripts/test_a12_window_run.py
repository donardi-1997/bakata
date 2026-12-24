#!/usr/bin/env python3
"""Sequencing and fail-safe tests for the A12 window runner (no ssh, no AWS)."""
import datetime as dt
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import a12_window_run as run  # noqa: E402

T0 = dt.datetime(2026, 12, 19, 21, 0, tzinfo=dt.timezone.utc)


class HostProbeTransportTests(unittest.TestCase):
    def test_only_ssh_transport_errors_are_retryable(self):
        env = run.Env(".", "unused-target")
        for outcome, error, reason in (
                (subprocess.TimeoutExpired("ssh", 15), run.a12.HostProbeTransport, "ssh-timeout"),
                (SimpleNamespace(returncode=255), run.a12.HostProbeTransport, "ssh-exit-255"),
                (SimpleNamespace(returncode=1), run.Stop, "host-probe-command-failed")):
            with self.subTest(reason=reason), mock.patch.object(
                    env, "_host_result", side_effect=[outcome]) as host:
                with self.assertRaisesRegex(error, reason):
                    env.host_bytes("probe", timeout=15)
                host.assert_called_once_with("probe", timeout=15, check=False)

    def test_host_retry_retries_only_transport_failures(self):
        env = run.Env(".", "unused-target")
        ok = SimpleNamespace(returncode=0, stdout=b"active", stderr=b"")
        with mock.patch.object(env, "_host_result", side_effect=[
                SimpleNamespace(returncode=255, stdout=b"", stderr=b""), ok]) as host:
            self.assertEqual(env.host_retry("start"), "active")
            self.assertEqual(host.call_count, 2)
        with mock.patch.object(env, "_host_result", side_effect=[
                SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom")]) as host:
            with self.assertRaisesRegex(run.Stop, "host-command-failed"):
                env.host_retry("start", timeout=5)
            self.assertEqual(host.call_count, 1)


class SsoSessionTests(unittest.TestCase):
    def home(self, config, tokens):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name)
        (home / ".aws" / "sso" / "cache").mkdir(parents=True)
        (home / ".aws" / "config").write_text(config, encoding="utf-8")
        for name, row in tokens.items():
            (home / ".aws" / "sso" / "cache" / name).write_text(
                json.dumps(row), encoding="utf-8")
        return home

    def test_sso_session_expiry_uses_only_the_matching_token(self):
        home = self.home(
            "[profile bakata]\nsso_session = bakata\n"
            "[sso-session bakata]\nsso_start_url = https://example.awsapps.com/start\n",
            {"client.json": {"startUrl": "https://other.awsapps.com/start",
                             "expiresAt": "2030-01-01T00:00:00UTC"},
             "token.json": {"startUrl": "https://example.awsapps.com/start",
                            "expiresAt": "2026-12-20T23:17:50UTC",
                            "registrationExpiresAt": "2027-03-12T13:35:34Z",
                            "refreshToken": "never-read", "clientId": "never-read",
                            "accessToken": "never-read"},
             "zulu.json": {"startUrl": "https://example.awsapps.com/start",
                           "expiresAt": "2026-12-21T01:00:00Z",
                           "registrationExpiresAt": "2027-03-12T13:35:34Z",
                           "refreshToken": "never-read", "clientId": "never-read"}})
        info = run.sso_session_info(home=home, profile="bakata")
        self.assertEqual(info["expires_at"],
                         dt.datetime(2026, 12, 21, 1, 0, tzinfo=dt.timezone.utc))
        self.assertEqual(info["registration_expires_at"],
                         dt.datetime(2027, 3, 12, 13, 35, 34, tzinfo=dt.timezone.utc))
        self.assertTrue(info["refreshable"])

    def test_profile_without_sso_has_no_session_expiry(self):
        home = self.home("[profile plain]\nregion = us-east-1\n", {})
        self.assertIsNone(run.sso_session_info(home=home, profile="plain"))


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
        self.stop_output = None
        self.restore_delay = 0
        self.restore_output = ("ssm active=active enabled=enabled cred_present=yes\n"
                                "sha /root/.aws/credentials: OK")
        self.collector_rc = 0
        self.control_ready = True
        self.timeouts = []
        self.status_polls = 0
        self.stale_polls = 0
        self.selectors_ready = True
        self.masked_at = None
        self.sampler_error = None
        self.expiry_hours = 4
        self.sso_expiry_hours = 4
        self.sso_refreshable = True
        self.sso_registration_hours = 24

    def aws_credential_expiry(self):
        return self.clock + dt.timedelta(hours=self.expiry_hours)

    def sso_session_info(self):
        if self.sso_expiry_hours is None:
            return None
        return {"expires_at": self.clock + dt.timedelta(hours=self.sso_expiry_hours),
                "registration_expires_at": (
                    None if self.sso_registration_hours is None
                    else self.clock + dt.timedelta(hours=self.sso_registration_hours)),
                "refreshable": self.sso_refreshable}

    def host_retry(self, script, *, timeout=300):
        return self.host(script, timeout=timeout)

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += dt.timedelta(seconds=seconds)

    def host(self, script, check=True, *, timeout=300):
        self.host_scripts.append(script)
        if script is run.MASK:
            self.sleep(4)
            self.masked_at = self.now() if self.mask_ok else None
            return ("stopped_at=x\nssm active=inactive enabled=masked cred_present=no\n"
                    "neg-read bakata-poller PASS\nneg-read bakata-executor PASS"
                    if self.mask_ok else "ssm active=active enabled=enabled "
                    "cred_present=yes\nneg-read bakata-poller FAIL")
        if script is run.RESTORE:
            self.sleep(self.restore_delay)
            self.calls.append(("restore-response", self.now()))
            if self.restore_failures:
                self.restore_failures -= 1
                raise run.Stop("ssh down")
            return self.restore_output
        if "systemctl stop" in script and "is-active $u" in script:
            if self.stop_output is not None:
                return self.stop_output
            return "\n".join(f"{unit.format(i=run.INSTANCE)}={self.stop_state}"
                             for unit in run.UNITS)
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

    def local_result(self, argv, timeout=None):
        self.timeouts.append((argv[-1] if argv else None, timeout))
        if "await-selectors" in argv:
            kind, rc = "selectors", 0 if self.selectors_ready else 1
        elif "get-trail-status" in argv:
            if argv != ["aws", "cloudtrail", "get-trail-status", "--name", run.a12.TRAIL,
                        "--region", run.a12.REGION, "--output", "json", "--no-cli-pager"]:
                raise AssertionError(f"invalid trail-status invocation: {argv!r}")
            kind, rc = "trail-status", 0
            self.status_polls += 1
            late = self.status_polls <= self.stale_polls
            delivered = (self.now() - dt.timedelta(days=1)) if late else self.now()
            self.calls.append((kind, self.now()))
            return SimpleNamespace(returncode=0, stdout=json.dumps(
                {"LatestDeliveryTime": delivered.isoformat()}).encode())
        else:
            kind, rc = "collector", self.collector_rc
        self.calls.append((kind, self.now()))
        return SimpleNamespace(returncode=rc, stdout=json.dumps(
            {"verdict": "FAIL" if rc else "PASS"}).encode())


class FakeSampler:
    def __init__(self, env, node):
        self.env, self.node = env, node

    def sample(self, *, running_after=None):
        self.env.calls.append(("sample", self.env.now()))
        if self.env.now() == self.env.masked_at:
            self.env.sleep(1)
        if running_after is not None and not self.env.control_ready:
            return None
        return {"host": {"unit_active": "active", "unit_enabled": "enabled",
                         "processes": 1, "ssm_connections": 1},
                "service": {"last_ping": self.env.now().isoformat(), "ping_status": "Online"}}

    def start(self, *, first_at):
        self.env.calls.append(("sampling", first_at))

    def set_count(self, counted):
        self.env.calls.append(("count", counted))

    def stop(self):
        if not any(isinstance(call, tuple) and call[0] == "sampler-stop" for call in self.env.calls):
            self.env.calls.append(("sampler-stop", self.env.now()))

    def finish(self, opened, counted, *, boundaries=()):
        if self.env.sampler_error:
            raise ValueError(self.env.sampler_error)
        return {"schema": "bakata-a12-agent-state-v1", "node": self.node, "samples": []}


class WindowRunTests(unittest.TestCase):
    def setUp(self):
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def window(self, **kwargs):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return run.Window(FakeEnv(directory.name, **kwargs),
                          sampler_factory=FakeSampler), directory.name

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
        self.assertEqual(names[:9], ["PREFLIGHT", "IDLE_PUBLISHED", "T_OPEN",
                                     "T_CONTROL_RESTART", "T_STOP", "T_MASKED",
                                     "T_MASK", "T_ARM", "T_POLL"])
        self.assertLess(names.index("T_ARM"), names.index("T_POLL"))
        self.assertLess(names.index("SIGNED"), names.index("T_FLOW"))
        self.assertLess(names.index("T_OBS"), names.index("T_CLOSE"))
        self.assertLess(names.index("T_CLOSE"), names.index("T_RESTORE"))
        t_mask = dt.datetime.fromisoformat(window.marks["T_MASK"])
        flow = dt.datetime.fromisoformat(window.marks["T_FLOW"])
        self.assertGreaterEqual((flow - t_mask).total_seconds(), 1171)
        self.assertGreaterEqual((times[0] - t_mask).total_seconds(),
                                 run.SIGN_OFFSET)

    def test_pre_window_covers_the_credential_refresh_cycle(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        opened = dt.datetime.fromisoformat(window.marks["T_OPEN"])
        masked = dt.datetime.fromisoformat(window.marks["T_MASK"])
        self.assertGreater((masked - opened).total_seconds(), 1800)
        self.assertGreater(run.MIN_LEAD_SECONDS, 1800)
        self.assertGreaterEqual(run.LEAD_SECONDS, run.MIN_LEAD_SECONDS)

    def test_mask_refuses_a_preexisting_held_credential(self):
        self.assertIn('held-exists', run.MASK)
        self.assertLess(run.MASK.index('held-exists'), run.MASK.index('systemctl stop'))

    def test_post_wait_covers_the_refresh_cycle_and_delivery(self):
        self.assertGreaterEqual(run.POST_SECONDS, 2040)
        self.assertGreaterEqual(run.DELIVERY_WAIT, 2100)

    def test_t_mask_keeps_a_quiet_margin_after_the_agent_stopped(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        masked = dt.datetime.fromisoformat(window.marks["T_MASK"])
        self.assertGreaterEqual((masked - window.env.masked_at).total_seconds(),
                                run.QUIET_SECONDS)

    def test_preflight_records_the_signature_time_and_anchor_deadline(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        log = window.log.read_text(encoding="utf-8")
        self.assertIn("sign_at_utc", log)
        self.assertIn("anchor_deadline", log)

    def test_anchor_expiry_margin_stops_before_opening(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        anchor = Path(directory.name) / "anchor.json"
        trust = Path(directory.name) / "trust.json"
        anchor.write_text(json.dumps({"anchored_at": int(T0.timestamp()) - 86400}),
                          encoding="utf-8")
        trust.write_text(json.dumps({"max_anchor_age": 86400}), encoding="utf-8")
        window, _ = self.window()
        with mock.patch.dict(run.args_state,
                            {"anchor": str(anchor), "trust": str(trust)}):
            with self.assertRaisesRegex(run.Stop, "anchor-expiry-margin"):
                window.run(sign=self.sign(window.env, []))
        self.assertNotIn("T_OPEN", window.marks)

    def test_expiring_cli_session_stops_before_opening(self):
        window, _ = self.window()
        window.env.sso_expiry_hours = None
        window.env.expiry_hours = 0.5
        with self.assertRaisesRegex(run.Stop, "aws-session-expiring"):
            window.run(sign=self.sign(window.env, []))
        self.assertNotIn("T_OPEN", window.marks)

    def test_expiring_sso_without_refresh_stops_before_opening(self):
        window, _ = self.window()
        window.env.sso_expiry_hours = 1
        window.env.sso_refreshable = False
        with self.assertRaisesRegex(run.Stop, "aws-session-expiring"):
            window.run(sign=self.sign(window.env, []))
        self.assertNotIn("T_OPEN", window.marks)

    def test_short_lived_sso_token_with_refresh_does_not_stop(self):
        window, _ = self.window()
        window.env.sso_expiry_hours = 1
        window.env.sso_refreshable = True
        window.run(sign=self.sign(window.env, []))
        self.assertIn("T_OPEN", window.marks)

    def test_expiring_sso_registration_stops_before_opening(self):
        window, _ = self.window()
        window.env.sso_registration_hours = 1
        with self.assertRaisesRegex(run.Stop, "aws-session-expiring"):
            window.run(sign=self.sign(window.env, []))
        self.assertNotIn("T_OPEN", window.marks)

    def test_selector_wait_allows_the_collector_timeout(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        self.assertIn(("1800", 1810), window.env.timeouts)

    def test_restore_reports_unverified_when_checksum_cannot_be_reproved(self):
        window, _ = self.window()
        window.env.restore_output = "ssm active=active enabled=enabled cred_present=yes"
        with self.assertRaisesRegex(run.Stop, "close-or-restore-unverified"):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_UNVERIFIED", window.marks)
        self.assertNotIn("T_RESTORE", window.marks)
        restores = [call for call in window.env.calls
                    if isinstance(call, tuple) and call[0] == "restore-response"]
        self.assertEqual(len(restores), 1)

    def test_a12_evidence_runs_after_verified_restore_and_frozen_count(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        env = window.env
        marks = {key: dt.datetime.fromisoformat(value) for key, value in window.marks.items()}
        self.assertTrue(any(call[0] == "sample" and env.masked_at <= call[1] <= marks["T_MASK"]
                            for call in env.calls if isinstance(call, tuple)))
        self.assertGreater(marks["T_MASK"], env.masked_at)
        self.assertGreaterEqual(marks["T_MASK"] - marks["T_STOP"], dt.timedelta(seconds=5))
        self.assertLessEqual(marks["T_MASK"] - marks["T_STOP"], dt.timedelta(seconds=300))
        self.assertLess(env.calls.index(("selectors", T0)),
                        env.calls.index(("sample", marks["T_OPEN"])))
        self.assertGreaterEqual(marks["T_COUNT"] - marks["T_CLOSE"],
                                dt.timedelta(seconds=900))
        self.assertGreaterEqual(marks["T_COUNT"] - marks["T_RESTORE"],
                                dt.timedelta(seconds=1800))
        self.assertLess(env.calls.index(("count", marks["T_COUNT"])),
                        env.calls.index(("sampler-stop", marks["T_COUNT"])))
        collect_at = marks["T_COUNT"] + dt.timedelta(seconds=run.DELIVERY_GRACE)
        self.assertEqual(env.calls[-2:], [("trail-status", collect_at), ("collector", collect_at)])
        for name in ("scope.json", "instrument.json", "agent-state.json",
                     "cloudtrail-trail-status.json", "a12-6-result.json"):
            self.assertIsInstance(json.loads((env.evidence / name).read_bytes()), dict)
        self.assertIn("A12_6", marks)

    def test_waits_for_trail_delivery_past_the_frozen_count(self):
        window, _ = self.window()
        window.env.stale_polls = 3
        window.run(sign=self.sign(window.env, []))
        count = dt.datetime.fromisoformat(window.marks["T_COUNT"])
        polls = json.loads((window.env.evidence / "cloudtrail-delivery-polls.json").read_bytes())
        self.assertEqual(len(polls), 4)
        self.assertEqual(dt.datetime.fromisoformat(window.marks["T_COUNT"]), count)
        self.assertEqual(window.env.calls[-1][0], "collector")

    def test_silent_trail_stops_waiting_and_lets_the_collector_decide(self):
        window, _ = self.window()
        window.env.stale_polls = 10 ** 6
        window.run(sign=self.sign(window.env, []))
        polls = json.loads((window.env.evidence / "cloudtrail-delivery-polls.json").read_bytes())
        self.assertLessEqual(len(polls), (run.DELIVERY_WAIT // 60) + 2)
        self.assertEqual(window.env.calls[-1][0], "collector")

    def test_t_open_is_floored_to_the_whole_second(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        self.assertEqual(dt.datetime.fromisoformat(window.marks["T_OPEN"]).microsecond, 0)

    def test_t_restore_is_when_the_restore_began(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        restored = dt.datetime.fromisoformat(window.marks["T_RESTORE"])
        closed = dt.datetime.fromisoformat(window.marks["T_CLOSE"])
        self.assertEqual(restored.microsecond, 0)
        self.assertGreater(restored, closed)
        self.assertLessEqual(restored, closed + dt.timedelta(seconds=1))

    def test_control_failure_never_masks(self):
        window, _ = self.window()
        window.env.control_ready = False
        with self.assertRaisesRegex(run.Stop, "control-restart"):
            window.run(sign=self.sign(window.env, []))
        self.assertNotIn(run.MASK, window.env.host_scripts)
        self.assertNotIn("T_MASK", window.marks)

    def test_control_failure_recovers_ssm_before_giving_up(self):
        window, _ = self.window()
        window.env.control_ready = False
        with self.assertRaises(run.Stop):
            window.run(sign=self.sign(window.env, []))
        recover = [s for s in window.env.host_scripts
                   if "systemctl start amazon-ssm-agent" in s and s is not run.RESTORE]
        self.assertTrue(recover, "no best-effort SSM start after a failed control restart")
        self.assertIn("unmask amazon-ssm-agent", recover[-1])
        self.assertIn("CONTROL_RECOVERY", window.marks)
        self.assertNotIn("T_MASK", window.marks)

    def test_collector_and_local_calls_have_timeouts(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        collector = [t for arg, t in window.env.timeouts if arg == "--agent-state" or t]
        self.assertTrue(any(t is not None and t >= 2400 for t in collector))
        self.assertGreaterEqual(run.COLLECTOR_TIMEOUT, 2400)
        self.assertEqual(run.LOCAL_TIMEOUT, 600)

    def test_unsettled_selectors_never_open(self):
        window, _ = self.window()
        window.env.selectors_ready = False
        with self.assertRaisesRegex(run.Stop, "selectors"):
            window.run(sign=self.sign(window.env, []))
        self.assertNotIn(run.MASK, window.env.host_scripts)
        self.assertNotIn("T_OPEN", window.marks)

    def test_collector_failure_is_marked_and_preserves_exit_code(self):
        window, _ = self.window()
        window.env.collector_rc = 1
        with self.assertRaises(run.Stop) as caught:
            window.run(sign=self.sign(window.env, []))
        self.assertEqual(caught.exception.exit_code, 1)
        self.assertLess(window.marks["T_RESTORE"], window.marks["A12_6"])
        row = json.loads(window.log.read_bytes().splitlines()[-1])
        self.assertEqual((row["mark"], row["value"]["verdict"]), ("A12_6", "FAIL"))

    def test_sampler_failure_cannot_skip_restore_or_run_collector(self):
        window, _ = self.window()
        window.env.sampler_error = "probe-failures: 1"
        with self.assertRaisesRegex(run.Stop, "a12-sampler: probe-failures: 1"):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("T_RESTORE", window.marks)
        self.assertIn("T_COUNT", window.marks)
        self.assertFalse((window.env.evidence / "a12-6-result.json").exists())
        row = json.loads(window.log.read_bytes().splitlines()[-1])
        self.assertEqual((row["mark"], row["value"]["verdict"]), ("A12_6", "FAIL"))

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
        with self.assertRaisesRegex(run.Stop, "unverified"):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_FAILED", window.marks)

    def test_signing_failure_restores(self):
        window, _ = self.window()

        def refuse(request, signed):
            raise run.Stop("not-confirmed")
        with self.assertRaises(run.Stop):
            window.run(sign=refuse)
        self.assertIn("T_RESTORE", window.marks)

    def test_close_log_write_failure_does_not_prevent_restore(self):
        window, _ = self.window()
        mark = window.mark

        def failing_mark(name, *args, **kwargs):
            if name == "T_CLOSE":
                raise OSError("disk unavailable")
            return mark(name, *args, **kwargs)

        with mock.patch.object(window, "mark", side_effect=failing_mark):
            with self.assertRaises(OSError):
                window.run(sign=self.sign(window.env, []))
        self.assertIn(run.RESTORE, window.env.host_scripts)
        self.assertFalse((window.env.evidence / "a12-6-result.json").exists())

    def test_close_requires_every_unit_to_be_explicitly_inactive(self):
        for output in (
                f"{run.UNITS[0].format(i=run.INSTANCE)}=inactive",
                "\n".join(f"{unit.format(i=run.INSTANCE)}=failed" for unit in run.UNITS)):
            with self.subTest(output=output):
                window, _ = self.window()
                window.env.stop_output = output
                with self.assertRaisesRegex(run.Stop, "unverified"):
                    window.run(sign=self.sign(window.env, []))
                self.assertIn("CLOSE_UNVERIFIED", window.marks)
                self.assertNotIn("T_CLOSE", window.marks)
                self.assertIn(run.RESTORE, window.env.host_scripts)

    def test_missing_checksum_does_not_certify_restore(self):
        window, _ = self.window()
        window.env.restore_output = "ssm active=active enabled=enabled cred_present=yes"
        with self.assertRaisesRegex(run.Stop, "unverified"):
            window.run(sign=self.sign(window.env, []))
        self.assertNotIn("T_RESTORE", window.marks)
        self.assertIn("RESTORE_UNVERIFIED", window.marks)

    def test_post_dwell_starts_when_restore_is_verified(self):
        window, _ = self.window(restore_failures=2)
        window.env.restore_delay = 300
        window.run(sign=self.sign(window.env, []))
        healthy = [at for kind, at in (call for call in window.env.calls
                                      if isinstance(call, tuple))
                   if kind == "restore-response"][-1]
        counted = dt.datetime.fromisoformat(window.marks["T_COUNT"])
        self.assertEqual(counted - healthy, dt.timedelta(seconds=window.post_seconds))
        self.assertEqual(dt.datetime.fromisoformat(window.marks["T_RESTORE_VERIFIED"]), healthy)

    def test_unverified_stop_or_restore_is_not_reported_as_done(self):
        window, _ = self.window()
        window.env.stop_state = "active"
        with self.assertRaisesRegex(run.Stop, "unverified"):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("CLOSE_UNVERIFIED", window.marks)
        self.assertNotIn("T_CLOSE", window.marks)
        window, _ = self.window()
        window.env.restore_output = "ssm active=failed enabled=enabled cred_present=yes"
        with self.assertRaisesRegex(run.Stop, "unverified"):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_FAILED", window.marks)
        self.assertNotIn("T_RESTORE", window.marks)
        window, _ = self.window()
        window.env.restore_output = ("ssm active=active enabled=enabled cred_present=yes\n"
                                     "sha /root/.aws/credentials: FAILED")
        with self.assertRaisesRegex(run.Stop, "unverified"):
            window.run(sign=self.sign(window.env, []))
        self.assertIn("RESTORE_UNVERIFIED", window.marks)
        self.assertNotIn("T_RESTORE", window.marks)
        self.assertNotIn("RESTORE_FAILED", window.marks)

    def test_executor_journal_is_read_only_since_flow(self):
        window, _ = self.window()
        window.run(sign=self.sign(window.env, []))
        scripts = [s for s in window.env.host_scripts if "executor@" in s and "journalctl" in s]
        self.assertTrue(scripts and all("--since" in s for s in scripts))
        self.assertTrue((window.env.evidence / "s3-versions.json").exists())

    def test_describe_node_uses_bounded_sdk_read_without_context_manager(self):
        env = run.Env("evidence", "target")
        env.aws_credentials = mock.Mock(return_value={"AWS_ACCESS_KEY_ID": "fixture",
                                                     "AWS_SECRET_ACCESS_KEY": "fixture",
                                                     "AWS_SESSION_TOKEN": "fixture"})
        response = {"ResponseMetadata": {"RequestId": "fixture"}}
        describe = mock.Mock(return_value=response)
        close = mock.Mock()
        client = mock.Mock(return_value=SimpleNamespace(
            describe_instance_information=describe, close=close))
        config = mock.Mock()
        modules = {"boto3": SimpleNamespace(client=client),
                   "botocore": SimpleNamespace(),
                   "botocore.config": SimpleNamespace(Config=config)}
        with mock.patch.dict(sys.modules, modules):
            self.assertIs(env.describe_node(run.a12.NODE), response)
        env.aws_credentials.assert_called_once_with(timeout=10)
        config.assert_called_once_with(connect_timeout=5, read_timeout=5,
                                       retries={"total_max_attempts": 1})
        describe.assert_called_once_with(InstanceInformationFilterList=[
            {"key": "InstanceIds", "valueSet": [run.a12.NODE]}])
        close.assert_called_once_with()

    def test_host_script_is_sent_as_lf_bytes(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = run.Env(directory.name, "t.json")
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


class StageSegmentEnv(FakeEnv):
    """Fake all process and host calls, including the owner prompt."""

    def __init__(self, evidence, target):
        super().__init__(evidence)
        self.target = target
        self.events = []
        self.commands = []
        self.fail_dispatch = None
        self.missing_receipt = None
        self.wrong_outcome_id = None
        self.wrong_outcome_sequence = None
        self.receipt_missing_id = None
        self.receipt_wrong_id = None
        self.stage_active = "active"
        self.stage_stop_state = "inactive"
        self.signal_unit = f"bakata-host-agent-signal@{run.INSTANCE}.path"
        self.poller_unit = f"bakata-host-agent-poller@{run.INSTANCE}.service"
        self.stage_signal_stop_state = "inactive"
        self.signal_restart_state = "active"
        self.poller_restart_state = "active"
        self.stage_outcomes = []
        self.stage_poll_times = []
        self.stage_rows = []
        self.failed_unit = None
        self.interrupt = None
        self.deliveries = []

    def local(self, argv, *, interactive=False, check=True):
        self.commands.append(argv)

        def arg(name):
            return argv[argv.index(name) + 1]

        script = argv[1]
        if script in ("scripts/a12_observe_prepare.py", "scripts/a12_stage_prepare.py"):
            if argv[2] == "request":
                if script == "scripts/a12_stage_prepare.py":
                    operation = json.loads(Path(arg("--identity")).read_bytes())
                else:
                    before, sequence = arg("--not-before"), int(arg("--sequence"))
                    operation = {"sequence": sequence, "not_before": before,
                                 "operation_id": hashlib.sha256(
                                     f"a12-observe|{before}|{sequence}".encode()).hexdigest()}
                Path(arg("--output")).write_text(json.dumps({"operation": operation}))
                return ""
            if argv[2] == "bundle":
                Path(arg("--output")).write_bytes(Path(arg("--signed")).read_bytes())
                return ""
        if script == "scripts/bakata_ops_pull_entry.py":
            kind = arg("--operation") if "--operation" in argv else "observe"
            operation = json.loads(Path(arg("--bundle")).read_bytes())
            sequence = operation["sequence"]
            self.events.append(("dispatch", kind, sequence, self.now()))
            self.deliveries.append(operation)
            receipt = dict(operation, state="dispatched")
            if sequence == self.fail_dispatch:
                receipt = {"state": "reconciliation-required", "reason": "lost-cas"}
            if sequence == self.receipt_missing_id:
                receipt.pop("operation_id", None)
            if sequence == self.receipt_wrong_id:
                receipt["operation_id"] = "unrelated-operation"
            Path(arg("--output")).write_text(json.dumps(receipt))
            return ""
        return super().local(argv, interactive=interactive, check=check)

    def sign(self, request, signed):
        operation = json.loads(request.read_bytes())["operation"]
        sequence = operation["sequence"]
        if sequence == self.interrupt:
            raise KeyboardInterrupt
        self.events.append(("sign", sequence, self.now()))
        signed.write_text(json.dumps(operation))

    def host(self, script, check=True, *, timeout=300):
        stop_line = (
            f"systemctl stop {self.signal_unit} {self.poller_unit} 2>&1")
        if stop_line in script.splitlines():
            self.events.append(("stage-poller-stop", len(self.deliveries)))
            self.host_scripts.append(script)
            return (f"{self.signal_unit}={self.stage_signal_stop_state}\n"
                    f"{self.poller_unit}=inactive")
        if script.startswith(f"systemctl start {self.signal_unit} "):
            self.events.append(("signal-restart", len(self.deliveries)))
            self.host_scripts.append(script)
            return self.signal_restart_state
        if self.deliveries and script.startswith(f"systemctl start {self.poller_unit}"):
            self.events.append(("poller-restart", len(self.deliveries)))
            self.host_scripts.append(script)
            return f"{self.signal_restart_state}\n{self.poller_restart_state}"
        if "systemctl start bakata-host-agent-stage@" in script:
            self.events.append(("stage-start", len(self.deliveries)))
            self.host_scripts.append(script)
            return self.stage_active
        stage_unit = f"bakata-host-agent-stage@{run.INSTANCE}.service"
        if script == run.STOP % {"units": stage_unit}:
            self.events.append(("stage-stop", len(self.deliveries)))
            self.host_scripts.append(script)
            return f"{stage_unit}={self.stage_stop_state}"
        journal = "journalctl" in script
        stage = "bakata-host-agent-stage@" in script
        if journal and (stage or "bakata-host-agent-executor@" in script) and self.deliveries:
            self.host_scripts.append(script)
            operation = self.deliveries[-1]
            sequence = operation["sequence"]
            self.events.append(("await", "stage" if stage else "observe", sequence))
            prior = dict(self.deliveries[0], state="succeeded", executed=True,
                         receipt={"version_id": "prior"})
            row = dict(operation, state="succeeded", executed=True,
                       receipt=None if self.missing_receipt == sequence else {"version_id": "v"})
            if stage:
                poll = len(self.stage_poll_times)
                self.stage_poll_times.append(self.now())
                if self.stage_outcomes:
                    row.update(self.stage_outcomes[min(poll, len(self.stage_outcomes) - 1)])
            if self.wrong_outcome_id == sequence:
                row["operation_id"] = "unrelated-operation"
            if self.wrong_outcome_sequence == sequence:
                row["sequence"] = 999
            terminal = ("Failed with result 'exit-code'.\n" if self.failed_unit == sequence
                        else "Deactivated successfully.\n")
            rows = json.dumps(row) + "\n"
            if stage and self.stage_outcomes:
                if not self.stage_rows or self.stage_rows[-1] != rows:
                    self.stage_rows.append(rows)
                rows = "".join(self.stage_rows)
            return ((json.dumps(prior) + "\nDeactivated successfully.\n" if sequence != 23 else "") +
                    rows + (terminal if not stage or self.failed_unit == sequence else ""))
        return super().host(script, check=check, timeout=timeout)


class StageSegmentTests(unittest.TestCase):
    def setUp(self):
        from a12_observe_prepare import hp

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.evidence = self.root / "evidence"
        self.target = self.root / "target.json"
        self.env = StageSegmentEnv(self.evidence, self.target)
        self.argv = ["--custody", "fake-custody", "--public", "fake-public",
                     "--evidence", str(self.evidence), "--target-file", str(self.target),
                     "--base-sequence", "22"]
        for name in ("owner-keys", "trust", "anchor", "previous-anchor"):
            path = self.root / (name + ".json")
            path.write_bytes(b"{}\n")
            self.argv.extend(("--" + name, str(path)))
        self.owner_sub = "84f1d5a7-d472-4230-9057-255c7c20ea22"
        self.config = self.root / "stage.json"
        self.config_fields = {
            "plan": "plan.json", "fixture": "fixture.json", "auxiliary": "fonts",
            "staging_pins": "pins.json", "migration_policy": "policy.json",
            "executor_package": "executor.json",
        }
        self.config.write_text(json.dumps(self.config_fields))
        self.authorization = hp.center.PROD_AUTHORIZATION
        self.stdout, self.stderr = io.StringIO(), io.StringIO()

    def main(self, *, enabled=True):
        import a12_observe_prepare as observe

        def window(env, **kwargs):
            return real_window(env, sampler_factory=FakeSampler, **kwargs)

        real_window = run.Window
        self.argv += ["--stage-segment-config", str(self.config)] if enabled else []
        with (mock.patch.object(run, "Env", return_value=self.env) as env_factory,
              mock.patch.object(run, "Window", side_effect=window),
              mock.patch.object(run, "interactive_sign", return_value=self.env.sign),
              mock.patch.object(observe, "derive_owner_sub",
                                return_value=self.owner_sub) as self.derive,
              mock.patch.dict(run.args_state, clear=True),
              mock.patch.object(run.subprocess, "run", side_effect=AssertionError("real process")),
              redirect_stdout(self.stdout), redirect_stderr(self.stderr)):
            rc = run.main(self.argv)
        if self.evidence.exists():
            env_factory.assert_called_once_with(self.evidence, self.target)
        return rc

    def marks(self):
        return {row["mark"]: row for row in map(
            json.loads, (self.evidence / "marks.jsonl").read_text().splitlines())}

    def dispatches(self):
        return [event[1:3] for event in self.env.events if event[0] == "dispatch"]

    def assert_stop_output(self, marks, reason):
        self.assertEqual(marks["STOP"]["value"], reason)
        self.assertEqual(self.stdout.getvalue().splitlines()[-1],
                         f"{marks['STOP']['at']} STOP {reason}")

    def test_disabled_flag_preserves_the_single_observe_evidence_and_route(self):
        self.assertEqual(self.main(enabled=False), 0)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23)])
        self.assertEqual([event[1] for event in self.env.events if event[0] == "sign"], [23])
        self.assertTrue({"SIGNED", "DISPATCH", "T_OBS", "T_SECOND"} <= self.marks().keys())
        self.assertNotIn("OBS1_SIGNED", self.marks())
        self.assertTrue((self.evidence / "request.json").is_file())
        self.assertTrue((self.evidence / "dispatch-receipt.json").is_file())
        self.assertFalse(any("a12_stage_prepare" in cmd[1] for cmd in self.env.commands))
        self.derive.assert_not_called()

    def test_opt_in_signs_and_dispatches_each_operation_after_flow(self):
        self.assertEqual(self.main(), 0, self.stdout.getvalue().splitlines()[-3:])
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24), ("observe", 25)])
        self.assertEqual([(event[0], event[1] if event[0] == "sign" else event[2])
                          for event in self.env.events if event[0] in ("sign", "dispatch")],
                         [(verb, seq) for seq in (23, 24, 25) for verb in ("sign", "dispatch")])
        self.assertIn(("stage-start", 2), self.env.events)
        self.assertIn(("await", "stage", 24), self.env.events)
        self.assertIn(("stage-stop", 2), self.env.events)
        marks = self.marks()
        times = {name: dt.datetime.fromisoformat(row["at"]) for name, row in marks.items()}
        self.assertEqual((times["T_FLOW"] - times["T_MASK"]).total_seconds(), run.FLOW_OFFSET)
        self.assertEqual(times["T_COUNT"], max(times["T_CLOSE"] + dt.timedelta(seconds=960),
                                              times["T_RESTORE_VERIFIED"] +
                                              dt.timedelta(seconds=run.POST_SECONDS)))
        self.assertTrue(all(event[2] >= times["T_FLOW"]
                            for event in self.env.events if event[0] == "sign"))
        for label, operation in zip(("OBS1", "STAGE", "OBS2"), self.env.deliveries):
            for suffix in ("SIGNED", "DISPATCH", "OUTCOME"):
                value = marks[f"{label}_{suffix}"]["value"]
                self.assertEqual((value["sequence"], value["operation_id"]),
                                 (operation["sequence"], operation["operation_id"]))
            self.assertEqual(marks[f"{label}_DISPATCH"]["value"]["state"], "dispatched")
            self.assertTrue(marks[f"{label}_OUTCOME"]["value"]["outcome"]["receipt"])

        stage = self.env.deliveries[1]
        seed = hashlib.sha256(f"a12-stage|{stage['not_before']}|24".encode())
        self.assertEqual(stage["operation_id"], seed.hexdigest())
        self.assertEqual(stage["nonce"], hashlib.sha256(seed.digest()).hexdigest())
        self.assertEqual(stage["host_epoch"], 1)
        self.assertEqual(stage["owner_sub"], self.owner_sub)
        self.assertEqual(stage["authorization"], self.authorization)
        self.assertEqual(stage["approved_at"], stage["not_before"])
        self.assertEqual(dt.datetime.fromisoformat(stage["claim_before"]) -
                         dt.datetime.fromisoformat(stage["not_before"]),
                         dt.timedelta(minutes=14, seconds=30))
        self.derive.assert_called_once_with(b"{}\n")
        prep = [cmd for cmd in self.env.commands if cmd[1] == "scripts/a12_stage_prepare.py"]
        self.assertEqual([cmd[2] for cmd in prep], ["request", "bundle"])
        for command in prep:
            for field, path in self.config_fields.items():
                option = "--" + ("pins" if field == "staging_pins" else field.replace("_", "-"))
                self.assertEqual(command[command.index(option) + 1], str(self.root / path))
        dispatch = next(cmd for cmd in self.env.commands if "--operation" in cmd)
        self.assertEqual(dispatch[dispatch.index("--owner-sub") + 1], self.owner_sub)
        self.assertEqual(dispatch[dispatch.index("--plan") + 1], str(self.root / "plan.json"))

    def test_stage_poller_is_stopped_before_publication_and_restarted_after_obs2_dispatch(self):
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.stderr.getvalue(), "")
        events = self.env.events
        stage_dispatch = next(event for event in events if event[:3] == ("dispatch", "stage", 24))
        obs2_dispatch = next(event for event in events if event[:3] == ("dispatch", "observe", 25))
        ordered = [("stage-poller-stop", 1), stage_dispatch, ("stage-start", 2),
                   ("stage-stop", 2), obs2_dispatch, ("signal-restart", 3),
                   ("poller-restart", 3), ("await", "observe", 25)]
        self.assertEqual([event for event in events if event in ordered], ordered)
        signal, poller = self.env.signal_unit, self.env.poller_unit
        scripts = self.env.host_scripts
        stop = next(i for i, script in enumerate(scripts)
                    if f"systemctl stop {signal} {poller} 2>&1" in script.splitlines())
        start = next(i for i, script in enumerate(scripts)
                     if script.startswith(f"systemctl start {run.STAGE_UNIT}"))
        path = next(i for i, script in enumerate(scripts)
                    if script.startswith(f"systemctl start {signal} && "))
        poll = next(i for i, script in enumerate(scripts) if i > path and
                    script.startswith(f"systemctl start {poller}"))
        self.assertLess(stop, start)
        self.assertIn(f"systemctl is-active {signal}", scripts[path])
        self.assertIn(f"systemctl is-active {signal} {poller}", scripts[poll])
        names = list(self.marks())
        ordered_marks = ["OBS1_OUTCOME", "STAGE_POLLER_STOPPED", "STAGE_DISPATCH",
                         "STAGE_OUTCOME", "OBS2_DISPATCH", "STAGE_POLLER_RESTARTED", "OBS2_OUTCOME"]
        self.assertEqual([name for name in names if name in ordered_marks], ordered_marks)

    def test_retryable_stage_outcome_then_success_records_receipt_and_dispatches_obs2(self):
        self.env.stage_outcomes = [
            {"state": "busy", "reason": "guard-busy", "executed": False, "receipt": None},
            {"state": "succeeded", "reason": None, "executed": True, "receipt": {"version_id": "v"}},
        ]
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24), ("observe", 25)])
        self.assertEqual(len(self.env.stage_poll_times), 2)
        self.assertEqual(self.marks()["STAGE_OUTCOME"]["value"]["outcome"],
                         {"state": "succeeded", "reason": None, "executed": True,
                          "receipt": True, "sequence": 24})
        journal = (self.evidence / "stage-journal.txt").read_text()
        self.assertIn('"reason": "guard-busy"', journal)

    def test_retryable_stage_outcome_exhausts_the_existing_deadline(self):
        self.env.stage_outcomes = [
            {"state": "busy", "reason": "guard-busy", "executed": False, "receipt": None},
        ]
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        polls = self.env.stage_poll_times
        self.assertEqual([(at - polls[0]).total_seconds() for at in polls],
                         list(range(0, run.CLAIM_WAIT, 10)))
        marks = self.marks()
        self.assert_stop_output(marks, "stage-outcome: executor-outcome-timeout")
        self.assertFalse(marks["STAGE_OUTCOME"]["value"]["executor_finished_after_flow"])
        self.assertEqual(marks["STAGE_OUTCOME"]["value"]["outcome"]["reason"], "guard-busy")
        self.assertIn("T_RESTORE_VERIFIED", marks)
        self.assertNotIn("STAGE_POLLER_RESTARTED", marks)

    def test_unverified_stage_poller_stop_prevents_stage_publication(self):
        self.env.stage_signal_stop_state = "active"
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23)])
        marks = self.marks()
        self.assert_stop_output(marks, "stage-poller-stop: stage-poller-stop-unverified")
        self.assertNotIn("STAGE_POLLER_STOPPED", marks)
        self.assertNotIn(("stage-start", 2), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_obs2_dispatch_identity_is_checked_before_restart(self):
        self.env.receipt_wrong_id = 25
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24), ("observe", 25)])
        marks = self.marks()
        self.assert_stop_output(marks, "obs2-dispatch: dispatch-identity-mismatch")
        self.assertNotIn(("signal-restart", 3), self.env.events)
        self.assertNotIn(("await", "observe", 25), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_failed_restart_reports_unknown_only_after_poller_start_was_attempted(self):
        for attempted in (False, True):
            with self.subTest(attempted=attempted):
                self.setUp()
                if attempted:
                    self.env.poller_restart_state = "failed"
                else:
                    self.env.signal_restart_state = "failed"
                self.assertEqual(self.main(), 2)
                self.assertEqual(self.stderr.getvalue(), "")
                self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24), ("observe", 25)])
                self.assertNotIn(("await", "observe", 25), self.env.events)
                self.assertEqual(("poller-restart", 3) in self.env.events, attempted)
                marks = self.marks()
                self.assertNotIn("STAGE_POLLER_RESTARTED", marks)
                self.assertIn("T_CLOSE", marks)
                self.assertIn("T_RESTORE_VERIFIED", marks)
                reason = "obs2-consumption-unknown" if attempted else "stage-poller-restart-unverified"
                self.assert_stop_output(marks, f"obs2-poller-restart: {reason}")
                failure = marks["STAGE_POLLER_RESTART_FAILED"]["value"]
                self.assertEqual(failure["operation_id"], self.env.deliveries[-1]["operation_id"])
                self.assertEqual(failure["sequence"], 25)
                self.assertEqual(failure["poller_start_attempted"], attempted)
                if attempted:
                    self.assertEqual(failure["consumption"], "UNKNOWN")
                    self.assertEqual(failure["action"], "Reconcile OBS2 before the next idle publish.")
                else:
                    self.assertNotIn("consumption", failure)
                    self.assertNotIn("action", failure)

    def test_nonretryable_stage_outcome_does_not_advance_the_segment(self):
        for row, reason in (
                ({"state": "blocked", "reason": "guard-unavailable", "executed": False,
                  "receipt": None}, "executor-outcome-blocked-guard-unavailable"),
                ({"state": "blocked", "reason": "stage-timeout", "executed": False,
                  "receipt": {"version_id": "blocked"}}, "executor-outcome-blocked-stage-timeout"),
                ({"executed": False}, "executor-receipt-unverified"),
                ({"receipt": None}, "executor-receipt-unverified")):
            with self.subTest(row=row):
                self.setUp()
                self.env.stage_outcomes = [row]
                self.assertEqual(self.main(), 2)
                self.assertEqual(self.stderr.getvalue(), "")
                self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
                self.assertEqual(len(self.env.stage_poll_times), 1)
                marks = self.marks()
                self.assert_stop_output(marks, f"stage-outcome: {reason}")
                self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_failed_stage_unit_does_not_advance_even_with_a_receipt(self):
        self.env.failed_unit = 24
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        marks = self.marks()
        self.assert_stop_output(marks, "stage-outcome: executor-unit-failed")
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_missing_first_receipt_stops_before_second_dispatch_and_restores(self):
        self.env.missing_receipt = 23
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23)])
        self.assertEqual(self.marks()["STOP"]["value"], "obs1-outcome: executor-receipt-unverified")
        self.assertIn("T_RESTORE_VERIFIED", self.marks())
        self.assertNotIn("T_COUNT", self.marks())

    def test_second_dispatch_failure_stops_before_third_and_restores(self):
        self.env.fail_dispatch = 24
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        self.assertEqual(self.marks()["STOP"]["value"], "stage-dispatch: dispatch-reconciliation-required")
        self.assertIn("T_RESTORE_VERIFIED", self.marks())
        self.assertNotIn("T_COUNT", self.marks())
        self.assertFalse(any(event[0] == "stage-start" for event in self.env.events))

    def test_failed_observe_unit_does_not_advance_even_with_a_receipt(self):
        self.env.failed_unit = 23
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23)])
        self.assertEqual(self.marks()["STOP"]["value"], "obs1-outcome: executor-unit-failed")
        self.assertIn("T_RESTORE_VERIFIED", self.marks())

    def test_stale_or_unrelated_outcome_cannot_unblock_third_operation(self):
        self.env.wrong_outcome_id = 24
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        self.assertEqual(self.marks()["STOP"]["value"],
                         "stage-outcome: executor-outcome-None-no-structured-outcome")
        self.assertIn("T_RESTORE_VERIFIED", self.marks())

    def test_right_operation_id_with_wrong_sequence_cannot_unblock_third_operation(self):
        self.env.wrong_outcome_sequence = 24
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        self.assertEqual(self.marks()["STOP"]["value"],
                         "stage-outcome: executor-outcome-None-no-structured-outcome")
        rows = [json.loads(line) for line in
                (self.evidence / "stage-journal.txt").read_text().splitlines()
                if line.startswith("{")]
        stage = self.env.deliveries[1]
        row = next(r for r in rows if r["operation_id"] == stage["operation_id"])
        self.assertEqual((row["sequence"], row["state"]), (999, "succeeded"))
        self.assertIn("T_RESTORE_VERIFIED", self.marks())
        self.assertNotIn("T_COUNT", self.marks())

    def test_dispatch_receipt_without_the_operation_identity_never_starts_the_stage_unit(self):
        for variant, knob in (("missing", "receipt_missing_id"),
                              ("different", "receipt_wrong_id")):
            with self.subTest(variant=variant):
                # Each variant needs its own window, evidence directory and argv.
                self.setUp()
                setattr(self.env, knob, 24)
                self.assertEqual(self.main(), 2)
                self.assertEqual(self.stderr.getvalue(), "")
                self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
                self.assertEqual(self.marks()["STOP"]["value"],
                                 "stage-dispatch: dispatch-identity-mismatch")
                receipt = json.loads(
                    (self.evidence / "stage-dispatch-receipt.json").read_text())
                self.assertNotEqual(receipt.get("operation_id"),
                                    self.env.deliveries[1]["operation_id"])
                self.assertFalse(any(event[0] == "stage-start" for event in self.env.events))
                self.assertIn("T_RESTORE_VERIFIED", self.marks())
                self.assertNotIn("T_COUNT", self.marks())

    def test_stage_unit_that_does_not_report_active_blocks_the_second_observe(self):
        self.env.stage_active = "activating"
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        self.assertEqual(self.marks()["STOP"]["value"], "stage-start: stage-unit-not-active")
        self.assertIn(("stage-start", 2), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", self.marks())
        self.assertNotIn("T_COUNT", self.marks())

    def test_unverified_stage_unit_stop_blocks_the_second_observe(self):
        self.env.stage_stop_state = "active"
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        self.assertEqual(self.marks()["STOP"]["value"],
                         "stage-stop: stage-unit-stop-unverified")
        self.assertIn(("stage-stop", 2), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", self.marks())
        self.assertNotIn("T_COUNT", self.marks())

    def test_interrupt_between_operations_still_marks_restore(self):
        self.env.interrupt = 24
        with self.assertRaises(KeyboardInterrupt):
            self.main()
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23)])
        marks = self.marks()
        self.assertTrue({"OBS1_OUTCOME", "T_CLOSE", "T_RESTORE", "T_RESTORE_VERIFIED"} <= marks.keys())
        self.assertEqual(marks["A12_6"]["value"], {"verdict": "FAIL", "reason": "KeyboardInterrupt"})
        self.assertNotIn("T_COUNT", marks)

    def test_preflight_receives_the_anchor_and_trust_paths(self):
        # The expiry margin is only checked when main() hands the paths over;
        # obs25 recorded anchor_deadline null, so the check was silently off.
        self.root.joinpath("anchor.json").write_text(
            json.dumps({"anchored_at": int(T0.timestamp())}))
        self.root.joinpath("trust.json").write_text(json.dumps({"max_anchor_age": 10 ** 9}))
        self.assertEqual(self.main(), 0)
        self.assertIsNotNone(self.marks()["PREFLIGHT"]["value"]["anchor_deadline"])

    def test_invalid_config_is_rejected_before_any_window_side_effect(self):
        self.config.write_text("{}")
        with self.assertRaises(SystemExit) as exc:
            self.main()
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertTrue(self.stderr.getvalue().endswith(
            "error: --stage-segment-config: expected six non-empty stage input paths\n"))
        self.assertFalse(self.evidence.exists())
        self.assertEqual(self.env.events, [])
        self.assertEqual(self.env.commands, [])


class InstallSegmentEnv(StageSegmentEnv):
    """Adds the install preparation scripts, grant signing and the install unit."""

    def __init__(self, evidence, target):
        super().__init__(evidence, target)
        self.install_unit = f"bakata-host-agent-install@{run.INSTANCE}.service"
        self.fail_grant_role = None
        self.install_failed = False
        self.install_stop_state = "inactive"
        self.install_start_state = "activating"
        self.install_row = {}
        self.install_pending_polls = 0
        self.grant_instructions = 2
        self.fail_grant_payload = False
        self.install_journal_override = None
        self.broker_state = "active"

    def local(self, argv, *, interactive=False, check=True):
        script = argv[1]

        def arg(name):
            return argv[argv.index(name) + 1]

        if script == "scripts/a12_install_request.py":
            self.commands.append(argv)
            if "--emit-owner-act" in argv:
                document = {"authorization": "act", "claim_before": "later"}
            else:
                identity = json.loads(Path(arg("--identity")).read_bytes())
                claim_before = (dt.datetime.fromisoformat(identity["not_before"])
                                + dt.timedelta(minutes=14, seconds=30)).isoformat()
                document = {"operation": dict(identity, type="release.install",
                                              claim_before=claim_before)}
            Path(arg("--output")).write_text(json.dumps(document))
            return ""
        if script == "scripts/sandbox_grant_prepare.py":
            self.commands.append(argv)
            self.events.append(("grant-payload", len(self.deliveries)))
            if self.fail_grant_payload:
                raise subprocess.CalledProcessError(2, argv)
            Path(arg("--output")).write_text(json.dumps({"payload": True}))
            return "\n".join(json.dumps([
                "owner_sign_approval.py", "--payload", arg("--output"), "--role", role,
                "--purpose", "sandbox-first-install-" + role, "--signer-id", role + "-id"])
                for role in ("owner", "verifier")[:self.grant_instructions]) + "\n"
        if script == "scripts/owner_sign_approval.py":
            self.commands.append(argv)
            role = arg("--role")
            assert interactive
            if role == self.fail_grant_role:
                raise subprocess.CalledProcessError(1, argv)
            self.events.append(("grant-sign", role, len(self.deliveries)))
            Path(arg("--output")).write_text(json.dumps({"role": role}))
            return ""
        if script == "scripts/a12_install_prepare.py":
            self.commands.append(argv)
            operation = json.loads(Path(arg("--request")).read_bytes())["operation"]
            grant = json.loads(Path(arg("--grant")).read_bytes())
            Path(arg("--output")).write_text(json.dumps(dict(operation, **grant)))
            return ""
        return super().local(argv, interactive=interactive, check=check)

    def host(self, script, check=True, *, timeout=300):
        if script.startswith("systemctl start bakata-host-agent-sts-broker.socket"):
            self.events.append(("broker-start", len(self.deliveries)))
            self.host_scripts.append(script)
            return self.broker_state
        if script.startswith(f"systemctl start --no-block {self.install_unit}"):
            self.events.append(("install-start", len(self.deliveries)))
            self.host_scripts.append(script)
            return self.install_start_state
        if script == run.STOP % {"units": self.install_unit}:
            self.events.append(("install-stop", len(self.deliveries)))
            self.host_scripts.append(script)
            return f"{self.install_unit}={self.install_stop_state}"
        if "journalctl" in script and self.install_unit in script and self.deliveries:
            self.host_scripts.append(script)
            operation = self.deliveries[-1]
            if "--since" in script:
                self.events.append(("await", "install", operation["sequence"]))
            if self.install_journal_override is not None and "--since" not in script:
                return self.install_journal_override
            if self.install_pending_polls:
                self.install_pending_polls -= 1
                return json.dumps({"pending": True}) + "\n"
            row = dict(operation, state="succeeded", executed=True,
                       receipt={"version_id": "v"})
            row.update(self.install_row)
            return json.dumps(row) + "\n" + (
                "Failed with result 'exit-code'.\n" if self.install_failed
                else "Deactivated successfully.\n")
        return super().host(script, check=check, timeout=timeout)


class InstallSegmentTests(unittest.TestCase):
    main = StageSegmentTests.main
    marks = StageSegmentTests.marks
    dispatches = StageSegmentTests.dispatches
    assert_stop_output = StageSegmentTests.assert_stop_output

    def setUp(self):
        StageSegmentTests.setUp(self)
        self.env = InstallSegmentEnv(self.evidence, self.target)
        (self.root / "latch.json").write_text(json.dumps({"row": {}}))
        (self.root / "pins-install.json").write_text(json.dumps({"latch_generation": 1}))
        self.install_config = self.root / "install.json"
        self.install_config.write_text(json.dumps({
            "latch": "latch.json", "install_pins": "pins-install.json",
            "intake_version_id": "intake-version",
            "verifier_custody": "verifier-custody"}))
        self.argv += ["--install-segment-config", str(self.install_config)]

    def assert_no_install_effect(self, marks):
        self.assertNotIn(("install-start", 3), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", marks)
        self.assertNotIn("T_COUNT", marks)

    def test_install_follows_stage_without_a_second_observe(self):
        self.assertEqual(self.main(), 0, self.stdout.getvalue().splitlines()[-3:])
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24), ("install", 25)])
        events = self.env.events
        ordered = [("stage-stop", 2), ("grant-payload", 2), ("grant-sign", "owner", 2),
                   ("grant-sign", "verifier", 2)]
        self.assertEqual([e for e in events if e in ordered], ordered)
        position = {e[:3] if e[0] == "dispatch" else e: i for i, e in enumerate(events)}
        install = next(i for i, e in enumerate(events) if e[:3] == ("dispatch", "install", 25))
        self.assertLess(position[("grant-sign", "verifier", 2)], install)
        self.assertLess(install, position[("install-start", 3)])
        # The broker comes up before the dispatch freezes the lineage.
        self.assertLess(position[("broker-start", 2)], install)
        self.assertLess(position[("broker-start", 2)], position[("install-start", 3)])
        self.assertLess(position[("install-start", 3)], position[("await", "install", 25)])
        self.assertLess(position[("await", "install", 25)], position[("install-stop", 3)])
        self.assertEqual([e[1] for e in events if e[0] == "sign"], [23, 24, 25])
        self.assertFalse([e for e in events if e[0] in ("signal-restart", "poller-restart")])
        marks = self.marks()
        for name in ("INSTALL_SIGNED", "INSTALL_GRANT_OWNER_SIGNED",
                     "INSTALL_GRANT_VERIFIER_SIGNED", "INSTALL_DISPATCH", "INSTALL_OUTCOME"):
            value = marks[name]["value"]
            self.assertEqual((value["sequence"], value["operation_id"]),
                             (25, self.env.deliveries[2]["operation_id"]))
        self.assertTrue(marks["INSTALL_OUTCOME"]["value"]["outcome"]["receipt"])
        self.assertFalse({"OBS2_SIGNED", "OBS2_DISPATCH", "STAGE_POLLER_RESTARTED"} & marks.keys())
        self.assertIn("T_RESTORE_VERIFIED", marks)
        bundle = self.env.deliveries[2]
        self.assertEqual(bundle["sandbox_grant"]["owner"], {"role": "owner"})
        self.assertEqual(bundle["sandbox_grant"]["verifier"], {"role": "verifier"})
        self.assertEqual(bundle["sandbox_grant"]["payload"], {"payload": True})
        stage, install = self.env.deliveries[1], bundle
        self.assertNotEqual(stage["operation_id"], install["operation_id"])
        self.assertEqual(install["sequence"], 25)
        # The offline CLIs have no subcommand except sandbox_grant_prepare's "payload".
        for script in ("a12_install_request", "a12_install_prepare"):
            for command in (c for c in self.env.commands if c[1] == f"scripts/{script}.py"):
                self.assertTrue(command[2].startswith("--"), command)
        grant = next(c for c in self.env.commands if c[1] == "scripts/sandbox_grant_prepare.py")
        self.assertEqual(grant[2], "payload")
        signs = {c[c.index("--role") + 1]: c for c in self.env.commands
                 if c[1] == "scripts/owner_sign_approval.py"}
        self.assertEqual(signs["owner"][signs["owner"].index("--custody") + 1], "fake-custody")
        self.assertEqual(signs["verifier"][signs["verifier"].index("--custody") + 1],
                         str(self.root / "verifier-custody"))
        self.assertEqual(grant[grant.index("--intake-version-id") + 1], "intake-version")
        dispatch = next(c for c in self.env.commands
                        if "--operation" in c and c[c.index("--operation") + 1] == "install")
        self.assertEqual(dispatch[dispatch.index("--plan") + 1], str(self.root / "plan.json"))
        for option, source in (("--registry", "owner-keys.json"), ("--anchor", "anchor.json"),
                               ("--previous-anchor", "anchor-previous.json")):
            self.assertEqual(dispatch[dispatch.index(option) + 1],
                             str(self.evidence / source))

    def test_stage_noop_with_receipt_still_reaches_install(self):
        # Re-staging the same candidate promotes nothing; the slot keeps it.
        self.env.stage_outcomes = [{"state": "succeeded", "executed": False,
                                    "receipt": {"version_id": "v"}}]
        self.assertEqual(self.main(), 0, self.stdout.getvalue().splitlines()[-3:])
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24), ("install", 25)])
        marks = self.marks()
        self.assertFalse(marks["STAGE_OUTCOME"]["value"]["outcome"]["executed"])
        self.assertIn("STAGE_NOOP", marks)
        self.assertIn("INSTALL_OUTCOME", marks)

    def test_inactive_broker_blocks_the_install_unit(self):
        self.env.broker_state = "inactive"
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-broker: install-broker-not-active")
        self.assertEqual(marks["INSTALL_BROKER"]["value"], ["inactive"])
        self.assertNotIn(("install-start", 3), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_install_flag_requires_the_stage_segment(self):
        with self.assertRaises(SystemExit) as exc:
            self.main(enabled=False)
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--install-segment-config requires --stage-segment-config",
                      self.stderr.getvalue())
        self.assertFalse(self.evidence.exists())
        self.assertEqual(self.env.commands, [])

    def test_invalid_install_config_is_rejected_before_any_side_effect(self):
        self.install_config.write_text(json.dumps({"latch": "latch.json"}))
        with self.assertRaises(SystemExit) as exc:
            self.main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("--install-segment-config", self.stderr.getvalue())
        self.assertFalse(self.evidence.exists())
        self.assertEqual(self.env.commands, [])

    def test_dispatch_identity_mismatch_never_starts_the_install_unit(self):
        self.env.receipt_wrong_id = 25
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-dispatch: dispatch-identity-mismatch")
        self.assert_no_install_effect(marks)

    def test_unsignable_verifier_grant_stops_before_dispatch_and_restores(self):
        self.env.fail_grant_role = "verifier"
        self.assertEqual(self.main(), 2)
        self.assertEqual(self.dispatches(), [("observe", 23), ("stage", 24)])
        marks = self.marks()
        self.assertEqual(marks["STOP"]["value"], "install-grant-verifier: CalledProcessError")
        self.assertIn("INSTALL_GRANT_OWNER_SIGNED", marks)
        self.assertNotIn("INSTALL_GRANT_VERIFIER_SIGNED", marks)
        self.assert_no_install_effect(marks)

    def test_failed_install_unit_stops_the_window_and_restores(self):
        self.env.install_failed = True
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-outcome: executor-unit-failed")
        self.assertIn(("install-start", 3), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_install_outcome_without_receipt_is_not_accepted(self):
        self.env.install_row = {"receipt": None}
        self.assertEqual(self.main(), 2)
        self.assert_stop_output(self.marks(), "install-outcome: executor-receipt-unverified")

    def test_unverified_install_unit_stop_is_a_failure(self):
        self.env.install_stop_state = "active"
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-stop: install-unit-stop-unverified")
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_install_unit_that_never_starts_is_a_failure_with_its_journal(self):
        self.env.install_start_state = "failed"
        self.env.install_journal_override = json.dumps(
            {"state": "blocked", "reason": "credentials-unavailable"})
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-start: install-unit-not-active")
        self.assertEqual(marks["INSTALL_STARTED"]["value"]["unit"], "failed")
        # An unbound row is kept in the journal but never attributed to the attempt.
        self.assertIsNone(marks["INSTALL_OUTCOME"]["value"]["outcome"]["state"])
        self.assertIn("credentials-unavailable",
                      (self.evidence / "install-journal.txt").read_text())
        self.assertNotIn(("await", "install", 25), self.env.events)
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_finished_oneshot_is_judged_by_its_bound_journal_not_the_probe(self):
        self.env.install_start_state = "inactive"
        self.assertEqual(self.main(), 0, self.stdout.getvalue().splitlines()[-3:])
        marks = self.marks()
        self.assertEqual(marks["INSTALL_OUTCOME"]["value"]["outcome"]["state"], "succeeded")
        self.assertTrue(marks["INSTALL_OUTCOME"]["value"]["outcome"]["receipt"])
        self.assertIn(("install-stop", 3), self.env.events)

    def test_prompt_is_never_opened_inside_the_margin(self):
        with mock.patch.object(run, "INSTALL_PROMPT_MARGIN", 10 ** 6):
            self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-sign: install-window-expiring")
        self.assertNotIn("INSTALL_SIGNED", marks)
        self.assertEqual([e[1] for e in self.env.events if e[0] == "sign"], [23, 24])
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_install_wait_outlives_the_executor_claim_wait(self):
        self.env.install_pending_polls = run.CLAIM_WAIT // 10 + 5
        self.assertEqual(self.main(), 0)
        pending = run.CLAIM_WAIT // 10 + 5
        reads = [script for script in self.env.host_scripts
                 if "journalctl" in script and self.env.install_unit in script
                 and "--since" in script]
        self.assertEqual(len(reads), pending + 1)
        self.assertGreater(pending * 10, run.CLAIM_WAIT)
        self.assertLess(pending * 10, run.INSTALL_WAIT)
        self.assertIn("INSTALL_OUTCOME", self.marks())

    def test_install_timeout_records_the_interruption(self):
        self.env.install_pending_polls = 10 ** 6
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-outcome: executor-outcome-None-no-structured-outcome")
        self.assertEqual(marks["INSTALL_INTERRUPTED"]["value"]["unit"], "active")
        self.assertIn("Reconcile", marks["INSTALL_INTERRUPTED"]["value"]["action"])
        self.assertIn("T_RESTORE_VERIFIED", marks)

    def test_unexpected_grant_role_set_stops_before_signing(self):
        self.env.grant_instructions = 1
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-grant: install-grant-roles-unexpected")
        self.assertNotIn("INSTALL_SIGNED", marks)
        self.assert_no_install_effect(marks)

    def test_grant_payload_refusal_stops_before_signing(self):
        self.env.fail_grant_payload = True
        self.assertEqual(self.main(), 2)
        marks = self.marks()
        self.assert_stop_output(marks, "install-grant-payload: CalledProcessError")
        self.assertNotIn("INSTALL_SIGNED", marks)
        self.assert_no_install_effect(marks)

    def test_verifier_custody_must_differ_from_the_owner_custody(self):
        self.install_config.write_text(json.dumps({
            "latch": "latch.json", "install_pins": "pins-install.json",
            "intake_version_id": "intake-version",
            "verifier_custody": str(Path("fake-custody").resolve())}))
        with self.assertRaises(SystemExit) as exc:
            self.main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("verifier_custody must differ", self.stderr.getvalue())
        self.assertFalse(self.evidence.exists())


if __name__ == "__main__":
    unittest.main()
