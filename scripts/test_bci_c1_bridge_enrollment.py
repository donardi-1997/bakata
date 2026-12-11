"""Offline bridge enrollment tests, using synthetic files only."""
import copy
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import bakata_c1_bridge_enrollment as b
from test_bci_c1_swap_journal import ident, record

REPO=Path(__file__).resolve().parents[1]
LOADER=(REPO/"infra/ops-control/c1-first-release-bridge.php").read_bytes()
GUARD=(REPO/b.app.GUARD).read_bytes()


def policy(prepared, config, original):
    return dict(schema=b.SCHEMA,host=b.up.HOST,review="synthetic review",
        prepared=prepared,backup=dict(name="backup-20261211T122250Z",
        manifest_sha256=ident(80),receipt_sha256=ident(81)),
        config_sha256=b.sha(config),loader_sha256=b.LOADER_SHA,guard_sha256=b.GUARD_SHA,
        existing_mu=original,allow_custody_remediation=True)


class PolicyTests(unittest.TestCase):
    def test_exact_source_pins(self):
        self.assertEqual(b.sha(LOADER),b.LOADER_SHA)
        self.assertEqual(b.sha(GUARD),b.GUARD_SHA)

    def test_policy_requires_exact_descriptor_and_remediation(self):
        row=record()
        p=policy(row,b"synthetic",{})
        self.assertEqual(b.validate_policy(p,row),p)
        for change in (dict(prepared=dict(row,transaction=ident(90))),
                       dict(allow_custody_remediation=False),
                       dict(loader_sha256=ident(91)),dict(guard_sha256=ident(92))):
            with self.subTest(change=change),self.assertRaises(ValueError):
                b.validate_policy(dict(p,**change),row)

    def test_preexisting_bridge_and_earlier_mu_loader_denied(self):
        row=record()
        p=policy(row,b"synthetic",{})
        for name in (b.LOADER,b.GUARD,b.COMPANION_DIR,"../foreign.php","000-aaa.php"):
            with self.subTest(name=name),self.assertRaises(ValueError):
                b.validate_policy(dict(p,existing_mu={name:{"type":"file","sha256":ident(90)}}),row)

    def test_php_owned_parent_not_admitted_as_secure(self):
        row=SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=33,st_gid=33)
        path=Mock()
        path.lstat.return_value=row
        self.assertEqual(b.metadata(path,directory=True,allowed=(0,33),mode=0o755),row)
        with self.assertRaisesRegex(ValueError,"unsafe-custody"):
            b.metadata(path,directory=True,allowed=(0,),mode=0o755)


