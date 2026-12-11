"""Offline admission tests: no production data or host operations."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bakata_c1_initial_entry as entry
import bakata_c1_backup_evidence as backup
from test_bci_c1_initial_activation import initial
from test_bci_c1_swap_journal import ident


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime(2026,12,11,18,0,tzinfo=dt.timezone.utc)
        self.row=initial()
        self.auth={"schema":entry.SCHEMA,"host":entry.up.HOST,"review":"fixture",
                   "prepared":self.row,"issued_at":(self.now-dt.timedelta(minutes=10)).isoformat(),
                   "expires_at":(self.now+dt.timedelta(minutes=10)).isoformat(),
                   "backup":{"name":"backup-20261211T122250Z","manifest_sha256":ident(1),
                             "receipt_sha256":ident(2)},
                   "policies":{key:ident(3) for key in entry.POLICIES}}

    def check(self, value=None, *, activating=True, now=None):
        return entry.validate_authorization(self.auth if value is None else value,
                    self.row["transaction"], now or self.now, activating=activating)

    def test_exact_authorization_and_descriptor(self):
        self.assertEqual(self.check(),self.auth)
        entry.require_binding(dict(self.row,phase="candidate-recorded",candidate_id=ident(9)),self.row)

    def test_expiry_blocks_activation_not_recovery(self):
        later=self.now+dt.timedelta(hours=2)
        with self.assertRaisesRegex(ValueError,"time-invalid"):
            self.check(now=later)
        self.assertEqual(self.check(now=later,activating=False),self.auth)

    def test_unreviewed_or_unbound_authorization_refused(self):
        for change in ({"review":""},{"host":"other"},{"policies":{}},
                       {"prepared":dict(self.row,transaction=ident(100))},
                       {"issued_at":self.now.replace(tzinfo=None).isoformat()}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.check(dict(self.auth,**change))

    def test_descriptor_drift_refused(self):
        with self.assertRaisesRegex(ValueError,"descriptor-drift"):
            entry.require_binding(dict(self.row,base_ip="172.20.0.199"),self.row)

    def test_writer_verifier_required_before_host_access(self):
        with self.assertRaisesRegex(ValueError,"entry-invalid"):
            entry.run(operation="activate",transaction=self.row["transaction"],verify_writers=None)


class RestoreEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.name="backup-20261211T122250Z"
        self.now=dt.datetime(2026,12,11,18,0,tzinfo=dt.timezone.utc)
        self.base=Path("/fixture-backups")/self.name
        self.manifest=b"fixture-manifest"
        self.manifest_sha=hashlib.sha256(self.manifest).hexdigest()
        self.actual=dict(captured="2026-12-11T12:22:50+00:00",
                         database_sha256=ident(1),wordpress_sha256=ident(2))
        self.receipt=dict(schema=backup.SCHEMA,status="verified-disposable-restore",
            backup=self.name,manifest_sha256=self.manifest_sha,**self.actual,
            restored_file_count=101,restored_table_count=72,
            verified_at="2026-12-11T17:38:32+00:00",network="none",
            wordpress_bootstrapped=False,production_activated=False,deployment_authorized=False)

    def invoke(self, *, fresh=True, change=None, other=False, bad_pin=False):
        raw=json.dumps(dict(self.receipt,**(change or {}))).encode()
        pin=hashlib.sha256(raw).hexdigest()
        def metadata(path):
            is_file=path.name in backup.FILES
            return SimpleNamespace(st_mode=(stat.S_IFREG|0o600) if is_file else (stat.S_IFDIR|0o700),
                                   st_uid=0,st_nlink=1,st_size=42)
        names=[self.base]+([self.base.parent/"backup-20261211T130000Z"] if other else [])
        with patch.object(backup.outer,"BACKUP_ROOT",self.base.parent), \
             patch.object(Path,"lstat",autospec=True,side_effect=metadata), \
             patch.object(Path,"iterdir",return_value=iter(names)), \
             patch.object(backup.host,"read_private",side_effect=[self.manifest,raw]), \
             patch.object(backup.outer,"verify_backup",return_value=self.actual) as check:
            result=backup.verify(self.name,self.manifest_sha,ident(99) if bad_pin else pin,
                                  now=self.now,fresh=fresh)
            check.assert_called_once_with(self.base,self.now if fresh else None)
            return result

    def test_exact_receipt_and_backup(self):
        self.assertEqual(self.invoke(),self.base)

    def test_latest_required_for_activation(self):
        with self.assertRaisesRegex(ValueError,"not-latest"):
            self.invoke(other=True)
        self.assertEqual(self.invoke(other=True,fresh=False),self.base)

    def test_receipt_pin_required(self):
        with self.assertRaisesRegex(ValueError,"receipt-drift"):
            self.invoke(bad_pin=True)

    def test_no_authorization_or_wrong_bytes_accepted(self):
        for change in ({"deployment_authorized":True},{"restored_table_count":0},
                       {"database_sha256":ident(17)},{"verified_at":"2026-12-12T00:00:00+00:00"},
                       {"wordpress_bootstrapped":True},{"network":"bridge"}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.invoke(change=change)


if __name__=="__main__":
    unittest.main()
