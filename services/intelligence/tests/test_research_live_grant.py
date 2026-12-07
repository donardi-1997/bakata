import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from intelligence.research_live_egress import EgressBinding
from intelligence.research_live_kernel_lease import KernelLease
from intelligence.research_live_grant import consume_grant


class GrantTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lease=KernelLease(EgressBinding("bk-e89abcdef","ens5","10.252.217.0/24",
                              "10.252.217.2","8.8.8.8","pilot-0123456789abcdef"))
        self.root=Path(tmp.name).resolve()/self.lease.binding.run
        self.root.mkdir(mode=0o700)
        # Test on unprivileged CI runners without requiring root.
        info=self.root.lstat()
        root_meta=SimpleNamespace(st_uid=0,st_gid=0,st_mode=info.st_mode,
                                  st_dev=info.st_dev,st_ino=info.st_ino)
        for p in (patch("intelligence.research_live_grant.os.geteuid",return_value=0),
                  patch("intelligence.research_live_grant.Path.lstat",return_value=root_meta)):
            p.start()
            self.addCleanup(p.stop)
        self.claim=self.root/"egress-grant.claim"

    def test_consumed_once_and_exact_payload_bound(self):
        payload=consume_grant(self.root,self.lease,until=120,clock=lambda:100)
        record=json.loads(self.claim.read_text())
        self.assertEqual(record["schema"],"bakata-live-egress-grant-v1")
        self.assertEqual(record["payload_sha256"],hashlib.sha256(payload).hexdigest())
        self.assertEqual(record["binding"]["run"],self.lease.binding.run)
        self.assertEqual(self.claim.stat().st_mode & 0o777,0o600)
        with self.assertRaises(FileExistsError):
            consume_grant(self.root,self.lease,until=120,clock=lambda:100)
        self.assertEqual(json.loads(self.claim.read_text()),record)

    def test_partial_claim_blocks_replay(self):
        self.claim.write_bytes(b"{")
        with self.assertRaises(FileExistsError):
            consume_grant(self.root,self.lease,until=120,clock=lambda:100)
        self.assertEqual(self.claim.read_bytes(),b"{")

    def test_failed_persistence_and_clock_drift_consume_claim(self):
        with patch("intelligence.research_live_grant.os.fsync",side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                consume_grant(self.root,self.lease,until=120,clock=lambda:100)
        with self.assertRaises(FileExistsError):
            consume_grant(self.root,self.lease,until=120,clock=lambda:100)

    def test_clock_drift_after_persistence(self):
        ticks=iter((100,101))
        with self.assertRaises(RuntimeError):
            consume_grant(self.root,self.lease,until=120,clock=lambda:next(ticks))
        self.assertTrue(self.claim.is_file())

    def test_expired_or_untrusted_scope_never_consumed(self):
        for deadline in (100,99,401):
            with self.assertRaises(ValueError):
                consume_grant(self.root,self.lease,until=deadline,clock=lambda:100)
        with patch("intelligence.research_live_grant.os.geteuid",return_value=33):
            with self.assertRaises(ValueError):
                consume_grant(self.root,self.lease,until=120,clock=lambda:100)
        self.assertFalse(self.claim.exists())

    def test_symlink_claim_never_followed(self):
        target=self.root/"unrelated"
        target.write_bytes(b"preserve")
        self.claim.symlink_to(target)
        with self.assertRaises(FileExistsError):
            consume_grant(self.root,self.lease,until=120,clock=lambda:100)
        self.assertEqual(target.read_bytes(),b"preserve")


if __name__=="__main__":unittest.main()
