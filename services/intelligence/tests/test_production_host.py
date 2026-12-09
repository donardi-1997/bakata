from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from intelligence import production_host as host


@contextmanager
def root_owned(*paths):
    """Present exact metadata without running the tests as root."""
    original = Path.lstat
    targets = {Path(path) for path in paths}
    def metadata(path):
        info = original(path)
        if path in targets:
            return SimpleNamespace(st_mode=info.st_mode, st_uid=0, st_gid=0,
                st_nlink=1, st_size=info.st_size, st_dev=info.st_dev,
                st_ino=info.st_ino, st_mtime_ns=info.st_mtime_ns)
        return info
    with patch.object(Path, "lstat", metadata):
        yield


def record(**changes):
    data = {"schema": host.SCHEMA, "hostname": "ip-172-26-0-229",
            "private_ipv4": "172.26.0.229", "instance_id": "i-0a10430256ad6f22d",
            "managed_node": "mi-071156ed6317fad48", "account": "765761474007",
            "region": "us-east-1", "approval_ref": "census-host-2026-12-09-a2",
            "approved_at": 1796830000}
    data.update(changes)
    return data


def approval(**changes):
    data = {"schema": host.ADMISSION_SCHEMA, "state": host.APPROVED,
            "hostname": "ip-172-26-0-229", "private_ipv4": "172.26.0.229",
            "instance_id": "i-0a10430256ad6f22d",
            "managed_node": "mi-071156ed6317fad48", "account": "765761474007",
            "region": "us-east-1", "approval_ref": "census-host-2026-12-09-a2",
            "source_sha": "a"*40, "full_ci": 48340111014,
            "valid_until": 1796833600}
    data.update(changes)
    return data


class HostRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.path = self.parent/"production-host.json"

    def write(self, data, mode=0o600):
        self.path.write_bytes(host.canonical(data))
        self.path.chmod(mode)

    def test_exact_hostname_required_and_no_fallback(self):
        self.write(record())
        with root_owned(self.path, self.parent):
            self.assertEqual(host.verify(self.path,
                hostname="ip-172-26-0-229")["managed_node"], "mi-071156ed6317fad48")
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                host.verify(self.path, hostname="ip-172-26-1-7")

    def test_missing_record_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Untrusted"):
            host.read(self.path)

    def test_incomplete_or_unsafe_record_rejected(self):
        for change in ({"schema": "other"}, {"extra": 1}, {"hostname": "bad host"},
                       {"private_ipv4": "8.8.8.8"}, {"private_ipv4": "127.0.0.1"},
                       {"instance_id": "x"}, {"managed_node": "x"}, {"account": "1"},
                       {"region": "x"}, {"approval_ref": ""}, {"approved_at": 0}):
            self.write(record(**change))
            with self.subTest(change=change), root_owned(self.path, self.parent):
                with self.assertRaises(ValueError):
                    host.read(self.path)

    def test_noncanonical_or_public_record_rejected(self):
        self.path.write_text(json.dumps(record(), indent=2), encoding="utf-8")
        self.path.chmod(0o600)
        with root_owned(self.path, self.parent):
            with self.assertRaisesRegex(ValueError, "Non-canonical"):
                host.read(self.path)
        self.write(record(), mode=0o644)
        with root_owned(self.path, self.parent):
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                host.read(self.path)

    @unittest.skipUnless(os.name == "posix", "symlink contract is POSIX")
    def test_symlink_record_rejected(self):
        target = self.parent/"target.json"
        target.write_bytes(host.canonical(record()))
        self.path.symlink_to(target)
        with root_owned(self.path, self.parent):
            with self.assertRaisesRegex(ValueError, "Untrusted"):
                host.read(self.path)

    def test_admission_is_exact_and_time_bounded(self):
        now = 1796830000
        self.assertEqual(host.approve(approval(), now=now,
            observed_hostname="ip-172-26-0-229",
            observed_addresses=("172.26.0.229", "10.0.0.5"))["hostname"],
            "ip-172-26-0-229")
        for bad in (approval(hostname="other"), approval(private_ipv4="8.8.8.8"),
                    approval(full_ci=0), approval(valid_until=now),
                    approval(valid_until=now+86401), approval(source_sha="x"),
                    approval(state="OTHER"), approval(extra=1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                host.approve(bad, now=now, observed_hostname="ip-172-26-0-229")
        with self.assertRaisesRegex(ValueError, "observed host"):
            host.approve(approval(), now=now, observed_hostname="ip-172-26-9-9")
        with self.assertRaisesRegex(ValueError, "observed address"):
            host.approve(approval(), now=now, observed_hostname="ip-172-26-0-229",
                         observed_addresses=("10.0.0.1",))

    def test_install_is_idempotent_and_migration_archives_once(self):
        now = 1796830000
        archive = self.path.with_name(host.ARCHIVE)
        with root_owned(self.path, self.parent, archive):
            self.assertEqual(host.install(approval(), now=now, path=self.path,
                observed_hostname="ip-172-26-0-229")["state"], "installed")
            self.assertEqual(host.install(approval(), now=now, path=self.path,
                observed_hostname="ip-172-26-0-229")["state"], "unchanged")
            migrated = approval(hostname="ip-172-26-9-9", private_ipv4="172.26.9.9")
            with self.assertRaisesRegex(ValueError, "explicit migration"):
                host.install(migrated, now=now, path=self.path,
                             observed_hostname="ip-172-26-9-9")
            self.assertEqual(host.install(migrated, now=now, path=self.path, replace=True,
                observed_hostname="ip-172-26-9-9")["state"], "installed")
            self.assertEqual(host.read(self.path)["hostname"], "ip-172-26-9-9")
            self.assertEqual(host.read(self.path.with_name(host.ARCHIVE))["hostname"],
                             "ip-172-26-0-229")
            with self.assertRaisesRegex(ValueError, "already archived"):
                host.install(approval(hostname="ip-172-26-8-8",
                    private_ipv4="172.26.8.8"), now=now, path=self.path, replace=True,
                    observed_hostname="ip-172-26-8-8")

    def test_reader_contracts_do_not_hardcode_hostnames(self):
        package = Path(host.__file__).resolve().parent
        paths = [package/name for name in
                 ("research_live_census_boot.py", "research_live_historical_stop.py")]
        root = next((parent for parent in package.parents if (parent/"scripts").is_dir()), None)
        if root is not None:
            paths += [root/"scripts"/name for name in
                      ("research_boot_production_preflight.py",
                       "research_census_install_transaction.py",
                       "research_catalog_controller_pki.py")]
        for path in paths:
            with self.subTest(path=path.name):
                self.assertIsNone(re.search(r"ip-\d+-\d+-\d+-\d+",
                                            path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
