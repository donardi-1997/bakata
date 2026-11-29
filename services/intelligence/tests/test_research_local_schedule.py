from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from intelligence.research_local_schedule import LocalSchedule,MIN_INTERVAL
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_history import LocalHistory
from test_research_local_census import NOW,raw


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.s=LocalSchedule.initialize(self.root,name="fixture-daily",first_due=NOW,
            interval=MIN_INTERVAL,runs=2,until=NOW+2*MIN_INTERVAL,now=NOW)
        self.addCleanup(self.s.close)

    def prepare(self,slot,at):
        name=f"fixture-daily-r{slot:04d}"
        with closing(LocalReceipts.initialize(self.root/(name+".sqlite"))) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=at+600,now=at,operator="ci",source_ref="fixture-schedule")
            a=c.reserve(1,now=at)["attempt"]
            c.persist(1,a,raw(p,1,at,count=3),now=at)
            c.close_window(now=at)

    def tick(self,at):
        return self.s.tick(clock=lambda:at)

    def test_schedule_two_slots_and_no_duplicate(self):
        self.assertEqual(self.tick(NOW-1)["state"],"ready")
        self.assertEqual(self.tick(NOW)["state"],"ready")
        self.assertEqual(self.s.events(),[])
        self.prepare(1,NOW)
        s=self.tick(NOW)
        self.assertEqual((s["state"],s["slot"],s["due"]),("ready",2,NOW+MIN_INTERVAL))
        self.assertEqual(self.tick(NOW)["slot"],2)
        self.prepare(2,NOW+MIN_INTERVAL)
        self.assertEqual(self.tick(NOW+MIN_INTERVAL)["state"],"complete")
        self.assertEqual(len(self.s.events()),4)
        with closing(LocalHistory(self.root/"history.sqlite")) as h:
            self.assertEqual(len(h.history("1")),2)

    def test_missing_slot_expires_without_catchup(self):
        self.assertEqual(self.tick(NOW+300)["state"],"expired")
        self.prepare(1,NOW+300)
        self.assertEqual(self.tick(NOW+301)["state"],"expired")
        self.assertEqual(self.s.events(),[])

    def test_ambiguous_claim_blocks_second_process(self):
        self.prepare(1,NOW)
        with patch.object(LocalHistory,"_apply_round",side_effect=RuntimeError("interrupted before commit")):
            with self.assertRaises(RuntimeError): self.tick(NOW)
        with closing(LocalSchedule(self.root)) as other:
            self.assertEqual(other.tick(clock=lambda:NOW+1)["state"],"claimed")
            with self.assertRaises(ValueError): other.reconcile(now=NOW+1)
        self.assertEqual(len(self.s.events()),1)

    def test_reconcile_after_history_commit(self):
        self.prepare(1,NOW)
        with patch.object(self.s,"_finish",side_effect=OSError("lost response after history commit")):
            with self.assertRaises(OSError): self.tick(NOW)
        with closing(LocalSchedule(self.root)) as other:
            with patch.object(LocalHistory,"_apply_round",side_effect=AssertionError("Must not import again")):
                self.assertEqual(other.reconcile(now=NOW+1)["slot"],2)
            self.assertTrue(other.events()[-1]["reconciled"])
        with closing(LocalHistory(self.root/"history.sqlite")) as h:
            self.assertEqual(len(h.history("1")),1)

    def test_late_reconciliation_blocks_future_slots(self):
        self.prepare(1,NOW)
        with patch.object(self.s,"_finish",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError): self.tick(NOW)
        self.assertEqual(self.s.reconcile(now=NOW+120)["state"],"review")
        self.assertEqual(self.tick(NOW+MIN_INTERVAL)["state"],"review")

    def test_stale_evidence_and_invalid_configuration(self):
        self.prepare(1,NOW-1)
        with self.assertRaises(ValueError): self.tick(NOW)
        self.assertEqual(self.s.events(),[])
        with tempfile.TemporaryDirectory() as tmp:
            for name,interval,runs in (("live",MIN_INTERVAL,1),("fixture-ok",60,1),("fixture-ok",MIN_INTERVAL,5)):
                with self.assertRaises(ValueError):
                    LocalSchedule.initialize(Path(tmp),name=name,first_due=NOW,interval=interval,
                        runs=runs,until=NOW+86400,now=NOW)

if __name__=="__main__": unittest.main()
