import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/ops-control"))
import bab_aggregate as bab

NOW = 1_800_000_000


def agent_row(**over):
    row = {"id": "A1", "registered": True, "active_session": True, "responsibility": "Control",
           "goal": "g", "task": "t", "blockers": 0, "pending_messages": 2,
           "checkpoint": "cp", "last_activity": "2026-12-10T10:00:00Z"}
    row.update(over)
    return row


def document(rows=None, **over):
    rows = rows if rows is not None else [agent_row()]
    counts = {"registered": sum(1 for r in rows if r["registered"]),
              "active": sum(1 for r in rows if r["active_session"] is True),
              "blockers": sum(r["blockers"] for r in rows),
              "pending_messages": sum(r["pending_messages"] for r in rows)}
    row = {"schema": "bakata-bab-aggregate-v1", "generated_at": NOW - 60,
           "source_digest": "a" * 64, "agents": rows, "counts": counts}
    row.update(over)
    return row


class BabAggregateTests(unittest.TestCase):
    def test_valid_document_separates_registered_from_active(self):
        view = bab.aggregate(document(), NOW)
        self.assertEqual(view["state"], "fresh")
        self.assertEqual(view["counts"], {"active": 1, "blockers": 0,
                                         "pending_messages": 2, "registered": 1})
        labels = bab.indicators(view)
        self.assertEqual((labels["registered"], labels["active"]), (1, 1))

    def test_registered_without_active_session(self):
        view = bab.aggregate(document([agent_row(active_session=False)]), NOW)
        self.assertEqual(bab.indicators(view)["active"], 0)
        self.assertEqual(bab.indicators(view)["registered"], 1)

    def test_active_requires_registered(self):
        self.assertEqual(bab.aggregate(document([agent_row(registered=False, active_session=True)]), NOW)["state"], "unknown")

    def test_invalid_rows(self):
        for broken in (agent_row(id="A0"), agent_row(blockers=-1), agent_row(blockers=True),
                       agent_row(extra="x"), agent_row(last_activity="now"),
                       agent_row(pending_messages=1.5)):
            self.assertEqual(bab.aggregate(document([broken]), NOW)["state"], "unknown", broken)
        self.assertEqual(bab.aggregate(document([agent_row(), agent_row()]), NOW)["state"], "unknown")

    def test_no_pii_secrets_or_commands(self):
        row = agent_row()
        row["command"] = "rm -rf /"
        self.assertEqual(bab.aggregate(document([row]), NOW)["state"], "unknown")
        self.assertEqual(bab.aggregate(document([agent_row(goal="line1\nline2")]), NOW)["state"], "unknown")

    def test_counts_must_match(self):
        counts = {"registered": 2, "active": 1, "blockers": 0, "pending_messages": 2}
        self.assertEqual(bab.aggregate(document(counts=counts), NOW)["state"], "unknown")

    def test_expiry_cap_returns_unknown_shape(self):
        generated = NOW - 60
        at_cap = bab.aggregate(document(), generated + 86400)
        self.assertEqual(at_cap["state"], "stale")
        self.assertEqual(len(at_cap["agents"]), 1)
        expired = bab.aggregate(document(), generated + 86401)
        self.assertEqual(expired["state"], "unknown")
        self.assertEqual(expired["agents"], [])
        self.assertEqual(expired["counts"], {"registered": None, "active": None,
                                             "blockers": None, "pending_messages": None})
        self.assertEqual(expired["sessions"], {"active": None, "unknown": None})
        self.assertEqual(expired["captured"], generated)
        self.assertEqual(bab.indicators(expired)["active"], "Sin verificar")
        self.assertEqual(bab.indicators(expired)["unknown"], "Sin verificar")
        far = bab.aggregate(document(), generated + 90000)
        self.assertEqual(far["state"], "unknown")
        self.assertEqual(far["agents"], [])

    def test_freshness_and_absence(self):
        self.assertEqual(bab.aggregate(document(), NOW + 2000)["state"], "stale")
        self.assertEqual(bab.aggregate(document(), NOW - 1000)["state"], "unknown")
        empty = bab.aggregate({}, NOW)
        self.assertEqual((empty["state"], empty["agents"]), ("unknown", None))
        self.assertEqual(bab.indicators(empty)["active"], "Sin verificar")
        self.assertEqual(bab.aggregate(document(), "bad")["state"], "unknown")


