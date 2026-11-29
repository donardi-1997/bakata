from contextlib import closing
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from intelligence.research_local_schedule import LocalSchedule,MIN_INTERVAL
from intelligence.research_local_schedule_supervisor import _run,exclusive,supervised_tick
from intelligence.research_local_receipts import LocalReceipts
from intelligence.research_local_census import LocalCensus
from intelligence.research_local_history import LocalHistory
from test_research_local_census import raw


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.now=int(time.time())
        with closing(LocalSchedule.initialize(self.root,name="fixture-test",first_due=self.now,
                interval=MIN_INTERVAL,runs=1,until=self.now+600,now=self.now)):
            pass

    def prepare(self):
        name="fixture-test-r0001"
        with closing(LocalReceipts.initialize(self.root/(name+".sqlite"))) as r:
            c=LocalCensus(r,name)
            c.initialize(max_page=1)
            p=c.start_window(last=1,until=self.now+300,now=self.now,operator="ci",source_ref="fixture")
            a=c.reserve(1,now=self.now)["attempt"]
            c.persist(1,a,raw(p,1,self.now,count=3),now=self.now)
            c.close_window(now=self.now)

    def test_actual_child_import_and_no_repeat(self):
        self.prepare()
        result=supervised_tick(self.root,seconds=20)
        self.assertEqual(result["schedule"]["state"],"complete")
        self.assertEqual(supervised_tick(self.root)["supervisor"],"no-launch")
        with closing(LocalHistory(self.root/"history.sqlite")) as h:
            self.assertEqual(len(h.history("1")),1)

    def test_exclusive_lock(self):
        with exclusive(self.root):
            with self.assertRaises(BlockingIOError):
                supervised_tick(self.root)
        self.assertEqual(supervised_tick(self.root,seconds=20)["schedule"]["state"],"ready")

    def test_kill_real_hung_process(self):
        marker=self.root/"pid"
        code="import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
        start=time.monotonic()
        with self.assertRaises(TimeoutError):
            _run([sys.executable,"-I","-c",code,str(marker)],seconds=2)
        self.assertLess(time.monotonic()-start,10)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()),0)

    def test_child_failure_not_retried(self):
        with self.assertRaisesRegex(RuntimeError,"Scheduler failed"):
            _run([sys.executable,"-I","-c","raise SystemExit(9)"],seconds=5)
        self.prepare()
        with patch("intelligence.research_local_schedule_supervisor._run",side_effect=TimeoutError) as run:
            with self.assertRaises(TimeoutError): supervised_tick(self.root)
            self.assertEqual(run.call_count,1)

    def test_unsafe_lock_and_timeout(self):
        target=self.root/"other"
        target.write_text("untouched")
        (self.root/".scheduler-supervisor.lock").symlink_to(target)
        # _path rejects the symlink before open(O_NOFOLLOW). Neither
        # the scheduler nor the child process should be reached.
        with patch("intelligence.research_local_schedule_supervisor._run") as run:
            with self.assertRaisesRegex(ValueError,"Absolute private local ledger required"):
                supervised_tick(self.root)
            run.assert_not_called()
        self.assertEqual(target.read_text(),"untouched")
        with closing(LocalSchedule(self.root)) as schedule:
            self.assertEqual(schedule.events(),[])
        with self.assertRaises(ValueError): _run([],seconds=121)

if __name__=="__main__": unittest.main()
