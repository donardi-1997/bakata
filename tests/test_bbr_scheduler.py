"""Scheduler core: bounded admission, safe stop, dynamic state, idempotency."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bbr_scheduler as scheduler  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
