import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1] / ".opencode/skills/bakata-prod-deploy/assets/deploy.py"
SPEC = importlib.util.spec_from_file_location("prod_deploy_skill", SOURCE)
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)

SHA, DIGEST = "a" * 40, "b" * 64
CLOSED = {"/": 200, "/shop/": 503, "/wp-login.php": 200, "/wp-json/": 403, "/wp-content/uploads/": 503,
          "/wp-cron.php": 503, "/xmlrpc.php": 503}
RECORD = {"outcome": "succeeded", "executor": {"sha": SHA, "verified": True, "state": "succeeded", "release": SHA}}
URL = b"https://github.com/donardi-1997/bakata/actions/runs/77\n"


def listed(number, title="SSH deploy production " + SHA):
    return {"databaseId": number, "displayTitle": title, "event": "workflow_dispatch"}


class LaunchTests(unittest.TestCase):
    listings = ([],)

    def launch(self, *, answer=URL, result="success", record=RECORD, before=CLOSED, after=CLOSED, waiting=()):
        """Run launch() with GitHub, the site and the runner replaced; return what an operator would see."""
        self.dispatches, self.killed, sites = [], [], [before] + [after] * 9

        def run(*argv, **_):
            if argv[:3] == ("gh", "workflow", "run"):
                self.dispatches.append(argv)
                if isinstance(answer, BaseException):
                    raise answer
                return answer
            return b""

        listings = list(self.listings)

        def process(argv, **_):
            if argv[:3] == ["gh", "run", "list"]:
                return types.SimpleNamespace(returncode=0, stdout=json.dumps(
                    listings.pop(0) if len(listings) > 1 else listings[0]).encode())
            if argv[0] == "taskkill":
                self.killed.append(argv)
            return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            def start(*_, stdout, **__):
                stdout.write(b"Listening for Jobs")
                stdout.flush()
                return types.SimpleNamespace(pid=4242)

            for name, value in {"commit": lambda name: SHA, "site": lambda: sites.pop(0), "listeners": lambda: [],
                                "runner_environment": dict, "run": run, "finished": lambda *_: result,
                                "record": lambda _: record,
                                "gh": lambda *_: [{"databaseId": 1, "status": s} for s in waiting]}.items():
                stack.enter_context(mock.patch.object(deploy, name, value))
            stack.enter_context(mock.patch.object(deploy.subprocess, "Popen", start))
            stack.enter_context(mock.patch.object(deploy.subprocess, "run", process))
            stack.enter_context(mock.patch.object(deploy.subprocess, "CREATE_NO_WINDOW", 0, create=True))
            stack.enter_context(mock.patch.object(deploy.tempfile, "gettempdir", lambda: folder))
            stack.enter_context(mock.patch.object(deploy.time, "sleep", lambda _: None))
            output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            try:
                deploy.launch(argparse.Namespace(sha=SHA, digest=DIGEST, operation="deploy", base=None, dry_run=False))
                failure = None
            except SystemExit as error:
                failure = str(error)
        return failure, output.getvalue()

    def test_a_healthy_deploy_ends_with_the_runner_off(self):
        failure, output = self.launch()
        self.assertIsNone(failure)
        self.assertIn("actions/runs/77", output)
        self.assertEqual(len(self.killed), 1)

    def test_the_runner_survives_when_the_dispatched_run_is_unknown_or_unfinished(self):
        for case in ({"answer": b""}, {"answer": SystemExit("STOP: gh failed")}, {"result": "unfinished"}):
            with self.subTest(case):
                failure, output = self.launch(**case)
                self.assertIsNotNone(failure)
                self.assertIn("LEFT ON (PID 4242)", output)
                self.assertEqual(self.killed, [])

    def test_a_failed_run_turns_the_runner_off_and_is_not_a_deploy(self):
        failure, _ = self.launch(result="failure", record={})
        self.assertIn("not deployed", failure)
        self.assertEqual(len(self.killed), 1)

    def test_a_receipt_without_verification_is_not_a_deploy(self):
        failure, _ = self.launch(record={**RECORD, "executor": {**RECORD["executor"], "verified": False}})
        self.assertIn("not deployed", failure)

    def test_a_502_on_any_route_blocks_before_and_fails_after(self):
        failing = {**CLOSED, "/shop/": 502}
        for before, after in ((failing, failing), (CLOSED, failing)):
            with self.subTest(before["/shop/"]):
                failure, _ = self.launch(before=before, after=after)
                self.assertIn("/shop/=502", failure)
                self.assertEqual(len(self.dispatches), 0 if before is failing else 1)

    def test_opening_the_store_by_accident_is_reported(self):
        self.assertIn("now open to the public: /shop/", self.launch(after={**CLOSED, "/shop/": 200})[0])

    def test_a_healthy_change_of_a_route_is_not_a_failure(self):
        self.assertIsNone(self.launch(before={**CLOSED, "/wp-json/": 404}, after={**CLOSED, "/wp-json/": 200})[0])

    def test_without_an_address_only_the_single_new_run_with_this_title_is_followed(self):
        other = listed(90, "SSH deploy production " + "c" * 40)
        self.listings = ([listed(5)], [other, listed(5)], [listed(91), other, listed(5)])
        failure, output = self.launch(answer=b"")
        self.assertIsNone(failure)
        self.assertIn("actions/runs/91", output)
        self.listings = ([], [listed(91), listed(92)])
        failure, output = self.launch(answer=b"")
        self.assertIn("not certain", failure)
        self.assertEqual(self.killed, [])

    def test_a_waiting_deploy_run_blocks(self):
        failure, _ = self.launch(waiting=["queued"])
        self.assertIn("another deploy run", failure)
        self.assertEqual(self.dispatches, [])


class FinishedTests(unittest.TestCase):
    def test_a_failed_query_is_asked_again(self):
        answers = [types.SimpleNamespace(returncode=1, stdout=b""),
                   types.SimpleNamespace(returncode=0, stdout=b'{"status":"completed","conclusion":"failure"}')]
        with mock.patch.object(deploy.subprocess, "run", lambda *_, **__: answers.pop(0)), \
                mock.patch.object(deploy.time, "sleep", lambda _: None):
            self.assertEqual(deploy.finished(77, 1), "failure")


if __name__ == "__main__":
    unittest.main()
