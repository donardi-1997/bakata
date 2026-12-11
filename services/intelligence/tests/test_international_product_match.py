import hashlib
import json
import unittest
from datetime import datetime,timezone

from intelligence.international_product_match import search

NOW=int(datetime(2026,12,11,18,tzinfo=timezone.utc).timestamp())


def row(i,title,at="2026-12-11T15:00:00.000Z"):
    v={"external_id":str(i),"title":title,"store":"bakata.store","sku":"","category":"",
       "warehouse":"","display_price":35000,"suggested_price":70000,"display_stock":20}
    payload=json.dumps(v,ensure_ascii=False,separators=(",",":"))
    ident=json.dumps([v["store"],v["external_id"]],separators=(",",":"))
    return {"identity":hashlib.sha256(ident.encode()).hexdigest(),"payload":payload,
            "digest":hashlib.sha256(payload.encode()).hexdigest(),"observed_at":at}


def query(title="Portable electric vacuum pump"):
    return {"query_ref":"ad-1","title":title,"aliases":[
        {"title":"Bomba de vacío eléctrica portátil","language":"es","evidence_ref":"translation-1"}]}


class InternationalProductMatchTests(unittest.TestCase):
    def test_translated_hint(self):
        r=search(query(),[row(1,"Bomba de vacío eléctrica portátil"),row(2,"Organizador de zapatos")],now=NOW)
        self.assertEqual(r["matched"],1)
        self.assertEqual(r["candidates"][0]["external_id"],"1")
        self.assertFalse(r["candidates"][0]["equivalence_confirmed"])
        self.assertEqual(r["model_calls"],0)

    def test_alias_cannot_hide_conflicting_capacity(self):
        q=query("Portable electric vacuum pump 500 ml")
        q["aliases"][0]["title"]="Bomba de vacío eléctrica portátil 1 L"
        r=search(q,[row(1,"Bomba de vacío eléctrica portátil 1 L")],now=NOW)
        self.assertEqual(r["matched"],0)
        self.assertEqual(r["variant_conflicts"],1)

    def test_missing_original_measure_still_requires_review(self):
        q=query("Portable electric vacuum pump 500 ml")
        r=search(q,[row(1,"Bomba de vacío eléctrica portátil")],now=NOW)
        self.assertEqual(r["candidates"][0]["missing_measure_dimensions"],["volume"])
        self.assertTrue(r["candidates"][0]["variant_review_required"])

    def test_stale_duplicate_and_integrity(self):
        r=search(query(),[row(1,"Bomba de vacío eléctrica portátil","2026-12-09T15:00:00.000Z")],now=NOW)
        self.assertEqual(r["stale_or_future"],1)
        x=row(1,"Bomba de vacío eléctrica portátil")
        with self.assertRaises(ValueError): search(query(),[x,x],now=NOW)
        with self.assertRaises(ValueError): search(query(),[{**x,"digest":"0"*64}],now=NOW)

    def test_bounded_catalog(self):
        rows=(row(i,"Bomba de vacío eléctrica portátil" if i<=25 else "Organizador zapatos") for i in range(1,10001))
        r=search(query(),rows,now=NOW)
        self.assertEqual((r["scanned"],r["matched"],len(r["candidates"])),(10000,25,20))
        self.assertTrue(r["truncated"])
        self.assertFalse(r["catalog_coverage_verified"])
        with self.assertRaises(ValueError):
            search(query(),(row(i,"Organizador zapatos") for i in range(1,10002)),now=NOW)

    def test_determinism(self):
        rows=[row(i,"Bomba de vacío eléctrica portátil") for i in range(1,5)]
        self.assertEqual(search(query(),rows,now=NOW,limit=2),search(query(),reversed(rows),now=NOW,limit=2))

    def test_pack_conflict(self):
        q=query("Portable electric vacuum pump 2 pack")
        q["aliases"][0]["title"]="Bomba de vacío eléctrica portátil 3 pack"
        r=search(q,[row(1,"Bomba de vacío eléctrica portátil 3 pack")],now=NOW)
        self.assertEqual(r["matched"],0)
