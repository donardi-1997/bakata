import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bci import dispatch_and_watch, find_dispatch_run, run


class BciCliTest(unittest.TestCase):
    def test_matches_only_unique_requested_dispatch(self):
        rows = [
            {"id": 101, "display_title": "Foundation checks"},
            {"id": 102, "display_title": "BCI dispatch abc123"},
            {"id": 103, "display_title": "BCI dispatch old"},
        ]
        self.assertEqual(find_dispatch_run(rows, "abc123"), rows[1])

    def test_ignores_unrelated_runs_and_rejects_duplicates(self):
        self.assertIsNone(find_dispatch_run([], "abc123"))
        with self.assertRaisesRegex(RuntimeError, "multiple"):
            find_dispatch_run([
                {"id": 1, "display_title": "BCI dispatch abc123"},
                {"id": 2, "display_title": "BCI dispatch abc123"},
            ], "abc123")

    def test_invalid_response_is_rejected(self):
        with self.assertRaises(ValueError):
            find_dispatch_run({}, "abc123")

    def test_missing_local_tool_is_actionable(self):
        with patch("bci.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "required executable not found: node"):
                run(["node", "qa/header-css-test.mjs"])

    def test_dispatch_watches_the_unique_run_not_the_latest_branch_run(self):
        with patch("bci.secrets.token_hex", return_value="abc123"), \
             patch("bci.run") as run_mock, \
             patch("bci.subprocess.run", return_value=SimpleNamespace(
                 stdout='{"workflow_runs":[{"id":700,"display_title":"Foundation checks"},'
                 '{"id":701,"display_title":"BCI dispatch abc123",'
                 '"html_url":"https://example.invalid/run/701"}]}'
             )) as api_mock:
            dispatch_and_watch("ci.yml", "feature/bci")
        self.assertEqual(run_mock.call_args_list[0].args[0], [
            "gh", "workflow", "run", "ci.yml", "--ref", "feature/bci",
            "--field", "bci_request_id=abc123",
        ])
        self.assertEqual(run_mock.call_args_list[1].args[0],
                         ["gh", "run", "watch", "701", "--exit-status"])
        self.assertIn("branch=feature%2Fbci", api_mock.call_args.args[0][2])

    def test_dispatch_rejects_unsupported_workflow_and_option_like_ref(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            dispatch_and_watch("arbitrary.yml", "main")
        with self.assertRaisesRegex(ValueError, "invalid branch"):
            dispatch_and_watch("ci.yml", "--help")


if __name__ == "__main__":
    unittest.main()
