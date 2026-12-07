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
