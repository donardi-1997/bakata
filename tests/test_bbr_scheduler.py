"""Scheduler core: bounded admission, safe stop, dynamic state, idempotency."""
import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bab  # noqa: E402
import bbr_scheduler as scheduler  # noqa: E402

REQ_A2 = "11111111-1111-4111-8111-111111111111"
REQ_A4 = "22222222-2222-4222-8222-222222222222"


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

    def test_stop_between_launches_is_immediate(self):
        checks = []

        def stop():
            checks.append(len(self.launched))
            return len(self.launched) >= 1

        result = self.serve(stop=stop)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual([item["agent"] for item in result["launched"]], ["A1"])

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
                       {"state": None}, {"launch": "x"}, {"stop": 1}, {"sleep": None}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.serve(**kwargs)


class WorkerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bab.init_bus(self.root, agents=["A0", "A2", "A4"])

    def deliver(self, request_id, recipient, mtype="request"):
        message = {
            "schema": bab.MESSAGE_SCHEMA, "id": request_id,
            "correlation_id": request_id,
            "sender": "A0" if mtype == "request" else "A2",
            "recipient": recipient if mtype == "request" else "A0",
            "timestamp": "2026-12-17T12:00:00Z",
            "type": mtype, "subject": "Synthetic", "content": "Synthetic",
            "priority": "normal", "references": [],
        }
        bab.validate_message(message)
        bab.publish_json(
            bab.inbox_dir(self.root, recipient) / bab.message_filename(message), message)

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

    def test_worker_launcher_uses_the_real_cycle_contract(self):
        calls = []

        def cycle(root, **kwargs):
            calls.append((root, kwargs))
            return {"status": "cycle-complete"}

        launcher = scheduler.worker_launcher(
            "root", cli="cli", session="ses", model="model", cycle=cycle)
        self.assertTrue(launcher("A2", "req-1"))
        self.assertEqual(calls[0][0], "root")
        self.assertTrue(calls[0][1]["apply"])
        self.assertTrue(calls[0][1]["dispatch_enabled"])
        self.assertTrue(calls[0][1]["publish_structured"])

    def test_worker_launcher_reports_non_complete_cycle(self):
        for result in ({"status": "stopped"}, {}, None, {"status": 7}):
            launcher = scheduler.worker_launcher(
                "root", cli="cli", session="ses", model="model",
                cycle=lambda root, **kwargs: result)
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

    def test_stop_wins_mid_cycle_and_launch_never_publishes(self):
        self.deliver(REQ_A2, "A2")
        self.deliver(REQ_A4, "A4")
        launched = []

        def launcher(agent, request_id):
            launched.append(agent)
            # Emergency stop raised by the operator while the cycle runs.
            (self.root / "bbr.stop").touch()
            return True

        result = scheduler.serve_worker(
            self.root, launcher=launcher,
            stop=lambda: (self.root / "bbr.stop").exists(),
            passes=1, sleep=lambda seconds: None)
        self.assertEqual(launched, ["A2"])  # A4 never launched after the stop
        self.assertEqual(result["status"], "stopped")
        # Dispatch is not publication: export stays independent and untouched.
        self.assertFalse((self.root / "bbr-exports").exists())

    def test_serve_worker_respects_stop(self):
        self.deliver(REQ_A2, "A2")
        launches = []
        result = scheduler.serve_worker(
            self.root, launcher=lambda agent, rid: launches.append(agent) or True,
            stop=lambda: True, passes=3, sleep=lambda seconds: None)
        self.assertEqual(result["status"], "stopped")
        self.assertEqual(launches, [])


if __name__ == "__main__":
    unittest.main()
