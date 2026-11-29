from dataclasses import asdict
import copy
import json
import subprocess
import sys
import unittest

from intelligence.commercial_center import encode, export
from test_commercial_action import good
from test_competitive_pricing import sample
from test_experiment_portfolio import data as portfolio_data, item


def fixture():
    action = good()
    quotes, links, kw = sample()
    pricing = {"product_ref":action["product_ref"], "as_of":kw["as_of"].isoformat(),
               "max_age_seconds":86400,"max_skew_seconds":3600,
               "costs":asdict(kw["costs"]), "tick_minor":kw["tick_minor"],
               "price_ceiling_minor":kw["price_ceiling_minor"],"policy_ref":"synthetic-price",
               "quotes":[{"observation":{**asdict(q.observation),
                                       "observed_at":q.observation.observed_at.isoformat()},
                          "context":{**asdict(q.context),"observation_key":list(q.context.observation_key)}}
                         for q in quotes],
               "links":[{"left_key":list(l.left_key),"right_key":list(l.right_key),"review_ref":l.review_ref} for l in links]}
    candidate = item(action["product_ref"])
    candidate["campaign"] = copy.deepcopy(action["next_plan"]["campaign"])
    portfolio = portfolio_data(candidate)
    # Explicit budgets for one 12-order plan.
    portfolio["policy"].update(available_direct_spend_minor=19000000, available_loss_minor=43000000,
                               max_supplier_loss_minor=43000000)
    return {"as_of":action["as_of"],"review_ref":"synthetic-center","products":[{"action":action,"pricing":pricing}],
            "portfolio":portfolio}


class CommercialCenterTests(unittest.TestCase):
    def test_recompute_and_crosslink(self):
        r=export(fixture())
        row=r["rows"][0]
        self.assertEqual(row["action"],"scale")
        self.assertEqual(row["actual_net_minor"],"25000000")
        self.assertEqual(row["pricing"]["minimum_minor"],"8900000")
        self.assertTrue(row["pricing"]["proposed_compatible"])
        self.assertEqual(row["portfolio_status"],"selected-for-review")
        self.assertFalse(row["selection_conflict"])
        self.assertEqual(r["portfolio"]["direct_spend_minor"],"19000000")
        self.assertEqual(r["portfolio"]["loss_minor"],"43000000")
        for key in ("evidence_authenticated","spend_authorized","execution_authorized","woo_mutation"):
            self.assertIs(r[key],False)

    def test_missing_pricing_and_adverse_action_conflict(self):
        d=fixture()
        d["products"][0]["pricing"]=None
        self.assertTrue(export(d)["rows"][0]["selection_conflict"])
        d=fixture()
        d["products"][0]["action"]["operations"]["status"]="blocked"
        r=export(d)["rows"][0]
        self.assertEqual(r["action"],"suspend")
        self.assertTrue(r["selection_conflict"])

    def test_mismatched_plan_or_pricing(self):
        for mutate in (lambda d:d["portfolio"]["candidates"][0]["campaign"]["plan"].update(placed_orders=10),
                       lambda d:d["products"][0]["pricing"]["costs"].update(retained_fixed_minor=1),
                       lambda d:d["products"][0]["pricing"].update(product_ref="other"),
                       lambda d:d["products"][0]["pricing"]["links"].pop()):
            d=fixture()
            mutate(d)
            with self.assertRaises(ValueError):
                export(d)

    def test_missing_portfolio_is_not_zero(self):
        d=fixture()
        d["portfolio"]=None
        r=export(d)
        self.assertIsNone(r["portfolio"])
        self.assertEqual(r["rows"][0]["portfolio_status"],"not-reviewed")

    def test_duplicate_and_date(self):
        d=fixture()
        d["products"].append(copy.deepcopy(d["products"][0]))
        with self.assertRaises(ValueError):
            export(d)
        d=fixture()
        d["as_of"]="2026-11-28"
        with self.assertRaises(ValueError):
            export(d)

    def test_cli_and_canonical(self):
        d=fixture()
        p=subprocess.run([sys.executable,"-m","intelligence.commercial_center"],input=json.dumps(d).encode(),
                         capture_output=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(p.stdout.decode(),encode(export(d))+"\n")
        self.assertEqual(json.loads(p.stdout),export(d))


if __name__=="__main__":
    unittest.main()
