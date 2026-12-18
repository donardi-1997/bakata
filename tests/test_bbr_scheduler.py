"""Scheduler core: bounded admission, safe stop, dynamic state, idempotency."""
import json
import sys
import tempfile
import threading
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bab  # noqa: E402
import bbr_scheduler as scheduler  # noqa: E402
import bbr_worker  # noqa: E402

REQ_A2 = "11111111-1111-4111-8111-111111111111"
REQ_A4 = "22222222-2222-4222-8222-222222222222"
REQ_A5 = "55555555-5555-4555-8555-555555555555"


def deliver_message(root, request_id, recipient, *, mtype="request", sender="A0",
                    references=(), content="Synthetic"):
    message = {
        "schema": bab.MESSAGE_SCHEMA, "id": request_id,
        "correlation_id": request_id,
        "sender": sender,
        "recipient": recipient,
        "timestamp": "2026-12-17T12:00:00Z",
        "type": mtype, "subject": "Synthetic", "content": content,
        "priority": "normal", "references": list(references),
    }
    bab.validate_message(message)
    bab.publish_json(
        bab.inbox_dir(root, recipient) / bab.message_filename(message), message)
    return message


def entry(running=0, available=True, queue=()):
    return {"running": running, "available": available, "queue": list(queue)}


class PlanTests(unittest.TestCase):
    def test_one_per_agent_and_five_global(self):
        state = {f"A{n}": entry(queue=[f"req-{n}"]) for n in range(1, 8)}
        admitted = scheduler.plan(state)
        self.assertEqual([item["agent"] for item in admitted["launch"]],
                         ["A1", "A2", "A3", "A4", "A5"])
        self.assertEqual(admitted["skipped"], {"A6": "global-limit", "A7": "global-limit"})

    def test_running_counts_consume_the_budget(self):
        state = {"A1": entry(running=1, queue=["r1"]), "A2": entry(queue=["r2"]),
                 "A3": entry(queue=["r3"])}
        admitted = scheduler.plan(state, max_global=2)
        self.assertEqual([item["agent"] for item in admitted["launch"]], ["A2"])
        self.assertEqual(admitted["skipped"]["A1"], "agent-limit")
        self.assertEqual(admitted["skipped"]["A3"], "global-limit")

    def test_unavailable_and_idle_are_skipped(self):
        state = {"A1": entry(available=False, queue=["r1"]), "A2": entry()}
        admitted = scheduler.plan(state)
        self.assertEqual(admitted["launch"], [])
        self.assertEqual(admitted["skipped"], {"A1": "unavailable", "A2": "idle"})

    def test_priority_is_the_queue_head(self):
        admitted = scheduler.plan({"A1": entry(queue=["first", "second"])})
        self.assertEqual(admitted["launch"], [{"agent": "A1", "request_id": "first"}])

    def test_caps_cannot_be_raised_by_the_caller(self):
        for kwargs in ({"max_per_agent": 2}, {"max_global": 6}, {"max_global": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                scheduler.plan({"A1": entry(queue=["r"])}, **kwargs)

    def test_invalid_state_is_rejected(self):
        for state in (None, [], {"A1": {"running": True, "available": True, "queue": []}},
                      {"A1": {"running": 0, "available": 1, "queue": []}},
                      {"A1": {"running": 0, "available": True, "queue": ["a", "a"]}},
                      {"A1": {"running": 0, "available": True, "queue": [1]}}):
            with self.subTest(state=state), self.assertRaises(ValueError):
                scheduler.plan(state)


class ServeTests(unittest.TestCase):
    def setUp(self):
        self.launched = []
        self.sleeps = []
        self.clock = 0

    def state(self):
        # Dynamic: each launched request fills the agent for the next pass.
        return {agent: entry(running=1 if any(item[0] == agent for item in self.launched) else 0,
                             queue=[agent + "-req"]) for agent in ("A1", "A2")}

    def launch(self, agent, request_id):
        self.launched.append((agent, request_id))
        return True

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def serve(self, **kwargs):
        options = {"state": self.state, "launch": self.launch, "stop": lambda: False,
                   "passes": 3, "sleep": self.sleep}
        options.update(kwargs)
        return scheduler.serve("root", **options)

    def test_bounded_loop_launches_each_request_once(self):
        result = self.serve()
        self.assertEqual(result["status"], "bounded")
        self.assertEqual(result["passes"], 3)
        self.assertEqual(result["launched"],
                         [{"agent": "A1", "request_id": "A1-req"},
                          {"agent": "A2", "request_id": "A2-req"}])
        self.assertEqual(self.sleeps, [15, 15])

    def test_stop_before_any_pass(self):
        result = self.serve(stop=lambda: True)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["passes"], 0)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.sleeps, [])

    def test_stop_prevents_the_next_pass(self):
        # Concurrent semantics: a stop prevents NEW passes/launches; the
        # admitted batch of the current pass completes and is reported.
        calls = {"n": 0}

        def stop():
            # clear at pass start and for both admitted items; true next pass.
            calls["n"] += 1
            return calls["n"] > 3

        result = self.serve(stop=stop)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(result["passes"], 1)
        self.assertEqual([item["agent"] for item in result["launched"]], ["A1", "A2"])

    def test_rejected_launch_is_retried_in_the_next_pass(self):
        attempts = []

        def launch(agent, request_id):
            attempts.append((agent, request_id))
            return agent != "A1" or attempts.count(("A1", request_id)) > 1

        result = self.serve(launch=launch)
        self.assertEqual(result["launched_count"], 2)
        self.assertEqual(attempts.count(("A1", "A1-req")), 2)  # rejected once, retried
        self.assertEqual(attempts.count(("A2", "A2-req")), 1)  # accepted once, never repeated

    def test_dependencies_and_bounds_are_strict(self):
        for kwargs in ({"passes": 0}, {"passes": True}, {"interval": 0},
                       {"state": None}, {"launch": "x"}, {"stop": 1}, {"sleep": None},
                       {"prepare": 1}, {"publish": "x"}, {"record": 2}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.serve(**kwargs)


class ServeHookTests(unittest.TestCase):
    """Per-pass import, independent publication and bounded recording."""

    def idle_state(self):
        return {"A1": entry(), "A2": entry()}

    def serve(self, **kwargs):
        options = {"state": self.idle_state, "launch": lambda agent, rid: True,
                   "stop": lambda: False, "passes": 1,
                   "sleep": lambda seconds: None}
        options.update(kwargs)
        return scheduler.serve("root", **options)

    def test_prepare_runs_once_per_pass_before_admission(self):
        order = []

        def prepare():
            order.append("prepare")
            return {"status": "scan-complete", "results": []}

        def state():
            order.append("state")
            return self.idle_state()

        self.serve(passes=2, prepare=prepare, state=state)
        self.assertEqual(order, ["prepare", "state", "prepare", "state", "prepare"])

    def test_prepare_error_is_isolated_in_the_pass_report(self):
        reports = []
        calls = {"n": 0}

        def prepare():
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("synthetic discovery failure")
            return {"status": "scan-complete",
                    "results": [{"id": REQ_A2, "agent": "A2", "status": "imported"}]}

        result = self.serve(passes=3, prepare=prepare, record=reports.append)
        self.assertEqual(result["passes"], 3)
        self.assertEqual(len(reports), 4)
        self.assertEqual(reports[-1]["status"], "drained")
        self.assertEqual([report["errors"] for report in reports[:-1]],
                         [[], [{"stage": "prepare", "error": "RuntimeError"}], []])
        self.assertEqual(reports[0]["scan"]["results"],
                         [{"id": REQ_A2, "agent": "A2", "status": "imported"}])
        self.assertEqual(result["stage_errors"],
                         [{"stage": "prepare", "error": "RuntimeError"}])

    def test_publish_runs_each_pass_without_active_agents(self):
        calls = []
        prepared = {"status": "scan-complete", "results": []}

        def publish(scan):
            calls.append(scan)
            return {"status": "publication-complete",
                    "results": [{"request": REQ_A2, "export": "published"}]}

        result = self.serve(passes=2, prepare=lambda: prepared, publish=publish)
        self.assertEqual(calls, [prepared, prepared, prepared])
        self.assertEqual(result["launched"], [])
        self.assertEqual(result["active"], [])

    def test_publish_error_is_isolated(self):
        reports = []

        def publish(scan):
            raise OSError("synthetic publication failure")

        result = self.serve(passes=2, publish=publish, record=reports.append)
        self.assertEqual(result["passes"], 2)
        self.assertEqual([report["errors"] for report in reports],
                         [[{"stage": "publish", "error": "OSError"}]] * 2)

    def test_record_receives_one_bounded_report_per_pass(self):
        reports = []
        self.serve(passes=2, record=reports.append)
        self.assertEqual([report["pass"] for report in reports[:-1]], [1, 2])
        self.assertEqual(reports[-1]["status"], "drained")
        for report in reports[:-1]:
            self.assertEqual(report["status"], "pass-complete")
            for key in ("scan", "results", "launched", "errors", "active", "counters"):
                self.assertIn(key, report)

    def test_record_error_is_isolated(self):
        def record(report):
            raise OSError("synthetic record failure")

        result = self.serve(passes=2, record=record)
        self.assertEqual(result["passes"], 2)
        self.assertEqual(result["stage_errors"],
                         [{"stage": "record", "error": "OSError"}] * 2
                         + [{"stage": "drain", "error": "OSError"}])

    def test_summary_counts_active_agents_not_all_registered(self):
        state = {agent: entry(queue=[agent + "-req"] if agent in ("A2", "A4") else [])
                 for agent in ("A1", "A2", "A3", "A4", "A5")}
        reports = []
        result = self.serve(passes=1, state=lambda: state, record=reports.append)
        self.assertEqual(reports[0]["active"], ["A2", "A4"])
        self.assertEqual(reports[0]["counters"]["active"], 2)
        self.assertEqual(result["active"], ["A2", "A4"])
        self.assertEqual(result["active_count"], 2)


class WorkerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bab.init_bus(self.root, agents=["A0", "A2", "A4", "A5"])

    def deliver(self, request_id, recipient, mtype="request"):
        if mtype == "request":
            deliver_message(self.root, request_id, recipient)
        else:
            deliver_message(self.root, request_id, "A0", mtype=mtype, sender="A2")

    def test_state_reads_queued_requests_per_agent(self):
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4", "response")  # lands in A0's mailbox
        state = scheduler.worker_state(self.root)
        self.assertEqual(state["A2"]["queue"], [REQ_A2])
        self.assertTrue(state["A2"]["available"])
        self.assertEqual(state["A4"]["queue"], [])
        self.assertEqual(state["A2"]["running"], 0)

    def test_running_map_is_validated(self):
        for bad in ({"A2": -1}, {"A2": True}, {"A2": "1"}, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                scheduler.worker_state(self.root, running=bad)

    def test_state_excludes_dispatched_and_in_flight_requests(self):
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4")
        (self.root / "bbr-dispatch").mkdir()
        (self.root / "bbr-dispatch" / (REQ_A2 + ".json")).write_text(
            "{}", encoding="utf-8")
        state = scheduler.worker_state(self.root, in_flight={REQ_A4})
        self.assertEqual(state["A2"]["queue"], [])
        self.assertEqual(state["A4"]["queue"], [])
        self.assertEqual(scheduler.worker_state(self.root)["A4"]["queue"], [REQ_A4])
        (self.root / "bbr-dispatch" / (REQ_A2 + ".json")).unlink()
        self.assertEqual(scheduler.worker_state(self.root)["A2"]["queue"], [REQ_A2])

    def test_in_flight_set_is_validated(self):
        for bad in ({"A2": 1}, [1], "request", {""}, [None]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                scheduler.worker_state(self.root, in_flight=bad)

    def test_serve_worker_dispatches_free_agents_once(self):
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4")
        launches = []

        def launcher(agent, request_id):
            launches.append((agent, request_id))
            return True

        result = scheduler.serve_worker(
            self.root, launcher=launcher, stop=lambda: False, passes=2,
            sleep=lambda seconds: None)
        self.assertEqual(result["status"], "bounded")
        self.assertEqual(sorted(agent for agent, _ in launches), ["A2", "A4"])
        self.assertEqual(result["launched_count"], 2)

    def test_worker_launcher_dispatches_per_request_and_agent(self):
        calls = []

        def dispatch(root, request_id, **kwargs):
            calls.append((root, request_id, kwargs))
            return {"status": "process-exited"}

        routes = {"A2": ("ses-a2", "model-a2"), "A5": ("ses-a5", "model-a5")}
        launcher = scheduler.worker_launcher(
            "root", cli="cli", session_routes=routes, dispatch=dispatch)
        self.assertTrue(launcher("A2", "req-1"))
        self.assertTrue(launcher("A5", "req-5"))
        self.assertEqual(calls[0][0], "root")
        self.assertEqual(calls[0][1], "req-1")
        self.assertEqual(calls[0][2]["agent"], "A2")
        self.assertEqual((calls[0][2]["session"], calls[0][2]["model"]), ("ses-a2", "model-a2"))
        self.assertEqual((calls[1][2]["session"], calls[1][2]["model"]), ("ses-a5", "model-a5"))
        self.assertTrue(calls[0][2]["apply"])
        with self.assertRaises(ValueError):
            launcher("A3", "req-3")

    def test_session_routes_file_is_loaded_fail_closed(self):
        import json as json_module
        self.deliver(REQ_A2, "A2")
        routes_path = self.root / "bbr-sessions.json"
        routes_path.write_text(json_module.dumps({"A2": {"session": "ses-a2", "model": "model-a2"}}), encoding="utf-8")
        self.assertEqual(scheduler.load_session_routes(self.root), {"A2": ("ses-a2", "model-a2")})
        for bad in ('{"A2": {"session": "only"}}', '{"X9": {"session": "s", "model": "m"}}', "not-json{",
                    '{"A2": {"session": "s", "model": "m"}, "A2": {"session": "s2", "model": "m2"}}', "{}"):
            routes_path.write_text(bad, encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                scheduler.load_session_routes(self.root)
        routes_path.unlink()
        with self.assertRaises(ValueError):
            scheduler.load_session_routes(self.root)

    def test_worker_launcher_reports_non_dispatched_status(self):
        for result in ({"status": "stopped"}, {"status": "already-attempted"}, {}, None, {"status": 7}):
            launcher = scheduler.worker_launcher(
                "root", cli="cli", session_routes={"A2": ("ses", "model")},
                dispatch=lambda root, request_id, **kwargs: result)
            if not isinstance(result, dict) or not isinstance(result.get("status"), str):
                with self.assertRaises(ValueError):
                    launcher("A2", "req-1")
            else:
                self.assertFalse(launcher("A2", "req-1"))

    def test_launcher_errors_are_isolated_per_agent(self):
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4")
        launched = []

        def launcher(agent, request_id):
            if agent == "A2":
                raise RuntimeError("synthetic agent crash")
            launched.append(agent)
            return True

        result = scheduler.serve_worker(
            self.root, launcher=launcher, stop=lambda: False, passes=1,
            sleep=lambda seconds: None)
        self.assertEqual(launched, ["A4"])
        self.assertEqual(result["errors"], [{"agent": "A2", "request_id": REQ_A2,
                                             "error": "RuntimeError"}])
        self.assertEqual(result["launched_count"], 1)

    def test_stop_ends_the_loop_and_launch_never_publishes(self):
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4")
        launched = []
        calls = {"n": 0}

        def launcher(agent, request_id):
            launched.append(agent)
            return True

        def stop():
            # Deterministic emergency stop: pass start clear, first item
            # admitted, second item refused.
            calls["n"] += 1
            return calls["n"] >= 3

        result = scheduler.serve_worker(
            self.root, launcher=launcher, stop=stop,
            passes=3, sleep=lambda seconds: None)
        self.assertEqual(sorted(launched), ["A2"])  # nothing admitted after the stop
        self.assertEqual(result["passes"], 1)
        self.assertEqual(result["status"], "stopped")
        # Dispatch is not publication: export stays independent and untouched.
        self.assertFalse((self.root / "bbr-exports").exists())

    def test_late_orders_run_while_a4_keeps_running(self):
        # A0's review: new orders for A2/A5 arrive AFTER A4 started and must
        # execute before A4 finishes (persistent pool, no batch barrier).
        import threading
        import time as time_module
        self.deliver(REQ_A4, "A4")
        a4_started = threading.Event()
        release_a4 = threading.Event()
        late_done = threading.Event()
        finished = []

        def launcher(agent, request_id):
            if agent == "A4":
                a4_started.set()
                release_a4.wait(20)
                finished.append("A4")
                return True
            finished.append(agent)
            if {"A2", "A5"} <= set(finished):
                late_done.set()
            return True

        holder = {}
        thread = threading.Thread(target=lambda: holder.update(
            result=scheduler.serve_worker(
                self.root, launcher=launcher, stop=lambda: False, passes=400,
                sleep=lambda seconds: time_module.sleep(0.005))))
        thread.start()
        self.assertTrue(a4_started.wait(10))
        # The orders arrive while A4 is still executing.
        self.deliver(REQ_A2, "A2")
        self.deliver("55555555-5555-4555-8555-555555555555", "A5")
        self.assertTrue(late_done.wait(10), "late orders must execute before A4 ends")
        self.assertNotIn("A4", finished)
        release_a4.set()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(finished), ["A2", "A4", "A5"])
        self.assertEqual(holder["result"]["launched_count"], 3)

    def test_other_agents_are_served_while_a4_keeps_running(self):
        # The real complaint from A0's review: a long execution for one agent
        # must not block the others (no batch barrier, no synchronous queue).
        import threading
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4")
        self.deliver("55555555-5555-4555-8555-555555555555", "A5")
        a4_started = threading.Event()
        release_a4 = threading.Event()
        others_done = threading.Event()
        finished = []

        def launcher(agent, request_id):
            if agent == "A4":
                a4_started.set()
                release_a4.wait(10)
                finished.append("A4")
                return True
            if not a4_started.wait(10):
                raise AssertionError("A4 never started")
            finished.append(agent)
            if {"A2", "A5"} <= set(finished):
                others_done.set()
            return True

        holder = {}
        thread = threading.Thread(target=lambda: holder.update(
            result=scheduler.serve_worker(
                self.root, launcher=launcher, stop=lambda: False, passes=1,
                sleep=lambda seconds: None)))
        thread.start()
        self.assertTrue(others_done.wait(10), "A2/A5 must finish while A4 is still blocked")
        self.assertFalse(release_a4.is_set())
        self.assertNotIn("A4", finished)
        release_a4.set()
        thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(finished), ["A2", "A4", "A5"])
        self.assertEqual(holder["result"]["launched_count"], 3)

    def test_serve_worker_respects_stop(self):
        self.deliver(REQ_A2, "A2")
        launches = []
        result = scheduler.serve_worker(
            self.root, launcher=lambda agent, rid: launches.append(agent) or True,
            stop=lambda: True, passes=3, sleep=lambda seconds: None)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(launches, [])


class ServeWorkerInFlightTests(unittest.TestCase):
    def test_same_agent_is_not_admitted_twice_while_in_flight(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bab.init_bus(root, agents=["A0", "A4"])
            deliver_message(root, REQ_A4, "A4")
            deliver_message(root, REQ_A5, "A4")  # second order for the same agent
            started = threading.Event()
            release = threading.Event()
            passes_done = threading.Event()
            calls = []
            sleeps = []

            def launcher(agent, request_id):
                calls.append(request_id)
                started.set()
                release.wait(10)
                return True

            def sleep(seconds):
                sleeps.append(seconds)
                if len(sleeps) >= 2:  # admission of passes 1 and 2 already ran
                    passes_done.set()

            thread = threading.Thread(target=lambda: scheduler.serve_worker(
                root, launcher=launcher, stop=lambda: False, passes=3,
                sleep=sleep))
            thread.start()
            try:
                self.assertTrue(started.wait(10))
                self.assertTrue(passes_done.wait(10))
                # While the first execution is in flight, the second order of
                # the same agent must not be admitted.
                self.assertEqual(calls, [REQ_A4])
            finally:
                release.set()
                thread.join(20)
            self.assertFalse(thread.is_alive())


class PublicationPassTests(unittest.TestCase):
    """The existing reply review path runs with no agent execution at all."""

    REPLY = "33333333-3333-4333-8333-333333333333"
    POLICY = {"repository": "owner/repo", "repository_id": 1,
              "author_id": 2, "publisher_id": 2}

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bab.init_bus(self.root, agents=["A0", "A2"])
        deliver_message(self.root, REQ_A2, "A2")
        deliver_message(self.root, self.REPLY, "A0", mtype="response",
                        sender="A2", references=[REQ_A2])

    def run_pass(self, scan, **kwargs):
        calls = []

        def publish(root, **options):
            calls.append(options)
            return {"status": "published"}

        with patch.object(bbr_worker.bbr_identity, "load_policy",
                          return_value=self.POLICY), \
             patch.object(bbr_worker.bbr_publish, "preview",
                          return_value={"sha256": "digest"}), \
             patch.object(bbr_worker.bbr_publish, "publish", side_effect=publish):
            result = bbr_worker.publication_pass(self.root, scan=scan, **kwargs)
        return result, calls

    def test_compact_reply_publishes_without_agents(self):
        scan = {"results": [{"id": REQ_A2, "agent": "A2", "issue": 7,
                             "status": "already-imported"}]}
        result, calls = self.run_pass(scan, publish_structured=True)
        self.assertEqual(result["status"], "publication-complete")
        self.assertEqual(result["results"],
                         [{"request": REQ_A2, "reply": self.REPLY,
                           "export": "published", "sha256": "digest"}])
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["apply"])
        self.assertTrue(calls[0]["structured"])
        self.assertEqual(calls[0]["issue_number"], 7)

    def test_full_text_reply_waits_for_exact_approval(self):
        scan = {"results": [{"id": REQ_A2, "agent": "A2", "issue": 7,
                             "status": "already-imported"}]}
        _result, calls = self.run_pass(scan)
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0]["apply"])
        self.assertFalse(calls[0]["structured"])
        (self.root / "bbr-approved").mkdir()
        (self.root / "bbr-approved" / (self.REPLY + ".sha256")).write_text(
            "digest\n", encoding="ascii")
        _result, calls = self.run_pass(scan, publish_reviewed=True)
        self.assertTrue(calls[0]["apply"])