if __name__ == "__main__":
    unittest.main()


class ExtendedAgentTests(unittest.TestCase):
    def test_unknown_session_is_not_active(self):
        rows = [agent_row(active_session="unknown")]
        view = bab.aggregate(document(rows), NOW)
        self.assertEqual(view["state"], "fresh")
        labels = bab.indicators(view)
        self.assertEqual((labels["active"], labels["active_unknown"]), (0, 1))

    def test_a6_and_beyond_are_supported(self):
        rows = [agent_row(id="A6"), agent_row(id="A12")]
        counts = {"registered": 2, "active": 2, "blockers": 0, "pending_messages": 4}
        view = bab.aggregate(document(rows, counts=counts), NOW)
        self.assertEqual(view["state"], "fresh")
        self.assertEqual([r["id"] for r in view["agents"]], ["A6", "A12"])

    def test_invalid_session_values_rejected(self):
        for bad in ("active", 1, None):
            self.assertEqual(bab.aggregate(document([agent_row(active_session=bad)]), NOW)["state"], "unknown")
        self.assertEqual(bab.aggregate(document([agent_row(id="a1")]), NOW)["state"], "unknown")


class RealBusContractTests(unittest.TestCase):
    BUS_NOW = dt.datetime(2026, 12, 10, 17, 0, tzinfo=dt.timezone.utc)

    def bus(self, rows=None, counts=None, **meta_over):
        rows = rows if rows is not None else [
            {"id": "A1", "registered": True, "active_session": "unknown", "responsibility": "Control",
             "goal": "g", "task": None, "blockers": 0, "pending_messages": 2,
             "checkpoint": None, "session_id": None, "last_activity": "2026-12-10T14:40:44Z"}]
        base = {"agents": len(rows), "blockers": sum(r["blockers"] for r in rows), "cycles": 0,
                "invalid_messages": 0, "open_dependencies": 0,
                "pending_messages": sum(r["pending_messages"] for r in rows),
                "registered": sum(1 for r in rows if r["registered"]), "stale": 0}
        if counts:
            base.update(counts)
        meta = {"counts": base, "errors": [], "generated_at": "2026-12-10T16:54:22Z",
                "protocol_version": 1, "source_digest": "sha256:" + "b" * 64}
        meta.update(meta_over)
        return {"schema": "bakata-bab-aggregate-v1", "agents": rows, "meta": meta}

    def test_real_bus_document_is_accepted(self):
        view = bab.aggregate(self.bus(), self.BUS_NOW)
        self.assertEqual(view["state"], "fresh")
        self.assertEqual(view["sessions"], {"active": 0, "unknown": 1})
        labels = bab.indicators(view)
        self.assertEqual((labels["registered"], labels["active"], labels["unknown"]), (1, 0, 1))

    def test_real_bus_rejections(self):
        for broken in (self.bus(counts={"agents": 9}), self.bus(counts={"registered": 2}),
                       self.bus(rows=[dict(self.bus()["agents"][0], extra="x")]),
                       self.bus(generated_at="yesterday")):
            self.assertEqual(bab.aggregate(broken, self.BUS_NOW)["state"], "unknown", broken)

    def test_active_true_counts(self):
        rows = [dict(self.bus()["agents"][0], active_session=True)]
        self.assertEqual(bab.aggregate(self.bus(rows), self.BUS_NOW)["sessions"]["active"], 1)
