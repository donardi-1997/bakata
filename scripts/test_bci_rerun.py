import contextlib
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bci import (GhRunClient, RerunUnavailable, _classify_failed_job,
                 _rerun_command, _sanitize_text, _step_category, main, rerun_run)


SHA = "a" * 40
SECRET = "ghp_DO_NOT_LEAK_123"


def job(job_id, name, conclusion="failure", steps=()):
    return {
        "databaseId": job_id,
        "name": name,
        "conclusion": conclusion,
        "steps": [
            {"name": step_name, "conclusion": step_conclusion}
            for step_name, step_conclusion in steps
        ],
    }


def run_payload(jobs, attempt=1, conclusion="failure", **changes):
    payload = {
        "databaseId": 901,
        "workflowName": "Foundation checks",
        "headSha": SHA,
        "attempt": attempt,
        "status": "completed",
        "conclusion": conclusion,
        "jobs": jobs,
    }
    payload.update(changes)
    return payload


def external_jobs():
    return [
        job(11, "browser_admin", steps=[
            ("Install isolated browser QA tools", "failure"),
        ]),
        job(12, "browser_catalog", steps=[
            ("Install isolated browser QA tools", "failure"),
        ]),
        job(13, "checks", steps=[("Run gate", "failure")]),
    ]


EXTERNAL_LOGS = {
    11: "curl: (22) HTTP 502 Bad Gateway\n" + SECRET,
    12: "HTTP/1.1 503 Service Unavailable\nNo plugins installed\n",
}


class FakeGhClient:
    """Offline gh double: queued view payloads, canned logs, recorded reruns."""

    def __init__(self, payloads, logs=None, rerun_error=None):
        self.payloads = list(payloads)
        self.logs = dict(logs or {})
        self.rerun_error = rerun_error
        self.rerun_calls = []
        self.log_calls = []

    def view_run(self, run_id):
        if len(self.payloads) > 1:
            return self.payloads.pop(0)
        return self.payloads[0]

    def view_failed_logs(self, run_id, job_id):
        self.log_calls.append((run_id, job_id))
        value = self.logs.get(job_id)
        if isinstance(value, Exception):
            raise value
        return value

    def rerun_failed(self, run_id):
        self.rerun_calls.append(run_id)
        if self.rerun_error is not None:
            raise self.rerun_error


class StepCategoryTest(unittest.TestCase):
    def test_real_install_step_names_are_external_despite_embedded_words(self):
        for name in (
            "Install isolated browser QA tools",
            "Provision pinned CI test cryptography",
            "Install WordPress plugins",
            "actions/setup-node@v4",
            "actions/checkout@v4",
        ):
            with self.subTest(name=name):
                self.assertEqual(_step_category(name), "external-infra")

    def test_repo_test_and_build_steps_are_code(self):
        for name in (
            "Browser QA — populated catalog and cart",
            "Run tests",
            "Build assets",
            "Verify empty and populated homepage catalog",
        ):
            with self.subTest(name=name):
                self.assertEqual(_step_category(name), "code-failure")

    def test_coordinated_install_and_test_is_mixed(self):
        self.assertEqual(
            _step_category("Install dependencies and run tests"),
            "mixed-or-unknown",
        )

    def test_generic_step_falls_back_to_log_signals(self):
        self.assertEqual(
            _classify_failed_job("Prepare isolated store", "HTTP 502 Bad Gateway"),
            "external-infra",
        )
        self.assertEqual(
            _classify_failed_job("Prepare isolated store", "AssertionError: boom"),
            "code-failure",
        )
        self.assertEqual(_classify_failed_job("Prepare isolated store", None),
                         "mixed-or-unknown")
        self.assertEqual(_classify_failed_job(None, "HTTP 502 Bad Gateway"),
                         "mixed-or-unknown")

    def test_install_step_with_only_an_assertion_is_ambiguous(self):
        self.assertEqual(
            _classify_failed_job("Install dependencies", "AssertionError: boom"),
            "mixed-or-unknown",
        )

    def test_install_step_without_external_log_evidence_is_ambiguous(self):
        self.assertEqual(
            _classify_failed_job("Install isolated browser QA tools", None),
            "mixed-or-unknown",
        )
        self.assertEqual(
            _classify_failed_job(
                "Install isolated browser QA tools",
                "HTTP 502 Bad Gateway\nAssertionError: boom"),
            "mixed-or-unknown",
        )

    def test_cache_and_installed_names_do_not_classify_external_by_name(self):
        self.assertEqual(_step_category("Cache test results"), "code-failure")
        self.assertIsNone(_step_category(
            "Installed runtime wrapper — native isolated transaction and rollback"))

    def test_sanitize_text_redacts_token_shapes(self):
        cleaned = _sanitize_text("Bearer abc123 ghp_DEF456 done")
        self.assertNotIn("abc123", cleaned)
        self.assertNotIn("DEF456", cleaned)
        self.assertIn("[redacted]", cleaned)


