from dataclasses import replace
import hashlib
import copy
import sys
from types import ModuleType
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.bif_catalog import Candidate
from intelligence.bif_filter import FilterPolicy
from intelligence.bif_orchestrator import _allocate
from intelligence.bif_ledger import FunnelLedger
from intelligence.bif_integration import review_bundle, agent_pages, build_agent_inputs, _product_ref
from intelligence.bif_screening import build_screening
from test_research_local_census import NOW


class BifIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "runs.sqlite"
        self.ledger = FunnelLedger.initialize(self.path)
        self.addCleanup(self.ledger.close)
        digest = hashlib.sha256(b"fixture").hexdigest()
        rows = tuple(Candidate("synthetic:dropify:7:" + str(i), str(i),
                               "Botella acero 500 ml", "", "simple", ("Hogar",),
                               "", None, None, stock, NOW, NOW, "fixture-a",
                               digest, digest,
                               ("currency-unverified", "acquisition-cost-unknown"))
                     for i, stock in ((1, 5), (2, 20), (3, 10)))
        self.plan = _allocate(now=NOW, policy=FilterPolicy(shortlist_limit=2),
                              page_size=1, max_pages=3,
                              history_head=("fixture-a", digest, NOW),
                              pages=tuple((row,) for row in rows), truncated=False)
        self.run = self.ledger.register(self.plan, now=NOW)

    def complete(self, run=None):
        run = self.run if run is None else run
        lease = self.ledger.claim(run, now=NOW)
        self.ledger.step(lease, now=NOW)
        self.ledger.step(lease, now=NOW)

    def test_completed_gate_and_deterministic_bundle(self):
        with self.assertRaisesRegex(ValueError, "Completed"):
            review_bundle(self.ledger, self.run, now=NOW)
        self.complete()
        bundle = review_bundle(self.ledger, self.run, now=NOW)
        self.assertEqual(bundle, review_bundle(self.ledger, self.run, now=NOW))
        self.assertEqual(bundle["schema"], "bakata-bif-integration-v2")
        self.assertEqual(bundle["shortlist_count"], 2)
        self.assertEqual(bundle["scanned"], 3)
        self.assertFalse(bundle["commercial_authorized"])
        self.assertFalse(bundle["spend_authorized"])
        self.assertFalse(bundle["execution_authorized"])
        self.assertEqual(bundle["provider_queries"], 0)
        for row in bundle["rows"]:
            self.assertEqual(row["commercial"]["action"], "hold")
            self.assertIsNone(row["commercial"]["observed_metrics"])
            self.assertIsNone(row["commercial"]["next_plan"])
            self.assertIsNone(row["score"])
            self.assertEqual(row["screening"]["status"], "insufficient-evidence")
            self.assertEqual(row["screening"]["rubric_version"], "int06-v1")
            self.assertIsNone(row["screening"]["score_bps"])
            self.assertFalse(row["screening"]["eligible_for_test"])
            self.assertIn("unknown-costs", row["screening"]["blockers"])
            self.assertEqual(row["screening"]["coverage_pct"], 0)
            for engine in ("operational", "marketing", "analytics"):
                self.assertEqual(row[engine]["status"], "blocked")

    def test_bba_pages_preserve_global_budget(self):
        self.complete()
        pages = agent_pages(self.ledger, self.run, now=NOW)
        self.assertEqual(len(pages), 2)
        self.assertEqual(len({p[0] for p in pages}), 2)
        self.assertEqual(tuple(i for _, result, _ in pages for i in result.shortlist),
                         self.plan.shortlist)
        self.assertEqual([p[1].offset for p in pages], [1, 2])

    def test_stale_and_future(self):
        self.complete()
        with self.assertRaises(ValueError):
            review_bundle(self.ledger, self.run, now=NOW-1)
        self.assertFalse(review_bundle(self.ledger, self.run, now=NOW+86400)["stale"])
        bundle = review_bundle(self.ledger, self.run, now=NOW+86401)
        self.assertTrue(bundle["stale"])
        self.assertEqual(bundle["routes"]["bba"], "blocked-stale")
        with self.assertRaises(ValueError):
            agent_pages(self.ledger, self.run, now=NOW+86401)

    def test_empty_run(self):
        empty = _allocate(now=NOW, policy=FilterPolicy(), page_size=1, max_pages=1,
                          history_head=None, pages=(), truncated=False)
        run = self.ledger.register(empty, now=NOW)
        self.complete(run)
        self.assertEqual(review_bundle(self.ledger, run, now=NOW)["rows"], [])
        self.assertEqual(build_agent_inputs(self.ledger, run, now=NOW), ())

    def test_ledger_reopen_and_missing_adapter(self):
        self.complete()
        other = FunnelLedger(self.path)
        self.addCleanup(other.close)
        self.assertEqual(review_bundle(other, self.run, now=NOW),
                         review_bundle(self.ledger, self.run, now=NOW))
        with patch.dict("sys.modules", {"bba_runtime.bif_adapter": None}):
            with self.assertRaisesRegex(ValueError, "adapter not installed"):
                build_agent_inputs(other, self.run, now=NOW)


    @staticmethod
    def adapter(result, page, *, run_id, screening_by_id=None):
        by_id={r.candidate_id:r for r in page}
        screening_by_id = screening_by_id or {
            ident: build_screening(candidate_id=ident) for ident in result.shortlist
        }
        return dict(schema="bakata-bba-run-v2",run_id=run_id,bif_filter=result.summary(),
            policy_ref="bif-"+result.policy_digest[:32],
            portfolio_policy=dict(available_direct_spend_minor=0,available_loss_minor=0,
                max_supplier_loss_minor=1,max_products=1,max_per_supplier=1,
                max_per_category=1,min_score_bps=1),
            candidates=[dict(candidate_id=i,portfolio_ref=_product_ref(i),title=by_id[i].title[:200],
                source_digest=by_id[i].source_digest,page_sha256=by_id[i].page_sha256,
                quality_flags=list(by_id[i].quality_flags),stock_reported=by_id[i].stock_reported,
                score_bps=None,score_ref=None,screening=screening_by_id[i],
                supplier_ref="unknown-supplier",
                category_ref="category-"+hashlib.sha256("\\n".join(sorted(by_id[i].categories)).encode()).hexdigest()[:32],
                campaign=None,evidence_domains={n:dict(status="missing",refs=[],facts={})
                    for n in ("market","supplier","fulfillment","customer_policy")})
                for i in result.shortlist])

    def test_bba_output_contract_and_mutations(self):
        self.complete()
        module=ModuleType("bba_runtime.bif_adapter")
        parent=ModuleType("bba_runtime")
        parent.__path__=[]
        module.build_run_input=self.adapter
        with patch.dict(sys.modules,{"bba_runtime":parent,"bba_runtime.bif_adapter":module}):
            outputs=build_agent_inputs(self.ledger,self.run,now=NOW)
            self.assertEqual(sum(len(o["candidates"]) for o in outputs),2)
            self.assertEqual(len({o["run_id"] for o in outputs}),2)
            for change in ("budget","score","screening","identity","domain","duplicate","summary","extra","bool"):
                def altered(result,page,*,run_id,screening_by_id):
                    out=copy.deepcopy(self.adapter(
                        result,page,run_id=run_id,screening_by_id=screening_by_id))
                    row=out["candidates"][0]
                    if change=="budget": out["portfolio_policy"]["available_direct_spend_minor"]=1
                    elif change=="score": row["score_bps"]=9000
                    elif change=="screening": row["screening"]["score_bps"]=9000
                    elif change=="identity": row["candidate_id"]="synthetic:dropify:7:99"
                    elif change=="domain": row["evidence_domains"]["market"]["status"]="observed"
                    elif change=="duplicate": out["candidates"].append(row.copy())
                    elif change=="summary": out["bif_filter"]["commercial_authorized"]=True
                    elif change=="extra": out["execution_authorized"]=True
                    elif change=="bool": out["portfolio_policy"]["available_loss_minor"]=False
                    return out
                module.build_run_input=altered
                with self.subTest(change=change),self.assertRaises(ValueError):
                    build_agent_inputs(self.ledger,self.run,now=NOW)

    def test_installed_bba_adapter_if_available(self):
        try:
            from bba_runtime.bif_adapter import build_run_input
            from bba_runtime.contracts import deterministic_decision_summary, normalize_input
        except ModuleNotFoundError:
            self.skipTest("BBA package unavailable; run joint acceptance with both packages")
        self.complete()
        outputs=build_agent_inputs(self.ledger,self.run,now=NOW)
        self.assertEqual(tuple(i["candidate_id"] for p in outputs for i in p["candidates"]),
                         self.plan.shortlist)
        self.assertTrue(all(p["portfolio_policy"]["available_direct_spend_minor"]==0 for p in outputs))
        for output in outputs:
            context=normalize_input(output)
            candidate=context["candidates"][0]
            self.assertEqual(context["schema"],"bakata-bba-context-v2")
            self.assertEqual(candidate["screening"]["status"],"insufficient-evidence")
            self.assertIsNone(candidate["screening"]["score_bps"])
            self.assertFalse(candidate["screening"]["eligible_for_test"])
            self.assertEqual(
                deterministic_decision_summary(context)["candidates"][0]["screening"],
                candidate["screening"],
            )
            self.assertEqual(
                deterministic_decision_summary(context)["schema"],
                "bakata-bba-deterministic-decision-v2",
            )
            invalid=copy.deepcopy(output)
            invalid["candidates"][0]["screening"]["score_bps"]=9000
            with self.assertRaisesRegex(ValueError,"fail closed"):
                normalize_input(invalid)
            for field, value in (
                    ("score_bps", 9000),
                    ("portfolio_ref", "bif-" + "0" * 32),
            ):
                invalid=copy.deepcopy(output)
                invalid["candidates"][0][field]=value
                if field=="score_bps":
                    invalid["candidates"][0]["score_ref"]="fixture-score"
                with self.subTest(field=field),self.assertRaisesRegex(
                        ValueError,"bif-screening-conflicts"):
                    normalize_input(invalid)
            invalid=copy.deepcopy(output)
            invalid["candidates"][0]["evidence_domains"]["market"]["status"]="synthetic"
            with self.assertRaisesRegex(ValueError,"bif-screening-conflicts"):
                normalize_input(invalid)


if __name__ == "__main__":
    unittest.main()
