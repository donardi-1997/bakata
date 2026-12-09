from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from intelligence.dropify_bridge import BridgeArchive
from intelligence.dropify_capture import approval, policy
from intelligence.research_live_pilot import PilotLedger, run


class LivePilotTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.now=1795748400
        self.plan=policy("pilot-ci","7",1,3,self.now+600,"ci", "a"*64)
        self.ledger=PilotLedger.initialize(self.root/"ledger.sqlite",self.plan,now=self.now)
        self.addCleanup(self.ledger.close)
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.archive=BridgeArchive(self.db)
        self.calls=[]

    def sleep(self,n):
        self.now+=n

    def raw(self,scope,count=10,first=None):
        start=first if first is not None else (scope["page"]-1)*10+1
        rows=[dict(external_id=str(i),sku=str(i),title="Fixture",type="simple",base_price="7000",suggested_price=None,simple_stock=5,categories=[],warehouse="Fixture") for i in range(start,start+count)]
        return json.dumps(dict(schema="bakata-dropify-bridge-v1",captured_at=datetime.fromtimestamp(self.now,timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            store_id=scope["store"],page=scope["page"],page_size=10,offset=(scope["page"]-1)*10,possible_next=count==10,
            approval_ref=approval(scope["run"],scope["page"]),query_sha256=hashlib.sha256(b"").hexdigest(),rows=rows)).encode()

    def launch(self,scope,*,timeout):
        self.calls.append((scope["page"],self.now))
        self.assertEqual(self.ledger.status()["state"],"reserved")
        self.assertGreater(timeout,0)
        return self.raw(scope,count=3 if scope["page"]==2 else 10)

    def execute(self,fn):
        return run(self.ledger,self.archive,fn,clock=lambda:self.now,sleep=self.sleep)

    def test_partial_stop_archive_and_no_replay(self):
        r=self.execute(self.launch)
        self.assertEqual((r["state"],r["observations"]),("terminal-page-observed",13))
        self.assertEqual(self.calls,[(1,1795748400),(2,1795748410)])
        self.assertEqual(len(self.archive.candidates(store="7")),13)
        with self.assertRaises(ValueError): self.execute(self.launch)
        self.assertEqual(len(self.calls),2)

    def test_three_full_pages_stop_at_limit(self):
        r=self.execute(lambda scope,timeout:self.raw(scope))
        self.assertEqual((r["state"],r["observations"]),("pilot-limit",30))
        self.assertFalse(r["coverage_verified"])

    def test_uncertain_reservation_persists_across_reopen(self):
        with self.assertRaises(TimeoutError):
            self.execute(lambda scope,timeout: (_ for _ in ()).throw(TimeoutError()))
        with closing(PilotLedger(self.root/"ledger.sqlite")) as other:
            with self.assertRaises(ValueError): other.start_page(now=self.now+100)
            self.assertEqual(other.status()["state"],"reserved")
        with self.assertRaises(FileExistsError):
            PilotLedger.initialize(self.root/"ledger.sqlite",self.plan,now=self.now)

    def test_saved_recovery_never_calls_launcher(self):
        scope=self.ledger.start_page(now=self.now)
        raw=self.raw(scope)
        self.ledger.save(scope,raw,now=self.now)
        self.archive.ingest(raw,"ci",datetime.fromtimestamp(self.now,timezone.utc))
        with closing(PilotLedger(self.root/"ledger.sqlite")) as other:
            self.assertEqual(other.archive_saved(self.archive,now=self.now)["state"],"ready")
        self.assertEqual(len(self.archive.candidates(store="7")),10)
        self.assertEqual(self.calls,[])

    def test_duplicate_blocks_second_page(self):
        def launch(scope,timeout):
            return self.raw(scope,first=1)
        with self.assertRaisesRegex(ValueError,"overlapping"): self.execute(launch)
        self.assertEqual(self.ledger.status()["state"],"reserved")
        self.assertEqual(len(self.archive.candidates(store="7")),10)

    def continuation(self, first=4, last=13, **changes):
        plan = policy("pilot-next","7",first,last,self.now+600,"ci","a"*64)
        plan.update(changes)
        return PilotLedger.initialize(self.root/"next.sqlite",plan,now=self.now,predecessor=self.ledger)

    def test_ten_page_continuation_without_replaying_seed(self):
        self.execute(lambda scope,timeout:self.raw(scope))
        before = self.ledger.path.read_bytes()
        with closing(self.continuation()) as next_window:
            self.assertEqual(next_window.status()["first"],4)
            from intelligence.research_live_proxy import ReservationAdmission
            admission = ReservationAdmission(next_window.path,"pilot-next",self.now+600,clock=lambda:self.now)
            calls = []
            def launch(scope,timeout):
                self.assertTrue(admission.admit())
                self.assertFalse(admission.admit())
                calls.append(scope["page"])
                return self.raw(scope)
            r = run(next_window,self.archive,launch,clock=lambda:self.now,sleep=self.sleep)
            self.assertEqual(calls,list(range(4,14)))
            self.assertEqual((r["state"],r["observations"]),("pilot-limit",100))
            self.assertEqual(next_window.status()["next_page"],14)
            self.assertFalse(admission.admit())
            with self.assertRaises(ValueError):
                run(next_window,self.archive,launch,clock=lambda:self.now,sleep=self.sleep)
        self.assertEqual(self.ledger.path.read_bytes(),before)
        self.assertEqual(self.db.execute("SELECT COUNT(DISTINCT id) FROM observations").fetchone()[0],130)

    def test_continuation_rejects_gaps_overlap_and_wrong_source(self):
        self.execute(lambda scope,timeout:self.raw(scope))
        for first,last,changes in ((5,14,{}),(3,12,{}),(4,14,{}),(4,13,{"source_ref":"b"*64})):
            with self.subTest(first=first,last=last,changes=changes),self.assertRaises(ValueError):
                self.continuation(first,last,**changes)
        self.assertFalse((self.root/"next.sqlite").exists())

    def test_continuation_rejects_terminal_or_uncertain_predecessor(self):
        self.execute(self.launch)
        with self.assertRaises(ValueError):
            self.continuation(first=3,last=12)

    def test_cross_window_overlap_blocks_before_archive_and_no_retry(self):
        self.execute(lambda scope,timeout:self.raw(scope))
        with closing(self.continuation()) as ledger:
            with self.assertRaisesRegex(ValueError,"overlapping"):
                run(ledger,self.archive,lambda scope,timeout:self.raw(scope,first=30),
                    clock=lambda:self.now,sleep=self.sleep)
            self.assertEqual(ledger.status()["state"],"reserved")
            self.assertEqual(len(self.archive.candidates(store="7")),30)

    def test_extended_window_requires_predecessor_and_max_ten(self):
        for first,last in ((4,13),(1,11)):
            with self.assertRaises(ValueError):
                PilotLedger.initialize(self.root/"next.sqlite",
                    policy("pilot-next","7",first,last,self.now+600,"ci","a"*64),now=self.now)

    def test_manual_sealed_handoff_only_remaining_authorized_pages(self):
        self.execute(lambda scope,timeout:self.raw(scope))
        with closing(self.continuation()) as partial:
            self.now+=10
            scope=partial.start_page(now=self.now)
            partial.save(scope,self.raw(scope),now=self.now)
            partial.archive_saved(self.archive,now=self.now)
            sealed=partial.seal_window()
            self.assertEqual((sealed["next_page"],partial.status()["state"]),(5,"window-sealed"))
            self.assertEqual(partial.seal_window(),sealed)
            for first,last in ((4,12),(6,13),(5,14)):
                with self.subTest(first=first,last=last),self.assertRaises(ValueError):
                    PilotLedger.initialize(self.root/"remainder.sqlite",
                        policy("pilot-remainder","7",first,last,self.now+600,"ci","a"*64),
                        now=self.now,predecessor=partial)
            with closing(PilotLedger.initialize(self.root/"remainder.sqlite",
                    policy("pilot-remainder","7",5,13,self.now+600,"ci","a"*64),
                    now=self.now,predecessor=partial)) as remainder:
                calls=[]
                result=run(remainder,self.archive,
                    lambda scope,timeout:(calls.append(scope["page"]),self.raw(scope))[1],
                    clock=lambda:self.now,sleep=self.sleep)
                self.assertEqual(calls,list(range(5,14)))
                self.assertEqual(result["observations"],90)
            self.assertEqual(partial.status()["state"],"window-sealed")
            with self.assertRaises(ValueError):
                partial.start_page(now=self.now)

    def test_cannot_seal_v1_or_an_uncertain_reservation(self):
        with self.assertRaises(ValueError):
            self.ledger.seal_window()
        self.execute(lambda scope,timeout:self.raw(scope))
        with closing(self.continuation()) as partial:
            with self.assertRaises(ValueError):
                partial.seal_window()
            self.now+=10
            partial.start_page(now=self.now)
            with self.assertRaises(ValueError):
                partial.seal_window()


if __name__=="__main__": unittest.main()
