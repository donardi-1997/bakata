from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_proxy import ReservationAdmission, pinned_resolver, start_gate_ready


class ProxyAdmissionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"ledger.sqlite"
        self.now=1795748400
        self.until=self.now+600
        self.ledger=PilotLedger.initialize(self.path,policy("pilot-ci","7",1,3,self.until,"ci","a"*64),now=self.now)
        self.addCleanup(self.ledger.close)
        self.admission=ReservationAdmission(self.path,"pilot-ci",self.until,clock=lambda:self.now)

    def test_requires_reservation_and_never_replays(self):
        self.assertFalse(self.admission.admit())
        self.ledger.start_page(now=self.now)
        self.assertTrue(self.admission.admit())
        self.assertFalse(self.admission.admit())

    def test_wrong_run_and_expiry(self):
        self.ledger.start_page(now=self.now)
        other=ReservationAdmission(self.path,"pilot-other",self.until,clock=lambda:self.now)
        self.assertFalse(other.admit())
        self.now+=46
        self.assertFalse(self.admission.admit())

    def test_wrong_ledger(self):
        with closing(sqlite3.connect(self.path.parent/"unknown.sqlite")) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
        admission=ReservationAdmission(self.path.parent/"unknown.sqlite","pilot-ci",self.until,clock=lambda:self.now)
        self.assertFalse(admission.admit())

class PinnedResolverTests(unittest.TestCase):
    def test_returns_only_explicit_address(self):
        resolve=pinned_resolver("8.8.8.8")
        self.assertEqual(asyncio.run(resolve()),["8.8.8.8"])

    def test_rejects_missing_private_and_ambiguous_destinations(self):
        for value in (None,"","api.dropi.co","127.0.0.1","169.254.169.254",
                      "10.0.0.5","::1","8.8.8.8,1.1.1.1","8.8.8.8/32"):
            with self.subTest(value=value),self.assertRaises(ValueError):
                pinned_resolver(value)


class StartGateTests(unittest.TestCase):
    def test_missing_and_exact_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"ready"
            self.assertFalse(start_gate_ready(p,"pilot-ci",100))
            p.write_bytes(b"pilot-ci 100\n")
            p.chmod(0o444)
            s=p.stat()
            meta=SimpleNamespace(st_mode=s.st_mode,st_uid=0,st_gid=0,
                                 st_nlink=1,st_size=s.st_size)
            with patch("intelligence.research_live_proxy.os.fstat",return_value=meta):
                self.assertTrue(start_gate_ready(p,"pilot-ci",100))
                for run,until in (("pilot-other",100),("pilot-ci",101)):
                    with self.assertRaises(ValueError):start_gate_ready(p,run,until)
                for field,value in (("st_uid",33),("st_gid",33),("st_nlink",2),
                                    ("st_mode",s.st_mode|0o200),("st_size",129)):
                    with self.subTest(field=field),patch.object(meta,field,value):
                        with self.assertRaises(ValueError):start_gate_ready(p,"pilot-ci",100)
            other=Path(tmp)/"link"
            other.symlink_to(p)
            with self.assertRaises(OSError):start_gate_ready(other,"pilot-ci",100)


if __name__=="__main__": unittest.main()
