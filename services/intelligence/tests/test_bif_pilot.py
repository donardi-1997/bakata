"""BIF-14A: bounded end-to-end offline acceptance with actual private ledgers."""
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from intelligence.bif_capture import prepare_fixture
from intelligence.bif_catalog import ingest_fixture
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_orchestrator import plan, research_plan
from intelligence.bif_market import FixtureSearch, FixtureListing
from intelligence.bif_economics import FixtureCosts
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_view import publish
from intelligence.bif_integration import review_bundle
from intelligence.bif_experiments import ExperimentAssumption, SimulationBudget, prepare
from intelligence.campaign_economics import CampaignPlan, OutcomeMix
from intelligence.bif_reviews import FixtureReviewLedger
from intelligence.bif_portfolio import FixtureClassification, plan as portfolio_plan
from intelligence.experiment_portfolio import Policy
from intelligence.experiment_ledger import ExperimentLedger
from intelligence.bif_budget import configure, reserve, settle, view
from intelligence.bif_learning import learning
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from test_research_local_census import raw, NOW


class BifPilotTests(unittest.TestCase):
    def test_capture_to_learning_and_budget_incident(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            def opened(cls, name, **kwargs):
                return stack.enter_context(closing(cls.initialize(root/name, **kwargs)))

            # One bounded window, ten full pages; ceiling is NOT total coverage.
            receipts = opened(LocalReceipts, "receipts.sqlite")
            census = LocalCensus(receipts, "fixture-bif-pilot")
            census.initialize(max_page=10)
            window = census.start_window(last=10, until=NOW+600, now=NOW,
                                         operator="ci", source_ref="fixture-pilot")
            for page in range(1,11):
                at = NOW+10*(page-1)
                attempt = census.reserve(page,now=at)["attempt"]
                payload = json.loads(raw(window,page,at))
                for row in payload["rows"]:
                    ident = int(row["external_id"])
                    row.update(title="Botella acero 500 ml", categories=["Hogar"],
                               simple_stock=0 if ident<=10 else ident)
                census.persist(page,attempt,json.dumps(payload).encode(),now=at)
            now = NOW+100
            census.close_window(now=now)
            capture = prepare_fixture(census,now=now)
            self.assertEqual(len(capture.rows),100)
            self.assertEqual(capture.state,"page-ceiling-reached")
            self.assertFalse(capture.coverage_verified)
            history = opened(LocalHistory,"history.sqlite")
            imported = ingest_fixture(history,census,now=now)
            self.assertEqual(imported,ingest_fixture(history,census,now=now))
            frozen = plan(history,now=now,policy=FilterPolicy(shortlist_limit=20),
                          page_size=25,max_pages=4)
            self.assertEqual(sum(map(len,frozen.pages)),100)
            self.assertEqual(len(frozen.shortlist),20)
            self.assertEqual(frozen.shortlist[0],"synthetic:dropify:7:100")
            positive = frozen.shortlist[:5]
            searches = tuple(FixtureSearch(i,"ok",(
                FixtureListing("fixture:"+i.rsplit(":",1)[1],"Botella acero 500 ml",
                               "COP",100000,True),))
                if i in positive else FixtureSearch(i,"blocked") for i in frozen.shortlist)
            reports = research_plan(frozen,searches)
            refs = {r["candidate_id"]:m["report_digest"] for m in reports for r in m["results"]}
            costs = tuple(FixtureCosts(i,refs[i],"fixture-cost",now,40000,10000,0,5000,0,1000)
                          for i in positive)
            funnel = opened(FunnelLedger,"runs.sqlite")
            run = funnel.register(frozen,searches,costs,now=now)
            self.assertEqual(run,funnel.register(frozen,searches,costs,now=now))
            lease = funnel.claim(run,now=now,lease_seconds=1)
            self.assertEqual(funnel.step(lease,now=now),"researched")
            now += 1
            resumed = stack.enter_context(closing(FunnelLedger(root/"runs.sqlite")))
            replacement = resumed.claim(run,now=now)
            with self.assertRaises(ValueError):
                funnel.step(lease,now=now)
            self.assertEqual(resumed.step(replacement,now=now),"completed")
            result = resumed.result(run)
            self.assertEqual(result["scanned"],100)
            self.assertEqual(result["counts"]["shortlisted"],20)
            self.assertEqual(result["provider_queries"],0)
            self.assertFalse(result["commercial_authorized"])
            self.assertEqual(result,funnel.result(run))
            bundle = review_bundle(resumed,run,now=now)
            self.assertTrue(all(r["commercial"]["action"]=="hold" for r in bundle["rows"]))
            directory=root/"view"
            directory.mkdir(mode=0o750)
            projection=publish(resumed,run,directory,now=now)
            self.assertEqual(json.loads((directory/"funnel.json").read_text()),projection)
            self.assertEqual(len(projection["rows"]),20)
            self.assertTrue(all(r["action"]=="hold" for r in projection["rows"]))

            assumptions=tuple(ExperimentAssumption(i,"fixture-campaign",result["report_digest"],
                                10000,20000,CampaignPlan(10,5000,0,500000,1000),
                                OutcomeMix(9000,700,300),OutcomeMix(7000,2000,1000))
                              for i in positive)
            budget=SimulationBudget(250000,1250000)
            preview=prepare(resumed,run,assumptions,budget=budget,now=now)
            self.assertEqual(sum(r["campaign"] is not None for r in preview["rows"]),5)
            self.assertEqual(preview["hypothetical_direct_spend_minor"],250000)
            self.assertEqual(preview["hypothetical_worst_loss_minor"],1250000)
            self.assertTrue(all(not r["eligible_for_test"] for r in preview["rows"]))
            reviews=opened(FixtureReviewLedger,"reviews.sqlite")
            clock=datetime.fromtimestamp(now,timezone.utc)
            ico=opened(ExperimentLedger,"learning.sqlite",archive_ref="fixture-bif-learning-pilot",
                       maturity_days=14,clock=lambda:clock)
            configure(ico,expected_revision=0,actor_ref="fixture-owner",
                      policy_ref="fixture-budget",budget=budget)
            classes=tuple(FixtureClassification(i,preview["preview_digest"],
                           "fixture-supplier-"+str(index//3),
                           "fixture-category-"+str(index%2),9000-index,"fixture-score")
                          for index,i in enumerate(positive))
            policy=Policy(250000,1250000,750000,3,2,2,7000)
            portfolio=portfolio_plan(resumed,run,ico,assumptions,classes,budget=budget,
                        policy=policy,policy_ref="fixture-portfolio",
                        max_product_spend_minor=100000,max_product_loss_minor=500000,
                        expected_head=ico.snapshot()["head_sha256"],now=now)
            selected=set(portfolio["selected_for_fixture_review"])
            chosen=[r["candidate_id"] for r in portfolio["rows"] if r["product_ref"] in selected]
            self.assertEqual(len(chosen),3)
            self.assertFalse(portfolio["reservation_created"])
            self.assertFalse(portfolio["execution_authorized"])
            serial=0
            def register(candidate,offset):
                nonlocal serial
                serial+=1
                p=reviews.preview(resumed,run,candidate,assumptions,budget=budget,now=now)
                event=reviews.record(resumed,run,candidate,assumptions,budget=budget,now=now,
                    event_id="fixture-review-"+str(serial),action="accept-for-fixture-review",
                    actor_ref="fixture-reviewer",reason_ref="fixture-pilot",
                    expected_preview=p["preview_digest"],expected_previous=p["previous_sha256"])
                return reserve(ico,reviews,resumed,run,candidate,assumptions,budget=budget,
                    expected_review_sha256=event["sha256"],expected_revision=ico.snapshot()["revision"],
                    actor_ref="fixture-operator",
                    starts_on=(clock.date()+timedelta(days=offset)).isoformat(),
                    ends_on=(clock.date()+timedelta(days=offset+4)).isoformat())

            entries=[register(i,1) for i in chosen]
            repeated=register(chosen[0],5)
            b=view(ico,expected_head=ico.snapshot()["head_sha256"])
            self.assertEqual(b["hypothetical_totals"]["reserved_spend_minor"],200000)
            self.assertEqual(b["hypothetical_totals"]["reserved_loss_minor"],1000000)
            self.assertIsNone(b["actual_cash_available_minor"])
            self.assertIsNone(learning(ico,chosen[0])["simulated_summary"])

            clock+=timedelta(days=23)
            def reconcile(entry,index,spend):
                baseline=next(e["data"] for e in ico.snapshot()["events"]
                              if e["kind"]=="registered" and
                              e["data"]["baseline"]["experiment_ref"]==entry["experiment_ref"])
                return settle(ico,entry["experiment_ref"],expected_revision=ico.snapshot()["revision"],
                    expected_baseline_sha256=baseline["baseline_sha256"],actor_ref="fixture-reconciler",
                    outcome=dict(evidence_ref="fixture-outcome-"+str(index),reconciled=True,
                        placed_orders=10,retained_orders=8,failed_delivery_orders=1,returned_orders=1,
                        retained_revenue_minor=800000,retained_cost_minor=480000,
                        failed_delivery_loss_minor=10000,return_loss_minor=20000,
                        ad_spend_minor=spend,fixed_test_cost_minor=0))
            reconcile(entries[0],1,50000)
            self.assertIsNone(learning(ico,chosen[0])["simulated_summary"])
            reconcile(repeated,2,50000)
            learned=learning(ico,chosen[0])
            self.assertEqual(learned["simulated_summary"]["simulated_net_minor"],480000)
            self.assertFalse(learned["score_updated"])
            self.assertIsNone(learned["observed_metrics"])
            reconcile(entries[1],3,900000)
            b=view(ico,expected_head=ico.snapshot()["head_sha256"])
            self.assertEqual(b["status"],"frozen-for-review")
            self.assertEqual(b["hypothetical_totals"]["consumed_spend_minor"],1000000)
            self.assertEqual(b["hypothetical_totals"]["consumed_loss_minor"],610000)
            self.assertEqual(b["hypothetical_totals"]["reserved_spend_minor"],50000)
            self.assertFalse(b["spend_authorized"])
            self.assertFalse(b["execution_authorized"])
            with self.assertRaises(ValueError):
                reconcile(entries[1],4,50000)
            final=ico.snapshot()
            with closing(ExperimentLedger(root/"learning.sqlite",
                    archive_ref="fixture-bif-learning-pilot",clock=lambda:clock)) as reopened:
                self.assertEqual(reopened.snapshot(),final)
            with self.assertRaises(ValueError):
                publish(resumed,run,directory,now=now+86401)
            self.assertEqual(json.loads((directory/"funnel.json").read_text()),projection)


if __name__=="__main__":
    unittest.main()