class RerunClassificationTest(unittest.TestCase):
    def test_browser_pair_with_502_in_install_step_is_eligible(self):
        client = FakeGhClient([run_payload(external_jobs())], EXTERNAL_LOGS)
        decision, exit_code = rerun_run(901, client=client)
        self.assertEqual(exit_code, 0)
        self.assertEqual(decision["classification"], "external-infra")
        self.assertTrue(decision["eligible"])
        self.assertEqual(decision["attempt"], 1)
        self.assertEqual(decision["head_sha"], SHA)
        self.assertEqual(decision["action_taken"], "dry-run")
        self.assertFalse(decision["executed"])
        self.assertEqual(decision["command"], _rerun_command(901))
        self.assertEqual(
            [item["name"] for item in decision["failed_jobs"]],
            ["browser_admin", "browser_catalog", "checks"],
        )
        self.assertEqual(decision["failed_jobs"][0]["category"], "external-infra")
        self.assertEqual(decision["failed_jobs"][0]["failed_step"],
                         "Install isolated browser QA tools")
        self.assertEqual(decision["failed_jobs"][2]["category"], "gate")
        self.assertEqual(client.rerun_calls, [])
        serialized = json.dumps(decision)
        self.assertNotIn(SECRET, serialized)
        self.assertNotIn("Bad Gateway", serialized)

    def test_failed_test_assertion_is_code_failure_and_never_rerun(self):
        jobs = [job(21, "browser_catalog", steps=[
            ("Browser QA — populated catalog and cart", "failure"),
        ])]
        payload = run_payload(jobs)
        client = FakeGhClient(
            [payload], {21: "AssertionError: expected cart total"},
        )
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["classification"], "code-failure")
        self.assertEqual(decision["reason"], "code_failure_in_failed_jobs")
        self.assertFalse(decision["eligible"])
        self.assertEqual(decision["action_taken"], "refused")
        self.assertEqual(client.rerun_calls, [])

    def test_mixture_of_external_and_code_is_mixed_or_unknown(self):
        jobs = external_jobs()[:1] + [job(22, "offline_contracts", steps=[
            ("Run tests", "failure"),
        ])]
        logs = dict(EXTERNAL_LOGS)
        logs[22] = "AssertionError: contracts drifted"
        client = FakeGhClient([run_payload(jobs)], logs)
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["classification"], "mixed-or-unknown")
        self.assertEqual(decision["reason"], "mixed_failed_jobs")
        self.assertEqual(client.rerun_calls, [])

    def test_second_attempt_cannot_be_rerun_again(self):
        client = FakeGhClient(
            [run_payload(external_jobs(), attempt=2)], EXTERNAL_LOGS,
        )
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["classification"], "external-infra")
        self.assertEqual(decision["reason"], "attempt_limit_reached")
        self.assertFalse(decision["eligible"])
        self.assertEqual(client.rerun_calls, [])

    def test_unknown_or_foreign_run_is_refused(self):
        class RaisingClient(FakeGhClient):
            def view_run(self, run_id):
                raise RerunUnavailable("HTTP 404")
        for client in (RaisingClient([run_payload(external_jobs())]),):
            decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
            self.assertEqual(exit_code, 3)
            self.assertEqual(decision["classification"], "mixed-or-unknown")
            self.assertEqual(decision["reason"], "run_unavailable")
            self.assertEqual(client.rerun_calls, [])

        foreign = FakeGhClient([
            run_payload(external_jobs(), databaseId=999),
        ], EXTERNAL_LOGS)
        decision, exit_code = rerun_run(901, apply_rerun=True, client=foreign)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["reason"], "run_identity_mismatch")
        self.assertEqual(foreign.rerun_calls, [])

        # Repository fields are never emitted by `gh run view --json`; the
        # -R scoping asserted in GhRunClientTest is the attestation. An
        # injected repository field is ignored, not trusted either way.
        injected = FakeGhClient([
            run_payload(external_jobs(),
                        repository={"full_name": "someoneelse/bakata"}),
        ], EXTERNAL_LOGS)
        decision, exit_code = rerun_run(901, client=injected)
        self.assertEqual(exit_code, 0)
        self.assertEqual(decision["action_taken"], "dry-run")
        self.assertEqual(injected.rerun_calls, [])

    def test_successful_run_is_never_rerun(self):
        jobs = [job(31, "browser_admin", conclusion="success", steps=[
            ("Install isolated browser QA tools", "success"),
        ])]
        client = FakeGhClient(
            [run_payload(jobs, conclusion="success")], EXTERNAL_LOGS,
        )
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["reason"], "run_not_failed")
        self.assertEqual(client.rerun_calls, [])

    def test_gate_only_failure_has_no_identifiable_base_cause(self):
        jobs = [job(13, "checks", steps=[("Run gate", "failure")])]
        client = FakeGhClient([run_payload(jobs)], {})
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["classification"], "mixed-or-unknown")
        self.assertEqual(decision["reason"], "gate_only_failure")
        self.assertEqual(client.rerun_calls, [])

    def test_unclassifiable_failed_job_is_mixed_or_unknown(self):
        jobs = [job(41, "browser_admin", steps=[
            ("Prepare isolated store", "failure"),
        ])]
        client = FakeGhClient(
            [run_payload(jobs)], {41: RuntimeError("logs gone")},
        )
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["classification"], "mixed-or-unknown")
        self.assertEqual(decision["reason"], "failed_job_unclassifiable")
        self.assertEqual(client.rerun_calls, [])

    def test_install_step_without_log_or_with_mixed_signals_never_eligible(self):
        for logs in ({}, {11: "HTTP 502 Bad Gateway\nAssertionError: boom",
                             12: EXTERNAL_LOGS[12]},
                     {11: RuntimeError("logs gone"), 12: EXTERNAL_LOGS[12]}):
            client = FakeGhClient([run_payload(external_jobs())], logs)
            decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
            self.assertEqual(exit_code, 3)
            self.assertEqual(decision["classification"], "mixed-or-unknown")
            self.assertEqual(client.rerun_calls, [])

    def test_install_ok_then_test_failure_in_same_job_is_code_failure(self):
        jobs = [job(51, "browser_catalog", steps=[
            ("Install isolated browser QA tools", "success"),
            ("Browser QA — populated catalog and cart", "failure"),
        ])]
        client = FakeGhClient(
            [run_payload(jobs)], {51: "AssertionError: expected cart total"},
        )
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["classification"], "code-failure")
        self.assertEqual(client.rerun_calls, [])

    def test_status_missing_or_not_completed_is_refused(self):
        for changes in ({"status": None}, {"status": "in_progress"}):
            client = FakeGhClient(
                [run_payload(external_jobs(), **changes)], EXTERNAL_LOGS,
            )
            decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
            self.assertEqual(exit_code, 3, changes)
            self.assertEqual(decision["reason"], "run_not_completed", changes)
            self.assertEqual(client.rerun_calls, [])

    def test_preflight_gates_refuse_without_rerun(self):
        cases = [
            ({"workflowName": "Some other workflow"}, "workflow_not_allowed"),
            ({"headSha": "xyz"}, "head_sha_unavailable"),
            ({"attempt": 0}, "attempt_unavailable"),
            ({"jobs": []}, "failed_jobs_unavailable"),
        ]
        for changes, reason in cases:
            payload = run_payload(external_jobs())
            payload.update(changes)
            client = FakeGhClient([payload], EXTERNAL_LOGS)
            decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
            self.assertEqual(exit_code, 3, changes)
            self.assertEqual(decision["reason"], reason, changes)
            self.assertEqual(client.rerun_calls, [])
        ok_jobs = [job(61, "browser_admin", conclusion="success",
                       steps=[("Install isolated browser QA tools", "success")])]
        client = FakeGhClient([run_payload(ok_jobs)], EXTERNAL_LOGS)
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["reason"], "no_failed_jobs_identified")
        self.assertEqual(client.rerun_calls, [])
        for bad_id in (0, "abc"):
            decision, exit_code = rerun_run(bad_id or "abc", apply_rerun=True,
                                            client=FakeGhClient(
                                                [run_payload(external_jobs())],
                                                EXTERNAL_LOGS))
            self.assertEqual(exit_code, 3)
            self.assertEqual(decision["reason"], "invalid_run_id")


