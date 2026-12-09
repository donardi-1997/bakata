import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bci import (TrackingInterrupted, dispatch_and_watch, find_dispatch_run,
                 read_run, run, watch_run, main)


def run_row(run_id=701, request_id="abc123", **changes):
    row = {"id": run_id, "head_sha": "a"*40, "head_branch": "feature/bci",
           "event": "workflow_dispatch", "path": ".github/workflows/ci.yml",
           "display_title": "BCI dispatch " + request_id, "run_attempt": 1,
           "repository": {"full_name": "donardi-1997/bakata"},
           "head_repository": {"full_name": "donardi-1997/bakata"},
           "status": "completed", "conclusion": "success"}
    row.update(changes)
    return row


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
             ]) as api_mock, \
             patch("bci.read_run", return_value=run_row()) as read_mock:
             dispatch_and_watch("ci.yml", "feature/bci")
        read_mock.assert_called_once_with(701)
        self.assertEqual(run_mock.call_args_list[0].args[0], [
            "gh", "workflow", "run", "ci.yml", "--ref", "feature/bci",
            "--field", "bci_request_id=abc123",
        ])
        self.assertEqual(run_mock.call_count, 1)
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
             ]), patch("bci.read_run", return_value=run_row(702, request_id)) as read_mock:
            dispatch_and_watch("ci.yml", "feature/bci", request_id=request_id)
        read_mock.assert_called_once_with(702)
        self.assertEqual(run_mock.call_args_list[0].args[0][-2:],
                         ["--field", "bci_request_id=" + request_id])
        self.assertEqual(run_mock.call_count, 1)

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
             ]), patch("bci.read_run", return_value=run_row()):
            with self.assertRaisesRegex(RuntimeError, "advanced during Full CI"):
                dispatch_and_watch("ci.yml", "feature/bci")
        self.assertEqual(run_mock.call_count, 1)

    def test_resume_polls_once_per_interval_without_dispatch(self):
        with patch("bci.read_run", side_effect=[
            run_row(status="queued", conclusion=None),
            run_row(status="in_progress", conclusion=None), run_row(),
        ]) as reader, patch("bci.time.sleep") as sleep, \
             patch("bci.verify_full_ci_ref") as verify, patch("bci.run") as dispatch:
            watch_run("ci.yml", "feature/bci", "a"*40, 701, "abc123")
        self.assertEqual(reader.call_count, 3)
        self.assertEqual([c.args for c in sleep.call_args_list], [(30,), (30,)])
        verify.assert_called_once_with("ci.yml", "feature/bci", "a"*40)
        dispatch.assert_not_called()

    def test_rate_limit_does_not_retry_or_report_success(self):
        exc = subprocess.CalledProcessError(1, ["gh", "api"], stderr="HTTP 403: API rate limit exceeded")
        with patch("bci.subprocess.run", side_effect=exc) as api, \
             patch("bci.time.sleep") as sleep, patch("bci.run") as dispatch, \
             patch("bci.verify_full_ci_ref") as verify:
            with self.assertRaisesRegex(TrackingInterrupted, "outcome unknown"):
                watch_run("ci.yml", "feature/bci", "a"*40, 701, "abc123")
        api.assert_called_once()
        sleep.assert_not_called()
        dispatch.assert_not_called()
        verify.assert_not_called()

    def test_resume_rejects_wrong_identity_and_failed_run(self):
        for changes in ({"head_sha": "b"*40}, {"head_branch": "main"},
                        {"run_attempt": 2}, {"event": "push"},
                        {"display_title": "BCI dispatch other"},
                        {"path": ".github/workflows/ops-deploy.yml"},
                        {"repository": {"full_name": "other/repo"}},
                        {"head_repository": {"full_name": "other/repo"}},
                        {"id": 702}, {"conclusion": "failure"}):
            with self.subTest(changes=changes), patch("bci.read_run", return_value=run_row(**changes)), \
                 patch("bci.verify_full_ci_ref") as verify:
                with self.assertRaises(RuntimeError):
                    watch_run("ci.yml", "feature/bci", "a"*40, 701, "abc123")
                verify.assert_not_called()

    def test_bounded_polling_returns_unknown(self):
        with patch("bci.MAX_POLLS", 2), patch("bci.read_run", return_value=run_row(
            status="in_progress", conclusion=None)) as reader, patch("bci.time.sleep") as sleep:
            with self.assertRaisesRegex(TrackingInterrupted, "budget exhausted"):
                watch_run("ci.yml", "feature/bci", "a"*40, 701, "abc123")
        self.assertEqual(reader.call_count, 2)
        sleep.assert_called_once_with(30)

    def test_resume_command_exit_code_for_unknown_outcome(self):
        with patch("sys.argv", ["bci.py", "resume", "701", "--workflow", "ci.yml",
                               "--ref", "feature/bci", "--sha", "a"*40,
                               "--request-id", "abc123"]), \
             patch("bci.watch_run", side_effect=TrackingInterrupted("unknown")), \
             patch("bci.dispatch_and_watch") as dispatch:
            self.assertEqual(main(), 2)
        dispatch.assert_not_called()

    def test_dispatch_rejects_unsupported_workflow_and_option_like_ref(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            dispatch_and_watch("arbitrary.yml", "main")
        with self.assertRaisesRegex(ValueError, "invalid branch"):
            dispatch_and_watch("ci.yml", "--help")


if __name__ == "__main__":
    unittest.main()
