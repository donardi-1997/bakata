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
