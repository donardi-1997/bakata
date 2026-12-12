"""Pure restore-drill guards: metadata, receipt selection and bindings.

No Docker, root, fcntl or host access: these run on every platform and cover
the migration path decisions taken by bakata_candidate_backup_restore_drill.py.
"""
import hashlib
import importlib.util
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import bakata_candidate_identity as identity
import bakata_candidate_restore_contract as contract

POSIX_ROOT_DRILL = (os.name == "posix" and hasattr(os, "geteuid")
                    and os.geteuid() == 0 and importlib.util.find_spec("fcntl") is not None)
if POSIX_ROOT_DRILL:
    import bakata_candidate_backup_restore_drill as drill

ORIGIN = identity.ORIGIN
DESTINATION = identity.DESTINATION


def info(mode, uid=0, nlink=1):
    return SimpleNamespace(st_mode=mode, st_uid=uid, st_nlink=nlink)


def restore_v2(source, running, hostname=None):
    return {"schema": contract.RESTORE_SCHEMA_V2,
            "status": "verified-disposable-restore",
            "source_candidate": source,
            "restore_candidate": running,
            "restore_hostname": hostname or identity.candidate(running).hostname,
            "backup_receipt_sha256": "a" * 64,
            "restored_file_count": 100, "restored_table_count": 72,
            "network": "none", "production_activated": False,
            "deployment_authorized": False}


def restore_v1(candidate):
    return {"schema": contract.RESTORE_SCHEMA_V1,
            "status": "verified-disposable-restore", "candidate": candidate,
            "backup_receipt_sha256": "a" * 64,
            "restored_file_count": 100, "restored_table_count": 72,
            "network": "none", "production_activated": False,
            "deployment_authorized": False}


class ReceiptSelectionTests(unittest.TestCase):
    def test_origin_and_destination_never_share_a_receipt_name(self):
        self.assertEqual(contract.receipt_name(ORIGIN), contract.ORIGIN_RECEIPT)
        self.assertEqual(contract.receipt_name(DESTINATION), contract.DESTINATION_RECEIPT)
        self.assertNotEqual(contract.ORIGIN_RECEIPT, contract.DESTINATION_RECEIPT)
        self.assertEqual(contract.receipt_path("/b", DESTINATION),
                         Path("/b/restore-drill-receipt.destination.json"))
        for value in ("ip-172-26-9-9", "bakata-prod-2g", None):
            with self.assertRaises(ValueError):
                contract.receipt_name(value)
        with self.assertRaises(ValueError):
            contract.receipt_host("restore-drill-receipt.v3.json")

    def test_existing_origin_receipt_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            original = base / contract.ORIGIN_RECEIPT
            original.write_text('{"status":"historical-origin-pass"}', encoding="utf-8")
            before = original.read_bytes()
            contract.require_new_receipt(contract.receipt_path(base, DESTINATION))
            self.assertEqual(original.read_bytes(), before)
            self.assertFalse((base / contract.DESTINATION_RECEIPT).exists())
            (base / contract.DESTINATION_RECEIPT).write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "restore-drill-already-recorded"):
                contract.require_new_receipt(contract.receipt_path(base, DESTINATION))
            self.assertEqual(original.read_bytes(), before)

    def test_symlinked_receipt_is_never_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "real").write_text("{}", encoding="utf-8")
            link = base / contract.DESTINATION_RECEIPT
            try:
                link.symlink_to(base / "real")
            except OSError:
                self.skipTest("symlink privilege is not enabled")
            with self.assertRaises(ValueError):
                contract.require_new_receipt(link)


