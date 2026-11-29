import hashlib
import json
from datetime import datetime,timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.dropify_capture import approval
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus

NOW=1795748400
NAME="fixture-census"

def raw(plan,page,at,count=10,start=None):
    start=(page-1)*10+1 if start is None else start
    return json.dumps(dict(schema="bakata-dropify-bridge-v1",store_id="7",page=page,
        page_size=10,offset=(page-1)*10,possible_next=count==10,
        captured_at=datetime.fromtimestamp(at,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        approval_ref=approval(plan["run"],page),query_sha256=hashlib.sha256(b"").hexdigest(),
        rows=[dict(external_id=str(i),sku=str(i),title="Synthetic product",type="simple",
            base_price="7000",suggested_price="17000",simple_stock=5,categories=[],warehouse="Fixture")
            for i in range(start,start+count)])).encode()

class CensusTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"census.sqlite"
        self.r=LocalReceipts.initialize(self.path)
        self.addCleanup(self.r.close)
        self.c=LocalCensus(self.r,NAME)
        self.c.initialize(max_page=30)

    def window(self,last,now=NOW):
        return self.c.start_window(last=last,until=now+600,now=now,operator="ci",source_ref="fixture-catalog")

    def save(self,plan,n,at,count=10,start=None):
        a=self.c.reserve(n,now=at)["attempt"]
        return self.c.persist(n,a,raw(plan,n,at,count,start),now=at)

    def test_multwindow_restart_and_terminal(self):
        p=self.window(2)
        self.save(p,1,NOW)
        self.save(p,2,NOW+10)
        self.assertEqual(self.c.close_window(now=NOW+10)["next_page"],3)
        reopened=LocalReceipts(self.path)
        self.addCleanup(reopened.close)
        self.c=LocalCensus(reopened,NAME)
        p=self.window(4,NOW+20)
        self.assertEqual(p["first"],3)
        self.save(p,3,NOW+20,count=3)
        result=self.c.close_window(now=NOW+20)
        self.assertEqual((result["state"],result["unique_ids"],result["windows_archived"],result["pages_archived"]),
                         ("terminal-page-observed",23,2,3))
        self.assertFalse(result["coverage_verified"])
        self.assertIsNone(result["next_page"])
        with self.assertRaises(ValueError): self.window(5,NOW+30)

    def test_overlap_across_windows_blocks(self):
        p=self.window(1)
        self.save(p,1,NOW)
        self.c.close_window(now=NOW)
        p=self.window(2,NOW+10)
        a=self.c.reserve(2,now=NOW+10)["attempt"]
        with self.assertRaisesRegex(ValueError,"Non-increasing"):
            self.c.persist(2,a,raw(p,2,NOW+10,start=8),now=NOW+10)
        with self.assertRaises(ValueError): self.c.close_window(now=NOW+10)
        with self.assertRaises(ValueError): self.window(3,NOW+20)
        self.assertTrue(self.c.summary()["active_window"])
        self.assertEqual(self.c.summary()["unique_ids"],10)

    def test_active_window_and_expiry(self):
        p=self.window(2)
        with self.assertRaises(ValueError): self.window(3)
        with self.assertRaises(ValueError): self.c.reserve(2,now=NOW)
        a=self.c.reserve(1,now=NOW)["attempt"]
        with self.assertRaises(ValueError): self.c.reserve(1,now=NOW+1)
        with self.assertRaises(ValueError): self.c.close_window(now=p["until"])
        with self.assertRaises(ValueError): self.c.recover(1,a,now=p["until"])
        with self.assertRaises(ValueError): self.window(3,p["until"])
        self.assertEqual(self.c.status()["next_page"],1)

    def test_window_commit_ambiguity_and_reopen(self):
        p=self.window(1)
        self.save(p,1,NOW)
        real=self.r._txn
        def lost(*items):
            real(*items)
            raise OSError("lost response after commit")
        with patch.object(self.r,"_txn",side_effect=lost):
            with self.assertRaises(OSError): self.c.close_window(now=NOW)
        reopened=LocalReceipts(self.path)
        self.addCleanup(reopened.close)
        self.c=LocalCensus(reopened,NAME)
        self.assertEqual(self.c.summary()["unique_ids"],10)
        with self.assertRaises(ValueError): self.c.close_window(now=NOW)
        self.assertEqual(self.window(2,NOW+10)["first"],2)

    def test_limits_and_ceiling_not_coverage(self):
        for last in (0,11,2001,True):
            with self.assertRaises(ValueError): self.window(last)
        with self.assertRaises(ValueError): LocalCensus(self.r,"live-census")
        with self.assertRaises(ValueError): self.c.initialize(max_page=2)
        # Distinct fresh ledger for a small authorized ceiling.
        other=LocalReceipts.initialize(self.path.with_name("limited.sqlite"))
        self.addCleanup(other.close)
        self.c=LocalCensus(other,NAME)
        self.c.initialize(max_page=2)
        p=self.window(2)
        self.save(p,1,NOW)
        self.save(p,2,NOW+10)
        result=self.c.close_window(now=NOW+10)
        self.assertEqual(result["state"],"page-ceiling-reached")
        self.assertFalse(result["coverage_verified"])
        with self.assertRaises(ValueError): self.window(3,NOW+20)

    def test_empty_terminal_and_cooldown(self):
        p=self.window(1)
        self.save(p,1,NOW)
        self.c.close_window(now=NOW)
        with self.assertRaises(ValueError): self.window(2,NOW+9)
        p=self.window(2,NOW+10)
        self.save(p,2,NOW+10,count=0)
        s=self.c.close_window(now=NOW+10)
        self.assertEqual((s["unique_ids"],s["last_id"],s["state"]),(10,"10","terminal-page-observed"))

if __name__=="__main__": unittest.main()
