import unittest
from bci_gate import EXPECTED, SERIAL_EXPECTED, VALIDATION_EXPECTED, evaluate


class GateTest(unittest.TestCase):
    def setUp(self):
        self.ok = {job: {"result": "success", "outputs": {}} for job in EXPECTED}

    def test_all_success(self):
        self.assertTrue(evaluate(self.ok))
        self.assertEqual(len(VALIDATION_EXPECTED), 8)
        self.assertIn("security_validation", EXPECTED)

    def test_every_non_success_rejected(self):
        for job in EXPECTED:
            for result in ("failure", "cancelled", "skipped", "neutral", "", None):
                with self.subTest(job=job, result=result):
                    self.assertFalse(evaluate({**self.ok, job: {"result": result}}))

    def test_missing_or_extra_rejected(self):
        for job in EXPECTED:
            self.assertFalse(evaluate({k: v for k, v in self.ok.items() if k != job}))
        self.assertFalse(evaluate({**self.ok, "unexpected": {"result": "success"}}))

    def test_invalid_payload(self):
        for payload in (None, [], "success", {}, {job: "success" for job in EXPECTED},
                        {job: {"outputs": {"result": "success"}} for job in EXPECTED}):
            self.assertFalse(evaluate(payload))
        self.assertFalse(evaluate({}, expected=set()))

    def test_duplicate_needs_keys_are_rejected_by_strict_json_parser(self):
        from bci_gate import _unique_object
        import json
        with self.assertRaises(ValueError):
            json.loads(
                '{"security_validation":{"result":"failure"},'
                '"security_validation":{"result":"success"}}',
                object_pairs_hook=_unique_object,
            )

    def test_serial_control_requires_exact_successes_from_all_eight_serial_jobs(self):
        serial = {job: {"result": "success"} for job in SERIAL_EXPECTED}
        self.assertTrue(evaluate(serial, expected=SERIAL_EXPECTED))
        for job in SERIAL_EXPECTED:
            self.assertFalse(evaluate(
                {**serial, job: {"result": "skipped"}},
                expected=SERIAL_EXPECTED,
            ))
        self.assertFalse(evaluate(serial, expected=SERIAL_EXPECTED | {"unexpected"}))


if __name__ == "__main__":
    unittest.main()
