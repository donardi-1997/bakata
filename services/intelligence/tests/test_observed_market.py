import json
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from intelligence.observed_market import collect, canonical, digest
from intelligence.market_adapters import search
from intelligence.store_probe import PoliteFetcher, Response

NOW = int(datetime(2026,12,6,2,0,tzinfo=timezone.utc).timestamp())
AT = "2026-12-06T02:00:00.000Z"

def packet():
    row = dict(external_id="324",sku="A01",title="Termo acero 500 ml",display_price=12500,
               suggested_price=39900,display_stock=193,category="Hogar",warehouse="Bodega",store="Tienda á/1")
    payload = canonical(row)
    identity = digest(json.dumps([row["store"],row["external_id"]],ensure_ascii=True,separators=(",",":")).replace("/",r"\/"))
    h = digest(payload)
    return dict(schema="bakata-local-research-snapshot-v1",request_id=digest(canonical(["observed-research-intent-v1",identity,AT,h])),
                identity=identity,observed_at=AT,observation_digest=h,requested_at=NOW,payload=payload,
                commercial_authorized=False,dispatch_authorized=False)

class Tests(unittest.TestCase):
    def test_v2_catalog_binding(self):
        from intelligence.observed_market import validate
        def v2(value):
            snap=packet()
            row=json.loads(snap["payload"])
            row["supplier_store_id"]=value
            snap["payload"]=canonical(row)
            snap["observation_digest"]=digest(snap["payload"])
            snap["request_id"]=digest(canonical(["observed-research-intent-v1",snap["identity"],snap["observed_at"],snap["observation_digest"]]))
            return snap
        snap=v2("1")
        self.assertEqual(validate(snap,NOW)["supplier_store_id"],"1")
        self.assertEqual(snap["identity"],packet()["identity"])
        self.assertNotEqual(snap["request_id"],packet()["request_id"])
        searcher=Mock()
        for invalid in (None,True,1,"0","01","1a","12345678901",""):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                collect(v2(invalid),["pepeganga"],now=NOW,searcher=searcher)
        changed=v2("2")
        changed["request_id"]=snap["request_id"]
        with self.assertRaises(ValueError):
            collect(changed,["pepeganga"],now=NOW,searcher=searcher)
        searcher.assert_not_called()

    def test_adapter_receipt_and_match(self):
        calls=[]
        def fixture(url,timeout):
            calls.append(url)
            if url.endswith("robots.txt"):
                return Response(200,"text/plain",b"User-agent: *\nAllow: /\n")
            body=[dict(productId="1",productName="Termo acero 500 ml",link="https://www.pepeganga.com/termo/p",
                       items=[dict(sellers=[dict(commertialOffer=dict(Price=39900,IsAvailable=True))])]),
                  dict(productId="2",productName="Termo acero 1 l",link="https://www.pepeganga.com/otro/p",items=[])]
            return Response(200,"application/json",json.dumps(body).encode())
        fetcher=PoliteFetcher(open=fixture,clock=lambda:0,sleep=lambda _:None,max_requests=2)
        result=collect(packet(),["pepeganga"],now=NOW,searcher=lambda s,q:search(s,q,fetcher))
        self.assertEqual(len(calls),2)
        r=result["receipts"][0]
        self.assertEqual((r["status"],r["returned"],len(r["matches"])),("ok",2,1))
        self.assertEqual(r["matches"][0]["listing"]["price_minor"],3990000)
        self.assertFalse(r["matches"][0]["equivalence_confirmed"])
        self.assertFalse(result["commercial_authorized"])
        self.assertFalse(result["transport_verified"])
        self.assertIsNone(result["acquisition_cost_minor"])
        self.assertIsNone(result["demand"])
    def test_fail_before_search(self):
        searcher=Mock()
        for key,value in [("payload","{}"),("dispatch_authorized",True),("request_id","0"*64),("requested_at",NOW+1)]:
            bad=packet();bad[key]=value
            with self.assertRaises(ValueError): collect(bad,["pepeganga"],now=NOW,searcher=searcher)
        for sources in [["homecenter"],["mercadolibre"],["olimpica"],["pepeganga","pepeganga"],["hogarizado"]]:
            with self.assertRaises(ValueError): collect(packet(),sources,now=NOW,searcher=searcher)
        with self.assertRaises(ValueError): collect(packet(),["pepeganga"],now=NOW+86401,searcher=searcher)
        searcher.assert_not_called()
    def test_empty_vs_blocked(self):
        from intelligence.market_adapters import SearchResult,search_url
        def result(s,q):
            status="blocked" if s.source=="easy" else "ok"
            return SearchResult(s.source,q,search_url(s,q),status,"fixture",None if status=="blocked" else "a"*64,())
        out=collect(packet(),["easy","pepeganga"],now=NOW,searcher=result)
        self.assertEqual([r["status"] for r in out["receipts"]],["blocked","ok"])
        self.assertFalse(out["coverage_verified"])


