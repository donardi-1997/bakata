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
            raw = f"window-{number}-page-{page}".encode()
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
        return migration.export_package(
            self.fixture.root, self.fixture.archive, self.base / name,
            now=self.now, expect=self.fixture.expectation)

    def import_(self, name="destination"):
        if not (self.base / "package").exists():
            self.export()
        return migration.import_package(
            self.base / "package", self.base / name, now=self.now + 10)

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
        with self.assertRaisesRegex(ValueError, "not rebound"):
            migration.verify_destination(self.base / "destination")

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
        with self.assertRaisesRegex(ValueError, "already reconciled"):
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
        with self.assertRaisesRegex(ValueError, "Fresh empty output directory"):
            migration.import_package(self.base / "package", occupied, now=self.now)
        coordinator = self.base / "package" / "root" / "coordinator.sqlite"
        coordinator.write_bytes(coordinator.read_bytes() + b"tamper")
        with self.assertRaisesRegex(ValueError, "Package file changed"):
            migration.import_package(self.base / "package", self.base / "destination",
                                     now=self.now)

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
        self.import_()
        receipt = self.base / "destination" / "import-receipt.json"
        migration.rebind(self.base / "destination", receipt, "approval-A9", now=self.now)
        destination = self.base / "destination"
        checkpoint = migration.read_checkpoint(
            destination / "root" / "coordinator.sqlite")
        self.assertIsNotNone(checkpoint["state"]["retry_hold"])
        self.assertEqual(list(destination.rglob("retry-hold-cleared-*.json")), [])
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

    def test_mode_policy_keeps_ledger_group_read_only(self):
        self.assertEqual(migration.target_mode(
            "live/runs/x/ledger.sqlite", 0o640, posix=True), 0o640)
        self.assertEqual(migration.target_mode(
            "live/runs/x/ledger.sqlite", 0o640, posix=False), 0o640)
        with self.assertRaises(ValueError):
            migration.target_mode("coordinator.sqlite", 0o640, posix=True)
        with self.assertRaises(ValueError):
            migration.target_mode("live/runs/x/ledger.sqlite", 0o666, posix=True)
        with self.assertRaises(ValueError):
            migration.target_mode("live/runs/x/ledger.sqlite", 0o650, posix=True)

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


if __name__ == "__main__":
    unittest.main()