class RerunApplyTest(unittest.TestCase):
    def test_apply_dispatches_failed_jobs_exactly_once(self):
        client = FakeGhClient([run_payload(external_jobs())], EXTERNAL_LOGS)
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 0)
        self.assertEqual(client.rerun_calls, [901])
        self.assertEqual(decision["action_taken"], "rerun-failed-jobs")
        self.assertTrue(decision["executed"])
        self.assertEqual(decision["attempt"], 1)
        self.assertEqual(decision["command"], _rerun_command(901))
        self.assertIsNone(decision["watch"])

    def test_dispatch_failure_is_exit_4_without_retry(self):
        client = FakeGhClient(
            [run_payload(external_jobs())], EXTERNAL_LOGS,
            rerun_error=RerunUnavailable("HTTP 403"),
        )
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 4)
        self.assertEqual(client.rerun_calls, [901])
        self.assertEqual(decision["action_taken"], "rerun-failed")
        self.assertEqual(decision["error"], "rerun_dispatch_failed")
        self.assertFalse(decision["executed"])

    def test_watch_reports_new_attempt_success_without_chaining(self):
        payloads = [
            run_payload(external_jobs()),
            run_payload(external_jobs()),
            run_payload(external_jobs(), attempt=2, conclusion=None,
                        status="in_progress"),
            run_payload([], attempt=2, conclusion="success"),
        ]
        client = FakeGhClient(payloads, EXTERNAL_LOGS)
        with patch("bci.time.sleep") as sleep:
            decision, exit_code = rerun_run(
                901, apply_rerun=True, watch=True, client=client,
            )
        self.assertEqual(exit_code, 0)
        self.assertEqual(client.rerun_calls, [901])
        self.assertEqual(decision["watch"], {
            "attempt": 2, "conclusion": "success", "status": "success",
        })
        sleep.assert_called_once()

    def test_watch_failure_terminates_without_a_second_rerun(self):
        payloads = [
            run_payload(external_jobs()),
            run_payload(external_jobs()),
            run_payload([], attempt=2, conclusion="failure"),
        ]
        client = FakeGhClient(payloads, EXTERNAL_LOGS)
        with patch("bci.time.sleep") as sleep:
            decision, exit_code = rerun_run(
                901, apply_rerun=True, watch=True, client=client,
            )
        self.assertEqual(exit_code, 4)
        self.assertEqual(client.rerun_calls, [901])
        self.assertEqual(decision["watch"]["status"], "failure")
        self.assertEqual(decision["watch"]["conclusion"], "failure")
        sleep.assert_not_called()

    def test_run_changed_before_dispatch_is_refused_without_rerun(self):
        payloads = [
            run_payload(external_jobs()),
            run_payload(external_jobs(), attempt=2),
        ]
        client = FakeGhClient(payloads, EXTERNAL_LOGS)
        decision, exit_code = rerun_run(901, apply_rerun=True, client=client)
        self.assertEqual(exit_code, 3)
        self.assertEqual(decision["reason"], "run_changed_before_dispatch")
        self.assertFalse(decision["eligible"])
        self.assertEqual(client.rerun_calls, [])

    def test_watch_requires_database_identity(self):
        unattributed = run_payload([], attempt=2, conclusion="success")
        del unattributed["databaseId"]
        payloads = [
            run_payload(external_jobs()),
            run_payload(external_jobs()),
            unattributed,
        ]
        client = FakeGhClient(payloads, EXTERNAL_LOGS)
        with patch("bci.time.sleep"):
            decision, exit_code = rerun_run(
                901, apply_rerun=True, watch=True, client=client,
            )
        self.assertEqual(exit_code, 4)
        self.assertEqual(client.rerun_calls, [901])
        self.assertEqual(decision["watch"]["status"], "unknown")


