import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import bab
import bab_workspace as workspace

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(ROOT / "scripts" / "bab.py")]


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "bus"
        bab.init_bus(self.root)

    def tearDown(self):
        self.temporary.cleanup()


class TaskTest(WorkspaceCase):
    def test_dependency_blocks_then_becomes_ready(self):
        first = workspace.add_task(self.root, "foundation", "A1", priority="high")
        second = workspace.add_task(self.root, "consumer", "A2", depends_on=[first["id"]])
        rows = {row["id"]: row for row in workspace.list_tasks(self.root)}
        self.assertFalse(rows[second["id"]]["ready"])
        self.assertEqual(rows[second["id"]]["blocked_by"], [first["id"]])
        workspace.update_task(self.root, first["id"], status="done")
        rows = {row["id"]: row for row in workspace.list_tasks(self.root)}
        self.assertTrue(rows[second["id"]]["ready"])
        self.assertEqual(rows[second["id"]]["blocked_by"], [])

    def test_update_owner_status_and_priority(self):
        task = workspace.add_task(self.root, "work", "A1")
        updated = workspace.update_task(self.root, task["id"], status="in-progress",
                                        owner="A2", priority="urgent", checkpoint="half")
        self.assertEqual(updated["status"], "in-progress")
        self.assertEqual(updated["owner"], "A2")
        self.assertEqual(updated["priority"], "urgent")
        self.assertEqual(updated["checkpoint"], "half")

    def test_unknown_dependency_and_cycles_are_rejected(self):
        task = workspace.add_task(self.root, "one", "A1")
        with self.assertRaisesRegex(ValueError, "unknown task dependency"):
            workspace.add_task(self.root, "two", "A1", depends_on=["task-missing"])
        second = workspace.add_task(self.root, "two", "A1", depends_on=[task["id"]])
        with self.assertRaisesRegex(ValueError, "dependency cycle"):
            workspace.update_task(self.root, task["id"], add_dependency=[second["id"]])

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            workspace.add_task(self.root, "", "A1")
        with self.assertRaises(ValueError):
            workspace.add_task(self.root, "x", "A9")
        with self.assertRaises(ValueError):
            workspace.add_task(self.root, "x", "A1", priority="critical")
        with self.assertRaises(ValueError):
            workspace.update_task(self.root, "task-missing", status="done")

    def test_concurrent_adds_do_not_lose_tasks(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            tasks = list(pool.map(lambda index: workspace.add_task(
                self.root, f"task {index}", bab.AGENTS[index % 5]), range(20)))
        self.assertEqual(len({task["id"] for task in tasks}), 20)
        self.assertEqual(len(workspace.list_tasks(self.root)), 20)


class ClaimTest(WorkspaceCase):
    def test_claim_conflict_and_release(self):
        record = workspace.claim_resource(self.root, "file:scripts/bab.py", "A1", ttl=600)
        self.assertEqual(record["agent"], "A1")
        with self.assertRaisesRegex(ValueError, "already claimed"):
            workspace.claim_resource(self.root, "file:scripts/bab.py", "A2")
        with self.assertRaisesRegex(ValueError, "already claimed"):
            workspace.claim_resource(self.root, "file:scripts", "A2")
        with self.assertRaisesRegex(ValueError, "owned by A1"):
            workspace.release_resource(self.root, "file:scripts/bab.py", "A2")
        self.assertTrue(workspace.release_resource(self.root, "file:scripts/bab.py", "A1")["released"])
        self.assertEqual(workspace.claims_view(self.root), [])

    def test_expired_claim_is_recoverable(self):
        workspace.claim_resource(self.root, "port:19740", "A1", ttl=60, now=1000)
        with self.assertRaises(ValueError):
            workspace.claim_resource(self.root, "port:19740", "A2", now=1030)
        recovered = workspace.claim_resource(self.root, "port:19740", "A2", now=2000)
        self.assertEqual(recovered["agent"], "A2")
        self.assertEqual(workspace.claims_view(self.root), [])

    def test_force_and_validation(self):
        workspace.claim_resource(self.root, "component:checkout", "A1", ttl=600)
        forced = workspace.claim_resource(self.root, "component:checkout", "A2",
                                          ttl=600, force=True)
        self.assertEqual(forced["agent"], "A2")
        for resource in ("", "unknown:x", "port:70000", "file:"):
            with self.subTest(resource), self.assertRaises(ValueError):
                workspace.claim_resource(self.root, resource, "A1")
        with self.assertRaises(ValueError):
            workspace.claim_resource(self.root, "file:x", "A1", ttl=1)

    def test_concurrent_claim_has_one_winner(self):
        def attempt(index):
            try:
                return workspace.claim_resource(self.root, "file:scripts/bci.py",
                                                bab.AGENTS[index % 5], ttl=600)["agent"]
            except ValueError:
                return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(attempt, range(5)))
        winners = [value for value in results if value]
        self.assertEqual(len(winners), 1)


class CheckpointTest(WorkspaceCase):
    def test_checkpoints_are_appended_and_state_updated(self):
        workspace.record_checkpoint(self.root, "A1", "first", task="task-1")
        workspace.record_checkpoint(self.root, "A1", "second")
        lines = workspace.checkpoints_path(self.root, "A1").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["note"], "first")
        state = bab.read_state(self.root, "A1")
        self.assertEqual(state["checkpoint"], "second")

    def test_secret_like_checkpoint_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "secret-like"):
            workspace.record_checkpoint(self.root, "A1", "password=hunter2")
        with self.assertRaises(ValueError):
            workspace.record_checkpoint(self.root, "A1", "")


