import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from test_research_local_census import raw,NOW


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.path=self.root/"history.sqlite"
        self.h=LocalHistory.initialize(self.path)
        self.addCleanup(self.h.close)
        self.serial=0

    def census(self,name,at,ids,*,price=None,stock=None,ceiling=False):
        self.serial+=1
        r=LocalReceipts.initialize(self.root/f"source-{self.serial}.sqlite")
        self.addCleanup(r.close)
        c=LocalCensus(r,name)
        c.initialize(max_page=1 if ceiling else 2)
        p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-history")
        a=c.reserve(1,now=at)["attempt"]
        data=json.loads(raw(p,1,at,count=len(ids)))
        for row,ident in zip(data["rows"],ids):
            row.update(external_id=str(ident),sku=str(ident))
            if price and ident in price: row["base_price"]=price[ident]
            if stock and ident in stock: row["simple_stock"]=stock[ident]
        c.persist(1,a,json.dumps(data).encode(),now=at)
        c.close_window(now=at)
        return c

    def test_changes_absence_and_reappearance(self):
        a=self.census("fixture-first",NOW,[1,2,3])
        b=self.census("fixture-second",NOW+20,[1,3,4],price={1:"8000",3:"7000.00"},stock={1:0})
        self.assertEqual(self.h.import_census(a,now=NOW)["new"],3)
        result=self.h.import_census(b,now=NOW+20)
        self.assertEqual([result[k] for k in ("new","changed","unchanged","not_observed","price_changes","stock_changes")],[1,1,1,1,1,1])
        self.assertFalse(result["coverage_verified"])
        absent=self.h.history("2")[-1]
        self.assertEqual(absent["kind"],"not-observed")
        self.assertIsNone(absent["after"])
        self.assertEqual(absent["before"]["simple_stock"],5)
        c=self.census("fixture-third",NOW+40,[1,2,3,4])
        self.assertEqual(self.h.import_census(c,now=NOW+40)["reappeared"],1)
        self.assertEqual([e["kind"] for e in self.h.history("2")],["new","not-observed","reappeared"])

    def test_partial_never_marks_absence(self):
        a=self.census("fixture-first",NOW,[100])
        self.h.import_census(a,now=NOW)
        b=self.census("fixture-ceiling",NOW+20,list(range(1,11)),ceiling=True)
        result=self.h.import_census(b,now=NOW+20)
        self.assertFalse(result["absence_assessed"])
        self.assertEqual(result["not_observed"],0)
        self.assertEqual(len(self.h.history("100")),1)

    def test_idempotence_reopen_and_conflict(self):
        a=self.census("fixture-first",NOW,[1,2])
        expected=self.h.import_census(a,now=NOW)
        h=LocalHistory(self.path)
        self.addCleanup(h.close)
        self.assertEqual(h.import_census(a,now=NOW),expected)
        self.assertEqual(len(h.history("1")),1)
        other=self.census("fixture-first",NOW+20,[1,3])
        with self.assertRaises(ValueError): h.import_census(other,now=NOW+20)
        early=self.census("fixture-early",NOW-20,[1])
        with self.assertRaises(ValueError): h.import_census(early,now=NOW+20)

    def test_atomic_failure_and_retry_import_only(self):
        a=self.census("fixture-first",NOW,[1,2,3])
        # A failure after inserting the first product must roll back the round.
        self.h.db.execute("CREATE TEMP TRIGGER fail_event BEFORE INSERT ON events WHEN NEW.id='2' BEGIN SELECT RAISE(ABORT,'fixture'); END")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError): self.h.import_census(a,now=NOW)
        self.assertEqual(self.h.db.execute("SELECT count(*) FROM products").fetchone()[0],0)
        self.assertEqual(self.h.history("1"),[])
        self.h.db.execute("DROP TRIGGER fail_event")
        self.assertEqual(self.h.import_census(a,now=NOW)["new"],3)

    def test_open_or_corrupt_census_refused(self):
        a=self.census("fixture-first",NOW,[1,2])
        state=a.status()
        with patch.object(a,"status",return_value=dict(state,state="open")):
            with self.assertRaises(ValueError): self.h.import_census(a,now=NOW)
        with patch.object(a.r,"_read_evidence",side_effect=ValueError("invalid evidence")):
            with self.assertRaises(ValueError): self.h.import_census(a,now=NOW)
        self.assertEqual(self.h.history("1"),[])

    def test_empty_terminal_records_absence_not_deletion(self):
        a=self.census("fixture-first",NOW,[1])
        self.h.import_census(a,now=NOW)
        b=self.census("fixture-empty",NOW+20,[])
        result=self.h.import_census(b,now=NOW+20)
        self.assertEqual((result["observed"],result["not_observed"]),(0,1))
        self.assertEqual(self.h.db.execute("SELECT count(*) FROM products").fetchone()[0],1)

if __name__=="__main__": unittest.main()