class MetadataTests(unittest.TestCase):
    def test_root_is_exact_integer_zero(self):
        contract.require_root(0)
        for value in (1, -1, None, True, False, "0"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    contract.require_root(value)

    def test_lock_requires_root_regular_single_link_0600(self):
        contract.lock_metadata(info(stat.S_IFREG | 0o600))
        for broken in (info(stat.S_IFREG | 0o644), info(stat.S_IFREG | 0o400),
                       info(stat.S_IFDIR | 0o600), info(stat.S_IFREG | 0o600, uid=1),
                       info(stat.S_IFREG | 0o600, nlink=2),
                       info(stat.S_IFLNK | 0o777)):
            with self.subTest(broken=broken):
                with self.assertRaises(ValueError):
                    contract.lock_metadata(broken)

    def test_backup_root_is_private_root_directory(self):
        contract.backup_root_metadata(info(stat.S_IFDIR | 0o700))
        for broken in (info(stat.S_IFDIR | 0o750), info(stat.S_IFDIR | 0o701),
                       info(stat.S_IFREG | 0o700), info(stat.S_IFDIR | 0o700, uid=1)):
            with self.subTest(broken=broken):
                with self.assertRaises(ValueError):
                    contract.backup_root_metadata(broken)

    def test_backup_entries_are_root_owned_private_single_link(self):
        self.assertEqual(contract.private_entry(info(stat.S_IFDIR | 0o700)), "directory")
        # Directory link count includes subdirectories and is not a hardlink.
        self.assertEqual(contract.private_entry(info(stat.S_IFDIR | 0o700, nlink=2)), "directory")
        self.assertEqual(contract.private_entry(info(stat.S_IFREG | 0o600)), "file")
        self.assertEqual(contract.private_entry(info(stat.S_IFREG | 0o400)), "file")
        for broken in (info(stat.S_IFREG | 0o640), info(stat.S_IFREG | 0o600, nlink=2),
                       info(stat.S_IFREG | 0o600, uid=1), info(stat.S_IFIFO | 0o600)):
            with self.subTest(broken=broken):
                with self.assertRaises(ValueError):
                    contract.private_entry(broken)
        contract.receipt_metadata(info(stat.S_IFREG | 0o600))
        for broken in (info(stat.S_IFREG | 0o400), info(stat.S_IFDIR | 0o700),
                       info(stat.S_IFREG | 0o600, nlink=2)):
            with self.subTest(broken=broken):
                with self.assertRaises(ValueError):
                    contract.receipt_metadata(broken)
        contract.backup_file_metadata(info(stat.S_IFREG | 0o400))
        with self.assertRaises(ValueError):
            contract.backup_file_metadata(info(stat.S_IFDIR | 0o700))


class SchedulerTests(unittest.TestCase):
    def test_disabled_is_the_only_accepted_state(self):
        contract.require_scheduler_disabled(b"DISABLED\n")
        # A dump enabling the scheduler at runtime cannot pass this gate.
        for value in (b"OFF\n", b"ON\n", b"", b"disabled\n", None, "DISABLED"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    contract.require_scheduler_disabled(value)


class ReceiptBindingTests(unittest.TestCase):
    def test_old_origin_pass_and_new_destination_pass_stay_separate(self):
        self.assertEqual(
            contract.receipt_binding(ORIGIN.candidate, contract.ORIGIN_RECEIPT, restore_v1(ORIGIN.candidate)),
            (ORIGIN, ORIGIN))
        self.assertEqual(
            contract.receipt_binding(ORIGIN.candidate, contract.DESTINATION_RECEIPT,
                                     restore_v2(ORIGIN.candidate, DESTINATION.candidate)),
            (ORIGIN, DESTINATION))
        with self.assertRaisesRegex(ValueError, "restore-receipt-host-mismatch"):
            contract.receipt_binding(ORIGIN.candidate, contract.ORIGIN_RECEIPT,
                                     restore_v2(ORIGIN.candidate, DESTINATION.candidate))

    def test_source_must_be_the_backup_producer(self):
        with self.assertRaisesRegex(ValueError, "restore-receipt-source-mismatch"):
            contract.receipt_binding(ORIGIN.candidate, contract.DESTINATION_RECEIPT,
                                     restore_v2(DESTINATION.candidate, DESTINATION.candidate))
        with self.assertRaisesRegex(ValueError, "restore-receipt-source-mismatch"):
            contract.receipt_binding(DESTINATION.candidate, contract.ORIGIN_RECEIPT,
                                     restore_v1(ORIGIN.candidate))

    def test_destination_backup_is_accepted_only_on_destination(self):
        self.assertEqual(
            contract.receipt_binding(DESTINATION.candidate, contract.DESTINATION_RECEIPT,
                                     restore_v2(DESTINATION.candidate, DESTINATION.candidate)),
            (DESTINATION, DESTINATION))
        with self.assertRaises(ValueError):
            contract.receipt_binding(DESTINATION.candidate, contract.DESTINATION_RECEIPT,
                                     restore_v2(DESTINATION.candidate, ORIGIN.candidate))
        with self.assertRaises(ValueError):
            contract.receipt_binding(ORIGIN.candidate, contract.DESTINATION_RECEIPT,
                                     restore_v2(DESTINATION.candidate, ORIGIN.candidate))

    def test_unknown_or_malformed_bindings_fail_closed(self):
        for args in ((ORIGIN.candidate, "restore-drill-receipt.v3.json", restore_v1(ORIGIN.candidate)),
                     ("bakata-prod-2g", contract.ORIGIN_RECEIPT, restore_v1(ORIGIN.candidate)),
                     (ORIGIN.candidate, contract.ORIGIN_RECEIPT, {}),
                     (ORIGIN.candidate, contract.ORIGIN_RECEIPT, restore_v2(ORIGIN.candidate, ORIGIN.candidate,
                                                                            hostname=DESTINATION.hostname))):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    contract.receipt_binding(*args)


class DrillSourceTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(__file__).with_name(
            "bakata_candidate_backup_restore_drill.py").read_text(encoding="utf-8")

    def test_restore_stays_networkless_without_wordpress_and_events_disabled(self):
        self.assertIn('"--network", "none"', self.source)
        self.assertIn('"--event-scheduler=DISABLED"', self.source)
        self.assertIn("SELECT @@event_scheduler", self.source)
        self.assertIn("contract.require_scheduler_disabled(scheduler)", self.source)
        self.assertNotIn("docker", self.source.split("def restore_files", 1)[1].split("def restore_database", 1)[0])

    def test_drill_uses_the_shared_guards_and_no_hardcoded_host(self):
        for guard in ("contract.require_root", "identity.host", "contract.backup_root_metadata",
                      "contract.lock_metadata", "contract.receipt_metadata",
                      "contract.backup_file_metadata", "contract.receipt_path",
                      "contract.require_new_receipt"):
            self.assertIn(guard, self.source)
        for literal in ("bakata-prod-2gb", "bakata-prod-4gb", "ip-172-26-0-229", "ip-172-26-7-217"):
            self.assertNotIn(literal, self.source)


@unittest.skipUnless(POSIX_ROOT_DRILL, "POSIX root drill only")
class DrillMigrationTests(unittest.TestCase):
    """Execute drill() with real filesystem guards and fake Docker restores."""

    NAME = "backup-20261212T004509Z"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name) / "backups"
        root.mkdir(mode=0o700)
        self.lock = Path(self.tmp.name) / "ops.lock"
        self.lock.write_bytes(b"")
        self.lock.chmod(0o600)
        self.base = root / self.NAME
        self.base.mkdir(mode=0o700)
        payload = {drill.FILES[0]: b"synthetic-dump", drill.FILES[1]: b"synthetic-wordpress"}
        for name, data in payload.items():
            path = self.base / name
            path.write_bytes(data)
            path.chmod(0o600)
        receipt = {"schema": "bakata-candidate-backup-v1", "candidate": "bakata-prod-2gb",
                   "isolated": True, "production_activated": False,
                   "source_commit": "a" * 40, "runtime_digest": "b" * 64,
                   "files": {name: hashlib.sha256(data).hexdigest()
                             for name, data in payload.items()}}
        receipt_path = self.base / "receipt.json"
        receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
        receipt_path.chmod(0o600)
        self.origin_receipt = self.base / "restore-drill-receipt.json"
        self.origin_receipt.write_text('{"status":"historical-origin-pass"}', encoding="utf-8")
        self.origin_receipt.chmod(0o600)
        for target, name, value in ((drill, "ROOT", root), (drill, "LOCK", self.lock),
                                    (drill, "observed_hostname", lambda: "ip-172-26-7-217"),
                                    (drill, "restore_files", lambda *a, **k: 120),
                                    (drill, "restore_database", lambda *a, **k: 80)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_migration_writes_destination_receipt_and_keeps_origin(self):
        before = self.origin_receipt.read_bytes()
        result = drill.drill(self.NAME)
        self.assertEqual((result["source_candidate"], result["restore_candidate"]),
                         ("bakata-prod-2gb", "bakata-prod-4gb"))
        self.assertEqual(result["restore_hostname"], "ip-172-26-7-217")
        self.assertEqual(result["network"], "none")
        self.assertFalse(result["production_activated"])
        destination = self.base / "restore-drill-receipt.destination.json"
        self.assertTrue(destination.is_file())
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        self.assertEqual(self.origin_receipt.read_bytes(), before)
        written = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(written["schema"], "bakata-candidate-backup-restore-v2")
        self.assertEqual(written["backup_receipt_sha256"],
                         hashlib.sha256((self.base / "receipt.json").read_bytes()).hexdigest())

    def test_existing_destination_receipt_blocks_without_touching_origin(self):
        destination = self.base / "restore-drill-receipt.destination.json"
        destination.write_text("{}", encoding="utf-8")
        destination.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "restore-drill-already-recorded"):
            drill.drill(self.NAME)
        self.assertEqual(self.origin_receipt.read_text(), '{"status":"historical-origin-pass"}')

    def test_tampered_backup_bytes_block_before_restore(self):
        path = self.base / drill.FILES[0]
        path.write_bytes(b"tampered")
        path.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "backup-bytes-mismatch"):
            drill.drill(self.NAME)

    def test_unsafe_lock_blocks_before_restore(self):
        self.lock.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "unsafe-operations-lock"):
            drill.drill(self.NAME)


if __name__ == "__main__":
    unittest.main()
