"""Offline worker concurrency regression tests."""
import sys
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bbr_worker


class WorkerConcurrencyTests(unittest.TestCase):
    def test_five_agents_overlap_and_failure_is_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agents = ["A1", "A2", "A3", "A4", "A5"]
            items = [{"id": a, "agent": a, "status": "imported", "issue": i}
                     for i, a in enumerate(agents, 1)]
            items.append({"id": "second", "agent": "A1", "status": "imported", "issue": 6})
            barrier = threading.Barrier(5, timeout=5)
            calls = []
            lock = threading.Lock()

            def dispatch(root, rid, **kwargs):
                with lock:
                    calls.append(rid)
                barrier.wait()
                if rid == "A3":
                    raise OSError("synthetic failure")
                return {"status": "process-exited"}

            with patch.object(bbr_worker.bbr_fs, "check_tree", return_value=root), \
                 patch.object(bbr_worker.bab, "validate_root", return_value=root), \
                 patch.object(bbr_worker.bbr_identity, "load_policy", return_value={}), \
                 patch.object(bbr_worker.bbr_discover, "discover",
                              return_value={"status": "scan-complete", "results": items}), \
                 patch.object(bbr_worker.bab, "read_inbox", return_value=([], [])), \
                 patch.object(bbr_worker, "session_route",
                              side_effect=lambda root, agent, *args: ("ses_" + agent, "model")), \
                 patch.object(bbr_worker.bbr_opencode, "dispatch", side_effect=dispatch):
                result = bbr_worker.cycle(root, cli="unused", session="unused",
                                          model="unused", apply=True, dispatch_enabled=True)
            self.assertCountEqual(calls, agents)
            self.assertEqual(result["status"], "cycle-complete")
            statuses = {item["agent"]: item["dispatch"] for item in result["results"]
                        if "dispatch" in item}
            self.assertEqual(statuses["A3"], "agent-blocked")
            self.assertEqual(sum(v == "process-exited" for v in statuses.values()), 4)


if __name__ == "__main__":
    unittest.main()
