import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_observed_market import NOW
from test_observed_market_batch import candidate, empty
from intelligence.market_adapters import MarketListing, SearchResult, search_url
from intelligence.observed_market_journal import ObservedMarketJournal
from intelligence.observed_market_escalation import assess_fixture


def quota(reserved=0,completed=0,uncertain=0):
    used=reserved+completed+uncertain
    return {"lifetime_limit":3,"used":used,"remaining":3-used,
            "states":{"reserved":reserved,"completed":completed,"uncertain":uncertain}}


def listing(source,query,price=3990000,available=True):
    ref=MarketListing(source.source,"fixture-1","Termo acero 500 ml",
        "https://"+source.host+"/termo/p",None,None,None,"COP",price,None,available,None)
    return SearchResult(source.source,query,search_url(source,query),"ok","fixture","a"*64,(ref,))


class EscalationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j=ObservedMarketJournal.initialize(Path(tmp.name)/"journal.sqlite",budget=20)
        self.addCleanup(self.j.close)
        self.row=candidate(324)

    def collect(self,searcher=empty,sources=("easy","pepeganga")):
        return self.j.run_fixture([self.row],sources,now=NOW,search_budget=len(sources),
                                  searcher=searcher)["batch_id"]

    def assess(self,batch,q=None,state=None,now=NOW,row=None):
        return assess_fixture(self.j,batch,self.row if row is None else row,
                              now=now,quota=quota() if q is None else q,attempt_state=state)

    def test_empty_success_consider_only_not_authorize(self):
        search=Mock(side_effect=empty)
        batch=self.collect(search)
        first=self.assess(batch)
        self.assertEqual(first["decision"],"consider-discovery-review")
        self.assertEqual(first["counts"]["successful_sources"],2)
        self.assertIn("no-probable-references",first["reasons"])
        for flag in ("provider_called","model_called","commercial_authorized",
                     "dispatch_authorized","spend_authorized","persistence_authorized",
                     "coverage_verified","equivalence_verified","demand_verified"):
            self.assertIs(first[flag],False)
        self.assertFalse(first["pilot"]["reservation_made"])
        self.assertEqual(first,self.assess(batch))
        self.assertEqual(search.call_count,2)
        self.assertNotIn("Termo",json.dumps(first))
        self.assertNotIn("https",json.dumps(first))

    def test_budget_and_prior_attempt_never_override(self):
        batch=self.collect()
        for q,state in ((quota(completed=3),None),(quota(reserved=1),"reserved"),
                        (quota(completed=1),"completed"),(quota(uncertain=1),"uncertain")):
            self.assertEqual(self.assess(batch,q,state)["decision"],"hold-pilot-unavailable")
        for q,state in ((dict(quota(),remaining=True),None),(dict(quota(),lifetime_limit=4),None),
                        (quota(),"completed"),(quota(),"unknown"),({},None)):
            with self.assertRaises(ValueError):
                self.assess(batch,q,state)

    def test_source_failure_not_discovery(self):
        search=Mock(side_effect=lambda s,q:SearchResult(s.source,q,search_url(s,q),"blocked","fixture",None,()))
        batch=self.collect(search)
        result=self.assess(batch)
        self.assertEqual(result["decision"],"hold-source-review")
        self.assertIn("source-incomplete",result["reasons"])
        self.assertEqual(search.call_count,1)

    def test_one_success_requires_coverage_review(self):
        batch=self.collect(sources=("easy",))
        self.assertEqual(self.assess(batch)["decision"],"review-deterministic-coverage")

    def test_two_reference_sources_even_missing_price_review_manually(self):
        batch=self.collect(lambda s,q:listing(s,q,None,None))
        result=self.assess(batch)
        self.assertEqual(result["decision"],"review-existing-references")
        self.assertIn("price-information-incomplete",result["reasons"])
        self.assertIn("availability-information-incomplete",result["reasons"])
        self.assertEqual(result["counts"]["sources_with_probable_references"],2)

    def test_price_spread_review_not_ai(self):
        batch=self.collect(lambda s,q:listing(s,q,3000000 if s.source=="easy" else 4500000))
        result=self.assess(batch)
        self.assertEqual(result["decision"],"review-reference-discrepancy")
        self.assertIn("wide-reported-price-spread",result["reasons"])

    def test_one_reference_source_consider_additional_discovery(self):
        batch=self.collect(lambda s,q:listing(s,q) if s.source=="easy" else empty(s,q))
        self.assertEqual(self.assess(batch)["decision"],"consider-discovery-review")

    def test_wrong_stale_and_open_batch_refused(self):
        batch=self.collect()
        with self.assertRaises(ValueError):
            self.assess(batch,row=candidate(325))
        with self.assertRaises(ValueError):
            self.assess(batch,now=NOW+86401)
        self.row=candidate(326)
        with self.assertRaises(KeyboardInterrupt):
            self.collect(Mock(side_effect=KeyboardInterrupt()))
        open_id,=self.j.db.execute("SELECT id FROM batches WHERE id NOT IN (SELECT batch_id FROM closures)").fetchone()
        with self.assertRaises(ValueError):
            self.assess(open_id)