class WorkerLastRecordTests(unittest.TestCase):
    def test_record_cycle_persists_bounded_pass_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bbr_worker.record_cycle(root, {
                "status": "pass-complete", "pass": 3,
                "scan": {"results": [{"issue": 1, "id": REQ_A2, "agent": "A2",
                                      "status": "imported"}]},
                "results": [{"request": REQ_A2, "agent": "A2",
                             "dispatch": "submitted"}],
                "launched": [{"request": REQ_A2, "agent": "A2",
                              "dispatch": "submitted"}],
                "errors": [{"stage": "prepare", "error": "RuntimeError"}],
                "active": ["A2"],
                "counters": {"queued": 1, "active": 1},
            })
            snapshot = json.loads(
                (root / "bbr-worker-last.json").read_text(encoding="utf-8"))
            self.assertEqual(snapshot["status"], "pass-complete")
            self.assertEqual(snapshot["pass"], 3)
            self.assertEqual(snapshot["launched"],
                             [{"request": REQ_A2, "agent": "A2",
                               "dispatch": "submitted"}])
            self.assertEqual(snapshot["errors"],
                             [{"stage": "prepare", "error": "RuntimeError"}])
            self.assertEqual(snapshot["counters"], {"active": 1, "queued": 1})
            self.assertEqual(snapshot["active"], ["A2"])

    def test_serve_records_last_json_each_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshots = []

            def record(report):
                bbr_worker.record_cycle(root, report)
                snapshots.append(json.loads(
                    (root / "bbr-worker-last.json").read_text(encoding="utf-8")))

            scheduler.serve(
                root, state=lambda: {"A1": entry()},
                launch=lambda agent, rid: True, stop=lambda: False,
                passes=2, sleep=lambda seconds: None, record=record)
            self.assertEqual([snapshot["pass"] for snapshot in snapshots[:-1]], [1, 2])
            self.assertEqual(snapshots[-1]["status"], "drained")
            self.assertTrue(all("counters" in snapshot for snapshot in snapshots[:-1]))


