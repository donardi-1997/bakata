import unittest
from bci_gate import EXPECTED, evaluate


class GateTest(unittest.TestCase):
    def setUp(self):
        self.ok = {job: {"result": "success", "outputs": {}} for job in EXPECTED}

    def test_all_success(self):
        self.assertTrue(evaluate(self.ok))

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


if __name__ == "__main__":
    unittest.main()
