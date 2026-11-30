from datetime import datetime, timezone
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest

from intelligence.experiment_ledger import ExperimentLedger, Conflict, ZERO
from intelligence.experiment_learning import report
from test_campaign_economics import fixture
from test_experiment_learning import experiment


class ExperimentLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"experiments.sqlite"
        self.now = datetime(2026,10,1,tzinfo=timezone.utc)
        self.ledger = ExperimentLedger.initialize(self.path,archive_ref="test-archive",maturity_days=14,clock=lambda:self.now)
        self.addCleanup(self.ledger.close)

    def register(self, revision=0, eid="a", product="p", attribution="a", start="2026-10-02",end="2026-10-12",campaign=None):
        return self.ledger.register(revision,actor_ref="operator",experiment_ref=eid,product_ref=product,
                                    attribution_ref=attribution,starts_on=start,ends_on=end,
                                    campaign=fixture() if campaign is None else campaign)

    def actual(self):
        actual = experiment()["actual"].copy()
        actual.pop("recorded_on")
        return actual

    def reconcile(self, revision=1, eid="a", actual=None, sha=None):
        if sha is None:
            sha = self.ledger.snapshot()["events"][0]["data"]["baseline_sha256"]
        return self.ledger.reconcile(revision,actor_ref="reviewer",experiment_ref=eid,
                                     expected_baseline_sha256=sha,actual=self.actual() if actual is None else actual)

    def mature(self):
        self.now = datetime(2026,10,26,tzinfo=timezone.utc)

    def test_persistent_registration_and_learning(self):
        r=self.register()
        s=self.ledger.snapshot()
        self.assertEqual(s["revision"],1)
        self.assertEqual(s["events"][0]["previous_sha256"],ZERO)
        self.assertEqual(s["head_sha256"],r["sha256"])
        self.assertEqual(s["events"][0]["data"]["baseline"]["frozen_on"],"2026-10-01")
        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
        reopened=ExperimentLedger(self.path,archive_ref="test-archive",clock=lambda:self.now)
        try:
            self.assertEqual(reopened.snapshot(),s)
            self.mature()
            self.reconcile()
            inputs=reopened.learning_input("p",policy_ref="learning",min_completed=2)
            out=report(inputs)
            self.assertEqual(out["completed_count"],1)
            self.assertEqual(out["experiments"][0]["comparison"]["actual_net_minor"],-600000)
            self.assertEqual(reopened.snapshot()["events"][1]["previous_sha256"],r["sha256"])
        finally:
            reopened.close()

    def test_no_backdating_or_blocked_baseline(self):
        for start in ("2026-10-01","2026-09-30"):
            with self.assertRaises(ValueError):
                self.register(start=start)
        c=fixture()
        c["plan"]["max_loss_minor"]=0
        with self.assertRaises(ValueError):
            self.register(campaign=c)
        self.assertEqual(self.ledger.snapshot()["revision"],0)

    def test_stale_revision_two_connections(self):
        other=ExperimentLedger(self.path,archive_ref="test-archive",clock=lambda:self.now)
        try:
            self.register()
            with self.assertRaises(Conflict):
                other.register(0,actor_ref="other",experiment_ref="b",product_ref="q",attribution_ref="b",
                               starts_on="2026-10-02",ends_on="2026-10-12",campaign=fixture())
            self.assertEqual(other.snapshot()["revision"],1)
        finally:
            other.close()

    def test_overlap_duplicates_and_rollback(self):
        self.register()
        for kwargs in ({"eid":"a","product":"q","attribution":"b"},
                       {"eid":"b","product":"q","attribution":"a"},
                       {"eid":"b","product":"p","attribution":"b"}):
            with self.assertRaises(ValueError):
                self.register(1,**kwargs)
            self.assertEqual(self.ledger.snapshot()["revision"],1)
        self.register(1,eid="b",attribution="b",start="2026-10-12",end="2026-10-22")
        self.assertEqual(self.ledger.snapshot()["revision"],2)

    def test_reconcile_maturity_and_digest(self):
        self.register()
        with self.assertRaises(ValueError):
            self.reconcile()
        self.mature()
        with self.assertRaises(ValueError):
            self.reconcile(sha=ZERO)
        a=self.actual()
        a["recorded_on"]="2026-10-26"
        with self.assertRaises(ValueError):
            self.reconcile(actual=a)
        self.assertEqual(self.ledger.snapshot()["revision"],1)
        self.reconcile()
        with self.assertRaises(ValueError):
            self.reconcile(2)
        self.assertEqual(self.ledger.snapshot()["revision"],2)

    def test_duplicate_actual_evidence_across_products(self):
        self.register()
        self.register(1,eid="b",product="q",attribution="b")
        self.mature()
        self.reconcile(2)
        sha=self.ledger.snapshot()["events"][1]["data"]["baseline_sha256"]
        with self.assertRaises(ValueError):
            self.reconcile(3,eid="b",sha=sha)
        self.assertEqual(self.ledger.snapshot()["revision"],3)

    def test_append_only_sql_and_scope(self):
        self.register()
        db=self.ledger.db
        for sql in ("UPDATE events SET payload='x'","DELETE FROM events",
                    "INSERT OR REPLACE INTO events VALUES (1,'x','x')",
                    "UPDATE scope SET maturity_days=1","DELETE FROM scope",
                    "INSERT OR REPLACE INTO scope VALUES ('test-archive',1)"):
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(sql)
        self.assertEqual(self.ledger.snapshot()["revision"],1)

    def test_tampered_schema_and_clock_rollback(self):
        self.register()
        self.now=datetime(2026,9,30,tzinfo=timezone.utc)
        with self.assertRaises(ValueError):
            self.ledger.snapshot()
        self.mature()
        self.ledger.db.execute("DROP TRIGGER events_no_update")
        with self.assertRaises(ValueError):
            self.ledger.snapshot()

    def test_private_file_and_scope(self):
        with self.assertRaises(FileExistsError):
            ExperimentLedger.initialize(self.path,archive_ref="test-archive",maturity_days=14)
        with self.assertRaises(ValueError):
            ExperimentLedger(self.path,archive_ref="different")
        missing=Path(self.temp.name)/"missing.sqlite"
        with self.assertRaises(sqlite3.OperationalError):
            ExperimentLedger(missing,archive_ref="test-archive")
        self.assertFalse(missing.exists())

    def test_learning_includes_missing_outcomes(self):
        self.register()
        self.register(1,eid="b",attribution="b",start="2026-10-12",end="2026-10-22")
        self.mature()
        self.reconcile(2)
        out=report(self.ledger.learning_input("p",policy_ref="learning",min_completed=2))
        self.assertEqual(out["experiment_count"],2)
        self.assertEqual(out["completed_count"],1)
        self.assertIsNone(out["summary"])
        with self.assertRaises(ValueError):
            self.ledger.learning_input("other",policy_ref="learning",min_completed=2)


if __name__ == "__main__":
    unittest.main()
