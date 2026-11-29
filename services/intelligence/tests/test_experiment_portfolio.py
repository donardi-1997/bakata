import copy
import itertools
import json
import subprocess
import sys
import unittest

from intelligence.experiment_portfolio import report, MAX_INPUT
from test_campaign_economics import fixture


def item(ref, supplier="s1", category="c1", score=8000):
    return {"product_ref": ref, "supplier_ref": supplier, "category_ref": category,
            "score_bps": score, "score_ref": "score-test" if score is not None else None,
            "campaign": fixture()}


def data(*items):
    return {"currency": "COP", "policy_ref": "synthetic-policy",
            "policy": {"available_direct_spend_minor": 32000000, "available_loss_minor": 72000000,
                       "max_supplier_loss_minor": 72000000, "max_products": 2,
                       "max_per_supplier": 2, "max_per_category": 2, "min_score_bps": 7500},
            "candidates": list(items)}


class PortfolioTests(unittest.TestCase):
    def test_exact_aggregate_and_no_authorization(self):
        r = report(data(item("b"), item("a"), item("c")))
        self.assertEqual(r["selected_product_refs"], ["a", "b"])
        self.assertEqual(r["direct_spend_minor"], 32000000)
        self.assertEqual(r["worst_case_loss_minor"], 72000000)
        self.assertEqual(r["base_net_numerator"], 255000000000)
        self.assertEqual(r["stress_net_numerator"], 30000000000)
        self.assertEqual(r["remaining_loss_minor"], 0)
        self.assertEqual(r["remaining_direct_spend_minor"], 0)
        for flag in ("evidence_validated", "spend_authorized", "woo_mutation"):
            self.assertIs(r[flag], False)
        self.assertIn("product-count-cap", r["candidates"][2]["reasons"])

    def test_limits_independently(self):
        for field, value, reason in (("available_direct_spend_minor", 31999999, "direct-spend-cap"),
                                     ("available_loss_minor", 71999999, "portfolio-loss-cap"),
                                     ("max_supplier_loss_minor", 71999999, "supplier-loss-cap"),
                                     ("max_per_supplier", 1, "supplier-count-cap"),
                                     ("max_per_category", 1, "category-count-cap"),
                                     ("max_products", 1, "product-count-cap")):
            with self.subTest(field=field):
                d = data(item("a"), item("b"))
                d["policy"][field] = value
                r = report(d)
                self.assertEqual(r["selected_product_refs"], ["a"])
                self.assertEqual(r["candidates"][1]["reasons"], [reason])

    def test_blocked_economics_and_score(self):
        bad = item("bad", score=9900)
        bad["campaign"]["scenarios"]["stress"] = {"retained_bps": 0, "failed_delivery_bps": 10000, "returned_bps": 0}
        r = report(data(bad, item("low", score=7499), item("missing", score=None), item("ok", score=7500)))
        self.assertEqual(r["selected_product_refs"], ["ok"])
        rows = {x["product_ref"]: x for x in r["candidates"]}
        self.assertIn("stress:nonpositive-expected-test-profit", rows["bad"]["reasons"])
        self.assertEqual(rows["low"]["reasons"], ["below-score-threshold"])
        self.assertEqual(rows["missing"]["reasons"], ["missing-score"])

    def test_skip_expensive_and_continue(self):
        expensive = item("big", score=10000)
        expensive["campaign"]["plan"]["max_loss_minor"] = 72000000
        expensive["campaign"]["plan"]["placed_orders"] = 20
        d = data(expensive, item("small"))
        d["policy"]["available_loss_minor"] = 36000000
        self.assertEqual(report(d)["selected_product_refs"], ["small"])

    def test_diversification(self):
        d = data(item("a", score=9000), item("b", score=8500), item("c", "s2", "c2"))
        d["policy"].update(max_per_supplier=1, max_per_category=1)
        r = report(d)
        self.assertEqual(r["selected_product_refs"], ["a", "c"])
        self.assertEqual(r["supplier_counts"], {"s1": 1, "s2": 1})
        self.assertEqual(r["category_counts"], {"c1": 1, "c2": 1})

    def test_exact_rank_and_permutation_determinism(self):
        efficient = item("z")
        efficient["campaign"]["costs"]["retained_cost_minor"] -= 1
        items = [item("a"), efficient, item("high", score=8001)]
        for order in itertools.permutations(items):
            r = report(data(*order))
            self.assertEqual(r["selected_product_refs"], ["high", "z"])

    def test_zero_loss_and_zero_budget(self):
        free = item("free")
        free["campaign"]["costs"].update(failed_delivery_loss_minor=0, return_loss_minor=0)
        free["campaign"]["plan"].update(ad_cpa_minor=0, fixed_test_cost_minor=0, max_loss_minor=0)
        d = data(item("paid"), free)
        d["policy"].update(available_direct_spend_minor=0, available_loss_minor=0, max_supplier_loss_minor=0)
        r = report(d)
        self.assertEqual(r["selected_product_refs"], ["free"])
        self.assertEqual(r["worst_case_loss_minor"], 0)

    def test_no_selection_no_fictitious_gain(self):
        r = report(data(item("missing", score=None)))
        self.assertEqual(r["status"], "no-selection")
        self.assertEqual(r["stress_net_numerator"], 0)
        self.assertEqual(r["selected_product_refs"], [])

    def test_invalid_fails_whole_batch(self):
        for mutate in (lambda d: d.update(currency="USD"), lambda d: d.update(extra=1),
                       lambda d: d.update(policy_ref="bad ref"), lambda d: d["policy"].update(max_products=True),
                       lambda d: d["policy"].update(available_loss_minor=-1),
                       lambda d: d["candidates"][0].update(score_bps=10001),
                       lambda d: d["candidates"][0].update(score_ref=None),
                       lambda d: d["candidates"][0]["campaign"]["costs"].pop("return_loss_minor"),
                       lambda d: d["candidates"].append(copy.deepcopy(d["candidates"][0])),
                       lambda d: d.update(candidates=[]), lambda d: d.update(candidates=[item(str(i)) for i in range(101)])):
            d = data(item("a"), item("b"))
            mutate(d)
            with self.assertRaises(ValueError):
                report(d)

    def test_cap_invariants_grid(self):
        for spend, loss, group, count in itertools.product((0, 16000000, 48000000), (0, 36000000, 108000000), (0, 36000000, 72000000), (1, 2, 3)):
            d = data(item("a"), item("b"), item("c", "s2", "c2"))
            d["policy"].update(available_direct_spend_minor=spend, available_loss_minor=loss,
                               max_supplier_loss_minor=group, max_products=count)
            r = report(d)
            self.assertLessEqual(r["direct_spend_minor"], spend)
            self.assertLessEqual(r["worst_case_loss_minor"], loss)
            self.assertLessEqual(len(r["selected_product_refs"]), count)
            self.assertTrue(all(v <= group for v in r["supplier_loss_minor"].values()))

    def test_cli(self):
        def run(raw):
            return subprocess.run([sys.executable, "-m", "intelligence.experiment_portfolio"], input=raw, capture_output=True, timeout=10)
        d = data(item("a"))
        r = run(json.dumps(d).encode())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), report(d))
        for bad in (b"", b"\xff", b" "*(MAX_INPUT+1), b'{"currency":"COP","currency":"COP"}'):
            r = run(bad)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(r.stdout, b"")
            self.assertNotIn(b"Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