class WorkspaceViewTest(WorkspaceCase):
    def test_aggregate_merges_agents_sessions_tasks_claims_and_sandboxes(self):
        supervisor_root = self.base / "supervisor"
        supervisor_root.mkdir()
        (supervisor_root / "registry.json").write_text(json.dumps({
            "schema": "bakata-supervisor-registry-v1",
            "sessions": {"ses_x": {"agent": "A1", "session_id": "ses_x",
                                   "worktree": "C:/wt/a1", "consent": True}},
        }), encoding="utf-8")
        sandbox_root = self.base / "sandboxes"
        (sandbox_root / "control").mkdir(parents=True)
        (sandbox_root / "control" / ".env").write_text(
            "COMPOSE_PROJECT_NAME=bakata-sbx-aaaa11-control\nWP_PORT=19740\n"
            "WP_URL=http://localhost:19740\nMAILPIT_HTTP_PORT=19741\n", encoding="utf-8")
        bab.update_state(self.root, "A1", goal="goal", worktree="C:/wt/a1",
                         responsibility="Control")
        task = workspace.add_task(self.root, "ready task", "A1")
        workspace.claim_resource(self.root, "port:19740", "A1", task=task["id"], ttl=600)
        payload = workspace.workspace(
            self.root, supervisor_root=supervisor_root, sandbox_root=sandbox_root,
            active_sessions={"A1": {"session_id": "ses_x", "active": True}},
        )
        self.assertEqual(payload["schema"], "bakata-agent-bus-workspace-v1")
        self.assertEqual(payload["control"]["registered"], 1)
        self.assertEqual(payload["control"]["tasks"], 1)
        self.assertEqual(payload["control"]["ready_tasks"], 1)
        self.assertEqual(payload["control"]["claims"], 1)
        self.assertEqual(payload["control"]["sessions_mapped"], 1)
        self.assertEqual(payload["sandboxes"][0]["ports"]["WP_PORT"], 19740)
        candidate = payload["reactivation_candidates"][0]
        self.assertEqual(candidate["agent"], "A1")
        self.assertTrue(candidate["session_active"])
        self.assertEqual(candidate["reason"], "session busy")
        row = next(item for item in payload["agents"] if item["id"] == "A1")
        self.assertEqual(row["session_id"], "ses_x")
        self.assertEqual(row["claims"], ["port:19740"])

    def test_unknown_session_is_not_reported_inactive(self):
        payload = workspace.workspace(
            self.root, supervisor_root=self.base / "empty-supervisor",
            sandbox_root=self.base / "no-sandboxes")
        row = next(item for item in payload["agents"] if item["id"] == "A1")
        self.assertEqual(row["session_active"], "unknown")
        self.assertIsNone(row["session_id"])

    def test_empty_bus_is_backward_compatible(self):
        payload = workspace.workspace(self.root, sandbox_root=self.base / "no-sandboxes")
        self.assertEqual(payload["tasks"]["total"], 0)
        self.assertEqual(payload["claims"]["active"], 0)
        self.assertEqual(payload["sandboxes"], [])

    def test_informational_mail_does_not_create_a_candidate(self):
        bab.send_message(self.root, "A2", "A1", "ack", "just ack", "x")
        payload = workspace.workspace(
            self.root, supervisor_root=self.base / "empty-supervisor",
            sandbox_root=self.base / "no-sandboxes")
        row = next(item for item in payload["agents"] if item["id"] == "A1")
        self.assertEqual(row["pending_triage"],
                         {"action": 0, "resolved": 0, "informational": 1})
        self.assertFalse(any(item["agent"] == "A1"
                             for item in payload["reactivation_candidates"]))
        self.assertEqual(payload["control"]["pending_action"], 0)
        self.assertEqual(payload["control"]["pending_informational"], 1)

    def test_invalid_supervisor_registry_is_rejected(self):
        supervisor_root = self.base / "bad-supervisor"
        supervisor_root.mkdir()
        (supervisor_root / "registry.json").write_text('{"sessions": []}', encoding="utf-8")
        with self.assertRaises(ValueError):
            workspace.load_session_registry(supervisor_root)


class WorkspaceCliTest(WorkspaceCase):
    def cli(self, *args, timeout=90):
        return subprocess.run(
            [*CLI, "workspace", "--root", str(self.root), *[str(arg) for arg in args]],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )

    def test_task_claim_checkpoint_and_board(self):
        added = self.cli("task", "add", "--title", "CLI task", "--owner", "A1")
        self.assertEqual(added.returncode, 0, added.stderr)
        task_id = added.stdout.split()[0]
        listed = self.cli("task", "list", "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout)["tasks"][0]["id"], task_id)
        claimed = self.cli("claim", "file:scripts/bab.py", "--agent", "A1", "--task", task_id)
        self.assertEqual(claimed.returncode, 0, claimed.stderr)
        checkpoint = self.cli("checkpoint", "--agent", "A1", "--note", "halfway")
        self.assertEqual(checkpoint.returncode, 0, checkpoint.stderr)
        board = self.cli("board", "--json")
        self.assertEqual(board.returncode, 0, board.stderr)
        payload = json.loads(board.stdout)
        self.assertEqual(payload["control"]["tasks"], 1)
        self.assertEqual(payload["control"]["claims"], 1)
        released = self.cli("release", "file:scripts/bab.py", "--agent", "A1")
        self.assertEqual(released.returncode, 0, released.stderr)

    def test_claim_conflict_exits_two(self):
        self.cli("claim", "component:checkout", "--agent", "A1")
        conflict = self.cli("claim", "component:checkout", "--agent", "A2")
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("already claimed", conflict.stderr)


if __name__ == "__main__":
    unittest.main()
