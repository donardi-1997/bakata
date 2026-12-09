import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bci_checkout_pair import commands, run


class CheckoutPairTests(unittest.TestCase):
    def test_exact_modes_and_local_url(self):
        positive, negative = commands("test-run")
        for command in (positive, negative):
            self.assertIn("BAKATA_QA_BASE_URL=http://localhost:8080/", command)
            self.assertIn("BAKATA_QA_RUN_ID=test-run", command)
            self.assertEqual(command[-2:], ["node", "qa/checkout.mjs"])
        self.assertIn("BAKATA_QA_NEGATIVE=0", positive)
        self.assertIn("BAKATA_QA_NEGATIVE=1", negative)

    def test_rejects_unprepared_or_noncommerce_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                run()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true",
                                     "BAKATA_CI_FIXTURES": "1",
                                     "GITHUB_RUN_ID": "10",
                                     "GITHUB_JOB": "browser_catalog",
                                     "COMPOSE_PROJECT_NAME": "bci-10-browser_catalog"}, clear=True):
            with self.assertRaises(ValueError):
                run()

    def test_either_failure_fails_gate_and_both_results_are_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary"
            environment = {"GITHUB_ACTIONS": "true", "BAKATA_CI_FIXTURES": "1",
                           "GITHUB_RUN_ID": "10", "GITHUB_JOB": "browser_commerce",
                           "COMPOSE_PROJECT_NAME": "bci-10-browser_commerce",
                           "GITHUB_STEP_SUMMARY": str(summary)}
            with patch.dict(os.environ, environment, clear=True):
                for pair, expected in [([(0, 1.0), (7, 2.0)], 1),
                                       ([(8, 1.0), (0, 2.0)], 1),
                                       ([(0, 1.0), (0, 2.0)], 0)]:
                    with self.subTest(pair=pair), patch("bci_checkout_pair.run_pair", return_value=pair) as launch:
                        self.assertEqual(run(), expected)
                        launch.assert_called_once()
            self.assertIn("negative_exit=7", summary.read_text())
            self.assertIn("positive_exit=8", summary.read_text())


if __name__ == "__main__":
    unittest.main()
