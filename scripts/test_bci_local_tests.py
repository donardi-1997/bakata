import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

import bci_local_tests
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


class DiagnosticTest(unittest.TestCase):
    def test_failure_retains_traceback_for_diagnostics(self):
        output = "Traceback (most recent call last):\nValueError: fixture-drift\nFAILED (errors=1)"
        with mock.patch.object(bci_local_tests.subprocess, "run",
                               return_value=SimpleNamespace(returncode=1, stdout=output)):
            row = bci_local_tests.run_module("test_fixture")
        self.assertEqual(row["status"], "fail")
        self.assertEqual(row["output"], output)

    def test_success_does_not_emit_diagnostic_output(self):
        with mock.patch.object(bci_local_tests.subprocess, "run",
                               return_value=SimpleNamespace(returncode=0, stdout="OK")):
            row = bci_local_tests.run_module("test_fixture")
        self.assertEqual(row["status"], "pass")
        self.assertNotIn("output", row)


class DiscoveryTest(unittest.TestCase):
    def test_discovers_repository_test_modules(self):
        modules = discover("test_dev_*.py")
        self.assertIn("test_dev_doctor", modules)
        self.assertIn("test_dev_slot", modules)

    def test_pattern_without_matches_is_empty(self):
        self.assertEqual(discover("test_does_not_exist_*.py"), [])


class BatchTest(unittest.TestCase):
    def test_failing_modules_parses_failures_and_loader_errors(self):
        output = (
            "FAIL: test_x (test_dev_slot.SlotManagerTest.test_x)\n"
            "ERROR: test_y (test_bci_census_release.CensusReleaseTests.test_y)\n"
            "ERROR: test_bci_candidate_backup_contract (unittest.loader._FailedTest)\n"
        )
        self.assertEqual(bci_local_tests.failing_modules(output), [
            "test_bci_candidate_backup_contract",
            "test_bci_census_release",
            "test_dev_slot",
        ])

    def test_successful_batch_marks_every_module_as_pass(self):
        with mock.patch.object(bci_local_tests.subprocess, "run",
                               return_value=SimpleNamespace(returncode=0, stdout="OK")):
            records, seconds = bci_local_tests.run_batch(["test_dev_common", "test_dev_slot"])
        self.assertGreaterEqual(seconds, 0)
        self.assertEqual([row["status"] for row in records], ["pass", "pass"])
        self.assertEqual([row["seconds"] for row in records], [None, None])

    def test_failed_batch_isolates_only_the_failing_module(self):
        output = "FAIL: test_x (test_dev_slot.SlotManagerTest.test_x)\n"
        with mock.patch.object(bci_local_tests.subprocess, "run",
                               return_value=SimpleNamespace(returncode=1, stdout=output)), \
                mock.patch.object(bci_local_tests, "run_module",
                                  return_value={"module": "test_dev_slot", "status": "skip",
                                                "reason": "fcntl is POSIX-only", "seconds": 0.2}) as rerun:
            records, _seconds = bci_local_tests.run_batch(["test_dev_slot", "test_dev_common"])
        rerun.assert_called_once_with("test_dev_slot", 300)
        self.assertEqual(records[0]["status"], "skip")
        self.assertEqual(records[1]["status"], "pass")

    def test_unattributable_failure_requests_a_fallback(self):
        with mock.patch.object(bci_local_tests.subprocess, "run",
                               return_value=SimpleNamespace(returncode=1, stdout="boom")):
            records, _seconds = bci_local_tests.run_batch(["test_dev_common"])
        self.assertIsNone(records)

    def test_batch_timeout_requests_a_fallback(self):
        with mock.patch.object(bci_local_tests.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired("cmd", 1)):
            records, _seconds = bci_local_tests.run_batch(["test_dev_common"], timeout=1)
        self.assertIsNone(records)


if __name__ == "__main__":
    unittest.main()
