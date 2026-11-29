from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import unittest

from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_retention import compact,file_hash
from intelligence.research_local_report import read_snapshot,overview,products,timeline
from test_research_local_census import NOW,raw


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"history.sqlite"
        self.h=LocalHistory.initialize(self.path)
        self.addCleanup(self.h.close)

    def round(self,n,ids,*,price=None,stock=None):
        at=NOW+n*86400
        name=f"fixture-report-{n}"
        with closing(LocalReceipts.initialize(self.root/f"{name}.sqlite")) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-report")
            a=c.reserve(1,now=at)["attempt"]
            data=json.loads(raw(p,1,at,count=len(ids)))
            for row,ident in zip(data["rows"],ids):
                row.update(external_id=str(ident),sku=f"SKU-{ident}",title=f"Product {ident}")
                if price and ident in price: row["base_price"]=price[ident]
                if stock is not None and ident in stock: row["simple_stock"]=stock[ident]
            c.persist(1,a,json.dumps(data).encode(),now=at)
            c.close_window(now=at)
            self.h.import_census(c,now=at)

    def test_overview_and_readonly(self):
        self.round(1,[1,2,3])
        self.round(2,[1,3,4],price={1:"8000"},stock={1:0,3:None})
        before=file_hash(self.path)
        with read_snapshot(self.path) as db:
            report=overview(db,now=NOW+2*86400)
            self.assertEqual(report["products"]["known_ids"],4)
            self.assertEqual(report["products"]["last_presence_not_observed"],1)
            self.assertEqual(report["products"]["recent_observed_positive_stock"],1)
            self.assertEqual(report["products"]["recent_observed_zero_stock"],1)
            self.assertEqual(report["products"]["recent_observed_unknown_stock"],1)
            self.assertEqual(report["latest_round"]["summary"]["price_changes"],1)
            self.assertFalse(report["coverage_verified"])
            self.assertEqual(report["history"]["retained_events"],7)
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM events")
        self.assertEqual(file_hash(self.path),before)

    def test_filters_numeric_order_and_timeline(self):
        self.round(1,[1,2,10])
        self.round(2,[1,10])
        with read_snapshot(self.path) as db:
            result=products(db,now=NOW+2*86400,limit=2)
            self.assertEqual([x["id"] for x in result["items"]],["1","2"])
            self.assertEqual(result["next_offset"],2)
            self.assertEqual(products(db,now=NOW+2*86400,offset=2)["items"][0]["id"],"10")
            self.assertEqual(products(db,now=NOW+2*86400,query="sku-10")["items"][0]["id"],"10")
            self.assertEqual(products(db,now=NOW+2*86400,presence="not-observed")["items"][0]["id"],"2")
            self.assertEqual(products(db,now=NOW+2*86400,query="' OR 1=1 --")["items"],[])
            result=timeline(db,"2",now=NOW+2*86400,limit=1)
            self.assertEqual(result["items"][0]["kind"],"not-observed")
            self.assertEqual(result["next_offset"],1)
            self.assertFalse(result["complete_observation_history"])

    def test_compacted_and_original_counts(self):
        for i in range(1,6): self.round(i,[1,2])
        out=self.root/"out"
        out.mkdir(mode=0o700)
        manifest=compact(self.path,out,cutoff=NOW+10*86400,now=NOW+60*86400)
        with read_snapshot(out/"compact.sqlite") as db:
            report=overview(db,now=NOW+60*86400)
            self.assertEqual(report["history"]["unretained_unchanged"],manifest["events_removed"])
            self.assertEqual(report["history"]["retained_events"],manifest["events_retained"])
            self.assertEqual(report["products"]["observation_older_than_24h"],2)
            self.assertEqual(report["products"]["recent_observed_positive_stock"],0)
            self.assertEqual(report["latest_round"]["summary"]["observed"],2)

    def test_empty_invalid_filters_and_path(self):
        with read_snapshot(self.path) as db:
            self.assertIsNone(overview(db,now=NOW)["latest_round"])
            for args in ({"limit":101},{"offset":-1},{"presence":"deleted"},{"query":"\n"}):
                with self.assertRaises(ValueError): products(db,now=NOW,**args)
            with self.assertRaises(ValueError): timeline(db,"01",now=NOW)
        link=self.root/"link.sqlite"
        link.symlink_to(self.path)
        with self.assertRaises(ValueError):
            with read_snapshot(link): pass

    def test_missing_relevant_events_refused(self):
        self.round(1,[1])
        self.h.db.execute("DELETE FROM events")
        with read_snapshot(self.path) as db:
            with self.assertRaisesRegex(ValueError,"relevant history"):
                overview(db,now=NOW+86400)

if __name__=="__main__": unittest.main()