class ContinuousEntrypointTests(unittest.TestCase):
    """bbr_worker.main --continuous: argument gates and fail-closed blocked."""

    def run_main(self, argv):
        import contextlib
        import io
        from unittest.mock import patch

        import bbr_worker

        out = io.StringIO()
        with patch.object(sys, "argv", ["bbr_worker.py"] + argv), contextlib.redirect_stdout(out):
            try:
                code = bbr_worker.main()
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_continuous_requires_apply_import(self):
        code, _ = self.run_main(["--root", "root", "--cli", "cli", "--continuous"])
        self.assertNotEqual(code, 0)

    def test_continuous_rejects_a_fixed_session(self):
        code, _ = self.run_main(["--root", "root", "--cli", "cli", "--continuous",
                                 "--apply-import", "--session", "s", "--model", "m"])
        self.assertNotEqual(code, 0)

    def test_continuous_requires_explicit_dispatch(self):
        code, _ = self.run_main(["--root", "root", "--cli", "cli",
                                 "--continuous", "--apply-import"])
        self.assertNotEqual(code, 0)

    def test_continuous_without_routes_reports_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = self.run_main(["--root", tmp, "--cli", "cli",
                                       "--continuous", "--apply-import", "--enable-dispatch"])
        self.assertEqual(code, 2)
        self.assertIn('"status": "blocked"', out)
        self.assertIn('"error": "ValueError"', out)

    def test_continuous_wires_import_publication_and_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = {}

            def fake_serve(root, **kwargs):
                captured.update(kwargs)
                return {"status": "bounded"}

            with patch.object(scheduler, "load_session_routes",
                              return_value={"A2": ("ses_a2", "opencode/model-free")}), \
                 patch.object(scheduler, "serve_worker", side_effect=fake_serve):
                code, out = self.run_main(["--root", tmp, "--cli", "cli", "--continuous",
                                           "--apply-import", "--enable-dispatch"])
            self.assertEqual(code, 0)
            self.assertIn('"status": "bounded"', out)
            for hook in ("prepare", "publish", "record"):
                self.assertTrue(callable(captured[hook]), hook)
            captured["record"]({"status": "pass-complete", "pass": 1,
                                "scan": {"results": []}, "results": [],
                                "launched": [], "errors": [], "active": [],
                                "counters": {"passes": 1}})
            self.assertTrue((Path(tmp) / "bbr-worker-last.json").is_file())


if __name__ == "__main__":
    unittest.main()
