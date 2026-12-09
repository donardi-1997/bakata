import unittest

from bci_local_tests import classify, discover


class ClassifyTest(unittest.TestCase):
    def test_success_is_a_pass(self):
        self.assertEqual(classify("win32", 0, "OK"), ("pass", ""))

    def test_windows_environment_limits_are_explicit_skips(self):
        cases = (
            "ModuleNotFoundError: No module named 'fcntl'",
            "AttributeError: module 'os' has no attribute 'O_NOFOLLOW'",
            "OSError: [WinError 1314] El cliente no dispone de un privilegio requerido",
        )
        for output in cases:
            status, reason = classify("win32", 1, output)
            self.assertEqual(status, "skip", output)
            self.assertTrue(reason)

    def test_real_failures_are_never_skipped(self):
        status, reason = classify("win32", 1, "FAILED (failures=2)\nAssertionError: 1 != 2")
        self.assertEqual(status, "fail")
        self.assertIn("FAILED", reason)
        self.assertEqual(classify("linux", 1, "No module named 'fcntl'")[0], "fail")

    def test_unknown_failure_reports_the_exit_code(self):
        self.assertEqual(classify("linux", 7, "boom"), ("fail", "exit code 7"))


class DiscoveryTest(unittest.TestCase):
    def test_discovers_repository_test_modules(self):
        modules = discover("test_dev_*.py")
        self.assertIn("test_dev_doctor", modules)
        self.assertIn("test_dev_slot", modules)

    def test_pattern_without_matches_is_empty(self):
        self.assertEqual(discover("test_does_not_exist_*.py"), [])


if __name__ == "__main__":
    unittest.main()