@unittest.skipUnless(os.name=="posix","POSIX filesystem custody")
class EnrollmentTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid()!=os.getegid():
            self.skipTest("fixture requires matching effective owner and group")
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)/"volume"
        self.mu=self.root/"wp-content/mu-plugins"
        self.mu.mkdir(parents=True)
        for p in (self.root,self.root/"wp-content",self.mu):
            p.chmod(0o755)
        self.config=b"<?php // synthetic config"
        (self.root/"wp-config.php").write_bytes(self.config)
        (self.root/"wp-config.php").chmod(0o644)
        self.original=self.mu/"existing.php"
        self.original.write_bytes(b"<?php // synthetic MU")
        self.original.chmod(0o644)
        self.policy=policy(record(),self.config,{"existing.php":
                      {"type":"file","sha256":b.sha(self.original.read_bytes())}})
        # Only the disposable fixture uses its current account and a temp
        # directory. Production constants and ancestor checks are unchanged.
        for obj,key,value in ((b,"ROOT_UID",os.geteuid()),(b,"verify_ancestors",Mock())):
            patcher=patch.object(obj,key,value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def install(self):
        b.enroll_files(self.root,self.policy,LOADER,GUARD)

    def test_enrollment_preserves_original_and_config_and_is_idempotent(self):
        before=self.original.read_bytes()
        self.install()
        self.assertEqual(b.inspect_layout(self.root,self.policy,installed=True),
                         b.expected_tree(self.policy))
        self.install()
        self.assertEqual(self.original.read_bytes(),before)
        self.assertEqual((self.root/"wp-config.php").read_bytes(),self.config)

    def test_resume_after_companion_publication(self):
        d=self.mu/b.COMPANION_DIR
        d.mkdir()
        d.chmod(0o755)
        b.publish(self.mu/b.GUARD,GUARD,b.GUARD_SHA)
        with self.assertRaises(ValueError):
            b.inspect_layout(self.root,self.policy,installed=True)
        self.install()
        self.assertEqual((self.mu/b.LOADER).read_bytes(),LOADER)

    def test_loader_without_companion_never_admitted_or_overwritten(self):
        (self.mu/b.LOADER).write_bytes(LOADER)
        (self.mu/b.LOADER).chmod(0o644)
        with self.assertRaisesRegex(ValueError,"tree-drift"):
            self.install()
        self.assertFalse((self.mu/b.GUARD).exists())

    def test_unknown_mu_file_and_wrong_existing_bytes_denied(self):
        unknown=self.mu/"unknown.php"
        unknown.write_bytes(b"foreign")
        unknown.chmod(0o644)
        with self.assertRaises(ValueError):
            self.install()
        unknown.unlink()
        self.original.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse((self.mu/b.LOADER).exists())

    def test_symlink_and_hardlink_denied(self):
        target=self.root/"wp-config.php"
        foreign=self.mu/"other.php"
        foreign.symlink_to(target)
        with self.assertRaises(ValueError):
            self.install()
        foreign.unlink()
        os.link(target,foreign)
        with self.assertRaises(ValueError):
            self.install()

    def test_wrong_stage_bytes_refused_before_mutation(self):
        with patch.object(b,"harden") as harden:
            with self.assertRaisesRegex(ValueError,"stage-drift"):
                b.enroll_files(self.root,self.policy,LOADER+b"changed",GUARD)
            harden.assert_not_called()

    def test_parent_mode_and_config_drift_denied(self):
        p=self.root/"wp-content"
        p.chmod(0o777)
        with self.assertRaisesRegex(ValueError,"unsafe-custody"):
            self.install()
        p.chmod(0o755)
        (self.root/"wp-config.php").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"config-drift"):
            self.install()

    def test_interrupted_publication_keeps_existing_foreign_file(self):
        p=self.mu/"foreign.php"
        p.write_bytes(b"foreign")
        p.chmod(0o644)
        with self.assertRaisesRegex(ValueError,"existing-file-drift"):
            b.publish(p,LOADER,b.LOADER_SHA)
        self.assertEqual(p.read_bytes(),b"foreign")


class StoppedScopeTests(unittest.TestCase):
    def setUp(self):
        self.row=record()
        self.backend=Mock()
        old=self.row["old_policy"]["wordpress_id"]
        self.backend.inventory.return_value=dict(
            slots=dict(canonical=old,previous=None,next=None),
            pointer_release=self.row["old_release"],policy=self.row["old_policy"],
            database_id=self.row["database_id"])
        self.info=dict(Id=old,State=dict(Running=False,Restarting=False),Mounts=[
            dict(Destination="/var/www/html",Type="volume",Name=b.VOLUME,Source=str(b.ROOT),RW=True)])
        self.volume=dict(Name=b.VOLUME,Driver="local",Mountpoint=str(b.ROOT),Options=None)
        self.backend.one.side_effect=lambda kind,name: self.info if kind=="container" else self.volume

    def test_exact_stopped_scope(self):
        b.stopped_scope(self.backend,self.row)

    def test_running_or_restarting_denied(self):
        for state in (dict(Running=True,Restarting=False),dict(Running=False,Restarting=True)):
            self.info["State"]=state
            with self.assertRaisesRegex(ValueError,"wordpress-not-stopped"):
                b.stopped_scope(self.backend,self.row)

    def test_foreign_volume_or_driver_denied(self):
        self.info["Mounts"][0]["Source"]="/foreign"
        with self.assertRaisesRegex(ValueError,"volume-binding"):
            b.stopped_scope(self.backend,self.row)
        self.info["Mounts"][0]["Source"]=str(b.ROOT)
        self.volume["Options"]={"device":"/foreign"}
        with self.assertRaisesRegex(ValueError,"volume-driver"):
            b.stopped_scope(self.backend,self.row)


if __name__=="__main__":
    unittest.main()
