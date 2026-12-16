import hashlib
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path
from intelligence.dropify_bridge import BridgeArchive
from intelligence.dropify_capture import capture,policy,approval
from intelligence.dropify_census import audit


class CensusTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.archive=BridgeArchive(self.db)
        self.now=1795748400
        self.calls=0

    def pause(self,n):
        self.now+=n

    def window(self,first,last,total=9999,overlap=False,label=""):
        self.db.execute("PRAGMA query_only=OFF")
        run=f"fixture-{first}{label}"
        directory=self.root/run
        plan=policy(run,"7",first,last,self.now+1800,"fixture","fixture-files")
        def fetch(run,store,page):
            self.calls+=1
            start=(page-1)*10+1
            if overlap: start-=10
            rows=[{"external_id":str(i),"sku":str(i),"title":"Fixture","type":"simple",
                "base_price":"7000.25","suggested_price":None,"simple_stock":i%2,
                "categories":[],"warehouse":"Fixture"} for i in range(start,min(start+10,total+1))]
            return json.dumps({"schema":"bakata-dropify-bridge-v1",
                "captured_at":datetime.fromtimestamp(self.now,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "store_id":store,"page":page,"page_size":10,"offset":(page-1)*10,
                "possible_next":len(rows)==10,"approval_ref":approval(run,page),
                "query_sha256":hashlib.sha256(b"").hexdigest(),"rows":rows}).encode()
        capture(directory,self.archive,plan,fetch,clock=lambda:self.now,pause=self.pause)
        self.now+=10
        return directory

    def audit(self,windows):
        return audit(self.db,windows,now=datetime.fromtimestamp(self.now,timezone.utc))

    def test_9999_synthetic_products_across_100_windows(self):
        windows=[self.window(first,first+9) for first in range(1,1001,10)]
        r=self.audit(windows)
        self.assertEqual(r["unique_products_observed"],9999)
        self.assertEqual(r["pages_archived"],1000)
        self.assertEqual(self.calls,1000)
        self.assertEqual(r["state"],"terminal-page-observed")
        self.assertFalse(r["coverage_verified"])
        self.assertEqual(r["stock_reported_positive"],5000)
        self.assertEqual(r["stock_reported_zero"],4999)
        self.assertEqual(self.db.execute("PRAGMA query_only").fetchone()[0],1)

    def test_incomplete_and_duplicate_between_windows(self):
        first=self.window(1,1)
        self.assertEqual(self.audit([first])["next_page"],2)
        second=self.window(2,2,overlap=True)
        with self.assertRaisesRegex(ValueError,"Cross-window"):
            self.audit([first,second])

    def test_second_sweep_repeats_identities_with_different_offsets(self):
        first=self.window(1,3,total=25)
        result=self.audit([first])
        self.assertEqual((result["state"],result["unique_products_observed"],result["sweep_count"]),
                         ("terminal-page-observed",25,1))
        # Second sweep from page 1 repeats identities from sweep 1; catalog
        # shrank to 23, so offsets/pages differ on the last page.
        second=self.window(1,3,total=23,label="-s2")
        result=self.audit([first,second])
        self.assertEqual(result["state"],"terminal-page-observed")
        self.assertEqual((result["pages_archived"],result["unique_products_observed"]),(6,23))
        self.assertEqual(result["sweep_count"],2)
        self.assertEqual([s["unique_products"] for s in result["sweeps"]],[25,23])
        self.assertTrue(all(s["terminal"] for s in result["sweeps"]))
        self.assertNotEqual(result["sweeps"][0]["page_hashes"],result["sweeps"][1]["page_hashes"])
        expected=[hashlib.sha256((second/f"page-{p:03d}.json").read_bytes()).hexdigest()
                  for p in (1,2,3)]
        self.assertEqual(result["sweeps"][1]["page_hashes"],expected)

    def test_partial_second_sweep_does_not_close_or_bypass(self):
        first=self.window(1,3,total=25)
        second=self.window(1,2,total=25,label="-partial")
        result=self.audit([first,second])
        self.assertEqual(result["state"],"incomplete")
        self.assertEqual(result["next_page"],3)
        self.assertFalse(result["sweep_complete"])
        self.assertEqual([s["terminal"] for s in result["sweeps"]],[True,False])
        self.assertEqual(result["unique_products_observed"],20)
        third=self.window(1,1,total=25,label="-bypass")
        with self.assertRaisesRegex(ValueError,"continuity|Incomplete non-final"):
            self.audit([first,second,third])

    def test_window_after_terminal_must_start_at_page1(self):
        first=self.window(1,3,total=25)
        extra=self.window(4,4,total=35,label="-extra")
        with self.assertRaisesRegex(ValueError,"after terminal"):
            self.audit([first,extra])

    def test_gap(self):
        first=self.window(1,1)
        third=self.window(3,3)
        with self.assertRaisesRegex(ValueError,"continuity"):
            self.audit([first,third])

    def test_archive_missing(self):
        first=self.window(1,1)
        self.db.execute("DELETE FROM page_rows")
        self.db.commit()
        with self.assertRaisesRegex(ValueError,"observations differ"):
            self.audit([first])

    def sealed(self):
        first=self.window(1,1)
        plan=json.loads((first/"run.json").read_bytes())
        plan["last"]=10
        (first/"run.json").write_text(json.dumps(plan))
        receipt={"schema":"bakata-live-window-close-v1","run":plan["run"],
                 "first":1,"last":10,"next_page":2,
                 "page_sha256":[hashlib.sha256((first/"page-001.json").read_bytes()).hexdigest()]}
        (first/"closed.json").write_text(json.dumps(receipt))
        return first

    def test_sealed_handoff_reconciles_without_replaying_archived_page(self):
        first=self.sealed()
        second=self.window(2,10)
        result=self.audit([first,second])
        self.assertEqual((result["pages_archived"],result["unique_products_observed"],self.calls),(10,100,10))
        self.assertEqual(result["next_page"],11)

    def test_sealed_boundary_cannot_hide_uncertain_attempt(self):
        first=self.sealed()
        (first/"attempt-002.json").write_text("{}")
        with self.assertRaisesRegex(ValueError,"Attempt after sealed"):
            self.audit([first])

    def test_sealed_handoff_rejects_expanded_authorization_and_changed_hash(self):
        first=self.sealed()
        second=self.window(2,11)
        with self.assertRaisesRegex(ValueError,"expand"):
            self.audit([first,second])
        receipt=json.loads((first/"closed.json").read_bytes())
        receipt["page_sha256"]=["a"*64]
        (first/"closed.json").write_text(json.dumps(receipt))
        with self.assertRaisesRegex(ValueError,"receipt"):
            self.audit([first])
