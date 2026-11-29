from contextlib import closing
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_local_managed_censuses import ManagedCensuses
from intelligence.research_local_window_worker import worker
from intelligence.research_local_uncertainty import inspect_uncertainty
from test_research_local_census import NOW


class ManagedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.g=ManagedCensuses.initialize(self.root)
        self.addCleanup(self.g.close)
        self.now=NOW

    def auth(self,name,first,last,nonce):
        return dict(schema="bakata-fixture-window-v1",mode="synthetic-only",census=name,store="7",
                    first=first,last=last,until=self.now+120,operator="ci",nonce=nonce*32)

    def sleep(self,n): self.now+=n
    def invoke(self,request,*,timeout): return worker(request,now=self.now)
    def run_window(self,name,first,last,nonce):
        return self.g.run(name,self.auth(name,first,last,nonce),clock=lambda:self.now,sleep=self.sleep)

    def test_release_verified_and_cross_census_nonce(self):
        self.g.claim("fixture-first",now=self.now)
        with patch("intelligence.research_local_window_worker.invoke",side_effect=self.invoke):
            self.run_window("fixture-first",1,2,"1")
            self.now+=10
            with self.assertRaises(ValueError): self.g.claim("fixture-second",now=self.now)
            self.run_window("fixture-first",3,3,"2")
        self.assertEqual(self.g.release("fixture-first",now=self.now)["products"],23)
        with self.assertRaises(ValueError): self.g.claim("fixture-second",now=self.now)
        self.now+=10
        self.g.claim("fixture-second",now=self.now)
        with self.assertRaises(ValueError): self.run_window("fixture-second",1,2,"1")
        with self.g.active("fixture-second") as c:
            self.assertIsNone(c.status()["active"])

    def test_missing_evidence_blocks_new_census_across_reopen(self):
        self.g.claim("fixture-first",now=self.now)
        with patch("intelligence.research_local_window_worker.invoke",side_effect=TimeoutError):
            with self.assertRaises(TimeoutError): self.run_window("fixture-first",1,1,"3")
        with closing(ManagedCensuses(self.root)) as other:
            with self.assertRaises(ValueError): other.claim("fixture-second",now=self.now+600)
            with self.assertRaises(ValueError): other.release("fixture-first",now=self.now+600)
            with other.active("fixture-first") as c:
                self.assertEqual(inspect_uncertainty(c,now=self.now+600)["disposition"],"blocked-no-evidence")
        self.assertFalse((self.root/"fixture-second.sqlite").exists())

    def test_pending_claim_not_repaired(self):
        with patch("intelligence.research_local_managed_censuses.LocalReceipts.initialize",side_effect=OSError):
            with self.assertRaises(OSError): self.g.claim("fixture-first",now=self.now)
        self.assertEqual(self.g.status()["state"],"pending")
        with self.assertRaises(ValueError): self.g.claim("fixture-second",now=self.now+600)
        with self.assertRaises(ValueError): self.g.release("fixture-first",now=self.now+600)

    def test_replaced_ledger_refused(self):
        self.g.claim("fixture-first",now=self.now)
        p=self.root/"fixture-first.sqlite"
        p.rename(self.root/"old.sqlite")
        p.write_bytes((self.root/"old.sqlite").read_bytes())
        p.chmod(0o600)
        with self.assertRaisesRegex(ValueError,"identity mismatch"):
            with self.g.active("fixture-first"): pass
        with self.assertRaises(ValueError): self.g.claim("fixture-second",now=self.now+600)

    def pending_after_bind(self):
        real=self.g.r._txn
        def fail_final(*items):
            if items[0][3]["state"]=="bound":
                raise OSError("lost before bind CAS")
            return real(*items)
        with patch.object(self.g.r,"_txn",side_effect=fail_final):
            with self.assertRaises(OSError): self.g.claim("fixture-first",now=self.now)
        self.assertEqual(self.g.status()["state"],"pending")

    def test_reconcile_exact_pristine_pending_after_process_exit(self):
        # Independent real process exits after ledger initialization and before
        # binding registry CAS. No worker or transport is invoked.
        package=str(Path(__file__).resolve().parents[1])
        code="""
import os,sys
from intelligence.research_local_managed_censuses import ManagedCensuses
g=ManagedCensuses(sys.argv[1])
real=g.r._txn
def crash(*items):
    if items[0][3]["state"]=="bound": os._exit(86)
    return real(*items)
g.r._txn=crash
g.claim("fixture-first",now=int(sys.argv[2]))
"""
        child=subprocess.run([sys.executable,"-c",code,str(self.root),str(self.now)],
            env={"PATH":"/usr/bin:/bin","PYTHONPATH":package},timeout=15)
        self.assertEqual(child.returncode,86)
        with closing(ManagedCensuses(self.root)) as other:
            before=other.status()
            self.assertEqual(other.pending_review("fixture-first")["disposition"],"pristine-binding-review")
            self.assertEqual(other.status(),before)
            with self.assertRaises(ValueError): other.claim("fixture-second",now=self.now)
            result=other.reconcile_pending("fixture-first",now=self.now)
            self.assertTrue(result["reconciled"])
            self.assertEqual(other.status()["token"],before["token"])
            self.assertEqual(other.status()["count"],before["count"])
            with other.active("fixture-first") as c:
                self.assertEqual(c.status()["rows"],0)
            with self.assertRaises(ValueError): other.reconcile_pending("fixture-first",now=self.now)
            with self.assertRaises(ValueError): other.release("fixture-first",now=self.now)

    def test_missing_pending_ledger_never_created(self):
        with patch("intelligence.research_local_managed_censuses.LocalReceipts.initialize",side_effect=OSError):
            with self.assertRaises(OSError): self.g.claim("fixture-first",now=self.now)
        self.assertFalse(self.g.pending_review("fixture-first")["reconciliation_possible"])
        before=self.g.status()
        with self.assertRaises(FileNotFoundError): self.g.reconcile_pending("fixture-first",now=self.now)
        self.assertEqual(self.g.status(),before)
        self.assertFalse((self.root/"fixture-first.sqlite").exists())

    def test_pending_wrong_binding_or_nonpristine_refused(self):
        from intelligence.research_local_receipts import LocalReceipts
        self.pending_after_bind()
        path=self.root/"fixture-first.sqlite"
        with closing(LocalReceipts(path)) as r:
            key=r._key("7","MANAGED-BINDING")
            old=r._read(key)
            r._txn(r._put(key,old,dict(old,token="0"*32)))
        before=self.g.status()
        self.assertFalse(self.g.pending_review("fixture-first")["reconciliation_possible"])
        with self.assertRaises(ValueError): self.g.reconcile_pending("fixture-first",now=self.now)
        with closing(LocalReceipts(path)) as r:
            r._txn(r._put(key,r._read(key),old),r._put(r._key("7","UNEXPECTED"),None,{"state":"reserved"}))
        with self.assertRaisesRegex(ValueError,"inventory"): self.g.reconcile_pending("fixture-first",now=self.now)
        self.assertEqual(self.g.status(),before)

    def test_reconcile_cas_failure_and_competitor(self):
        self.pending_after_bind()
        before=self.g.status()
        with patch.object(self.g.r,"_txn",side_effect=OSError):
            with self.assertRaises(OSError): self.g.reconcile_pending("fixture-first",now=self.now)
        self.assertEqual(self.g.status(),before)
        self.g.reconcile_pending("fixture-first",now=self.now)
        with closing(ManagedCensuses(self.root)) as other:
            with self.assertRaises(ValueError): other.reconcile_pending("fixture-first",now=self.now)
            with self.assertRaises(ValueError): other.claim("fixture-second",now=self.now+600)

if __name__=="__main__": unittest.main()
