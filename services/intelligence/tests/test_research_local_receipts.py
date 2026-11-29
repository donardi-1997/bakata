import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime,timezone

from intelligence.dropify_capture import policy,approval
from intelligence.research_local_receipts import LocalReceipts

NOW=1795748400
PLAN=policy("fixture-restart","7",1,3,NOW+600,"ci-reviewer","fixture-local")

def page(n,at,count=10,start=None):
    start=start if start is not None else (n-1)*10+1
    return json.dumps({"schema":"bakata-dropify-bridge-v1","store_id":"7","page":n,"page_size":10,
        "offset":(n-1)*10,"possible_next":count==10,"captured_at":datetime.fromtimestamp(at,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "approval_ref":approval(PLAN["run"],n),"query_sha256":hashlib.sha256(b"").hexdigest(),
        "rows":[dict(external_id=str(i),sku=str(i),title="Synthetic product",type="simple",base_price="7000",
                     suggested_price="17000",simple_stock=5,categories=[],warehouse="Fixture") for i in range(start,start+count)]}).encode()

class LocalReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"receipt.sqlite"
        self.r=LocalReceipts.initialize(self.path)
        self.addCleanup(self.r.close)
        self.r.register(PLAN,now=NOW)

    def crash(self,mode):
        # Real process exit, no Python finally/connection close. Inherit only a
        # local module path, not any AWS config or credentials.
        code="""
import os,sys
from intelligence.research_local_receipts import LocalReceipts
from test_research_local_receipts import PLAN,NOW,page
r=LocalReceipts(sys.argv[1])
a=r.reserve(PLAN,1,now=NOW)['attempt']
if sys.argv[2]=='reserved': os._exit(81)
r._finish=lambda *a: os._exit(82)
r.persist(PLAN,1,a,page(1,NOW),now=NOW)
"""
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([sys.executable,"-c",code,str(self.path),mode],
            env={"PYTHONPATH":os.pathsep.join((str(root),str(root/"tests")))},timeout=15)
        self.assertEqual(result.returncode,81 if mode=="reserved" else 82)

    def test_death_after_reserve_blocks_all_windows(self):
        self.crash("reserved")
        with self.assertRaises(ValueError): self.r.reserve(PLAN,1,now=NOW+10)
        receipt=self.r.status(PLAN,1)["page"]
        with self.assertRaises(ValueError): self.r.recover(PLAN,1,receipt["attempt"],now=NOW+700)
        self.assertTrue(self.r.status(PLAN,1)["requires_reconciliation"])
        other=policy("fixture-other","7",1,3,NOW+1800,"ci","fixture-local")
        self.r.register(other,now=NOW)
        with self.assertRaises(ValueError): self.r.reserve(other,1,now=NOW+900)

    def test_death_after_evidence_recover_and_continue(self):
        self.crash("saved")
        reopened=LocalReceipts(self.path)
        self.addCleanup(reopened.close)
        receipt=reopened.status(PLAN,1)["page"]
        with self.assertRaises(sqlite3.IntegrityError):
            reopened.persist(PLAN,1,receipt["attempt"],page(1,NOW),now=NOW)
        result=reopened.recover(PLAN,1,receipt["attempt"],now=NOW+1)
        self.assertEqual(result["next_page"],2)
        self.assertEqual(result["provider_queries"],0)
        self.assertEqual(result["sha256"],hashlib.sha256(page(1,NOW)).hexdigest())
        self.assertEqual(reopened.db.execute("SELECT count(*) FROM evidence").fetchone()[0],1)
        with self.assertRaises(ValueError): reopened.reserve(PLAN,2,now=NOW+10)
        a=reopened.reserve(PLAN,2,now=NOW+11)["attempt"]
        result=reopened.persist(PLAN,2,a,page(2,NOW+11,count=3),now=NOW+11)
        self.assertEqual(result["state"],"terminal-page-observed")
        self.assertFalse(result["coverage_verified"])
        self.assertEqual(reopened.db.execute("SELECT count(*) FROM evidence").fetchone()[0],2)
        with self.assertRaises(ValueError): reopened.reserve(PLAN,3,now=NOW+21)

    def test_recover_after_expiry_but_no_further_capture(self):
        self.crash("saved")
        a=self.r.status(PLAN,1)["page"]["attempt"]
        self.r.recover(PLAN,1,a,now=NOW+700)
        with self.assertRaises(ValueError): self.r.reserve(PLAN,2,now=NOW+711)

    def test_wrong_scope_or_overlap_never_archived(self):
        a=self.r.reserve(PLAN,1,now=NOW)["attempt"]
        self.r.persist(PLAN,1,a,page(1,NOW),now=NOW)
        a=self.r.reserve(PLAN,2,now=NOW+10)["attempt"]
        for raw in (page(1,NOW+10),page(2,NOW+10,start=5)):
            with self.assertRaises(ValueError): self.r.persist(PLAN,2,a,raw,now=NOW+10)
        self.assertTrue(self.r.status(PLAN,2)["requires_reconciliation"])
        self.assertEqual(self.r.db.execute("SELECT count(*) FROM evidence").fetchone()[0],1)

    def test_evidence_immutable_and_schema_guard(self):
        a=self.r.reserve(PLAN,1,now=NOW)["attempt"]
        self.r.persist(PLAN,1,a,page(1,NOW),now=NOW)
        for sql in ("DELETE FROM evidence","UPDATE evidence SET raw=x'00'","INSERT OR REPLACE INTO evidence SELECT * FROM evidence"):
            with self.assertRaises(sqlite3.IntegrityError): self.r.db.execute(sql)
        self.r.db.execute("DROP TRIGGER evidence_no_delete")
        with self.assertRaises(ValueError): LocalReceipts(self.path)

    def test_explicit_creation_and_stale_cas(self):
        with self.assertRaises(FileExistsError): LocalReceipts.initialize(self.path)
        missing=self.path.with_name("missing.sqlite")
        with self.assertRaises(FileNotFoundError): LocalReceipts(missing)
        self.assertFalse(missing.exists())
        control,run,p=self.r._keys(PLAN,1)
        old=self.r._read(run)
        self.r.reserve(PLAN,1,now=NOW)
        with self.assertRaises(ValueError):
            self.r._txn(self.r._check(run,old),self.r._put(control,None,{"state":"idle"}))
        self.assertEqual(self.r._read(p)["state"],"reserved")

if __name__=="__main__": unittest.main()
