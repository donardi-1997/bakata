import datetime as dt
import hashlib
import json
import unittest
from unittest.mock import patch

import bakata_c1_application_evidence as app


class ApplicationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.old = "a"*40 + "-" + "b"*64
        self.new = "c"*40 + "-" + "d"*64
        self.tx, self.identity = "e"*64, "f"*64
        self.raw = b"fixture guard"
        self.pin = hashlib.sha256(self.raw).hexdigest()
        self.now = dt.datetime(2026, 12, 11, tzinfo=dt.timezone.utc)
        self.policy = dict(schema=app.SCHEMA, host=app.up.HOST, review="fixture review",
                           releases={name: dict(guard_sha256=self.pin,
                                                native_proof="fixture proof", writer_review="fixture review")
                                     for name in (self.old, self.new)})
        self.evidence = dict(schema=app.LIVE_SCHEMA, host=app.up.HOST, transaction=self.tx,
                             wordpress_id=self.identity, release=self.old, guard_sha256=self.pin,
                             captured_at=self.now.isoformat(), runtime_running=True,
                             flags={key: True for key in app.FLAGS}, in_progress=0)

    def verify(self, **changes):
        return app.verify_live_evidence(dict(self.evidence, **changes), policy=self.policy,
                                        transaction=self.tx, identity=self.identity,
                                        release=self.old, now=self.now)

    def test_exact_binding_not_authorization(self):
        result = self.verify()
        self.assertEqual(result["state"], "live-observation-admitted")
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["activation_authorized"])

    def test_refuses_foreign_or_stopped_runtime(self):
        for change in (dict(transaction="1"*64), dict(wordpress_id="2"*64),
                       dict(release=self.new), dict(guard_sha256="3"*64),
                       dict(host="foreign"), dict(runtime_running=False)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify(**change)

    def test_refuses_stale_future_naive_evidence(self):
        for timestamp in ((self.now-dt.timedelta(seconds=121)).isoformat(),
                          (self.now+dt.timedelta(seconds=1)).isoformat(),
                          self.now.replace(tzinfo=None).isoformat(), "invalid"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                self.verify(captured_at=timestamp)

    def test_refuses_missing_or_ineffective_guards_and_active_actions(self):
        for flag in app.FLAGS:
            flags = dict(self.evidence["flags"])
            del flags[flag]
            with self.assertRaises(ValueError):
                self.verify(flags=flags)
            flags[flag] = 1
            with self.assertRaises(ValueError):
                self.verify(flags=flags)
        for count in (1, -1, False, "0"):
            with self.assertRaises(ValueError):
                self.verify(in_progress=count)

    def test_review_must_cover_both_releases(self):
        app.validate_policy(self.policy, (self.old, self.new))
        with self.assertRaises(ValueError):
            app.validate_policy(self.policy, (self.old,))
        self.policy["releases"][self.new]["writer_review"] = ""
        with self.assertRaises(ValueError):
            app.validate_policy(self.policy, (self.old, self.new))

    def test_no_policy_no_release_verification(self):
        with patch.object(app.host, "read_private", side_effect=FileNotFoundError), \
             patch.object(app.outer, "verify_release") as verify:
            with self.assertRaises(FileNotFoundError):
                app.verify_release_set((self.old, self.new))
            verify.assert_not_called()

    def test_reviewed_guard_bytes_checked_for_each_release(self):
        policy_bytes = json.dumps(self.policy).encode()
        with patch.object(app.host, "read_private", side_effect=[policy_bytes, self.raw, self.raw]), \
             patch.object(app.outer, "verify_release") as verify:
            self.assertEqual(app.verify_release_set((self.old, self.new)), self.policy)
            self.assertEqual(verify.call_count, 2)
        with patch.object(app.host, "read_private", side_effect=[policy_bytes, b"changed"]), \
             patch.object(app.outer, "verify_release"):
            with self.assertRaisesRegex(ValueError, "guard-drift"):
                app.verify_release_set((self.old, self.new))


if __name__ == "__main__":
    unittest.main()
