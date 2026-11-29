from contextlib import closing
from pathlib import Path
import json
import tempfile
import unittest

from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_report import read_snapshot
from intelligence.research_local_quality import quality
from intelligence.research_local_retention import file_hash
from test_research_local_census import NOW,raw


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"history.sqlite"
        self.h=LocalHistory.initialize(self.path)
        self.addCleanup(self.h.close)

    def round(self,n,items):
        at=NOW+n*86400
        name=f"fixture-quality-{n}"
        with closing(LocalReceipts.initialize(self.root/(name+".sqlite"))) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-quality")
            a=c.reserve(1,now=at)["attempt"]
            data=json.loads(raw(p,1,at,count=len(items)))
            for row,update in zip(data["rows"],items): row.update(update)
            c.persist(1,a,json.dumps(data).encode(),now=at)
            c.close_window(now=at)
            self.h.import_census(c,now=at)

    def test_overlapping_flags_and_numeric_prices(self):
        self.round(1,[dict(sku="same",categories=["Fixture"],base_price="10000",suggested_price="9000"),
                      dict(sku="same",categories=[],base_price=None,suggested_price="0",simple_stock=None,type="unresolved",warehouse=""),
                      dict(sku="",categories=["Fixture"],base_price="0.00",suggested_price=None)])
        before=file_hash(self.path)
        with read_snapshot(self.path) as db:
            report=quality(db,now=NOW+86400)
        r={x["rule"]:x for x in report["rules"]}
        for k,n in dict(duplicate_sku_exact=2,missing_sku=1,missing_warehouse=1,missing_categories=1,
                        missing_base_price=1,missing_suggested_price=1,zero_base_price=1,
                        zero_suggested_price=1,suggested_below_base=1,unknown_stock=1,unresolved_type=1).items():
            self.assertEqual(r[k]["count"],n,k)
        self.assertEqual(report["duplicate_sku_groups"],1)
        self.assertEqual(report["products_with_flags"],3)
        self.assertEqual(r["duplicate_sku_exact"]["example_ids"],["1","2"])
        self.assertIsNone(report["quality_score"])
        self.assertEqual(file_hash(self.path),before)

    def test_staleness_and_absence_separate(self):
        self.round(1,[dict(categories=["Fixture"]),dict(categories=["Fixture"])])
        self.round(2,[dict(categories=["Fixture"])])
        with read_snapshot(self.path) as db:
            report=quality(db,now=NOW+2*86400+1)
        r={x["rule"]:x["count"] for x in report["rules"]}
        self.assertEqual(r["stale_observation"],1)
        self.assertEqual(r["last_presence_not_observed"],1)
        self.assertEqual(r["unknown_stock"],0)
        self.assertEqual(report["products_without_flags"],1)
        self.assertFalse(report["coverage_verified"])

    def test_empty_and_bad_payload(self):
        with read_snapshot(self.path) as db:
            report=quality(db,now=NOW)
            self.assertEqual(report["products_scanned"],0)
            self.assertTrue(all(x["percent"] is None for x in report["rules"]))
        self.round(1,[{}])
        self.h.db.execute("UPDATE products SET payload='{}'")
        with read_snapshot(self.path) as db:
            with self.assertRaises(ValueError): quality(db,now=NOW+86400)

if __name__=="__main__": unittest.main()
