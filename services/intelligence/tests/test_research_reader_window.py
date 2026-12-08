from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence import research_reader_window as window
from intelligence.research_reader_identity import ACCOUNT, PROFILE, ANCHOR, ROLE_ARN
from intelligence.research_reader_stop_watchdog import GROUP


class Control:
    def __init__(self):
        self.profile = False
        self.anchor = False
        self.items = {}
        self.calls = []
        self.fail = None
        self.role = window.CONTROL_ROLE

    def get_caller_identity(self):
        return {"Account": ACCOUNT, "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/{self.role}/offline-test"}

    def get_profile(self, **kwargs):
        assert kwargs == {"profileId": window.PROFILE_ID}
        return {"profile": {"profileArn": PROFILE, "enabled": self.profile,
                            "roleArns": [ROLE_ARN], "durationSeconds": 900}}

    def get_trust_anchor(self, **kwargs):
        assert kwargs == {"trustAnchorId": window.ANCHOR_ID}
        return {"trustAnchor": {"trustAnchorArn": ANCHOR, "enabled": self.anchor}}

    def list_schedules(self, **kwargs):
        assert kwargs == {"GroupName": GROUP, "MaxResults": 100}
        return {"Schedules": [{"Name": name} for name in self.items]}

    def create_schedule(self, **kwargs):
        self.calls.append("create")
        if self.fail == "partial-arm" and self.items:
            raise ValueError("offline failure")
        self.items[kwargs["Name"]] = deepcopy(kwargs)
        return {"ScheduleArn": f"arn:aws:scheduler:us-east-1:{ACCOUNT}:schedule/{GROUP}/{kwargs['Name']}"}

    def get_schedule(self, **kwargs):
        return deepcopy(self.items[kwargs["Name"]])

    def delete_schedule(self, **kwargs):
        self.calls.append("delete")
        del self.items[kwargs["Name"]]
        return {}  # SDK/CLI success need not contain a response body.

    def enable_trust_anchor(self, **kwargs):
        self.calls.append("enable-anchor")
        self.anchor = True

    def enable_profile(self, **kwargs):
        self.calls.append("enable-profile")
        if self.fail == "enable-profile":
            raise ValueError("offline ambiguous enable")
        self.profile = True

    def disable_profile(self, **kwargs):
        self.calls.append("disable-profile")
        if self.fail == "disable-profile":
            raise ValueError("offline disable uncertainty")
        self.profile = False

    def disable_trust_anchor(self, **kwargs):
        self.calls.append("disable-anchor")
        self.anchor = False


class ReaderWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.control = Control()
        self.now = datetime(2026, 12, 8, 1, 0, 0, tzinfo=timezone.utc)
        self.closed = 0
        self.policy = {"approved": True, "valid_until": int(self.now.timestamp())+3600}
        self.patch = patch.object(window, "read_policy", side_effect=lambda *a, **k: self.policy)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def close(self):
        self.closed += 1
        return True

    def context(self, **kwargs):
        return window.reader_window(root=self.root, policy_path="/offline/not-installed-policy",
                                    sts=self.control, roles=self.control, scheduler=self.control,
                                    close_egress=kwargs.get("close", self.close), clock=lambda: self.now)

    def test_arm_readback_before_enable_and_finally_close(self):
        with self.context() as (admit, receipt):
            self.assertTrue(admit())
            self.assertEqual((self.control.profile, self.control.anchor), (True, True))
            self.assertEqual(len(self.control.items), 2)
            self.assertEqual(receipt["provider_calls"], 0)
        self.assertEqual(receipt["state"], "reader-disabled-verified")
        self.assertEqual(self.control.calls[:4], ["create", "create", "enable-anchor", "enable-profile"])
        self.assertEqual((self.control.profile, self.control.anchor, self.control.items), (False, False, {}))
        self.assertEqual(self.closed, 1)

    def test_unapproved_policy_never_calls_control(self):
        self.policy = None
        with self.assertRaisesRegex(ValueError, "not approved"):
            with self.context():
                self.fail("must not admit")
        self.assertEqual(self.control.calls, [])

    def test_shared_store_lock_excludes_concurrent_window_before_sdk(self):
        with self.context():
            before = list(self.control.calls)
            with self.assertRaises(BlockingIOError):
                with self.context():
                    self.fail("concurrent entry")
            self.assertEqual(self.control.calls, before)

    def test_reader_writer_and_operator_identities_are_not_control(self):
        for role in ("BakataIntelligenceDropiCatalogReader", "BakataIntelligenceDropiCredentialWriter",
                     "AWSReservedSSO_Operator"):
            self.control.role = role
            with self.subTest(role=role), self.assertRaisesRegex(ValueError, "control identity"):
                with self.context():
                    self.fail("must not admit")
        self.assertEqual(self.control.calls, [])

    def test_partial_arming_never_enables_and_retains_disable_schedule(self):
        self.control.fail = "partial-arm"
        with self.assertRaises(ValueError):
            with self.context():
                self.fail("must not admit")
        self.assertEqual(self.control.calls, ["create", "create"])
        self.assertEqual(len(self.control.items), 1)
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_partial_enable_always_disables_both(self):
        self.control.fail = "enable-profile"
        with self.assertRaises(ValueError):
            with self.context():
                self.fail("must not admit")
        self.assertFalse(self.control.profile or self.control.anchor)
        self.assertEqual(self.control.calls[4:6], ["disable-profile", "disable-anchor"])

    def test_provider_exception_is_not_retried(self):
        with self.assertRaises(TimeoutError):
            with self.context():
                raise TimeoutError("offline task uncertainty")
        self.assertEqual(self.closed, 1)
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_egress_uncertainty_disables_but_retains_watchdog(self):
        with self.assertRaisesRegex(ValueError, "closure uncertain"):
            with self.context(close=lambda: False):
                pass
        self.assertFalse(self.control.profile or self.control.anchor)
        self.assertEqual(len(self.control.items), 2)

    def test_disable_uncertainty_retains_watchdog_and_tries_other_target(self):
        self.control.fail = "disable-profile"
        with self.assertRaisesRegex(ValueError, "closure uncertain"):
            with self.context():
                pass
        self.assertFalse(self.control.anchor)
        self.assertEqual(len(self.control.items), 2)

    def test_expiry_and_policy_revocation_fail_admission(self):
        with self.context() as (admit, _):
            self.policy = None
            with self.assertRaises(ValueError):
                admit()
            self.policy = {"approved": True, "valid_until": int(self.now.timestamp())+3600}
            self.now += timedelta(seconds=271)
            with self.assertRaises(ValueError):
                admit()
        self.assertFalse(self.control.profile or self.control.anchor)

    def test_existing_window_is_never_disabled_by_another_entry(self):
        self.control.profile = True
        with self.assertRaisesRegex(ValueError, "not closed"):
            with self.context():
                pass
        self.assertTrue(self.control.profile)
        self.assertEqual(self.control.calls, [])


if __name__ == "__main__":
    unittest.main()
