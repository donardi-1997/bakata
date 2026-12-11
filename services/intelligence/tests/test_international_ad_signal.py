import unittest
from copy import deepcopy
from intelligence.international_ad_signal import report, Policy


def ad(i, group=None, started="2026-09-01", active=True, match=True):
    return dict(ad_ref=f"ad-{i}", advertiser_group_ref=group or f"group-{i}",
                started_on=started, active=active, match_reviewed=match, evidence_ref=f"receipt-{i}")


def sample(country, ads, status="reviewed", observed="2026-12-11"):
    return dict(country=country, observed_on=observed, status=status,
                query_refs=["query-1","query-2","query-3"], evidence_ref=f"sample-{country}", ads=ads)


def fixture():
    return dict(product_ref="product-1", as_of="2026-12-11",
                markets=[sample("US",[ad(1)]),sample("ES",[ad(2)]),sample("CO",[ad(3)])],
                local_sellers=dict(observed_on="2026-12-11",status="reviewed",source_refs=["market-1","market-2"],
                                   seller_refs=["seller-1"],evidence_ref="local-sample"))


class InternationalSignalsTests(unittest.TestCase):
    def test_priority_is_advisory(self):
        r=report(fixture())
        self.assertEqual(r["state"],"priority-for-research")
        self.assertEqual(r["persistent_foreign_markets"],["ES","US"])
        self.assertEqual(r["persistent_foreign_advertiser_groups"],2)
        for key in ("sales_verified","profit_verified","coverage_verified","commercial_authorized","dispatch_authorized","continuous_delivery_verified","saturation_verified","advertiser_independence_verified"):
            self.assertIs(r[key],False)

    def test_missing_colombia_not_zero(self):
        v=fixture();v["markets"].pop();v["local_sellers"]=None
        r=report(v)
        self.assertEqual(r["state"],"needs-evidence")
        self.assertIsNone(r["local_active_advertisers_observed"])
        self.assertIsNone(r["local_sellers_observed"])

    def test_group_dedup_across_countries(self):
        v=fixture();v["markets"][1]["ads"]=[ad(1)]
        r=report(v)
        self.assertEqual(r["persistent_foreign_advertiser_groups"],1)
        self.assertFalse(r["foreign_persistence_signal"])

    def test_inactive_unreviewed_short_and_partial(self):
        for ads in ([ad(2,active=False)],[ad(2,match=False)],[ad(2,started="2026-09-13")]):
            v=fixture();v["markets"][1]["ads"]=ads
            self.assertFalse(report(v)["foreign_persistence_signal"])
        v=fixture();v["markets"][1]["status"]="partial"
        self.assertFalse(report(v)["foreign_persistence_signal"])

    def test_age_boundary(self):
        v=fixture();v["markets"][1]["ads"]=[ad(2,started="2026-09-12")]
        self.assertTrue(report(v)["foreign_persistence_signal"])

    def test_local_above_threshold(self):
        v=fixture();v["markets"][2]["ads"]=[ad(i) for i in range(3,7)]
        self.assertEqual(report(v)["state"],"review-local-competition")
        v=fixture();v["local_sellers"]["seller_refs"]=[f"seller-{i}" for i in range(6)]
        self.assertEqual(report(v)["state"],"review-local-competition")

    def test_local_stale_partial_or_small_sample(self):
        for change in ({"status":"partial"},{"observed_on":"2026-12-03"},{"query_refs":["one"]}):
            v=fixture();v["markets"][2].update(change)
            self.assertEqual(report(v)["state"],"needs-evidence")
        v=fixture();v["local_sellers"]["source_refs"]=["one"]
        self.assertIsNone(report(v)["local_sellers_observed"])

    def test_zero_sample_not_absence(self):
        v=fixture();v["markets"][2]["ads"]=[];v["local_sellers"]["seller_refs"]=[]
        r=report(v);self.assertEqual(r["local_active_advertisers_observed"],0)
        self.assertFalse(r["coverage_verified"])

    def test_invalid_evidence(self):
        for change in ({"observed_on":"2026-12-12"},{"country":"XX"},{"query_refs":["one","one"]}):
            v=fixture();v["markets"][2].update(change)
            with self.assertRaises(ValueError): report(v)
        v=fixture();v["markets"][0]["ads"]=[ad(1),ad(1)]
        with self.assertRaises(ValueError): report(v)
        v=fixture();v["markets"][1]["ads"]=[ad(1,group="different")]
        with self.assertRaises(ValueError): report(v)
        with self.assertRaises(ValueError): Policy(min_age_days=0)


if __name__=="__main__":
    unittest.main()
