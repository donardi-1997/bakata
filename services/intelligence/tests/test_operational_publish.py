import fcntl
import os
from pathlib import Path
import tempfile
import unittest

from intelligence.operational_publish import publish, NAME
from test_product_lifecycle import LifecycleTests


class PublicationTests(unittest.TestCase):
    def setUp(self):
        case=LifecycleTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case=case
        self.ledger=case.ledger
        self.config=case.config
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory=Path(tmp.name)
        self.file=self.directory/NAME

    def test_atomic_projection_and_refresh(self):
        self.case.enroll()
        self.assertEqual(publish(self.ledger,self.config,self.directory)["revision"],2)
        before=self.file.stat()
        self.assertEqual(before.st_mode&0o777,0o640)
        self.case.approve()
        self.assertEqual(publish(self.ledger,self.config,self.directory)["revision"],3)
        self.assertNotEqual(before.st_ino,self.file.stat().st_ino)
        self.assertEqual(self.ledger.snapshot()["revision"],3)
        self.assertEqual(sorted(x.name for x in self.directory.iterdir()),[".publish.lock",NAME])

    def test_failed_export_preserves_last_projection(self):
        publish(self.ledger,self.config,self.directory)
        old=self.file.read_bytes()
        before=self.file.stat().st_mtime_ns
        self.config["first_due"]="2026-12-01"
        with self.assertRaises(ValueError):
            publish(self.ledger,self.config,self.directory)
        self.assertEqual(self.file.read_bytes(),old)
        self.assertEqual(self.file.stat().st_mtime_ns,before)

    def test_lock_exclusion(self):
        publish(self.ledger,self.config,self.directory)
        with (self.directory/".publish.lock").open("rb") as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                publish(self.ledger,self.config,self.directory)

    def test_reject_symlink_and_unsafe_directory(self):
        outside=self.directory/"outside"
        outside.write_bytes(b"do-not-touch")
        self.file.symlink_to(outside)
        with self.assertRaises(OSError):
            publish(self.ledger,self.config,self.directory)
        self.assertEqual(outside.read_bytes(),b"do-not-touch")
        self.file.unlink()
        self.directory.chmod(0o770)
        with self.assertRaises(ValueError):
            publish(self.ledger,self.config,self.directory)
        self.directory.chmod(0o700)

    def test_rollback_rejected(self):
        import json
        publish(self.ledger,self.config,self.directory)
        d=json.loads(self.file.read_bytes())
        d["revision"]+=1
        self.file.write_text(json.dumps(d))
        with self.assertRaisesRegex(ValueError,"roll back"):
            publish(self.ledger,self.config,self.directory)

if __name__=="__main__":
    unittest.main()
