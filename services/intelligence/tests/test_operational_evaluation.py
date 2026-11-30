from datetime import datetime,timezone,timedelta
from pathlib import Path
import tempfile
import unittest
import sqlite3

from intelligence.experiment_ledger import ExperimentLedger
from intelligence.operational_evaluation import evaluate
from intelligence.operational_scheduler import initialize, run_once
from test_commercial_action import good
from test_campaign_economics import fixture


class OperationalEvaluationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=datetime(2026,9,30,tzinfo=timezone.utc)
        self.ledger=ExperimentLedger.initialize(self.root/"ledger.sqlite",archive_ref="fixture",maturity_days=14,clock=lambda:self.now)
        self.addCleanup(self.ledger.close)
        self.ledger.configure_budget(0,actor_ref="owner",policy_ref="budget",direct_spend_minor=52000000,loss_minor=115000000)
        g=good()
        for i,row in enumerate(g["learning"]["experiments"],1):
            b=row["baseline"]
            self.now=datetime.fromisoformat(b["frozen_on"]).replace(tzinfo=timezone.utc)
            self.ledger.register(i,actor_ref="operator",experiment_ref=b["experiment_ref"],product_ref=b["product_ref"],
                                 attribution_ref=b["attribution_ref"],starts_on=b["starts_on"],ends_on=b["ends_on"],campaign=b["campaign"])
        self.now=datetime(2026,11,6,tzinfo=timezone.utc)
        for i,row in enumerate(g["learning"]["experiments"],3):
            actual=row["actual"].copy()
            actual.pop("recorded_on")
            self.ledger.reconcile(i,actor_ref="reviewer",experiment_ref=row["baseline"]["experiment_ref"],
                                  expected_baseline_sha256=row["baseline_sha256"],actual=actual)
        self.now=datetime(2026,11,29,tzinfo=timezone.utc)
        policy={k:v for k,v in g["policy"].items() if not k.startswith("available_")}
        self.config={"schedule_ref":"daily","policy_ref":"review-policy","interval_days":1,"first_due":"2026-11-29",
                     "products":[{"product_ref":g["product_ref"],"policy":policy,"operations":g["operations"],
                                  "demand":g["demand"],"next_plan":g["next_plan"]}]}
        self.path=self.root/"evaluations.sqlite"

    def test_authoritative_balances_and_history(self):
        result=evaluate(self.ledger,self.config)
        self.assertEqual(result["available_spend_minor"],20000000)
        self.assertEqual(result["available_loss_minor"],115000000)
        r=result["rows"][0]
        self.assertEqual(r["observed"]["net_minor"],25000000)
        self.assertEqual(r["analytical_recommendation"],"scale")
        self.assertEqual(r["recommendation"],"hold")
        self.assertIn("historical-baseline-unlinked",r["evidence_gaps"])
        self.assertIn("historical-outcome-manual",r["evidence_gaps"])
        self.assertFalse(result["spend_authorized"])

    def test_caller_cannot_override_balances_or_history(self):
        row=self.config["products"][0]
        row["policy"]["available_direct_spend_minor"]=1
        with self.assertRaises(ValueError):
            evaluate(self.ledger,self.config)
        row["policy"].pop("available_direct_spend_minor")
        row["learning"]={}
        with self.assertRaises(ValueError):
            evaluate(self.ledger,self.config)

    def test_all_registered_products_required(self):
        self.config["products"][0]["product_ref"]="other"
        with self.assertRaisesRegex(ValueError,"omits registered"):
            evaluate(self.ledger,self.config)

    def test_periodic_coalescing_and_changes(self):
        initialize(self.path,"fixture",self.config)
        first=run_once(self.path,self.ledger,self.config)
        self.assertEqual(first["status"],"evaluated")
        self.assertEqual(first["record"]["evaluation"]["slot"],"2026-11-29")
        self.assertEqual(run_once(self.path,self.ledger,self.config)["status"],"already-evaluated")
        self.now+=timedelta(days=5)
        second=run_once(self.path,self.ledger,self.config)
        self.assertEqual(second["record"]["evaluation"]["slot"],"2026-12-04")
        self.assertEqual(second["record"]["previous_sha256"],first["sha256"])
        self.assertIn("demand-window-expired",second["record"]["changes"][0]["added_flags"])
        self.assertEqual(self.ledger.snapshot()["revision"],5)

    def test_not_due_and_exclusive_file(self):
        self.config["first_due"]="2026-12-01"
        initialize(self.path,"fixture",self.config)
        self.assertEqual(run_once(self.path,self.ledger,self.config)["status"],"not-due")
        with self.assertRaises(FileExistsError):
            initialize(self.path,"fixture",self.config)

    def test_schedule_identity_and_clock(self):
        initialize(self.path,"fixture",self.config)
        run_once(self.path,self.ledger,self.config)
        self.config["interval_days"]=2
        with self.assertRaisesRegex(ValueError,"scope changed"):
            run_once(self.path,self.ledger,self.config)
        self.config["interval_days"]=1
        self.now-=timedelta(days=1)
        with self.assertRaises(ValueError):
            run_once(self.path,self.ledger,self.config)

    def test_immutable_archive(self):
        initialize(self.path,"fixture",self.config)
        run_once(self.path,self.ledger,self.config)
        db=sqlite3.connect(self.path)
        try:
            for sql in ("UPDATE runs SET payload='x'","DELETE FROM runs","INSERT OR REPLACE INTO runs VALUES ('2026-11-29','x','x')"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(sql)
            db.execute("DROP TRIGGER runs_no_update")
            db.commit()
        finally:
            db.close()
        with self.assertRaisesRegex(ValueError,"schema"):
            run_once(self.path,self.ledger,self.config)

    def test_overrun_precedence(self):
        # New reservations consume shared capacity; actual overrun remains truthful.
        self.ledger.register(5,actor_ref="operator",experiment_ref="next",product_ref="product-fixture",
                             attribution_ref="attr-next",starts_on="2026-11-30",ends_on="2026-12-02",campaign=fixture())
        b=self.ledger.snapshot()["events"][-1]["data"]
        self.now=datetime(2026,12,16,tzinfo=timezone.utc)
        actual=dict(evidence_ref="overrun",reconciled=True,placed_orders=0,retained_orders=0,failed_delivery_orders=0,
                    returned_orders=0,retained_revenue_minor=0,retained_cost_minor=0,failed_delivery_loss_minor=0,
                    return_loss_minor=0,ad_spend_minor=17000000,fixed_test_cost_minor=0)
        self.ledger.reconcile(6,actor_ref="reviewer",experiment_ref="next",expected_baseline_sha256=b["baseline_sha256"],actual=actual)
        r=evaluate(self.ledger,self.config)
        self.assertEqual(r["rows"][0]["recommendation"],"suspend")
        self.assertIn("ledger-budget-frozen",r["rows"][0]["risk_flags"])

if __name__=="__main__":
    unittest.main()
