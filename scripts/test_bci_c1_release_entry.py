import contextlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import bakata_c1_release_entry as e
from test_bci_c1_swap_journal import record, ident


class ReleaseSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.sha="a"*40
        self.name=self.sha+"-"+"b"*64

    def test_exact_composite_release(self):
        r=self.root/self.name
        r.mkdir()
        (r/"runtime-manifest.json").touch()
        with patch.object(e.up,"RELEASES",self.root),patch.object(e.outer,"verify_release") as verify:
            self.assertEqual(e.select_release(self.sha),r)
            verify.assert_called_once_with(r)

    def test_ambiguous_release_refused_before_verification(self):
        for digest in ("b"*64,"c"*64):
            (self.root/(self.sha+"-"+digest)).mkdir()
        with patch.object(e.up,"RELEASES",self.root),patch.object(e.outer,"verify_release") as verify:
            with self.assertRaisesRegex(ValueError,"ambiguous"):
                e.select_release(self.sha)
            verify.assert_not_called()

    def test_symlink_target_refused(self):
        target=self.root/"target"
        target.mkdir()
        (self.root/self.name).symlink_to(target,target_is_directory=True)
        with patch.object(e.up,"RELEASES",self.root),patch.object(e.outer,"verify_release") as verify:
            with self.assertRaisesRegex(ValueError,"untrusted"):
                e.select_release(self.sha)
            verify.assert_not_called()

    def test_bad_sha_refused(self):
        with self.assertRaisesRegex(ValueError,"invalid-sha"):
            e.select_release("../*")

    def test_newest_invalid_backup_no_fallback(self):
        for name in ("backup-20261210T010000Z","backup-20261211T010000Z"):
            (self.root/name).mkdir()
        with patch.object(e.outer,"BACKUP_ROOT",self.root),patch.object(e.outer,"verify_backup",side_effect=ValueError("bad")) as verify:
            with self.assertRaisesRegex(ValueError,"bad"):
                e.select_backup(None)
            verify.assert_called_once_with(self.root/"backup-20261211T010000Z",None)


class DescriptorTests(unittest.TestCase):
    def setUp(self):
        self.r=record()
        self.previous=e.up.RELEASES/self.r["old_release"]
        self.release=e.up.RELEASES/self.r["new_release"]
        self.backend=Mock()
        self.backend.current=e.up.CURRENT
        self.wp={"Id":self.r["old_policy"]["wordpress_id"],"State":{"Running":True},
                 "NetworkSettings":{"Networks":{e.up.NETWORK:{
                     "IPAddress":self.r["base_ip"],"IPAMConfig":{"IPv4Address":self.r["base_ip"]}}}}}
        self.db={"Id":self.r["database_id"],"State":{"Running":True}}
        self.net={"Id":self.r["base_network_id"]}
        self.backend.one.side_effect=lambda kind,name: {e.up.WP:self.wp,e.up.DB:self.db,e.up.NETWORK:self.net}[name]
        self.backend.inventory.return_value={
            "slots":{"canonical":self.wp["Id"],"previous":None,"next":None},
            "policy":self.r["old_policy"],"pointer_release":self.previous.name}
        self.policy=self.r["old_policy"]

    def invoke(self):
        with patch.object(e.up,"resolve_release",return_value=self.previous), \
             patch.object(e.up,"read_commerce_policy",return_value=self.policy):
            return e.describe(self.backend,self.release,self.r["transaction"])

    def test_descriptor_matches_inventory(self):
        self.assertEqual(self.invoke(),self.r)
        self.backend.verify_original.assert_called_once_with(self.r)
        self.assertIsNone(self.backend.captured)

    def test_missing_activation_no_docker_inspection(self):
        self.policy=None
        with self.assertRaisesRegex(ValueError,"initial-activation"):
            self.invoke()
        self.backend.one.assert_not_called()

    def test_dynamic_address_refused(self):
        self.wp["NetworkSettings"]["Networks"][e.up.NETWORK]["IPAMConfig"]=None
        with self.assertRaisesRegex(ValueError,"live-profile"):
            self.invoke()
        self.backend.verify_original.assert_not_called()

    def test_previous_slot_refused(self):
        self.backend.inventory.return_value["slots"]["previous"]=ident(9)
        with self.assertRaisesRegex(ValueError,"inventory-drift"):
            self.invoke()
        self.backend.verify_original.assert_not_called()

class LiveRecordTests(unittest.TestCase):
    def setUp(self):
        self.r=record()
        self.backend=Mock()
        self.backend.inventory.return_value={
            "slots":{"canonical":self.r["old_policy"]["wordpress_id"],"previous":None,"next":None},
            "policy":self.r["old_policy"],"pointer_release":self.r["old_release"],
            "database_id":self.r["database_id"]}

    def test_original_identity_bound_to_old_release(self):
        with patch.object(e.live,"collect") as collect:
            e.verify_live_record(self.backend,self.r)
            collect.assert_called_once_with(transaction=self.r["transaction"],
                identity=self.r["old_policy"]["wordpress_id"],database_id=self.r["database_id"],
                release=self.r["old_release"],releases=(self.r["old_release"],self.r["new_release"]))

    def test_candidate_identity_bound_to_new_release(self):
        candidate=ident(20)
        row=dict(self.r,phase="verified",candidate_id=candidate)
        data=self.backend.inventory.return_value
        data.update(pointer_release=row["new_release"],policy=dict(row["old_policy"],wordpress_id=candidate),
                    slots={"canonical":candidate,"previous":row["old_policy"]["wordpress_id"],"next":None})
        with patch.object(e.live,"collect") as collect:
            e.verify_live_record(self.backend,row)
            self.assertEqual(collect.call_args.kwargs["identity"],candidate)
            self.assertEqual(collect.call_args.kwargs["release"],row["new_release"])

    def test_pointer_changed_but_old_runtime_refused(self):
        self.backend.inventory.return_value["pointer_release"]=self.r["new_release"]
        with patch.object(e.live,"collect") as collect:
            with self.assertRaisesRegex(ValueError,"identity-drift"):
                e.verify_live_record(self.backend,self.r)
            collect.assert_not_called()



if __name__=="__main__":
    unittest.main()
