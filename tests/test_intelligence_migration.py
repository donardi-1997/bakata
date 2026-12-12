"""Offline tests for the durable Intelligence migration preparation.

Synthetic fixtures only: no AWS, provider, systemd, production dump or secret.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import intelligence_migration as migration  # noqa: E402

STORE = "1"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def write_record(path, value, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    raw = value if isinstance(value, bytes) else canonical(value)
    path.write_bytes(raw)
    if os.name == "posix":
        os.chmod(path, mode)
    return hashlib.sha256(raw).hexdigest()


class Fixture:
    """Build a synthetic coordinator + bridge pair shaped like the real census."""

    def __init__(self, base, now=1797000000):
        self.base = Path(base)
        self.now = now
        self.root = self.base / "catalog-census"
        self.root.mkdir(mode=0o700)
        self.archive_dir = self.base / "catalog-census-archive"
        self.archive_dir.mkdir(mode=0o700)
        self.archive = self.archive_dir / "bridge.sqlite"
        self._bridge()
        self._windows()
        self._abandoned()
        self._coordinator()

    def _bridge(self):
        with closing(sqlite3.connect(self.archive)) as db:
            with db:
                db.execute("""CREATE TABLE pages (sha TEXT PRIMARY KEY,store TEXT NOT NULL,
                    at TEXT NOT NULL,page INTEGER NOT NULL,size INTEGER NOT NULL,
                    operator TEXT NOT NULL,rows INTEGER NOT NULL,approval_ref TEXT NOT NULL,
                    query_sha256 TEXT NOT NULL)""")
                db.execute("""CREATE TABLE observations (store TEXT NOT NULL,id TEXT NOT NULL,
                    at TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(store,id,at))""")
                for page in range(1, 14):
                    at = f"2026-12-12T00:{page:02d}:00Z"
                    sha = hashlib.sha256(f"page-{page}".encode()).hexdigest()
                    db.execute("INSERT INTO pages VALUES (?,?,?,?,?,?,?,?,?)",
                               (sha, STORE, at, page, 10, "op", 10, "approval-" + str(page),
                                hashlib.sha256(b"").hexdigest()))
                    for offset in range(10):
                        identifier = str((page - 1) * 10 + offset)
                        db.execute("INSERT INTO observations VALUES (?,?,?,?)",
                                   (STORE, identifier, at, canonical({"id": identifier})))
                db.execute(f"PRAGMA application_id={migration.BRIDGE_APP_ID}")
                db.execute("PRAGMA user_version=1")
        if os.name == "posix":
            os.chmod(self.archive, 0o600)

    def _window(self, number, pages):
        directory = self.root / f"window-{number:04d}"
        directory.mkdir(mode=0o700)
        plan = {"schema": "bakata-dropify-capture-run-v1", "run": f"pilot-{number}",
                "store": STORE, "first": pages[0], "last": pages[-1],
                "until": self.now + 600, "operator": "op", "source_ref": "a" * 64}
        write_record(directory / "run.json", plan)
        hashes = []
        for page in pages:
            raw = canonical({"schema": "bakata-dropify-bridge-v1",
                             "window": number, "page": page})
            write_record(directory / f"page-{page:03d}.json", raw)
            write_record(directory / f"attempt-{page:03d}.json",
                         {"run": f"pilot-{number}", "page": page, "at": self.now - 60})
            hashes.append(hashlib.sha256(raw).hexdigest())
        write_record(directory / "runtime-receipt.json",
                     {"reader_state": "reader-disabled-verified", "egress_closed": True})
        return {"state": "adopted", "kind": "historical-seed", "directory": directory.name,
                "run": f"pilot-{number}", "pages": len(hashes), "page_hashes": hashes,
                "reader_state": "reader-disabled-verified"}

    def _windows(self):
        self.adopted = [self._window(1, [1, 2, 3, 4, 5]),
                        self._window(2, [6, 7, 8, 9, 10]),
                        self._window(3, [11, 12, 13])]

    def _abandoned(self):
        self.abandoned_name = "abandoned-0004-1796941921"
        directory = self.root / self.abandoned_name
        directory.mkdir(mode=0o700)
        write_record(directory / "abandoned.json",
                     {"schema": "bakata-census-claim-abort-v1",
                      "state": "aborted-before-provider", "run": "pilot-4",
                      "receipt_fabricated": False, "aborted_at": self.now - 120})
        ledger = directory / "live" / "runs" / "pilot-e208cec9b90443db" / "ledger.sqlite"
        ledger.parent.mkdir(parents=True, mode=0o700)
        with closing(sqlite3.connect(ledger)) as db:
            with db:
                db.execute("CREATE TABLE pilot (slot INTEGER PRIMARY KEY,state TEXT NOT NULL)")
                db.execute("INSERT INTO pilot VALUES (1,'ready')")
                db.execute(f"PRAGMA application_id={migration.PILOT_APP_ID}")
                db.execute("PRAGMA user_version=1")
        if os.name == "posix":
            os.chmod(ledger, 0o640)
        self.ledger = ledger
        write_record(directory / "live" / "egress" / "current.json",
                     {"schema": "bakata-live-stop-intent-v1",
                      "binding": {"run": "pilot-4", "store": STORE,
                                  "bridge": "b" * 64}})

    def _coordinator(self):
        path = self.root / "coordinator.sqlite"
        info = self.archive.stat()
        state = {
            "schema": migration.CHECKPOINT_SCHEMA, "name": "catalog-test",
            "archive": str(self.archive), "archive_device": info.st_dev,
            "archive_inode": info.st_ino, "windows": 3, "active": None,
            "state": "incomplete", "next_page": 14, "pages_completed": 13,
            "unique_products": 130, "requests_observed": 43, "requests_new": 43,
            "errors": 0, "duplicates": 0, "initialized_at": self.now - 3600,
            "budget_charged": 43, "budget_days": {"2026-12-10": 43},
            "policy_digest": "c" * 64, "next_due": None, "recurrence_authorized": True,
            "goal_reached": False, "history_new": 130, "history_updated": 0,
            "history_unchanged": 0, "last_checkpoint_at": self.now - 90,
            "authorized_total": 280, "authorized_max_page": 2000,
            "authorized_goal": None,
            "retry_hold": {"reason": "aborted-before-provider", "at": self.now - 120},
        }
        with closing(sqlite3.connect(path)) as db:
            with db:
                db.execute("""CREATE TABLE ledger (pk TEXT NOT NULL,sk TEXT NOT NULL,
                    payload TEXT NOT NULL CHECK(length(payload)<=16384),PRIMARY KEY(pk,sk))""")
                db.execute("""CREATE TABLE evidence (key TEXT PRIMARY KEY NOT NULL,
                    attempt TEXT NOT NULL,version TEXT NOT NULL UNIQUE,sha TEXT NOT NULL,
                    raw BLOB NOT NULL)""")
                db.execute("INSERT INTO ledger VALUES (?,?,?)",
                           ("OBSERVED#STORE#1", "CENSUS", canonical(state).decode()))
                for number, receipt in enumerate(self.adopted, 1):
                    db.execute("INSERT INTO ledger VALUES (?,?,?)",
                               ("OBSERVED#STORE#1", f"WINDOW#{number:04d}",
                                canonical(receipt).decode()))
                db.execute("INSERT INTO ledger VALUES (?,?,?)",
                           ("OBSERVED#STORE#1", "WINDOW#0004", canonical(
                               {"state": "abandoned", "kind": "runtime",
                                "directory": "window-0004", "run": "pilot-4",
                                "pages": 0, "page_hashes": [],
                                "reason": "aborted-before-provider"}).decode()))
                db.execute(f"PRAGMA application_id={migration.COORDINATOR_APP_ID}")
                db.execute("PRAGMA user_version=1")
        if os.name == "posix":
            os.chmod(path, 0o600)
        self.coordinator = path

    @property
    def expectation(self):
        return {"unique_products": 130, "pages": 13, "next_page": 14,
                "budget_charged": 43, "windows": 3, "window_receipts": 4,
                "retry_hold": True}


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.fixture = Fixture(self.base)
        self.now = self.fixture.now + 300

    def tearDown(self):
        self.temporary.cleanup()

    def export(self, name="package"):
        self.exported = migration.export_package(
            self.fixture.root, self.fixture.archive, self.base / name,
            now=self.now, expect=self.fixture.expectation)
        return self.exported

    def import_(self, name="destination", pin=None):
        if not hasattr(self, "exported"):
            self.export()
        return migration.import_package(
            self.base / "package", self.base / name, now=self.now + 10,
            expect_export_sha256=pin or self.exported["receipt_sha256"])

    def rewrite_receipt(self, path, value):
        raw = canonical(value) + b"\n"
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def crash_after_commit(self):
        """Leave the exact P0-2 state: ledger applied, final receipt absent."""
        destination = self.base / "destination"
        final = destination / "root" / "binding-reconciliation.json"
        original = migration._publish_record

        def crashing(path, value):
            if Path(path) == final:
                raise OSError("injected crash before final publish")
            return original(path, value)

        with patch.object(migration, "_publish_record", side_effect=crashing):
            with self.assertRaises(OSError):
                migration.rebind(destination, destination / "import-receipt.json",
                                 "approval-A9", now=self.now)
        return destination

    def test_export_import_preserves_census_and_stays_inert(self):
        exported = self.export()
        imported = self.import_()
        self.assertEqual(imported["checkpoint_sha256"],
                         exported["source"]["checkpoint_sha256"])
        self.assertEqual(imported["preserved"], exported["preserved"])
        self.assertEqual(imported["preserved"]["unique_products"], 130)
        self.assertEqual(imported["preserved"]["pages_completed"], 13)
        self.assertEqual(imported["preserved"]["next_page"], 14)
        self.assertEqual(imported["preserved"]["budget_charged"], 43)
        self.assertTrue(imported["preserved"]["retry_hold_present"])
        self.assertEqual(imported["preserved"]["windows"], 3)
        self.assertEqual(imported["preserved"]["window_receipts"], 4)
        self.assertIsNone(imported["preserved"]["active"])
        self.assertEqual(imported["binding"]["state"], "pending-rebind")
        self.assertEqual(imported["binding"]["checkpoint_device"],
                         self.fixture.archive.stat().st_dev)
        self.assertFalse(imported["inert"]["reader_activated"])
        self.assertEqual(imported["inert"]["provider_calls"], 0)
        self.assertFalse(imported["inert"]["intelligence_transferred"])
        self.assertEqual(imported["excluded"], exported["excluded"])
        self.assertEqual(exported["platform"]["mode_exact"], os.name == "posix")
        self.assertEqual(imported["platform"]["mode_exact"], os.name == "posix")
        with self.assertRaisesRegex(ValueError, "not rebound"):
            migration.verify_destination(self.base / "destination")

    def test_export_never_mutates_source_and_import_never_mutates_package(self):
        before_source = migration._tree_inventory(
            self.fixture.root, self.fixture.archive)
        self.export()
        self.assertEqual(before_source, migration._tree_inventory(
            self.fixture.root, self.fixture.archive))
        package = self.base / "package"
        before_package = migration._package_inventory(package)
        self.import_()
        self.assertEqual(before_package, migration._package_inventory(package))

    def test_rebind_is_gated_and_auditable(self):
        self.export()
        imported = self.import_()
        receipt = self.base / "destination" / "import-receipt.json"
        rebound = migration.rebind(self.base / "destination", receipt,
                                   "approval-A9-001", now=self.now + 20)
        bridge = self.base / "destination" / "archive" / "bridge.sqlite"
        info = bridge.stat()
        self.assertEqual((rebound["binding_after"]["device"],
                          rebound["binding_after"]["inode"]), (info.st_dev, info.st_ino))
        self.assertEqual(rebound["binding_after"]["archive"], str(bridge.resolve()))
        self.assertEqual(rebound["preserved"], imported["preserved"])
        self.assertEqual(rebound["changed_fields"],
                         ["archive", "archive_device", "archive_inode"])
        verified = migration.verify_destination(
            self.base / "destination", expect=self.fixture.expectation)
        self.assertEqual(verified["binding"], "verified")
        self.assertFalse(verified["reader_activated"])
        self.assertEqual(verified["reconciliations"], 1)
        evidence = json.loads((self.base / "destination" / "root" /
                               "binding-reconciliation.json").read_text())
        self.assertEqual(evidence["approval_ref"], "approval-A9-001")
        with self.assertRaisesRegex(ValueError, "Preexisting reconciliation evidence"):
            migration.rebind(self.base / "destination", receipt,
                             "approval-A9-002", now=self.now + 30)

    def test_source_binding_mismatch_blocks_export(self):
        with closing(sqlite3.connect(self.fixture.coordinator)) as db:
            with db:
                payload = json.loads(db.execute(
                    "SELECT payload FROM ledger WHERE sk='CENSUS'").fetchone()[0])
                payload["archive_device"] += 1
                db.execute("UPDATE ledger SET payload=? WHERE sk='CENSUS'",
                           (canonical(payload).decode(),))
        with self.assertRaisesRegex(ValueError, "Archive identity changed"):
            self.export()

    def test_integrity_failure_blocks_export(self):
        self.fixture.archive.write_bytes(b"not a sqlite database")
        with self.assertRaises((ValueError, sqlite3.DatabaseError)):
            self.export()

    def test_unknown_file_fails_closed_but_secret_is_excluded(self):
        secret = self.fixture.root / "pki" / "server.key"
        write_record(secret, b"not-a-real-key")
        exported = self.export()
        self.assertIn({"path": "pki/server.key", "reason": "secret-or-pki"},
                      exported["excluded"])
        self.assertFalse((self.base / "package" / "root" / "pki").exists())
        imported = self.import_()
        self.assertEqual(imported["excluded"], exported["excluded"])
        self.assertFalse((self.base / "destination" / "root" / "pki").exists())
        write_record(self.fixture.root / "mystery.bin", b"unknown")
        with self.assertRaisesRegex(ValueError, "Unexpected durable file"):
            migration.export_package(
                self.fixture.root, self.fixture.archive, self.base / "second",
                now=self.now, expect=self.fixture.expectation)

    def test_hot_sidecar_and_activation_artifact_are_refused(self):
        sidecar = Path(str(self.fixture.coordinator) + "-journal")
        sidecar.write_bytes(b"hot")
        with self.assertRaisesRegex(ValueError, "SQLite sidecar"):
            self.export()
        sidecar.unlink()
        write_record(self.fixture.root / "reader-active", b"1")
        with self.assertRaisesRegex(ValueError, "Activation artifact"):
            self.export()

    def test_import_requires_fresh_destination_and_intact_package(self):
        self.export()
        occupied = self.base / "occupied"
        occupied.mkdir()
        (occupied / "keep").write_text("x")
        with self.assertRaisesRegex(ValueError, "Fresh final destination"):
            migration.import_package(
                self.base / "package", occupied, now=self.now,
                expect_export_sha256=self.exported["receipt_sha256"])
        coordinator = self.base / "package" / "root" / "coordinator.sqlite"
        coordinator.write_bytes(coordinator.read_bytes() + b"tamper")
        with self.assertRaisesRegex(ValueError, "Package file changed"):
            migration.import_package(
                self.base / "package", self.base / "destination", now=self.now,
                expect_export_sha256=self.exported["receipt_sha256"])

    def test_rebind_refuses_tampered_evidence(self):
        self.export()
        self.import_()
        receipt = self.base / "destination" / "import-receipt.json"
        with self.assertRaisesRegex(ValueError, "approval reference"):
            migration.rebind(self.base / "destination", receipt, "bad ref!", now=self.now)
        bridge = self.base / "destination" / "archive" / "bridge.sqlite"
        bridge.write_bytes(bridge.read_bytes() + b"tamper")
        with self.assertRaisesRegex(ValueError, "Destination file changed"):
            migration.rebind(self.base / "destination", receipt, "approval-A9", now=self.now)

    def test_rebind_refuses_changed_checkpoint(self):
        self.export()
        self.import_()
        receipt = self.base / "destination" / "import-receipt.json"
        coordinator = self.base / "destination" / "root" / "coordinator.sqlite"
        with closing(sqlite3.connect(coordinator)) as db:
            with db:
                payload = json.loads(db.execute(
                    "SELECT payload FROM ledger WHERE sk='CENSUS'").fetchone()[0])
                payload["unique_products"] = 129
                db.execute("UPDATE ledger SET payload=? WHERE sk='CENSUS'",
                           (canonical(payload).decode(),))
        with self.assertRaisesRegex(ValueError, "Checkpoint changed since import"):
            migration.rebind(self.base / "destination", receipt, "approval-A9", now=self.now)

    def test_retry_hold_and_abandoned_ledger_are_preserved(self):
        self.export()
        imported = self.import_()
        receipt = self.base / "destination" / "import-receipt.json"
        migration.rebind(self.base / "destination", receipt, "approval-A9", now=self.now)
        destination = self.base / "destination"
        checkpoint = migration.read_checkpoint(
            destination / "root" / "coordinator.sqlite")
        self.assertIsNotNone(checkpoint["state"]["retry_hold"])
        self.assertEqual(list(destination.rglob("retry-hold-cleared-*.json")), [])
        ledger_entry = next(item for item in imported["files"]
                            if item["path"].endswith("ledger.sqlite"))
        self.assertEqual(ledger_entry["mode"], "0640")
        copied = list(destination.rglob("ledger.sqlite"))
        self.assertEqual(len(copied), 1)
        with closing(sqlite3.connect(self.fixture.ledger)) as source, \
                closing(sqlite3.connect(copied[0])) as target:
            self.assertEqual(source.execute("SELECT * FROM pilot").fetchall(),
                             target.execute("SELECT * FROM pilot").fetchall())
            self.assertEqual(source.execute("PRAGMA application_id").fetchone(),
                             target.execute("PRAGMA application_id").fetchone())
            self.assertEqual(source.execute("PRAGMA user_version").fetchone(),
                             target.execute("PRAGMA user_version").fetchone())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(copied[0].stat().st_mode), 0o640)

    def test_mode_policy_keeps_only_abandoned_ledger_group_read(self):
        abandoned = "abandoned-0004-1796941921/live/runs/pilot-e208cec9b90443db/ledger.sqlite"
        self.assertEqual(migration.target_mode(abandoned, 0o640, posix=True), 0o640)
        self.assertEqual(migration.target_mode(abandoned, 0o640, posix=False), 0o640)
        self.assertEqual(migration.target_mode(
            "window-0001/live/runs/x/ledger.sqlite", 0o600, posix=False), 0o600)
        with self.assertRaises(ValueError):
            migration.target_mode(
                "window-0001/live/runs/x/ledger.sqlite", 0o640, posix=True)
        with self.assertRaises(ValueError):
            migration.target_mode("coordinator.sqlite", 0o640, posix=True)
        with self.assertRaises(ValueError):
            migration.target_mode(abandoned, 0o666, posix=True)
        with self.assertRaises(ValueError):
            migration.target_mode(abandoned, 0o650, posix=True)

    def test_verify_rejects_activation_marker(self):
        self.export()
        self.import_()
        migration.rebind(self.base / "destination",
                         self.base / "destination" / "import-receipt.json",
                         "approval-A9", now=self.now)
        write_record(self.base / "destination" / "root" / "reader-active", b"1")
        with self.assertRaisesRegex(ValueError, "Activation artifact"):
            migration.verify_destination(self.base / "destination")

    def test_output_cannot_overlap_source(self):
        with self.assertRaisesRegex(ValueError, "disjoint"):
            migration.export_package(
                self.fixture.root, self.fixture.archive,
                self.fixture.root / "package", now=self.now)

    def test_import_requires_external_manifest_pin(self):
        self.export()
        destination = self.base / "pinned-destination"
        with self.assertRaisesRegex(ValueError, "pinned manifest"):
            migration.import_package(
                self.base / "package", destination, now=self.now,
                expect_export_sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "pinned manifest"):
            migration.import_package(
                self.base / "package", destination, now=self.now,
                expect_export_sha256="zz")
        self.assertFalse(destination.exists())

    def test_import_rejects_traversal_paths_before_any_write(self):
        evil = ["../escape.txt", "/absolute.txt", "C:/escape.txt",
                "C:\\escape.txt", "root\\..\\escape.txt",
                "./root/coordinator.sqlite", "root/../escape.txt",
                "root//coordinator.sqlite", "root/",
                "root/coordinator.sqlite/../../escape.txt"]
        for index, path in enumerate(evil):
            with self.subTest(path=path):
                package = self.base / f"traversal-{index}"
                migration.export_package(
                    self.fixture.root, self.fixture.archive, package,
                    now=self.now, expect=self.fixture.expectation)
                receipt_path = package / "export-receipt.json"
                receipt = json.loads(receipt_path.read_text())
                receipt["files"].append(dict(receipt["files"][0], path=path))
                pin = self.rewrite_receipt(receipt_path, receipt)
                destination = self.base / f"traversal-destination-{index}"
                with self.assertRaises(ValueError):
                    migration.import_package(
                        package, destination, now=self.now,
                        expect_export_sha256=pin)
                self.assertFalse(destination.exists())

    def test_import_rejects_duplicate_and_unknown_package_entries(self):
        self.export()
        receipt_path = self.base / "package" / "export-receipt.json"
        receipt = json.loads(receipt_path.read_text())
        receipt["files"].append(dict(receipt["files"][0]))
        pin = self.rewrite_receipt(receipt_path, receipt)
        with self.assertRaisesRegex(ValueError, "Duplicate package path"):
            migration.import_package(
                self.base / "package", self.base / "duplicate", now=self.now,
                expect_export_sha256=pin)
        self.assertFalse((self.base / "duplicate").exists())

        self.export(name="package-unknown")
        unknown = self.base / "package-unknown" / "root" / "mystery.bin"
        unknown.write_bytes(b"unknown")
        with self.assertRaisesRegex(ValueError, "Unexpected package file"):
            migration.import_package(
                self.base / "package-unknown", self.base / "unknown", now=self.now,
                expect_export_sha256=self.exported["receipt_sha256"])
        self.assertFalse((self.base / "unknown").exists())

    def test_import_rejects_hardlinked_package_record(self):
        self.export()
        run = self.base / "package" / "root" / "window-0001" / "run.json"
        outside = self.base / "run-link.json"
        os.link(run, outside)
        with self.assertRaisesRegex(ValueError, "Hardlinked"):
            self.import_()
        self.assertFalse((self.base / "destination").exists())

    def test_import_rejects_symlink_ancestor(self):
        self.export()
        package = self.base / "package"
        link = package / "root" / "window-0005"
        try:
            os.symlink(self.base, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not available")
        receipt_path = package / "export-receipt.json"
        receipt = json.loads(receipt_path.read_text())
        entry = next(item for item in receipt["files"]
                     if item["path"].endswith("window-0001/run.json"))
        receipt["files"].append(dict(entry, path="root/window-0005/run.json"))
        pin = self.rewrite_receipt(receipt_path, receipt)
        with self.assertRaisesRegex(ValueError, "Symlink"):
            migration.import_package(
                package, self.base / "symlinked", now=self.now,
                expect_export_sha256=pin)
        self.assertFalse((self.base / "symlinked").exists())

    def test_import_rejects_malformed_mode_metadata(self):
        self.export()
        receipt_path = self.base / "package" / "export-receipt.json"
        receipt = json.loads(receipt_path.read_text())
        receipt["files"][0]["mode"] = "zzz"
        pin = self.rewrite_receipt(receipt_path, receipt)
        with self.assertRaisesRegex(ValueError, "mode"):
            migration.import_package(
                self.base / "package", self.base / "bad-mode", now=self.now,
                expect_export_sha256=pin)
        self.assertFalse((self.base / "bad-mode").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX mode semantics required")
    def test_import_rejects_world_readable_package_record(self):
        self.export()
        record = self.base / "package" / "root" / "window-0001" / "run.json"
        record.chmod(0o644)
        with self.assertRaises(ValueError):
            self.import_()
        self.assertFalse((self.base / "destination").exists())

    def test_export_detects_source_mutation_between_snapshots(self):
        original = migration._snapshot
        calls = {"count": 0}
        marker = self.fixture.root / "window-0002" / "run.json"

        def mutating(*args, **kwargs):
            result = original(*args, **kwargs)
            calls["count"] += 1
            if calls["count"] == 1:
                marker.write_bytes(marker.read_bytes() + b" ")
            return result

        with patch.object(migration, "_snapshot", side_effect=mutating):
            with self.assertRaisesRegex(ValueError, "Source tree changed"):
                self.export()
        self.assertFalse((self.base / "package").exists())

    def test_failed_export_discards_its_staging_without_final(self):
        original = migration._snapshot
        calls = {"count": 0}

        def failing(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] >= 2:
                raise ValueError("injected snapshot failure")
            return original(*args, **kwargs)

        with patch.object(migration, "_snapshot", side_effect=failing):
            with self.assertRaises(ValueError):
                self.export()
        self.assertFalse((self.base / "package").exists())
        self.assertEqual(list(self.base.glob(".package.staging-*")), [])

    def test_failed_import_discards_its_staging_without_destination(self):
        self.export()
        original = migration._copy_new
        calls = {"count": 0}

        def failing(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] >= 2:
                raise ValueError("injected copy failure")
            return original(*args, **kwargs)

        with patch.object(migration, "_copy_new", side_effect=failing):
            with self.assertRaises(ValueError):
                self.import_()
        self.assertFalse((self.base / "destination").exists())
        self.assertEqual(list(self.base.glob(".destination.staging-*")), [])

    def test_logical_digest_includes_sequence_types_and_triggers(self):
        def build(path, sequence, value=b"x", trigger=False):
            with closing(sqlite3.connect(path)) as db:
                with db:
                    db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, v)")
                    db.execute("INSERT INTO t(v) VALUES (?)", (value,))
                    db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='t'",
                               (sequence,))
                    if trigger:
                        db.execute("CREATE TRIGGER t_no_delete BEFORE DELETE ON t "
                                   "BEGIN SELECT RAISE(ABORT,'immutable'); END")
            with closing(sqlite3.connect(path)) as db:
                return migration.logical_digest(db)

        baseline = build(self.base / "a.sqlite", 2)
        self.assertNotEqual(baseline, build(self.base / "b.sqlite", 999))
        self.assertNotEqual(baseline, build(self.base / "c.sqlite", 2, value="x"))
        self.assertNotEqual(baseline, build(self.base / "d.sqlite", 2, trigger=True))

    def test_rebind_rejects_preexisting_receipt_before_mutation(self):
        self.export()
        self.import_()
        destination = self.base / "destination"
        final = destination / "root" / "binding-reconciliation.json"
        final.write_bytes(canonical({"schema": "bogus"}) + b"\n")
        before = migration.read_checkpoint(destination / "root" / "coordinator.sqlite")
        with self.assertRaisesRegex(ValueError, "Preexisting reconciliation evidence"):
            migration.rebind(destination, destination / "import-receipt.json",
                             "approval-A9", now=self.now)
        after = migration.read_checkpoint(destination / "root" / "coordinator.sqlite")
        self.assertEqual(before["raw"], after["raw"])
        self.assertEqual(after["reconciliations"], [])

    def test_rebind_crash_after_commit_is_recovered_by_reconcile(self):
        self.export()
        self.import_()
        destination = self.crash_after_commit()
        final = destination / "root" / "binding-reconciliation.json"
        pending = destination / "root" / "binding-reconciliation-pending.json"
        self.assertTrue(pending.exists())
        self.assertFalse(final.exists())
        applied = migration.read_checkpoint(destination / "root" / "coordinator.sqlite")
        self.assertEqual(len(applied["reconciliations"]), 1)
        applied_sha = hashlib.sha256(applied["raw"].encode("utf-8")).hexdigest()

        with self.assertRaisesRegex(ValueError, "Preexisting reconciliation evidence"):
            migration.rebind(destination, destination / "import-receipt.json",
                             "approval-A9", now=self.now + 1)
        with self.assertRaisesRegex(ValueError, "Pending binding reconciliation"):
            migration.verify_destination(destination)

        migration.reconcile(destination, now=self.now + 2)
        self.assertTrue(final.exists())
        self.assertFalse(pending.exists())
        after = migration.read_checkpoint(destination / "root" / "coordinator.sqlite")
        self.assertEqual(
            hashlib.sha256(after["raw"].encode("utf-8")).hexdigest(), applied_sha)
        self.assertEqual(len(after["reconciliations"]), 1)
        migration.verify_destination(destination, expect=self.fixture.expectation)

    def test_rebind_crash_before_commit_resumes_only_with_exact_approval(self):
        self.export()
        self.import_()
        destination = self.base / "destination"
        with patch.object(migration, "_apply_rebind",
                          side_effect=OSError("injected crash before commit")):
            with self.assertRaises(OSError):
                migration.rebind(destination, destination / "import-receipt.json",
                                 "approval-A9", now=self.now)
        pending = destination / "root" / "binding-reconciliation-pending.json"
        self.assertTrue(pending.exists())
        before = migration.read_checkpoint(destination / "root" / "coordinator.sqlite")
        self.assertEqual(before["reconciliations"], [])

        with self.assertRaisesRegex(ValueError, "Exact approval reference"):
            migration.reconcile(destination, now=self.now + 1)
        with self.assertRaisesRegex(ValueError, "Exact approval reference"):
            migration.reconcile(destination, now=self.now + 1,
                                approval_ref="another-approval")
        migration.reconcile(destination, now=self.now + 2,
                            approval_ref="approval-A9")
        after = migration.read_checkpoint(destination / "root" / "coordinator.sqlite")
        self.assertEqual(len(after["reconciliations"]), 1)
        migration.verify_destination(destination, expect=self.fixture.expectation)

    def test_abandoned_ledger_grammar_is_closed(self):
        good = (
            "abandoned-0004-1796941921/live/runs/pilot-e208cec9b90443db/ledger.sqlite",
            "root/abandoned-0004-1796941921/live/runs/pilot-e208cec9b90443db/ledger.sqlite",
            "archive/abandoned-0004-1796941921/live/runs/pilot-e208cec9b90443db/ledger.sqlite",
        )
        for path in good:
            with self.subTest(path=path):
                self.assertEqual(migration.target_mode(path, 0o640, posix=True),
                                 0o640)
        bad = (
            "root/evil/abandoned-0004-1/anything/ledger.sqlite",
            "root/window-0001/abandoned-0004-1/live/runs/pilot-a/ledger.sqlite",
            "evil/abandoned-0004-1/live/runs/pilot-a/ledger.sqlite",
            "abandoned-0004-1/ledger.sqlite",
            "abandoned-0004-1/live/runs/pilot-a/other.sqlite",
            "abandoned-0004-1/live/runs/x/ledger.sqlite",
            "root/abandoned-0004-1/live/runs/not-a-pilot/ledger.sqlite",
        )
        for path in bad:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    migration.target_mode(path, 0o640, posix=True)

    def test_tree_inventory_never_hashes_secret_pki(self):
        secret = self.fixture.root / "pki" / "server.key"
        write_record(secret, b"top-secret-value")
        called = []
        original = migration.sha256_file

        def recording(path):
            called.append(Path(path).resolve())
            return original(path)

        with patch.object(migration, "sha256_file", side_effect=recording):
            inventory = migration._tree_inventory(
                self.fixture.root, self.fixture.archive)
        self.assertNotIn(secret.resolve(), called)
        entry = inventory["root/pki/server.key"]
        self.assertEqual(entry["excluded"], "secret-or-pki")
        self.assertNotIn("sha256", entry)
        self.assertNotIn(hashlib.sha256(b"top-secret-value").hexdigest(),
                         json.dumps(inventory))

    def test_tree_inventory_fails_closed_before_reading_unknown_sensitive(self):
        unknown = self.fixture.root / "credentials.bak"
        unknown.write_bytes(b"unknown-sensitive-value")
        called = []
        original = migration.sha256_file

        def recording(path):
            called.append(Path(path).resolve())
            return original(path)

        with patch.object(migration, "sha256_file", side_effect=recording):
            with self.assertRaisesRegex(ValueError, "Unexpected durable file"):
                migration._tree_inventory(self.fixture.root, self.fixture.archive)
        self.assertNotIn(unknown.resolve(), called)

    def test_noncanonical_json_round_trips_verbatim(self):
        record = self.fixture.root / "window-0001" / "attempt-001.json"
        value = json.loads(record.read_text())
        raw = json.dumps(value, indent=1, sort_keys=False).encode("utf-8") + b"\n"
        record.write_bytes(raw)
        if os.name == "posix":
            os.chmod(record, 0o600)
        self.export()
        packaged = self.base / "package" / "root" / "window-0001" / "attempt-001.json"
        self.assertEqual(packaged.read_bytes(), raw)
        self.import_()
        copied = self.base / "destination" / "root" / "window-0001" / "attempt-001.json"
        self.assertEqual(copied.read_bytes(), raw)

    def test_nonfinite_json_numbers_rejected_before_publish(self):
        record = self.fixture.root / "window-0001" / "attempt-001.json"
        for raw in (b'{"a":1e999}', b'{"a":[-1e999]}', b'{"a":{"b":1e999}}'):
            with self.subTest(raw=raw):
                record.write_bytes(raw)
                if os.name == "posix":
                    os.chmod(record, 0o600)
                with self.assertRaises(ValueError):
                    self.export()
                self.assertFalse((self.base / "package").exists())
                self.assertEqual(record.read_bytes(), raw)

    def test_duplicate_json_keys_fail_before_publish(self):
        record = self.fixture.root / "window-0001" / "attempt-001.json"
        record.write_bytes(b'{"run":"a","run":"b"}')
        if os.name == "posix":
            os.chmod(record, 0o600)
        with self.assertRaises(ValueError):
            self.export()
        self.assertFalse((self.base / "package").exists())

    def test_export_detects_mutation_during_inspect_source(self):
        original = migration.inspect_source
        marker = self.fixture.root / "window-0001" / "attempt-002.json"
        calls = {"count": 0}

        def mutating(*args, **kwargs):
            result = original(*args, **kwargs)
            if calls["count"] == 0:
                marker.write_bytes(marker.read_bytes() + b" ")
            calls["count"] += 1
            return result

        with patch.object(migration, "inspect_source", side_effect=mutating):
            with self.assertRaisesRegex(ValueError, "Source tree changed"):
                self.export()
        self.assertFalse((self.base / "package").exists())

    def test_safe_relpath_rejects_windows_aliases(self):
        for path in ("root/a*b", "root/a?b", 'root/a"b', "root/a<b",
                     "root/a>b", "root/a|b", " root/a", "root/a "):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    migration._safe_relpath(path)
        self.assertEqual(migration._safe_relpath("root/window-0001/run.json"),
                         "root/window-0001/run.json")

    def test_operation_lock_is_exclusive(self):
        lock = self.base / "exclusive.lock"
        with migration._operation_lock(lock):
            with self.assertRaisesRegex(ValueError, "already in progress"):
                with migration._operation_lock(lock):
                    pass

    def test_operation_lock_rejects_hardlink_without_touching_target(self):
        outside = self.base / "outside.lock"
        outside.write_bytes(b"outside-content")
        hard = self.base / "hard.lock"
        os.link(outside, hard)
        with self.assertRaises(ValueError):
            with migration._operation_lock(hard):
                pass
        self.assertEqual(outside.read_bytes(), b"outside-content")

    def test_operation_lock_does_not_truncate_valid_preexisting(self):
        lock = self.base / "valid.lock"
        lock.write_bytes(b"keep-me")
        if os.name == "posix":
            os.chmod(lock, 0o600)
        with migration._operation_lock(lock):
            pass
        self.assertEqual(lock.read_bytes(), b"keep-me")

    def test_operation_lock_rejects_symlink_without_touching_target(self):
        outside = self.base / "outside-link-target"
        outside.write_bytes(b"outside-content")
        link = self.base / "link.lock"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not available")
        with self.assertRaises(ValueError):
            with migration._operation_lock(link):
                pass
        self.assertEqual(outside.read_bytes(), b"outside-content")

    @unittest.skipUnless(os.name == "posix", "POSIX mode semantics required")
    def test_operation_lock_rejects_posix_metadata_and_fifo(self):
        wrong = self.base / "wrong.lock"
        wrong.write_bytes(b"wrong-mode")
        os.chmod(wrong, 0o666)
        with self.assertRaises(ValueError):
            with migration._operation_lock(wrong):
                pass
        self.assertEqual(wrong.read_bytes(), b"wrong-mode")
        fifo = self.base / "fifo.lock"
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            with migration._operation_lock(fifo):
                pass

    @unittest.skipUnless(os.name == "posix", "POSIX ancestor semantics required")
    def test_operation_lock_rejects_writable_ancestor_before_open(self):
        unsafe = self.base / "unsafe-ancestor"
        unsafe.mkdir()
        os.chmod(unsafe, 0o777)
        with self.assertRaisesRegex(ValueError, "Writable-by-others"):
            migration._trusted_parent(unsafe)
        with self.assertRaisesRegex(ValueError, "Writable-by-others"):
            with migration._operation_lock(unsafe / "x.lock"):
                pass
        self.assertFalse((unsafe / "x.lock").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX ancestor semantics required")
    def test_root_sticky_ancestor_allowed_but_nonroot_sticky_rejected(self):
        sticky = self.base / "sticky-ancestor"
        sticky.mkdir()
        os.chmod(sticky, 0o1777)
        if os.getuid() == 0:
            self.assertEqual(migration._trusted_parent(sticky), sticky)
            with migration._operation_lock(sticky / "x.lock"):
                pass
        else:
            with self.assertRaisesRegex(ValueError, "Writable-by-others"):
                migration._trusted_parent(sticky)

    @unittest.skipUnless(os.name == "posix", "POSIX ancestor semantics required")
    def test_root_owned_non_sticky_ancestor_modes(self):
        for mode in (0o775, 0o777):
            unsafe = self.base / f"unsafe-{mode:04o}"
            unsafe.mkdir()
            os.chmod(unsafe, mode)
            with self.assertRaisesRegex(ValueError, "Writable-by-others"):
                migration._trusted_parent(unsafe)
        for mode in (0o755, 0o700):
            safe = self.base / f"safe-{mode:04o}"
            safe.mkdir()
            os.chmod(safe, mode)
            self.assertEqual(migration._trusted_parent(safe), safe)

    @unittest.skipUnless(os.name == "posix", "POSIX ancestor semantics required")
    def test_unsafe_ancestor_blocks_before_output_staging(self):
        unsafe = self.base / "unsafe-output"
        unsafe.mkdir()
        os.chmod(unsafe, 0o777)
        target = unsafe / "package"
        with self.assertRaisesRegex(ValueError, "Writable-by-others"):
            migration.export_package(
                self.fixture.root, self.fixture.archive, target,
                now=self.now, expect=self.fixture.expectation)
        self.assertFalse(target.exists())
        self.assertEqual(list(unsafe.glob(".package.staging-*")), [])

    def test_operation_lock_rejects_symlink_ancestor(self):
        real = self.base / "real-parent"
        real.mkdir()
        linked = self.base / "linked-parent"
        try:
            os.symlink(real, linked, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not available")
        with self.assertRaisesRegex(ValueError, "Symlink ancestor"):
            with migration._operation_lock(linked / "x.lock"):
                pass

    @unittest.skipUnless(os.name == "posix", "POSIX mode semantics required")
    def test_staging_requires_private_parent(self):
        shared = self.base / "shared"
        shared.mkdir()
        os.chmod(shared, 0o755)
        with self.assertRaisesRegex(ValueError, "Private directory"):
            migration._staging_directory(shared / "final")

    def test_publish_directory_refuses_existing_final(self):
        staging = self.base / "staging"
        final = self.base / "final"
        staging.mkdir()
        final.mkdir()
        with self.assertRaisesRegex(ValueError, "appeared"):
            migration._publish_directory(staging, final)

    def test_reconcile_refuses_inconsistent_state_without_rollback(self):
        self.export()
        self.import_()
        destination = self.crash_after_commit()
        coordinator = destination / "root" / "coordinator.sqlite"
        with closing(sqlite3.connect(coordinator)) as db:
            with db:
                payload = json.loads(db.execute(
                    "SELECT payload FROM ledger WHERE sk='CENSUS'").fetchone()[0])
                payload["unique_products"] = 129
                db.execute("UPDATE ledger SET payload=? WHERE sk='CENSUS'",
                           (canonical(payload).decode(),))
        with self.assertRaisesRegex(ValueError, "no blind retry"):
            migration.reconcile(destination, now=self.now + 3)
        checkpoint = migration.read_checkpoint(coordinator)
        self.assertEqual(len(checkpoint["reconciliations"]), 1)
        self.assertEqual(checkpoint["state"]["archive"],
                         str((destination / "archive" / "bridge.sqlite").resolve()))


if __name__ == "__main__":
    unittest.main()
