from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
import asyncio

from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger
from intelligence.research_live_proxy import ReservationAdmission, pinned_resolver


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


if __name__=="__main__": unittest.main()
