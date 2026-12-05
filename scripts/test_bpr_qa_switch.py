from dataclasses import replace
import unittest

from bpr_qa_switch import Runtime, SwitchError, exercise

SCOPE = "bakata-cd-fixture123"
PREVIOUS = "a" * 64
CANDIDATE = "b" * 64


class Adapter:
    def __init__(self):
        self.runtime = Runtime(SCOPE, "1" * 64, "2" * 64,
                               SCOPE + "-wpdata", SCOPE + "-dbdata",
                               SCOPE + "-net", "3" * 64, PREVIOUS,
                               0, True, True, False)
        self.calls = []
        self.counter = 3
        self.fail_candidate = False
        self.fail_rollback = False
        self.drift = False

    def verify_release(self, digest):
        self.calls.append(("verify", digest))

    def observe(self):
        return self.runtime

    def verify_synthetic_state(self):
        self.calls.append(("smoke", self.runtime.release_sha256))

    def recreate_wordpress(self, digest):
        self.calls.append(("recreate", digest))
        if digest == PREVIOUS and self.fail_rollback:
            raise RuntimeError("fixture rollback failure")
        self.counter += 1
        self.runtime = replace(self.runtime,
                               wordpress_id=format(self.counter, "064x"),
                               release_sha256=digest)
        if digest == CANDIDATE and self.drift:
            self.runtime = replace(self.runtime, database_id="9" * 64)
        if digest == CANDIDATE and self.fail_candidate:
            raise RuntimeError("fixture switch failure")


class BprQaSwitchTests(unittest.TestCase):
    def run_switch(self, adapter):
        return exercise(adapter, scope=SCOPE, previous=PREVIOUS, candidate=CANDIDATE)

    def test_switch_rollback_and_second_switch(self):
        a = Adapter()
        result = self.run_switch(a)
        self.assertEqual([v for k,v in a.calls if k=="recreate"],
                         [CANDIDATE, PREVIOUS, CANDIDATE])
        self.assertTrue(result["injected_failure_rollback_verified"])
        self.assertTrue(result["persistent_state_verified"])
        self.assertFalse(result["deployment_authorized"])

    def test_wrong_scope_and_payment_gate_never_recreate(self):
        for changes in ({"scope": "live"}, {"payment_approval": 1},
                        {"internal_network": False}, {"published_ports": True},
                        {"wordpress_volume": "bakata-lightsail-qa_wp_data"}):
            a = Adapter()
            a.runtime = replace(a.runtime, **changes)
            with self.assertRaises(SwitchError):
                self.run_switch(a)
            self.assertFalse(any(k=="recreate" for k,v in a.calls))

    def test_partial_switch_failure_rolls_back(self):
        a = Adapter()
        a.fail_candidate = True
        with self.assertRaisesRegex(SwitchError, "failed-rolled-back"):
            self.run_switch(a)
        self.assertEqual(a.runtime.release_sha256, PREVIOUS)

    def test_rollback_failure_not_reported_as_success(self):
        a = Adapter()
        a.fail_candidate = a.fail_rollback = True
        with self.assertRaisesRegex(SwitchError, "rollback-failed"):
            self.run_switch(a)

    def test_injected_rollback_failure_attempted_once(self):
        a = Adapter()
        a.fail_rollback = True
        with self.assertRaisesRegex(SwitchError, "rollback-failed"):
            self.run_switch(a)
        self.assertEqual([v for k,v in a.calls if k=="recreate"],
                         [CANDIDATE, PREVIOUS])

    def test_database_identity_drift_blocks(self):
        a = Adapter()
        a.drift = True
        with self.assertRaisesRegex(SwitchError, "rollback-failed"):
            self.run_switch(a)


if __name__ == "__main__":
    unittest.main()
