from contextlib import closing
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from intelligence.research_local_census import LocalCensus
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_history import LocalHistory
from intelligence.research_local_window_worker import authorize,run_window,worker,invoke,binding,_request
from test_research_local_census import NOW

NAME="fixture-integration"


class WindowWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"census.sqlite"
        self.r=LocalReceipts.initialize(self.path)
        self.addCleanup(self.r.close)
        self.c=LocalCensus(self.r,NAME)
        self.c.initialize(max_page=3)
        self.now=NOW

    def auth(self,first,last,nonce="1"*32):
        return dict(schema="bakata-fixture-window-v1",mode="synthetic-only",census=NAME,store="7",
                    first=first,last=last,until=self.now+180,operator="ci",nonce=nonce)

    def sleep(self,n): self.now+=n

    def local(self,request,*,timeout):
        self.assertGreater(timeout,0)
        return worker(request,now=self.now)

    def test_two_windows_and_import(self):
        with patch("intelligence.research_local_window_worker.invoke",side_effect=self.local) as call:
            a=self.auth(1,2)
            result=run_window(self.c,a,clock=lambda:self.now,sleep=self.sleep)
            self.assertEqual(result["census"]["next_page"],3)
            self.assertEqual(result["worker_calls"],2)
            self.now+=10
            with closing(LocalReceipts(self.path)) as r:
                c=LocalCensus(r,NAME)
                result=run_window(c,self.auth(3,3,"2"*32),clock=lambda:self.now,sleep=self.sleep)
                self.assertEqual(result["census"]["unique_ids"],23)
                self.assertEqual(result["census"]["windows_archived"],2)
                self.assertEqual(result["census"]["state"],"terminal-page-observed")
                self.assertFalse(result["live_authorized"])
                self.assertEqual(call.call_count,3)
                with closing(LocalHistory.initialize(self.root/"history.sqlite")) as h:
                    self.assertEqual(h.import_census(c,now=self.now)["new"],23)
            with self.assertRaises(ValueError): run_window(self.c,a,clock=lambda:self.now,sleep=self.sleep)
            self.assertEqual(call.call_count,3)

    def test_real_child_one_page(self):
        self.now=int(time.time())
        a=self.auth(1,1)
        result=run_window(self.c,a)
        self.assertEqual(result["census"]["unique_ids"],10)
        self.assertEqual(result["worker_calls"],1)

    def test_invalid_auth_no_effect(self):
        for patch_data in ({"mode":"live"},{"store":"8"},{"last":3},{"until":NOW},{"nonce":"bad"},{"first":2}):
            with patch("intelligence.research_local_window_worker.invoke") as call:
                with self.assertRaises(ValueError):
                    run_window(self.c,dict(self.auth(1,2),**patch_data),clock=lambda:self.now)
                call.assert_not_called()
        self.assertIsNone(self.c.status()["active"])

    def test_ambiguous_worker_blocks_without_retry(self):
        a=self.auth(1,2)
        with patch("intelligence.research_local_window_worker.invoke",side_effect=TimeoutError) as call:
            with self.assertRaises(TimeoutError): run_window(self.c,a,clock=lambda:self.now)
            with self.assertRaises(ValueError): run_window(self.c,self.auth(1,2,"2"*32),clock=lambda:self.now)
            call.assert_called_once()
        self.assertTrue(self.c.summary()["active_window"])
        plan=self.c.status()["active"]
        status=self.r.status(plan,1)
        self.assertTrue(status["requires_reconciliation"])

    def test_nonce_reuse_and_binding(self):
        with patch("intelligence.research_local_window_worker.invoke",side_effect=self.local) as call:
            run_window(self.c,self.auth(1,1),clock=lambda:self.now)
            self.now+=10
            with self.assertRaises(ValueError):
                run_window(self.c,self.auth(2,3),clock=lambda:self.now)
            self.assertEqual(call.call_count,1)
        a=self.auth(2,3,"2"*32)
        plan=self.c.start_window(last=3,until=a["until"],now=self.now,operator="ci",source_ref=binding(a))
        receipt=self.c.reserve(2,now=self.now)
        with self.assertRaises(ValueError):
            worker(_request(dict(a,nonce="3"*32),plan,receipt),now=self.now)

if __name__=="__main__": unittest.main()
