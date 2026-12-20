#!/usr/bin/env python3
"""Sequencing and fail-safe tests for the A12 window runner (no ssh, no AWS)."""
import datetime as dt
from contextlib import redirect_stdout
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


if __name__ == "__main__":
    unittest.main()
