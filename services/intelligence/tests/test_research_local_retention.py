import hashlib
import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_local_history import LocalHistory
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_retention import compact,file_hash,MIN_AGE
from test_research_local_census import NOW,raw


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.path=self.root/"history.sqlite"
        self.out=self.root/"out"
        self.out.mkdir(mode=0o700)
        self.h=LocalHistory.initialize(self.path)
        self.addCleanup(self.h.close)

    def round(self,n,ids=(1,2),price=None):
        at=NOW+n*86400
        name=f"fixture-retention-{n}"
        with closing(LocalReceipts.initialize(self.root/f"source-{n}.sqlite")) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-retention")
            a=c.reserve(1,now=at)["attempt"]
            data=json.loads(raw(p,1,at,count=len(ids)))
            for row,ident in zip(data["rows"],ids):
                row.update(external_id=str(ident),sku=str(ident))
                if price is not None and ident==1: row["base_price"]=price
            c.persist(1,a,json.dumps(data).encode(),now=at)
            c.close_window(now=at)
            return self.h.import_census(c,now=at)

    def perform(self):
        return compact(self.path,self.out,cutoff=NOW+20*86400,now=NOW+60*86400)

    def test_preserves_source_and_relevant_events(self):
        self.round(1)
        self.round(2)
        self.round(3,price="8000")
        self.round(4,ids=(1,),price="8000")
        self.round(5,price="8000")
        self.round(6,price="8000.00")
        self.round(7,price="8000.00")
        self.round(8,price="8000.00")
        before=file_hash(self.path)
        result=self.perform()
        self.assertEqual(file_hash(self.path),before)
        self.assertGreater(result["events_removed"],0)
        self.assertEqual(result["events_before"],result["events_removed"]+result["events_retained"])
        self.assertEqual(result["full"]["sha256"],file_hash(self.out/"full.sqlite"))
        self.assertEqual(result["compact"]["sha256"],file_hash(self.out/"compact.sqlite"))
        self.assertEqual(result,json.loads((self.out/"manifest.json").read_text()))
        with closing(LocalHistory(self.out/"full.sqlite")) as full, closing(LocalHistory(self.out/"compact.sqlite")) as small:
            self.assertEqual(full.history("1"),self.h.history("1"))
            kept=small.history("1")
            self.assertEqual([x["kind"] for x in kept if x["kind"]!="unchanged"],["new","changed"])
            self.assertIn("fixture-retention-6",[x["census"] for x in kept])
            self.assertIn("fixture-retention-8",[x["census"] for x in kept])
            self.assertEqual([x["kind"] for x in small.history("2") if x["kind"]!="unchanged"],["new","not-observed","reappeared"])
            self.assertEqual(full.db.execute("SELECT * FROM rounds ORDER BY census").fetchall(),
                             small.db.execute("SELECT * FROM rounds ORDER BY census").fetchall())

    def test_latest_observation_survives_absence(self):
        self.round(1)
        self.round(2)
        self.round(3,ids=(2,))
        self.round(4,ids=(2,))
        self.round(5,ids=(2,))
        self.perform()
        with closing(LocalHistory(self.out/"compact.sqlite")) as h:
            self.assertIn("fixture-retention-2",[x["census"] for x in h.history("1")])
            self.assertEqual(h.history("1")[-1]["kind"],"not-observed")

    def test_age_and_existing_output_refused(self):
        with self.assertRaises(ValueError):
            compact(self.path,self.out,cutoff=NOW,now=NOW+MIN_AGE-1)
        self.assertEqual(list(self.out.iterdir()),[])
        self.round(1)
        self.perform()
        with self.assertRaises(ValueError): self.perform()

    def test_failed_copy_never_publishes_manifest(self):
        self.round(1)
        before=file_hash(self.path)
        with patch("intelligence.research_local_retention.invariant",side_effect=ValueError("fixture")):
            with self.assertRaises(ValueError): self.perform()
        self.assertFalse((self.out/"manifest.json").exists())
        self.assertEqual(file_hash(self.path),before)

    def test_recent_rounds_and_replay(self):
        self.round(1)
        self.round(2)
        result=self.perform()
        self.assertEqual(result["events_removed"],0)
        with closing(LocalHistory(self.out/"compact.sqlite")) as h:
            with closing(LocalReceipts(self.root/"source-1.sqlite")) as r:
                self.assertEqual(h.import_census(LocalCensus(r,"fixture-retention-1"),now=NOW+86400)["new"],2)
            self.assertEqual(len(h.history("1")),2)

if __name__=="__main__": unittest.main()
