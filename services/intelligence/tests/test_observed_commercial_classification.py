import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from test_observed_market import NOW, ObservedEconomicsTests
from test_observed_market_batch import candidate, empty
from test_observed_market_escalation import quota, listing
from intelligence.observed_market_journal import ObservedMarketJournal
from intelligence.observed_commercial_classification import classify_fixture


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j=ObservedMarketJournal.initialize(Path(tmp.name)/"journal.sqlite",budget=10)
        self.addCleanup(self.j.close)
        self.row=candidate(324)
        self.fixture=ObservedEconomicsTests()
        self.review=self.fixture.review(self.row)
        self.assumptions=self.fixture.campaign_assumptions(self.row,self.review)
        self.assumptions["plan"]["max_loss_minor"]=120_000_000
        self.search=Mock(side_effect=listing)

    def collect(self,search=None):
        return self.j.run_fixture([self.row],["easy","pepeganga"],now=NOW,search_budget=2,
                                  searcher=self.search if search is None else search)["batch_id"]

    def classify(self,batch=None,**kwargs):
        inputs={"now":NOW}
        if batch is not None:
            inputs.update(journal=self.j,batch_id=batch,quota=quota())
        inputs.update(kwargs)
        return classify_fixture(self.row,**inputs)

    def test_no_market_is_not_positive(self):
        out=self.classify(review=self.review,assumptions=self.assumptions)
        self.assertEqual(out["category"],"requires-research")
        self.assertIn("market-not-assessed",out["reasons"])
        self.assertIsNone(out["market"])

    def test_empty_success_does_not_establish_market(self):
        batch=self.collect(empty)
        out=self.classify(batch,review=self.review,assumptions=self.assumptions)
        self.assertEqual(out["category"],"requires-research")
        self.assertEqual(out["market"]["decision"],"consider-discovery-review")

    def test_economic_review_needed_and_unknown_cost_is_null(self):
        batch=self.collect()
        out=self.classify(batch)
        self.assertEqual(out["category"],"requires-economic-review")
        self.assertIsNone(out["economics"])
        self.review["inputs"]["shipping_minor"]={"value":None,"evidence_ref":None}
        out=self.classify(batch,review=self.review)
        self.assertEqual(out["category"],"requires-economic-review")
        self.assertEqual(out["economics"]["missing_inputs"],["shipping_minor"])
        self.assertIsNone(out["economics"]["contribution_minor"])

    def test_positive_unit_does_not_replace_cod(self):
        batch=self.collect()
        self.assertEqual(self.classify(batch,review=self.review)["category"],
                         "requires-economic-review")

    def test_priority_is_only_human_review(self):
        batch=self.collect()
        out=self.classify(batch,review=self.review,assumptions=self.assumptions)
        self.assertEqual(out["category"],"priority-for-human-review")
        self.assertEqual(out["economics"]["contribution_minor"],5_440_500)
        self.assertEqual(out["cod"]["status"],"scenario-prepared")
        self.assertEqual(out["binding"]["request_id"],self.row["request_id"])
        self.assertIsNone(out["score"])
        self.assertIsNone(out["ranking"])
        for flag in ("eligible_for_test","commercial_authorized","dispatch_authorized",
                     "spend_authorized","persistence_authorized","equivalence_verified",
                     "demand_verified","forecast_validated","provider_called","model_called"):
            self.assertIs(out[flag],False)
        self.assertNotIn("Termo",json.dumps(out))
        self.assertNotIn("https://",json.dumps(out))
        self.assertEqual(out,self.classify(batch,review=self.review,assumptions=self.assumptions))
        self.assertEqual(self.search.call_count,2)

    def test_negative_unit_and_loss_cap_override_priority(self):
        batch=self.collect()
        self.assumptions["plan"]["max_loss_minor"]=50_000_000
        out=self.classify(batch,review=self.review,assumptions=self.assumptions)
        self.assertEqual(out["category"],"scenario-blocked")
        self.assertIn("declared-loss-cap-exceeded",out["cod"]["scenarios"]["stress"]["reasons"])
        self.review["inputs"]["variable_deduction_bps"]["value"]=10000
        out=self.classify(batch,review=self.review)
        self.assertEqual(out["category"],"scenario-blocked")
        self.assertIn("nonpositive-unit-contribution",out["reasons"])

    def test_missing_price_or_discrepancy_not_priority(self):
        batch=self.collect(lambda s,q:listing(s,q,None,None))
        self.assertEqual(self.classify(batch,review=self.review,assumptions=self.assumptions)["category"],
                         "requires-research")

    def test_invalid_stale_wrong_binding_and_half_input_refused(self):
        batch=self.collect()
        for kw in ({"journal":self.j},{"batch_id":batch},{"quota":quota()},
                   {"assumptions":self.assumptions},
                   {"now":NOW+86401},{"review":self.fixture.review(candidate(325))}):
            with self.assertRaises(ValueError):
                self.classify(**kw)
        bad=dict(self.assumptions,review_sha256="0"*64)
        with self.assertRaises(ValueError):
            self.classify(batch,review=self.review,assumptions=bad)
        other=candidate(325)
        with self.assertRaises(ValueError):
            classify_fixture(other,now=NOW,journal=self.j,batch_id=batch,quota=quota())
