"""First guarded release evidence: offline contract, no host access."""
import copy
import json
import unittest
from contextlib import ExitStack
from unittest.mock import Mock,patch

import bakata_c1_bridge_evidence as b
from test_bci_c1_swap_journal import record,ident
from test_bci_c1_bridge_enrollment import policy


class BridgeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.prepared=record()
        self.row=self.prepared
        self.enrollment=policy(self.prepared,b"synthetic config",{
            "existing.php":{"type":"file","sha256":ident(91)}})
        self.pins=dict(enrollment=ident(81),host=ident(82),writers=ident(83))
        self.review=dict(schema=b.SCHEMA,host=b.up.HOST,review="synthetic",
                         transaction=self.row["transaction"],policies=self.pins,
                         probe_sha256=b.PROBE_SHA256,database="fixture",prefix="wp_")
        self.backend=Mock()
        self.old=self.row["old_release"]
        self.new=self.row["new_release"]
        self.original=self.row["old_policy"]["wordpress_id"]
        self.candidate=ident(90)
        self.db=self.row["database_id"]
        self.backend.inventory.return_value=dict(pointer_release=self.old,
                slots=dict(canonical=self.original,previous=None,next=None),
                policy=self.row["old_policy"],database_id=self.db)
        self.payload=dict(flags={k:True for k in b.app.FLAGS},origin=b.COMPANION,
            guard_sha256=b.bridge.GUARD_SHA,loader_sha256=b.bridge.LOADER_SHA,
            companion_sha256=b.bridge.GUARD_SHA,
            config_sha256=self.enrollment["config_sha256"],database="fixture",prefix="wp_",
            mu_plugins=[b.LOADER,b.MU+"/existing.php"])
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        def mock(obj,key,**kw):
            return self.stack.enter_context(patch.object(obj,key,**kw))
        self.static=mock(b,"verify_static",return_value=(self.enrollment,self.review,ident(85)))
        self.fence=mock(b,"AccessFence").return_value
        self.snapshot=mock(b.live,"snapshot",return_value=("stable",))
        self.hashes=mock(b,"file_hashes",return_value=b.expected_hashes(self.enrollment,b.COMPANION))
        self.actions=mock(b.live,"active_actions",return_value=0)
        self.command=mock(b.live,"command",return_value=json.dumps(self.payload).encode())

    def collect(self):
        return b.collect(self.row,self.backend)

    def test_review_exact_transaction_and_policies(self):
        self.assertEqual(b.validate_review(self.review,self.row,self.enrollment,self.pins),self.review)
        for change in (dict(transaction=ident(99)),dict(probe_sha256=ident(99)),
                       dict(policies=dict(self.pins,host=ident(99))),
                       dict(database="foreign db"),dict(prefix="wp_;DROP"),dict(review="")):
            with self.subTest(change=change),self.assertRaises(ValueError):
                b.validate_review(dict(self.review,**change),self.row,self.enrollment,self.pins)

    def test_descriptor_cannot_be_reused_for_other_release_or_database(self):
        for change in (dict(new_release="a"*40+"-"+"b"*64),dict(database_id=ident(98))):
            with self.subTest(change=change),self.assertRaises(ValueError):
                b.validate_review(self.review,dict(self.row,**change),self.enrollment,self.pins)

    def test_original_live_observation_is_not_authorization(self):
        result=self.collect()
        self.assertEqual(result["origin"],b.COMPANION)
        self.assertEqual(result["wordpress_id"],self.original)
        self.assertEqual(result["database_id"],self.db)
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["activation_authorized"])
        self.assertEqual(self.actions.call_count,2)
        self.assertEqual(self.static.call_count,2)
        self.assertEqual(self.fence.verify_closed.call_count,2)
        self.assertEqual(self.command.call_args.args[-1],b.PROBE)
        self.assertEqual(self.command.call_args.args[:4],("exec","--user","33:33",self.original))

    def test_native_requires_native_origin_and_identity(self):
        self.row=dict(self.row,phase="verified",candidate_id=self.candidate)
        self.backend.inventory.return_value=dict(pointer_release=self.new,
            slots=dict(canonical=self.candidate,previous=self.original,next=None),
            policy=dict(self.row["old_policy"],wordpress_id=self.candidate),database_id=self.db)
        self.hashes.return_value=b.expected_hashes(self.enrollment,b.NATIVE)
        with self.assertRaisesRegex(ValueError,"probe-binding-drift"):
            self.collect()
        self.command.return_value=json.dumps(dict(self.payload,origin=b.NATIVE)).encode()
        result=self.collect()
        self.assertEqual(result["origin"],b.NATIVE)
        self.assertEqual(result["wordpress_id"],self.candidate)

    def test_rollback_uses_original_identity_and_companion(self):
        self.row=dict(self.row,phase="verified",candidate_id=self.candidate)
        result=self.collect()
        self.assertEqual(result["wordpress_id"],self.original)
        self.assertEqual(result["origin"],b.COMPANION)

    def test_no_closed_fence_no_bootstrap(self):
        self.fence.verify_closed.side_effect=ValueError("open")
        with self.assertRaises(ValueError):self.collect()
        self.static.assert_not_called()
        self.command.assert_not_called()

    def test_custody_or_policy_failure_no_bootstrap(self):
        self.static.side_effect=ValueError("custody")
        with self.assertRaises(ValueError):self.collect()
        self.command.assert_not_called()

    def test_foreign_identity_or_stopped_snapshot_rejected(self):
        data=self.backend.inventory.return_value
        data["slots"]["canonical"]=ident(99)
        with self.assertRaisesRegex(ValueError,"runtime-drift"):self.collect()
        data["slots"]["canonical"]=self.original
        self.snapshot.side_effect=ValueError("stopped")
        with self.assertRaisesRegex(ValueError,"stopped"):self.collect()
        self.command.assert_not_called()

    def test_hash_and_active_actions_gate_before_probe(self):
        hashes=self.hashes.return_value
        self.hashes.return_value=dict(hashes,**{b.LOADER:ident(99)})
        with self.assertRaisesRegex(ValueError,"reviewed-files-drift"):self.collect()
        self.hashes.return_value=hashes
        self.actions.return_value=1
        with self.assertRaisesRegex(ValueError,"active-actions"):self.collect()
        self.command.assert_not_called()

    def test_probe_rejects_wrong_mu_order_paths_hashes_and_flags(self):
        for change in (dict(mu_plugins=list(reversed(self.payload["mu_plugins"]))),
                       dict(mu_plugins=[b.LOADER]),dict(origin=b.NATIVE),
                       dict(loader_sha256=ident(99)),dict(companion_sha256=ident(99)),
                       dict(config_sha256=ident(99)),dict(database="other"),
                       dict(prefix="other_"),dict(flags=dict(self.payload["flags"],enabled=False))):
            self.command.return_value=json.dumps(dict(self.payload,**change)).encode()
            with self.subTest(change=change),self.assertRaises(ValueError):self.collect()

    def test_restart_policy_drift_and_new_active_actions_refused(self):
        self.snapshot.side_effect=[("before",),("after",)]
        with self.assertRaisesRegex(ValueError,"runtime-drift"):self.collect()
        self.snapshot.side_effect=None
        self.static.side_effect=[self.static.return_value,
            (self.enrollment,self.review,ident(99))]
        with self.assertRaisesRegex(ValueError,"runtime-drift"):self.collect()
        self.static.side_effect=None
        self.actions.side_effect=[0,1]
        with self.assertRaisesRegex(ValueError,"active-actions"):self.collect()


class VolumeBindingTests(unittest.TestCase):
    def test_exact_shared_local_volume_only(self):
        row=record()
        ident_old=row["old_policy"]["wordpress_id"]
        data={"slots":{"canonical":ident_old,"previous":None,"next":None}}
        info={"Id":ident_old,"Mounts":[dict(Destination="/var/www/html",
            Type="volume",Name=b.bridge.VOLUME,Source=str(b.bridge.ROOT),RW=True)]}
        vol=dict(Name=b.bridge.VOLUME,Driver="local",Mountpoint=str(b.bridge.ROOT),Options=None)
        backend=Mock()
        backend.one.side_effect=lambda kind,name:info if kind=="container" else vol
        b.volume_binding(backend,row,data)
        vol["Options"]={"device":"/foreign"}
        with self.assertRaises(ValueError):b.volume_binding(backend,row,data)


if __name__=="__main__":
    unittest.main()
