import hashlib
import json
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import bakata_c1_live_collector as live


class LiveCollectorTests(unittest.TestCase):
    def setUp(self):
        self.old = "a"*40+"-"+"b"*64
        self.new = "c"*40+"-"+"d"*64
        self.names = (self.old,self.new)
        self.tx,self.wp,self.db = "e"*64,"f"*64,"1"*64
        self.guard,self.config = "2"*64,"3"*64
        self.review = dict(schema=live.SCHEMA,host=live.up.HOST,review="fixture bootstrap review",
                           releases=sorted(self.names),probe_sha256=live.PROBE_SHA256,
                           config_sha256=self.config,database="fixture",prefix="wp_")
        self.policy = dict(schema=live.app.SCHEMA,host=live.up.HOST,review="fixture",
                           releases={name:dict(guard_sha256=self.guard,native_proof="fixture",
                                               writer_review="fixture") for name in self.names})
        self.payload = dict(flags={k:True for k in live.app.FLAGS},guard_sha256=self.guard,
                            config_sha256=self.config,database="fixture",prefix="wp_")
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        def mock(obj,key,**kw):
            return self.stack.enter_context(patch.object(obj,key,**kw))
        mock(live.os,"geteuid",return_value=0,create=True)
        mock(live.Path,"read_text",return_value=live.up.HOST)
        self.admit=mock(live.app,"verify_release_set",return_value=self.policy)
        self.review_read=mock(live.host,"read_private",return_value=json.dumps(self.review).encode())
        self.host=mock(live.host,"verify_host")
        self.fence=mock(live,"AccessFence").return_value
        self.snapshot=mock(live,"snapshot",return_value=("stable",))
        self.hashes=mock(live,"file_hashes",return_value={live.CONFIG:self.config,live.GUARD:self.guard})
        self.actions=mock(live,"active_actions",return_value=0)
        self.command=mock(live,"command",return_value=json.dumps(self.payload).encode())

    def collect(self):
        return live.collect(transaction=self.tx,identity=self.wp,database_id=self.db,
                            release=self.old,releases=self.names)

    def test_fixed_probe_bound_to_fenced_runtime(self):
        result=self.collect()
        self.assertEqual(result["wordpress_id"],self.wp)
        self.assertEqual(result["transaction"],self.tx)
        self.assertEqual(result["flags"],self.payload["flags"])
        self.assertEqual(result["in_progress"],0)
        self.assertEqual(self.fence.verify_closed.call_count,2)
        self.assertEqual(self.host.call_count,2)
        self.assertEqual(self.snapshot.call_count,2)
        self.assertEqual(self.hashes.call_count,2)
        self.assertEqual(self.actions.call_count,2)
        args=self.command.call_args.args
        self.assertEqual(args[:4],("exec","--user","33:33",self.wp))
        self.assertEqual(args[-1],live.PROBE)
        self.assertEqual(hashlib.sha256(live.PROBE.encode()).hexdigest(),self.review["probe_sha256"])

    def test_no_review_no_bootstrap(self):
        self.review_read.side_effect=FileNotFoundError
        with self.assertRaises(FileNotFoundError): self.collect()
        self.command.assert_not_called()

    def test_unreviewed_probe_or_invalid_sql_identifier_rejected(self):
        for changed in (dict(probe_sha256="0"*64),dict(prefix="wp_;DROP"),dict(database="a b"),
                        dict(releases=[self.old]),dict(review="")):
            self.review_read.return_value=json.dumps(dict(self.review,**changed)).encode()
            with self.subTest(changed=changed),self.assertRaises(ValueError): self.collect()
        self.command.assert_not_called()

    def test_open_fence_or_stopped_runtime_denied_before_bootstrap(self):
        self.fence.verify_closed.side_effect=ValueError("fence-open")
        with self.assertRaises(ValueError): self.collect()
        self.snapshot.assert_not_called()
        self.fence.verify_closed.side_effect=None
        self.snapshot.side_effect=ValueError("runtime-stopped")
        with self.assertRaises(ValueError): self.collect()
        self.command.assert_not_called()

    def test_config_guard_and_active_actions_checked_before_bootstrap(self):
        self.hashes.return_value={live.CONFIG:"0"*64,live.GUARD:self.guard}
        with self.assertRaises(ValueError): self.collect()
        self.hashes.return_value={live.CONFIG:self.config,live.GUARD:self.guard}
        self.actions.return_value=1
        with self.assertRaises(ValueError): self.collect()
        self.command.assert_not_called()

    def test_effective_guard_and_db_binding_must_match(self):
        for changed in (dict(database="foreign"),dict(prefix="other_"),
                        dict(guard_sha256="0"*64),dict(flags=dict(self.payload["flags"],enabled=False))):
            self.command.return_value=json.dumps(dict(self.payload,**changed)).encode()
            with self.subTest(changed=changed),self.assertRaises(ValueError): self.collect()

    def test_restart_and_active_actions_after_probe_refused(self):
        self.snapshot.side_effect=[("before",),("after",)]
        with self.assertRaisesRegex(ValueError,"runtime-drift"): self.collect()
        self.snapshot.side_effect=None
        self.actions.side_effect=[0,1]
        with self.assertRaisesRegex(ValueError,"active-actions"): self.collect()

    def test_database_count_uses_read_only_transaction_and_exact_identity(self):
        self.command.return_value=b"0\n"
        # Exercise the real helper using the saved original implementation.
        self.assertEqual(self.real_count(self.db,self.review),0)
        args,kwargs=self.command.call_args
        self.assertEqual(args[:3],("exec","-i",self.db))
        self.assertEqual(args[-1],"fixture")
        self.assertIn(b"SET SESSION TRANSACTION READ ONLY",kwargs["input"])
        self.assertIn(b"SELECT COUNT(*) FROM `wp_actionscheduler_actions`",kwargs["input"])
        self.assertTrue(kwargs["input"].endswith(b"ROLLBACK;"))
        for raw in (b"",b"-1",b"0\n1",b"unknown"):
            self.command.return_value=raw
            with self.assertRaises(ValueError): self.real_count(self.db,self.review)

    real_count=staticmethod(live.active_actions)


if __name__=="__main__":
    unittest.main()
