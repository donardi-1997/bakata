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

    def test_rejects_a_dispatch_run_for_another_commit(self):
        with self.assertRaisesRegex(RuntimeError, "SHA does not match"):
            find_dispatch_run([
                {"id": 101, "display_title": "BCI dispatch abc123", "head_sha": "b" * 40}
            ], "abc123", "a" * 40)

    def test_invalid_response_is_rejected(self):
        with self.assertRaises(ValueError):
            find_dispatch_run({}, "abc123")

    def test_missing_local_tool_is_actionable(self):
        with patch("bci.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(RuntimeError, "required executable not found: node"):
                run(["node", "qa/header-css-test.mjs"])

    def test_dispatch_watches_the_unique_run_not_the_latest_branch_run(self):
        expected_sha = "a" * 40
        with patch("bci.secrets.token_hex", return_value="abc123"), \
             patch("bci.run") as run_mock, \
             patch("bci.subprocess.check_output", side_effect=[
                 "", "feature/bci\n", expected_sha + "\n",
                 "", "feature/bci\n", expected_sha + "\n",
             ]), \
             patch("bci.subprocess.run", side_effect=[
                 SimpleNamespace(stdout=expected_sha + "\n"),
                 SimpleNamespace(stdout='{"workflow_runs":[{"id":700,"display_title":"Foundation checks"},'
                 '{"id":701,"display_title":"BCI dispatch abc123",'
                 '"head_sha":"' + expected_sha + '",'
                 '"html_url":"https://example.invalid/run/701"}]}'),
                 SimpleNamespace(stdout=expected_sha + "\n"),
             ]) as api_mock:
             dispatch_and_watch("ci.yml", "feature/bci")
        self.assertEqual(run_mock.call_args_list[0].args[0], [
            "gh", "workflow", "run", "ci.yml", "--ref", "feature/bci",
            "--field", "bci_request_id=abc123",
        ])
        self.assertEqual(run_mock.call_args_list[1].args[0],
                         ["gh", "run", "watch", "701", "--exit-status"])
        self.assertIn("/commits/feature%2Fbci", api_mock.call_args_list[0].args[0][2])
        self.assertIn("branch=feature%2Fbci", api_mock.call_args_list[1].args[0][2])

    def test_serial_control_uses_reserved_request_prefix(self):
        expected_sha = "a" * 40
        request_id = "serial-control-abc123"
        with patch("bci.run") as run_mock, \
             patch("bci.subprocess.check_output", side_effect=[
                 "", "feature/bci\n", expected_sha + "\n",
                 "", "feature/bci\n", expected_sha + "\n",
             ]), \
             patch("bci.subprocess.run", side_effect=[
                 SimpleNamespace(stdout=expected_sha + "\n"),
                 SimpleNamespace(stdout='{"workflow_runs":[{"id":702,'
                 '"display_title":"BCI dispatch ' + request_id + '",'
                 '"head_sha":"' + expected_sha + '"}]}'),
                 SimpleNamespace(stdout=expected_sha + "\n"),
             ]):
            dispatch_and_watch("ci.yml", "feature/bci", request_id=request_id)
        self.assertEqual(run_mock.call_args_list[0].args[0][-2:],
                         ["--field", "bci_request_id=" + request_id])
        self.assertEqual(run_mock.call_args_list[-1].args[0],
                         ["gh", "run", "watch", "702", "--exit-status"])

    def test_dispatch_refuses_a_dirty_checkout(self):
        with patch("bci.subprocess.check_output", return_value=" M README.md\n"), \
             patch("bci.run") as run_mock:
            with self.assertRaisesRegex(RuntimeError, "dirty checkout"):
                dispatch_and_watch("ci.yml", "feature/bci")
        run_mock.assert_not_called()

    def test_full_dispatch_refuses_an_unpushed_current_branch(self):
        expected_sha = "a" * 40
        with patch("bci.subprocess.check_output", side_effect=[
            "", "feature/bci\n", "b" * 40 + "\n",
        ]), \
             patch("bci.subprocess.run", return_value=SimpleNamespace(
                 stdout=expected_sha + "\n",
             )), \
             patch("bci.run") as run_mock:
            with self.assertRaisesRegex(RuntimeError, "push the exact commit"):
                dispatch_and_watch("ci.yml", "feature/bci")
        run_mock.assert_not_called()

    def test_dispatch_refuses_a_run_whose_sha_changed_after_ref_resolution(self):
        expected_sha = "a" * 40
        with patch("bci.secrets.token_hex", return_value="abc123"), \
             patch("bci.run") as run_mock, \
             patch("bci.subprocess.check_output", side_effect=[
                 "", "feature/bci\n", expected_sha + "\n",
             ]), \
             patch("bci.subprocess.run", side_effect=[
                 SimpleNamespace(stdout=expected_sha + "\n"),
                 SimpleNamespace(stdout='{"workflow_runs":[{"id":701,'
                 '"display_title":"BCI dispatch abc123","head_sha":"' + "b" * 40 + '"}]}'),
             ]):
            with self.assertRaisesRegex(RuntimeError, "SHA does not match"):
                dispatch_and_watch("ci.yml", "feature/bci")
        self.assertEqual(len(run_mock.call_args_list), 1)

    def test_full_dispatch_fails_if_the_remote_ref_advances_while_running(self):
        expected_sha = "a" * 40
        with patch("bci.secrets.token_hex", return_value="abc123"), \
             patch("bci.run") as run_mock, \
             patch("bci.subprocess.check_output", side_effect=[
                 "", "feature/bci\n", expected_sha + "\n",
                 "", "feature/bci\n", expected_sha + "\n",
             ]), \
             patch("bci.subprocess.run", side_effect=[
                 SimpleNamespace(stdout=expected_sha + "\n"),
                 SimpleNamespace(stdout='{"workflow_runs":[{"id":701,'
                 '"display_title":"BCI dispatch abc123","head_sha":"' + expected_sha + '"}]}'),
                 SimpleNamespace(stdout="b" * 40 + "\n"),
             ]):
            with self.assertRaisesRegex(RuntimeError, "advanced during Full CI"):
                dispatch_and_watch("ci.yml", "feature/bci")
        self.assertEqual(run_mock.call_count, 2)
        self.assertEqual(run_mock.call_args_list[-1].args[0],
                         ["gh", "run", "watch", "701", "--exit-status"])

    def test_dispatch_rejects_unsupported_workflow_and_option_like_ref(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            dispatch_and_watch("arbitrary.yml", "main")
        with self.assertRaisesRegex(ValueError, "invalid branch"):
            dispatch_and_watch("ci.yml", "--help")


if __name__ == "__main__":
    unittest.main()