class GhRunClientTest(unittest.TestCase):
    def test_view_log_and_rerun_commands_are_bounded_and_repo_scoped(self):
        payload = run_payload(external_jobs())
        results = [
            SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr=""),
            SimpleNamespace(returncode=0, stdout="log line", stderr=""),
            SimpleNamespace(returncode=0, stdout="", stderr=""),
        ]
        client = GhRunClient()
        with patch("bci.subprocess.run", side_effect=results) as run_mock:
            self.assertEqual(client.view_run(901), payload)
            self.assertEqual(client.view_failed_logs(901, 11), "log line")
            client.rerun_failed(901)
        commands = [call.args[0] for call in run_mock.call_args_list]
        self.assertEqual(commands[0], [
            "gh", "run", "view", "901", "-R", "donardi-1997/bakata", "--json",
            "attempt,conclusion,databaseId,headSha,jobs,status,workflowName",
        ])
        self.assertEqual(commands[1], [
            "gh", "run", "view", "901", "--job", "11",
            "-R", "donardi-1997/bakata", "--log-failed",
        ])
        self.assertEqual(commands[2], [
            "gh", "run", "rerun", "901", "--failed", "-R", "donardi-1997/bakata",
        ])
        self.assertEqual(
            [call.kwargs["timeout"] for call in run_mock.call_args_list],
            [60, 120, 60],
        )

    def test_gh_failure_is_sanitized(self):
        result = SimpleNamespace(returncode=1, stdout="", stderr=SECRET)
        client = GhRunClient()
        with patch("bci.subprocess.run", return_value=result):
            with self.assertRaises(RerunUnavailable) as caught:
                client.view_run(901)
        self.assertNotIn(SECRET, str(caught.exception))


class RerunCliTest(unittest.TestCase):
    def test_main_prints_only_sanitized_json_and_propagates_refusal(self):
        jobs = [job(21, "browser_catalog", steps=[
            ("Browser QA — populated catalog and cart", "failure"),
        ])]
        fake = FakeGhClient(
            [run_payload(jobs)], {21: "AssertionError: " + SECRET},
        )
        stdout = io.StringIO()
        with patch("sys.argv", ["bci.py", "rerun", "901", "--apply"]), \
             patch("bci.GhRunClient", return_value=fake), \
             contextlib.redirect_stdout(stdout):
            exit_code = main()
        self.assertEqual(exit_code, 3)
        decision = json.loads(stdout.getvalue())
        self.assertEqual(decision["classification"], "code-failure")
        self.assertEqual(decision["run_id"], 901)
        self.assertNotIn(SECRET, stdout.getvalue())
        self.assertEqual(fake.rerun_calls, [])


if __name__ == "__main__":
    unittest.main()
