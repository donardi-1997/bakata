import unittest
from dataclasses import replace

from intelligence.market_adapters import MarketListing
from intelligence.market_triage import TriagePolicy, price_change_bps, triage


def candidate(ident="BK-1", **fields):
    row = {"state":"confirmed","available":True,"currency":"COP","price_minor":100000,
           "first_observed":True,"absolute_price_change_bps":None,"availability_changed":False}
    row.update(fields)
    return {"id":ident,"dropi_id":None,"searches":{"s":"ok"},"listings":[row],
            "economics":{"market":{"n":1},"missing_inputs":[],
                         "scenarios":{"median":{"contribution_minor":20000}}}}


class MarketTriageTests(unittest.TestCase):
    def test_advisory_budget_stable_and_no_dispatch(self):
        a,b,c = candidate("A"),candidate("B",absolute_price_change_bps=500),candidate("C")
        policy = TriagePolicy(shortlist_limit=1)
        result = triage([c,b,a],policy=policy)
        self.assertEqual(result,triage([a,b,c],policy=policy))
        self.assertEqual(result["shortlist"],["B"])
        self.assertEqual(result["counts"]["budget-deferred"],2)
        self.assertFalse(result["model_dispatch_authorized"])
        self.assertFalse(result["commercial_authorized"])
        self.assertFalse(result["analysis_history_verified"])
        self.assertEqual(result["model_calls"],0)

    def test_missing_evidence_not_promoted(self):
        cases = [candidate("A",currency="USD"),candidate("B",available=None),
                 candidate("C",state="probable"),candidate("D"),candidate("E"),candidate("F")]
        cases[3]["searches"]={"s":"blocked"}
        cases[4]["economics"]["missing_inputs"]=["shipping_minor"]
        cases[5]["dropi_id"]="7"
        result = triage(cases)
        self.assertEqual(result["counts"]["evidence-review"],6)
        self.assertEqual(result["shortlist"],[])

    def test_monitor_negative_and_exact_threshold(self):
        a = candidate("A",first_observed=False,absolute_price_change_bps=499)
        b = candidate("B",first_observed=False,absolute_price_change_bps=500)
        c = candidate("C")
        c["economics"]["scenarios"]["median"]["contribution_minor"]=0
        d = candidate("D",first_observed=False,availability_changed=True)
        result=triage([a,b,c,d])
        self.assertEqual(result["shortlist"],["B","D"])
        self.assertEqual(result["counts"]["monitor"],1)
        self.assertEqual(result["counts"]["below-policy"],1)
        with self.assertRaises(ValueError):
            triage([a,a])
        with self.assertRaises(ValueError):
            TriagePolicy(shortlist_limit=True)

    def test_price_change_exact_same_currency(self):
        row = MarketListing("s","1","T","https://s.example.co/t",None,None,None,"COP",10500,None,True,1)
        previous = (10000,1,"2026-12-01","COP")
        self.assertEqual(price_change_bps(previous,row),500)
        self.assertEqual(price_change_bps(previous,replace(row,price_minor=10499)),499)
        self.assertIsNone(price_change_bps(previous,replace(row,currency="USD")))
        self.assertIsNone(price_change_bps(previous,replace(row,price_minor=None)))
        self.assertIsNone(price_change_bps(None,row))
