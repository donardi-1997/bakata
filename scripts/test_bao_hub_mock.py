#!/usr/bin/env python3
"""Pure local synthetic acceptance harness; no service, network, or model calls."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path


TRANSITIONS = {
    "proposed": {"ready", "cancelled"},
    "ready": {"in_progress", "blocked", "cancelled"},
    "in_progress": {"blocked", "in_review", "cancelled"},
    "blocked": {"ready", "cancelled"},
    "in_review": {"accepted", "rejected"},
    "rejected": {"ready", "cancelled"},
    "accepted": set(),
    "cancelled": set(),
}
ROLE_ACTIONS = {
    "owner": {"task.create", "task.approve", "job.cancel", "system.pause", "budget.reserve", "audit.read"},
    "reviewer": {"task.review", "audit.read"},
    "worker": {"job.claim", "job.complete"},
    "viewer": {"audit.read"},
}
SENSITIVE_KEYS = {"token", "secret", "password", "email", "customer", "prompt"}


def validate_dag(dependencies: dict[str, list[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node not in dependencies:
            raise ValueError(f"unknown dependency: {node}")
        if node in visiting:
            raise ValueError("dependency cycle")
        if node in visited:
            return
        visiting.add(node)
        for prerequisite in dependencies[node]:
            visit(prerequisite)
        visiting.remove(node)
        visited.add(node)

    for task_id in dependencies:
        visit(task_id)
    return True


def transition(current: str, target: str) -> str:
    if target not in TRANSITIONS.get(current, set()):
        raise ValueError(f"invalid task transition: {current}->{target}")
    return target


def approval_matches(approval: dict, *, task_id: str, revision: int, scope_hash: str) -> bool:
    return (
        approval.get("task_id") == task_id
        and approval.get("task_revision") == revision
        and approval.get("scope_hash") == scope_hash
        and approval.get("decision") == "approved"
    )


def authorize(role: str, action: str) -> bool:
    return action in ROLE_ACTIONS.get(role, set())


def redact(event: dict) -> dict:
    """Allowlist metadata and drop known sensitive keys at every nesting level."""
    def clean(value):
        if isinstance(value, dict):
            return {
                key: clean(child)
                for key, child in value.items()
                if key.lower() not in SENSITIVE_KEYS
            }
        if isinstance(value, list):
            return [clean(child) for child in value]
        return value
    return clean(event)


class MockQueue:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("""CREATE TABLE jobs (
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL, idempotency_key TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL, lease_owner TEXT, lease_until INTEGER
        )""")
        self.paused = False
        self.db.commit()

    def enqueue(self, job_id: str, task_id: str, key: str, *, max_attempts: int = 2) -> str:
        self.db.execute(
            "INSERT OR IGNORE INTO jobs(id,task_id,idempotency_key,status,max_attempts) VALUES(?,?,?,'queued',?)",
            (job_id, task_id, key, max_attempts),
        )
        self.db.commit()
        return self.db.execute("SELECT id FROM jobs WHERE idempotency_key=?", (key,)).fetchone()[0]

    def claim(self, worker: str, now: int, lease_seconds: int = 10):
        if self.paused:
            return None
        self.db.execute("BEGIN IMMEDIATE")
        row = self.db.execute(
            """SELECT id,attempts,max_attempts FROM jobs
               WHERE status='queued' OR (status='leased' AND lease_until<=?)
               ORDER BY id LIMIT 1""",
            (now,),
        ).fetchone()
        if row is None or row[1] >= row[2]:
            self.db.commit()
            return None
        job_id, attempts, _ = row
        self.db.execute(
            "UPDATE jobs SET status='leased',attempts=?,lease_owner=?,lease_until=? WHERE id=?",
            (attempts + 1, worker, now + lease_seconds, job_id),
        )
        self.db.commit()
        return job_id

    def retry(self, job_id: str) -> bool:
        row = self.db.execute(
            "SELECT attempts,max_attempts,status FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        if row is None or row[2] != "failed" or row[0] >= row[1]:
            return False
        self.db.execute("UPDATE jobs SET status='queued' WHERE id=?", (job_id,))
        self.db.commit()
        return True

    def finish(self, job_id: str, worker: str, status: str) -> bool:
        if status not in {"succeeded", "failed"}:
            raise ValueError("unsupported terminal state")
        cursor = self.db.execute(
            """UPDATE jobs SET status=?,lease_owner=NULL,lease_until=NULL
               WHERE id=? AND status='leased' AND lease_owner=?""",
            (status, job_id, worker),
        )
        self.db.commit()
        return cursor.rowcount == 1

    def cancel(self, job_id: str) -> bool:
        cursor = self.db.execute(
            """UPDATE jobs SET status=CASE WHEN status='queued' THEN 'cancelled'
                    WHEN status='leased' THEN 'cancel_requested' ELSE status END
               WHERE id=? AND status IN ('queued','leased')""",
            (job_id,),
        )
        self.db.commit()
        return cursor.rowcount == 1

    def status(self, job_id: str) -> str:
        return self.db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()[0]


def reserve_budget(db_path: Path, limit: int, amount: int) -> bool:
    """Conditional update under an immediate transaction; amounts are integer minor units."""
    connection = sqlite3.connect(db_path, timeout=10)
    try:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "UPDATE budget SET reserved=reserved+? WHERE id=1 AND reserved+?<=?",
            (amount, amount, limit),
        )
        connection.commit()
        return cursor.rowcount == 1
    finally:
        connection.close()


class MockHubAcceptance(unittest.TestCase):
    def test_dag_accepts_valid_graph_and_rejects_cycle_or_missing_node(self):
        self.assertTrue(validate_dag({"a": [], "b": ["a"], "c": ["a", "b"]}))
        with self.assertRaisesRegex(ValueError, "cycle"):
            validate_dag({"a": ["b"], "b": ["a"]})
        with self.assertRaisesRegex(ValueError, "unknown"):
            validate_dag({"a": ["missing"]})

    def test_task_state_machine_rejects_skipping_review(self):
        state = transition("proposed", "ready")
        state = transition(state, "in_progress")
        self.assertEqual(transition(state, "in_review"), "in_review")
        with self.assertRaisesRegex(ValueError, "invalid"):
            transition("in_progress", "accepted")

    def test_queue_deduplicates_and_lease_recovers_with_bounded_attempts(self):
        queue = MockQueue()
        self.assertEqual(queue.enqueue("j1", "t1", "key-1", max_attempts=3), "j1")
        self.assertEqual(queue.enqueue("other", "t1", "key-1"), "j1")
        self.assertEqual(queue.claim("worker-a", 100), "j1")
        self.assertEqual(queue.claim("worker-b", 111), "j1")
        self.assertFalse(queue.finish("j1", "worker-a", "succeeded"))
        self.assertTrue(queue.finish("j1", "worker-b", "failed"))
        self.assertTrue(queue.retry("j1"))
        self.assertEqual(queue.claim("worker-c", 122), "j1")
        self.assertTrue(queue.finish("j1", "worker-c", "failed"))
        self.assertFalse(queue.retry("j1"))

    def test_approval_is_bound_to_exact_revision_and_scope(self):
        approval = {"task_id": "t1", "task_revision": 4, "scope_hash": "abc", "decision": "approved"}
        self.assertTrue(approval_matches(approval, task_id="t1", revision=4, scope_hash="abc"))
        self.assertFalse(approval_matches(approval, task_id="t1", revision=5, scope_hash="abc"))
        self.assertFalse(approval_matches(approval, task_id="t1", revision=4, scope_hash="changed"))

    def test_rbac_denies_escalation_and_unknown_roles(self):
        self.assertTrue(authorize("worker", "job.claim"))
        self.assertFalse(authorize("worker", "task.approve"))
        self.assertFalse(authorize("unknown", "audit.read"))

    def test_audit_redacts_sensitive_fields_recursively(self):
        event = redact({"actor": "fixture", "prompt": "private", "meta": {"token": "fake", "task_id": "t1"}})
        self.assertEqual(event, {"actor": "fixture", "meta": {"task_id": "t1"}})

    def test_pause_and_cancel_are_cooperative_and_fail_closed(self):
        queue = MockQueue()
        queue.enqueue("j1", "t1", "key-1")
        queue.paused = True
        self.assertIsNone(queue.claim("worker", 10))
        queue.paused = False
        self.assertEqual(queue.claim("worker", 10), "j1")
        self.assertTrue(queue.cancel("j1"))
        self.assertEqual(queue.status("j1"), "cancel_requested")

    def test_budget_reservation_is_atomic_under_concurrent_claimants(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "budget.sqlite"
            db = sqlite3.connect(path)
            try:
                db.execute("CREATE TABLE budget(id INTEGER PRIMARY KEY, reserved INTEGER NOT NULL)")
                db.execute("INSERT INTO budget VALUES(1,0)")
                db.commit()
            finally:
                db.close()
            barrier = threading.Barrier(2)
            outcomes: list[bool] = []

            def claimant():
                barrier.wait()
                outcomes.append(reserve_budget(path, 100, 60))

            threads = [threading.Thread(target=claimant) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sorted(outcomes), [False, True])
            db = sqlite3.connect(path)
            try:
                self.assertEqual(db.execute("SELECT reserved FROM budget WHERE id=1").fetchone()[0], 60)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