class ObservedEconomicsTests(unittest.TestCase):
    def review(self, snapshot):
        from intelligence.observed_economics import SCHEMA, FIELDS
        values = (12_990_000, 4_500_000, 1_800_000, 100_000, 300_000, 200_000, 500)
        return dict(schema=SCHEMA, identity=snapshot["identity"],
                    observed_at=snapshot["observed_at"], observation_digest=snapshot["observation_digest"],
                    currency="COP", variant_ref="variant-1", variant_evidence_ref="variant-review-1",
                    reviewer_ref="operator-fixture", review_ref="cost-review-1",
                    reviewed_at=NOW, valid_until=NOW+3600,
                    inputs={key:dict(value=value,evidence_ref="fixture-"+key)
                            for key,value in zip(FIELDS,values)})

    def test_existing_engine_and_no_authorization(self):
        from intelligence.observed_economics import prepare
        from intelligence.scoring import UnitEconomics
        snapshot=packet()
        review=self.review(snapshot)
        result=prepare(snapshot,review,now=NOW)
        self.assertEqual(result["status"],"scenario-prepared")
        self.assertEqual(result["contribution_minor"],5_440_500)
        self.assertEqual(result["unit_break_even_ad_cost_minor"],5_440_500)
        self.assertEqual(result["currency"],"COP")
        self.assertEqual(result["unit"],"minor-100-per-peso")
        self.assertEqual(result["observation_digest"],snapshot["observation_digest"])
        self.assertEqual(result["missing_inputs"],[])
        for key in ("cost_evidence_authenticated","variant_verified","latest_observation_verified",
                    "market_equivalence_verified","forecast_validated","eligible_for_test",
                    "commercial_authorized","spend_authorized","dispatch_authorized"):
            self.assertIs(result[key],False)
        self.assertIsNone(result["score"])
        from unittest.mock import patch
        with patch("intelligence.observed_economics.UnitEconomics",wraps=UnitEconomics) as engine:
            self.assertEqual(prepare(snapshot,review,now=NOW),result)
            engine.assert_called_once()

    def test_missing_zero_negative_and_full_deduction(self):
        from intelligence.observed_economics import prepare, FIELDS
        snapshot=packet()
        for key in FIELDS:
            review=self.review(snapshot)
            review["inputs"][key]=dict(value=None,evidence_ref=None)
            result=prepare(snapshot,review,now=NOW)
            self.assertEqual(result["missing_inputs"],[key])
            self.assertEqual(result["status"],"incomplete")
            for metric in ("contribution_minor","margin_pct","unit_break_even_ad_cost_minor"):
                self.assertIsNone(result[metric])
        review=self.review(snapshot)
        review["inputs"]["fixed_fee_minor"]["value"]=0
        self.assertEqual(prepare(snapshot,review,now=NOW)["contribution_minor"],5_540_500)
        review["inputs"]["variable_deduction_bps"]["value"]=10000
        result=prepare(snapshot,review,now=NOW)
        self.assertEqual(result["status"],"nonpositive-contribution")
        self.assertLess(result["contribution_minor"],0)
        self.assertIsNone(result["unit_break_even_ad_cost_minor"])

    def test_refuse_mismatched_stale_and_unreviewed_inputs(self):
        from intelligence.observed_economics import prepare
        snapshot=packet()
        for key,value in (("identity","0"*64),("observation_digest","0"*64),
                          ("observed_at","2026-12-06T01:00:00.000Z"),("currency","USD"),
                          ("variant_ref",""),("variant_evidence_ref",None),("reviewer_ref","a b"),
                          ("reviewed_at",NOW+1),("valid_until",NOW),("valid_until",NOW+86401),
                          ("reviewed_at",NOW-1),("commercial_authorized",True)):
            review=self.review(snapshot); review[key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                prepare(snapshot,review,now=NOW)
        for item in (dict(value=True,evidence_ref="fixture"),dict(value=-1,evidence_ref="fixture"),
                     dict(value=1,evidence_ref=None),dict(value=None,evidence_ref="fixture"),
                     dict(value=10**12+1,evidence_ref="fixture"),dict(value=1.5,evidence_ref="fixture")):
            review=self.review(snapshot);review["inputs"]["supplier_cost_minor"]=item
            with self.assertRaises(ValueError):
                prepare(snapshot,review,now=NOW)
        review=self.review(snapshot)
        with self.assertRaises(ValueError):
            prepare(snapshot,review,now=NOW+3600)
        bad=packet();bad["payload"]="{}"
        with self.assertRaises(ValueError):
            prepare(bad,review,now=NOW)
        # A new capture with the same identity does not inherit an old review.
        newer=packet();newer["observed_at"]="2026-12-06T02:00:01.000Z";newer["requested_at"]=NOW+1
        newer["request_id"]=digest(canonical(["observed-research-intent-v1",newer["identity"],
                                               newer["observed_at"],newer["observation_digest"]]))
        with self.assertRaises(ValueError):
            prepare(newer,review,now=NOW+1)


    def campaign_assumptions(self, snapshot, review):
        from intelligence.observed_economics import prepare
        from intelligence.observed_campaign import SCHEMA, ALLOCATION, EVIDENCE
        unit=prepare(snapshot,review,now=NOW)
        return dict(schema=SCHEMA, identity=unit["identity"], observed_at=unit["observed_at"],
                    observation_digest=unit["observation_digest"], review_sha256=unit["review_sha256"],
                    currency="COP", unit="minor-100-per-peso", assumption_ref="campaign-fixture-1",
                    reviewer_ref="operator-fixture", reviewed_at=NOW, valid_until=NOW+1800,
                    allocation=ALLOCATION,
                    losses=dict(failed_delivery_loss_minor=1_800_000,return_loss_minor=3_000_000),
                    plan=dict(placed_orders=20,ad_cpa_minor=2_000_000,fixed_test_cost_minor=10_000_000,
                              max_loss_minor=50_000_000,target_profit_per_placed_order_minor=100_000),
                    scenarios=dict(base=dict(retained_bps=8000,failed_delivery_bps=1500,returned_bps=500),
                                   stress=dict(retained_bps=6500,failed_delivery_bps=2500,returned_bps=1000)),
                    evidence_refs={key:"fixture-"+key for key in EVIDENCE})

    def test_campaign_engine_and_risk_cap(self):
        from intelligence.observed_campaign import prepare_campaign
        from intelligence.campaign_economics import report
        from unittest.mock import patch
        snapshot=packet();review=self.review(snapshot)
        assumptions=self.campaign_assumptions(snapshot,review)
        with patch("intelligence.observed_campaign.report",wraps=report) as engine:
            result=prepare_campaign(snapshot,review,assumptions,now=NOW)
            engine.assert_called_once()
        campaign=result["campaign"];base=campaign["scenarios"]["base"];stress=campaign["scenarios"]["stress"]
        self.assertEqual(result["unit_preparation"]["contribution_minor"],5_440_500)
        self.assertEqual(result["return_reserve_excluded_minor"],300_000)
        self.assertEqual(campaign["costs"]["retained_cost_minor"],7_249_500)
        self.assertEqual(base["expected_net_test_floor_minor"],33_448_000)
        self.assertEqual(stress["expected_net_test_floor_minor"],9_626_500)
        self.assertEqual(base["max_break_even_cpa_minor"],3_672_400)
        self.assertEqual(stress["max_break_even_cpa_minor"],2_481_325)
        self.assertEqual(base["worst_case_test_loss_minor"],110_000_000)
        self.assertEqual(stress["max_orders_under_loss_cap"],8)
        self.assertIsNone(stress["max_loss_cap_cpa_minor"])
        self.assertEqual(result["status"],"blocked-by-assumptions")
        self.assertIn("declared-loss-cap-exceeded",stress["reasons"])
        assumptions["plan"]["max_loss_minor"]=110_000_000
        ready=prepare_campaign(snapshot,review,assumptions,now=NOW)
        self.assertEqual(ready["status"],"scenario-prepared")
        for key in ("cost_evidence_authenticated","campaign_assumptions_authenticated",
                    "variant_verified","latest_observation_verified","market_equivalence_verified",
                    "forecast_validated","live_budget_enforced","eligible_for_test",
                    "commercial_authorized","spend_authorized","dispatch_authorized","woo_mutation"):
            self.assertIs(ready[key],False)
        self.assertIsNone(ready["score"])

    def test_campaign_does_not_double_count_return_reserve(self):
        from intelligence.observed_campaign import prepare_campaign
        snapshot=packet();review=self.review(snapshot)
        first=prepare_campaign(snapshot,review,self.campaign_assumptions(snapshot,review),now=NOW)
        review["inputs"]["return_reserve_minor"]["value"]+=100_000
        second=prepare_campaign(snapshot,review,self.campaign_assumptions(snapshot,review),now=NOW)
        self.assertNotEqual(first["unit_preparation"]["contribution_minor"],second["unit_preparation"]["contribution_minor"])
        self.assertEqual(first["campaign"],second["campaign"])
        self.assertNotEqual(first["review_sha256"],second["review_sha256"])

    def test_campaign_rejects_unbound_or_invalid_assumptions(self):
        from intelligence.observed_campaign import prepare_campaign
        snapshot=packet();review=self.review(snapshot)
        for key,value in (("identity","0"*64),("observation_digest","0"*64),("review_sha256","0"*64),
                          ("observed_at","2026-12-06T01:00:00.000Z"),("currency","USD"),("unit","pesos"),
                          ("allocation","double-count"),("reviewer_ref",""),("reviewed_at",NOW+1),
                          ("valid_until",NOW),("valid_until",NOW+3601),("commercial_authorized",True)):
            assumptions=self.campaign_assumptions(snapshot,review);assumptions[key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                prepare_campaign(snapshot,review,assumptions,now=NOW)
        for invalid in (True,None,-1,10**12+1):
            assumptions=self.campaign_assumptions(snapshot,review)
            assumptions["losses"]["return_loss_minor"]=invalid
            with self.assertRaises(ValueError):
                prepare_campaign(snapshot,review,assumptions,now=NOW)
        assumptions=self.campaign_assumptions(snapshot,review)
        del assumptions["evidence_refs"]["retained_cost_allocation"]
        with self.assertRaises(ValueError):
            prepare_campaign(snapshot,review,assumptions,now=NOW)
        assumptions=self.campaign_assumptions(snapshot,review)
        assumptions["scenarios"]["stress"]=dict(retained_bps=9000,failed_delivery_bps=500,returned_bps=500)
        with self.assertRaises(ValueError):
            prepare_campaign(snapshot,review,assumptions,now=NOW)
        assumptions=self.campaign_assumptions(snapshot,review)
        assumptions["scenarios"]["base"]["returned_bps"]=501
        with self.assertRaises(ValueError):
            prepare_campaign(snapshot,review,assumptions,now=NOW)
        assumptions=self.campaign_assumptions(snapshot,review)
        with self.assertRaises(ValueError):
            prepare_campaign(snapshot,review,assumptions,now=NOW+1800)
        review["inputs"]["shipping_minor"]=dict(value=None,evidence_ref=None)
        with self.assertRaises(ValueError):
            prepare_campaign(snapshot,review,self.campaign_assumptions(snapshot,review),now=NOW)
        review=self.review(snapshot)
        assumptions=self.campaign_assumptions(snapshot,review)
        review["inputs"]["shipping_minor"]["value"]+=100
        with self.assertRaises(ValueError):
            prepare_campaign(snapshot,review,assumptions,now=NOW)
