from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from intelligence.catalog_census_coordinator import (
    adopt_pilot, initialize, materialize_window, read_policy,
    reconcile_active, snapshot, status, tick,
)
from intelligence.dropify_bridge import BridgeArchive
from intelligence.dropify_capture import policy
from intelligence.research_live_pilot import PilotLedger, run
from intelligence.storage import encode
from test_research_live_pilot import LivePilotTests


class OfflineRuntime:
    """The real durable runtime/archive contracts; only transport/panel are fake."""
    def __init__(self, *, terminal=False, publish_error=False):
        self.now = LivePilotTests.now = 1795748400
        self.now = 1795748600
        self.executions = 0
        self.pages = []
        self.terminal = terminal
        self.publish_error = publish_error
        self.published = {}

    def raw(self, scope):
        count = 3 if self.terminal else 10
        return LivePilotTests.raw(self.as_fixture(), scope, count=count)

    def as_fixture(self):
        return self

    def execute(self, *, root, claim, archive, policy_path):
        self.executions += 1
        self.archive = archive
        assert read_policy(policy_path, now=self.now)["approved"] is True
        directory = Path(root)/claim["directory"]
        directory.mkdir(mode=0o700)
        with closing(PilotLedger(claim["predecessor_ledger"])) as predecessor:
            ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                           now=self.now, predecessor=predecessor)
        with closing(ledger):
            with closing(sqlite3.connect(archive)) as db:
                db.execute("PRAGMA synchronous=FULL")
                result = run(ledger, BridgeArchive(db), lambda scope, timeout:
                    self.raw(scope), clock=lambda: self.now, sleep=self.sleep)
            hashes = []
            for page in result["pages"]:
                assert page["page"] not in self.pages
                self.pages.append(page["page"])
                hashes.append(page["sha256"])
            materialize_window(directory, ledger)
        (directory/"runtime-receipt.json").write_text(json.dumps({
            "pilot_ledger": str(directory/"ledger.sqlite"),
            "reader_state": "reader-disabled-verified", "egress_closed": True}))
        if self.publish_error:
            raise RuntimeError("offline publication")
    def sleep(self, seconds):
        self.now += seconds

    def publish(self, directory, hashes):
        total = 0
        for path in sorted(Path(directory).glob("page-*.json")):
            data = json.loads(path.read_bytes())
            assert hashlib.sha256(path.read_bytes()).hexdigest() in hashes
            for product in data["rows"]:
                self.published[product["external_id"]] = (data["captured_at"], product)
                total += 1
        return {"state": "intelligence-verified", "page_hashes": hashes, "products": total}

    def verify_publication(self, directory, hashes):
        # Read back seed observations too, as the real publication adapter must.
        with closing(sqlite3.connect(self.archive)) as db:
            for ident, at, payload in db.execute("SELECT id,at,payload FROM observations"):
                self.published[ident] = (at, json.loads(payload))
        return self.publish(directory, hashes)


class FailingRuntime(OfflineRuntime):
    """Fails before writing runtime-receipt.json, as a disabled identity does."""
    def execute(self, *, root, claim, archive, policy_path):
        self.executions += 1
        directory = Path(root)/claim["directory"]
        directory.mkdir(mode=0o700, exist_ok=True)
        manifest = directory/"run.json"
        manifest.write_bytes(encode(claim["plan"]).encode())
        manifest.chmod(0o600)
        with closing(PilotLedger(claim["predecessor_ledger"])) as predecessor:
            ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                            now=self.now, predecessor=predecessor)
        ledger.close()
        raise RuntimeError("controller identity unavailable")


class PreDirectoryRuntime(OfflineRuntime):
    """Fails before creating the window directory, as an early admission does."""
    def execute(self, *, root, claim, archive, policy_path):
        self.executions += 1
        raise RuntimeError("controller identity unavailable")


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.archive = self.base/"bridge.sqlite"
        self.now = 1795748400
        self.root = self.base/"coordinator"
        self.root.mkdir(mode=0o700)
        with closing(sqlite3.connect(self.archive)) as db:
            archive = BridgeArchive(db)
            with closing(PilotLedger.initialize(self.base/"seed.sqlite",
                    policy("pilot-seed", "1", 1, 3, self.now+600, "ci", "a"*64),
                    now=self.now)) as seed:
                fixture = LivePilotTests(methodName="test_partial_stop_archive_and_no_replay")
                fixture.now = self.now
                run(seed, archive, lambda scope, timeout: fixture.raw(scope),
                    clock=lambda: fixture.now, sleep=fixture.sleep)
        self.now = fixture.now
        self.archive.chmod(0o600)
        initialize(self.root, name="catalog-ci", archive=self.archive, now=self.now)
        adopt_pilot(self.root, self.base/"seed.sqlite", now=self.now)
        self.policy = self.base/"approved.json"
        self.write_policy(total=23)

    def write_policy(self, *, total, pages=10, mode=None, goal=None):
        data = {"schema": "bakata-real-census-policy-v1", "approved": True,
                "store": "1", "interval_seconds": 21600, "pages_per_window": pages,
                "max_requests_per_day": min(40, total), "total_request_budget": total,
                "max_catalog_page": 2000, "valid_until": self.now+180000,
                "approval_ref": "offline-owner-approval"}
        if mode is not None:
            data = {**data, "schema": "bakata-real-census-policy-v2", "mode": mode,
                    "goal_unique_products": goal,
                    "interval_seconds": 300 if mode == "initial" else 21600,
                    "max_requests_per_day": min(10, total) if mode == "initial" else min(40, total)}

        self.policy.write_text(json.dumps(data))
        self.policy.chmod(0o600)
        if __import__("os").geteuid() != 0:
            # Exercise the root-only production rule without chown or SDK I/O.
            info = self.policy.lstat()
            from types import SimpleNamespace
            fake = SimpleNamespace(st_uid=0, st_nlink=1, st_mode=info.st_mode, st_size=info.st_size)
            original = Path.lstat
            self.policy_metadata = patch.object(Path, "lstat",
                lambda path: fake if path == self.policy else original(path))
            self.policy_metadata.start()
            self.addCleanup(self.policy_metadata.stop)

    def test_checkpoint_budget_archive_history_and_idempotent_recovery(self):
        first = OfflineRuntime(terminal=True)
        result = tick(self.root, policy_path=self.policy, now=1795748600,
                      adapter=first, clock=lambda: first.now)
        self.assertEqual((result["tick_state"], result["pages_completed"],
                          result["unique_products"], result["next_page"]), ("window-reconciled", 4, 33, None))
        # Ten calls were reserved but only the terminal one was charged.
        self.assertEqual(result["budget_charged"], 4)
        self.assertEqual(result["last_history"]["new"], 3)
        self.assertEqual(result["traversal" if "traversal" in result else "state"], "terminal-page-observed")
        self.assertFalse(result["coverage_verified"])
        self.assertEqual(first.executions, 1)
        self.assertEqual(tick(self.root, policy_path=self.policy, now=1795748600,
                              adapter=first, clock=lambda: first.now)["tick_state"], "terminal-page-observed")
        with closing(sqlite3.connect(self.archive)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT COUNT(DISTINCT id) FROM observations").fetchone()[0], 33)
        # No total was invented and no second terminal/page request occurred.
        self.assertEqual(first.pages, [4])
        self.assertIsNone(result["next_due"])

    def test_uses_exact_closed_predecessor_without_replaying_any_page(self):
        first = OfflineRuntime()
        tick(self.root, policy_path=self.policy, now=1795748600,
             adapter=first, clock=lambda: first.now)
        second = OfflineRuntime()
        second.now = first.now+21600
        result = tick(self.root, policy_path=self.policy, now=second.now,
                      adapter=second, clock=lambda: second.now)
        self.assertEqual((result["pages_completed"], result["next_page"],
                          result["unique_products"], result["budget_charged"]), (23, 24, 230, 23))
        self.assertEqual(first.pages, list(range(4, 14)))
        self.assertEqual(second.pages, list(range(14, 24)))
        self.assertEqual(tick(self.root, policy_path=self.policy, now=second.now,
                              adapter=second, clock=lambda: second.now)["tick_state"], "not-due")

    def test_missing_admin_request_does_not_charge_or_reserve(self):
        self.write_policy(total=13, mode="initial", goal=40)
        runtime = OfflineRuntime()
        before = status(self.root, now=1795748600)
        gate = lambda policy, now: False
        result = tick(self.root, policy_path=self.policy, now=1795748600,
                      adapter=runtime, request_check=gate, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "awaiting-admin-request")
        self.assertEqual(runtime.executions, 0)
        after = status(self.root, now=1795748600)
        self.assertEqual(after["budget_charged"], before["budget_charged"])
        self.assertIsNone(after["active"])
        result = tick(self.root, policy_path=self.policy, now=1795748600,
                      adapter=runtime, request_check=lambda policy, now: True,
                      clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(runtime.executions, 1)

    def test_capacity_denial_preserves_checkpoint_and_reservation_budget(self):
        from intelligence.catalog_census_coordinator import ledger, window_key
        runtime = OfflineRuntime(terminal=True)
        before = status(self.root, now=1795748600)
        archive_before = self.archive.read_bytes()
        files_before = sorted(p.name for p in self.root.iterdir())
        with patch.object(runtime, "pre_reservation_capacity", create=True, return_value=False) as gate:
            for _ in range(2):
                result = tick(self.root, policy_path=self.policy, now=1795748600,
                              adapter=runtime, clock=lambda: runtime.now)
                self.assertEqual(result["tick_state"], "awaiting-memory-capacity")
                self.assertFalse(result["reader_activated"])
            self.assertEqual(gate.call_count, 2)
        self.assertEqual(runtime.executions, 0)
        self.assertEqual(status(self.root, now=1795748600), before)
        self.assertEqual(self.archive.read_bytes(), archive_before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), files_before)
        with ledger(self.root) as receipts:
            self.assertIsNone(receipts._read(window_key(2)))
        with patch.object(runtime, "pre_reservation_capacity", create=True, return_value=None):
            with self.assertRaisesRegex(ValueError, "Unexpected capacity admission"):
                tick(self.root, policy_path=self.policy, now=1795748600, adapter=runtime)
        self.assertEqual(status(self.root, now=1795748600), before)
        with patch.object(runtime, "pre_reservation_capacity", create=True, return_value=True):
            result = tick(self.root, policy_path=self.policy, now=1795748600,
                          adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(runtime.pages, [4])
        self.assertEqual(result["budget_charged"], 4)

    def test_initial_five_minute_mode_stops_at_authorized_product_goal(self):
        self.write_policy(total=13, mode="initial", goal=40)
        runtime = OfflineRuntime()
        result = tick(self.root, policy_path=self.policy, now=1795748600,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(result["unique_products"], 40)
        self.assertIsNone(result["next_due"])
        self.assertTrue(result["goal_reached"])
        self.assertEqual(result["budget_charged"], 4)
        self.assertEqual(tick(self.root, policy_path=self.policy, now=runtime.now+300,
                              adapter=runtime, clock=lambda: runtime.now)["tick_state"], "goal-reached")
        self.assertEqual(runtime.executions, 1)
        for bad in ({"interval_seconds": 299}, {"pages_per_window": 9}, {"goal_unique_products": None}):
            data = json.loads(self.policy.read_text())
            data.update(bad)
            self.policy.write_text(json.dumps(data))
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                read_policy(self.policy, now=runtime.now)

    def test_unresolved_publication_retains_charge_and_never_reexecutes(self):
        runtime = OfflineRuntime()
        runtime.publish_error = True
        with self.assertRaisesRegex(RuntimeError, "offline publication"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=1795748600)
        self.assertEqual(claim["state"], "incomplete")
        self.assertEqual(claim["budget_charged"], 13)
        self.assertEqual(claim["active"]["reserved"], 10)
        self.assertEqual(claim["errors"], 1)
        self.assertEqual(tick(self.root, policy_path=self.policy, now=1795748600,
                              adapter=runtime, clock=lambda: runtime.now)["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.executions, 1)
        runtime.publish_error = False
        result = reconcile_active(self.root, adapter=runtime, now=1795749000)
        self.assertEqual((result["budget_charged"], result["next_page"],
                          result["pages_completed"]), (13, 14, 13))
        self.assertEqual(runtime.executions, 1)
        self.assertEqual(runtime.pages, list(range(4, 14)))

    def test_budget_stops_before_runtime_and_policy_drift_never_resets_charges(self):
        self.write_policy(total=3, pages=3)
        runtime = OfflineRuntime()
        result = tick(self.root, policy_path=self.policy, now=1795748600,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "authorization-budget-or-deadline-limit")
        self.assertEqual(runtime.executions, 0)
        self.assertEqual(result["budget_charged"], 3)

    def test_default_publisher_is_release_relative(self):
        from intelligence import catalog_census_runtime as runtime
        root = next((parent for parent in Path(runtime.__file__).resolve().parents
                     if (parent/"infra/research-worker").is_dir()), None)
        if root is None:
            self.skipTest("release layout not present")
        self.assertEqual(runtime.PUBLISHER,
                         root/"infra/research-worker/catalog-census-publication.php")
        self.assertTrue(runtime.PUBLISHER.is_file())

    def test_pre_receipt_failure_retains_claim_and_never_reissues(self):
        before = status(self.root, now=1795748600)
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=1795748600)
        self.assertIsNotNone(claim["active"])
        self.assertEqual(claim["errors"], before["errors"]+1)
        self.assertEqual(claim["budget_charged"],
                         before["budget_charged"]+claim["active"]["reserved"])
        self.assertEqual((claim["next_page"], claim["unique_products"]),
                         (before["next_page"], before["unique_products"]))
        self.assertEqual(claim["windows"], before["windows"])
        again = tick(self.root, policy_path=self.policy, now=1795748600,
                     adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(again["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.executions, 1)
        # No receipt exists, so reconciliation must fail closed without
        # releasing budget or changing the claim.
        with self.assertRaises(ValueError):
            reconcile_active(self.root, adapter=runtime, now=1795748600)
        final = status(self.root, now=1795748600)
        self.assertEqual((final["active"], final["budget_charged"]),
                         (claim["active"], claim["budget_charged"]))

    def test_pre_receipt_failure_retains_claim_and_never_reissues(self):
        before = status(self.root, now=1795748600)
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=1795748600)
        self.assertIsNotNone(claim["active"])
        self.assertEqual(claim["errors"], before["errors"]+1)
        self.assertEqual(claim["budget_charged"],
                         before["budget_charged"]+claim["active"]["reserved"])
        self.assertEqual((claim["next_page"], claim["unique_products"]),
                         (before["next_page"], before["unique_products"]))
        again = tick(self.root, policy_path=self.policy, now=1795748600,
                     adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(again["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.executions, 1)
        with self.assertRaises(ValueError):
            reconcile_active(self.root, adapter=runtime, now=1795748600)
        final = status(self.root, now=1795748600)
        self.assertEqual((final["active"], final["budget_charged"]),
                         (claim["active"], claim["budget_charged"]))

    def test_pre_receipt_failure_can_be_abandoned_conservatively(self):
        from intelligence.catalog_census_coordinator import abandon_active
        before = status(self.root, now=1795748600)
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=1795748600)
        result = abandon_active(self.root, now=1795748600,
                                stop_verifier=lambda directory: True)
        self.assertEqual(result["state"], "ABANDONED_BEFORE_PROVIDER")
        after = status(self.root, now=1795748600)
        self.assertIsNone(after["active"])
        self.assertEqual(after["budget_charged"], claim["budget_charged"])
        self.assertEqual((after["next_page"], after["unique_products"]),
                         (before["next_page"], before["unique_products"]))
        self.assertIsNotNone(after["retry_hold"])
        self.assertTrue(result["evidence_directory"].startswith("abandoned-"))
        self.assertFalse(result["evidence_directory"].startswith("window-"))
        receipt = json.loads((self.root/result["evidence_directory"]/"abandoned.json").read_text())
        self.assertFalse(receipt["receipt_fabricated"])
        self.assertEqual((receipt["budget_policy"], receipt["refunded_minor"]),
                         ("conservative", 0))
        self.assertEqual(receipt["provider_calls"], 0)
        with self.assertRaises(ValueError):
            abandon_active(self.root, now=1795748600, stop_verifier=lambda directory: True)
        parked = tick(self.root, policy_path=self.policy, now=1795748600,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(parked["tick_state"], "retry-parked")
        self.assertEqual(runtime.executions, 1)
        from intelligence.catalog_census_coordinator import ledger, window_key
        with ledger(self.root) as r:
            record = r._read(window_key(2))
        self.assertEqual((record["state"], record["run"], record["pages"]),
                         ("abandoned", claim["active"]["plan"]["run"], 0))

    def test_abandon_without_window_directory(self):
        from intelligence.catalog_census_coordinator import abandon_active, clear_retry_hold
        runtime = PreDirectoryRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=1795748600)
        self.assertIsNotNone(claim["active"])
        self.assertFalse((self.root/claim["active"]["directory"]).exists())
        result = abandon_active(self.root, now=1795748600,
                                stop_verifier=lambda directory: True)
        self.assertIsNone(result["evidence_directory"])
        after = status(self.root, now=1795748600)
        self.assertIsNone(after["active"])
        self.assertEqual(after["budget_charged"], claim["budget_charged"])
        self.assertEqual((after["next_page"], after["unique_products"]),
                         (claim["next_page"], claim["unique_products"]))
        clear_retry_hold(self.root, now=1795748600, approval_ref="owner-retry-20261210")
        successor = OfflineRuntime()
        successor.now = runtime.now+300
        self.assertEqual(tick(self.root, policy_path=self.policy, now=successor.now,
            adapter=successor, clock=lambda: successor.now)["tick_state"], "window-reconciled")

    def test_abandoned_window_allows_next_reservation(self):
        from intelligence.catalog_census_coordinator import abandon_active, clear_retry_hold
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        abandon_active(self.root, now=1795748600, stop_verifier=lambda directory: True)
        clear_retry_hold(self.root, now=1795748600, approval_ref="owner-retry-20261210")
        successor = OfflineRuntime()
        successor.now = runtime.now+300
        result = tick(self.root, policy_path=self.policy, now=successor.now,
                      adapter=successor, clock=lambda: successor.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(result["windows"], 2)
        self.assertIsNone(result["active"])

    def test_legacy_abandoned_receipt_is_repaired(self):
        from intelligence.catalog_census_coordinator import (KEY, clear_retry_hold,
            ledger, repair_abandoned_window, window_key)
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=1795748600)["active"]
        directory = self.root/claim["directory"]
        with ledger(self.root) as r:
            state = r._read(KEY)
            r._txn(r._put(KEY, state, dict(state, active=None,
                retry_hold={"reason": "aborted-before-provider", "at": 1795748600})))
        receipt = {"schema": "bakata-census-claim-abort-v1",
                   "state": "aborted-before-provider", "run": claim["plan"]["run"],
                   "first": claim["plan"]["first"], "last": claim["plan"]["last"],
                   "reserved": claim["reserved"], "refunded_minor": 0,
                   "budget_policy": "conservative", "budget_charged_before": 23,
                   "budget_charged_after": 23, "checkpoint": {}, "preconditions": {},
                   "provider_calls": 0, "receipt_fabricated": False, "aborted_at": 1795748600}
        (directory/"abandoned.json").write_bytes(encode(receipt).encode())
        with self.assertRaises(ValueError):
            repair_abandoned_window(self.root, number=2, now=1795748600, approval_ref="bad ref")
        result = repair_abandoned_window(self.root, number=2, now=1795748600,
                                         approval_ref="owner-repair-20261210")
        self.assertEqual(result["state"], "ABANDONED_WINDOW_REPAIRED")
        self.assertFalse(directory.exists())
        self.assertTrue((self.root/result["evidence_directory"]/"abandoned-repair.json").is_file())
        with ledger(self.root) as r:
            self.assertEqual(r._read(window_key(2))["state"], "abandoned")
        clear_retry_hold(self.root, now=1795748600, approval_ref="owner-retry-20261210")
        successor = OfflineRuntime()
        successor.now = runtime.now+300
        self.assertEqual(tick(self.root, policy_path=self.policy, now=successor.now,
            adapter=successor, clock=lambda: successor.now)["tick_state"], "window-reconciled")

    def test_retry_hold_requires_explicit_clear(self):
        from intelligence.catalog_census_coordinator import abandon_active, clear_retry_hold
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        abandon_active(self.root, now=1795748600, stop_verifier=lambda directory: True)
        before = status(self.root, now=1795748600)
        self.assertIsNotNone(before["retry_hold"])
        with self.assertRaises(ValueError):
            clear_retry_hold(self.root, now=1795748600, approval_ref="bad ref")
        result = clear_retry_hold(self.root, now=1795748600,
                                  approval_ref="owner-go-2026-12-10")
        self.assertEqual(result["state"], "RETRY_HOLD_CLEARED")
        self.assertTrue((self.root/"retry-hold-cleared-1795748600.json").is_file())
        after = status(self.root, now=1795748600)
        self.assertIsNone(after["retry_hold"])
        self.assertEqual((after["budget_charged"], after["next_page"], after["unique_products"]),
                         (before["budget_charged"], before["next_page"], before["unique_products"]))
        with self.assertRaises(ValueError):
            clear_retry_hold(self.root, now=1795748600, approval_ref="owner-go-2026-12-10")

    def test_snapshot_reports_durable_progress_without_inventing_totals(self):
        runtime = OfflineRuntime()
        tick(self.root, policy_path=self.policy, now=1795748600,
             adapter=runtime, clock=lambda: runtime.now)
        result = snapshot(self.root, now=runtime.now)
        self.assertEqual(result["schema"], "bakata-catalog-capture-status-v1")
        self.assertIsNone(result["source_sha"])
        capture = result["capture"]
        self.assertEqual((capture["discovered"], capture["captured_pages"],
                          capture["captured_observations"], capture["new"]),
                         (130, 13, 130, 100))
        self.assertEqual((capture["updated"], capture["unchanged"], capture["duplicates"],
                          capture["repeated_observations"]), (0, 0, 0, 0))
        self.assertIsInstance(capture["stock_unknown"], int)
        self.assertEqual(capture["pending_reference"], 9999-130)
        self.assertEqual((capture["failed_windows"], capture["uncertain_windows"]), (0, 0))
        self.assertEqual(capture["next_page"], 14)
        self.assertGreater(capture["speed_products_per_hour"], 0)
        self.assertGreater(capture["eta_seconds"], 0)
        self.assertEqual(capture["eta_basis"], "reference")
        self.assertFalse(capture["coverage_verified"])
        self.assertFalse(capture["provider_total_verified"])
        self.assertEqual([entry["window"] for entry in result["history"]], [1, 2])
        self.assertIsNone(result["history"][0]["products"])
        self.assertEqual(result["history"][1]["products"], 100)
        self.assertEqual(result["components"], {
            "reader": "disabled-verified",
            "aws": {"sts": "verified", "rolesanywhere": "verified",
                    "scheduler": "verified", "secretsmanager": "unknown"}})

    def test_pause_cancel_and_invalid_control_never_reserve_or_charge(self):
        runtime = OfflineRuntime()
        before = status(self.root, now=1795748600)
        for control, expected in (("pause", "paused"), ("cancel", "cancelled")):
            result = tick(self.root, policy_path=self.policy, now=1795748600,
                          adapter=runtime, control_check=lambda now, c=control: c,
                          clock=lambda: runtime.now)
            self.assertEqual(result["tick_state"], expected)
            self.assertEqual(runtime.executions, 0)
            self.assertEqual(status(self.root, now=1795748600)["budget_charged"],
                             before["budget_charged"])
        with self.assertRaisesRegex(ValueError, "capture control"):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, control_check=lambda now: "resume",
                 clock=lambda: runtime.now)
        self.assertEqual(runtime.executions, 0)



class AdminRequestTests(unittest.TestCase):
    def test_bound_request_and_expiry(self):
        from intelligence.catalog_census_runtime import valid_admin_request
        now=1795748600
        request=dict(schema="bakata-catalog-census-request-v1",request_id="catalog-"+"a"*32,
                     operator_id=1,requested_at=now,expires_at=now+604800)
        policy=dict(approval_ref=request["request_id"],valid_until=now+3600)
        self.assertTrue(valid_admin_request(request,policy,now))
        self.assertFalse(valid_admin_request(None,policy,now))
        self.assertFalse(valid_admin_request(request,dict(policy,approval_ref="other"),now))
        self.assertFalse(valid_admin_request(request,dict(policy,valid_until=now+604801),now))
        self.assertFalse(valid_admin_request(dict(request,operator_id=True),policy,now))
        self.assertFalse(valid_admin_request(dict(request,command="anything"),policy,now))
        self.assertFalse(valid_admin_request(request,policy,now+604800))

    def test_unavailable_transport_fails_closed(self):
        from intelligence.catalog_census_runtime import require_admin_request
        with patch("intelligence.catalog_census_runtime.subprocess.run",side_effect=OSError):
            self.assertFalse(require_admin_request({"mode":"initial"},1795748600))
        with patch("intelligence.catalog_census_runtime.subprocess.run") as process:
            self.assertTrue(require_admin_request({"mode":"maintenance"},1795748600))
            process.assert_not_called()


class WordpressDiscoveryTests(unittest.TestCase):
    ROOT = Path("/srv/bakata/releases/3899853-ba9677ab")

    def mounts(self, ident, *, source=None, rw=False, kind="bind",
               destination="/var/www/html/wp-content/plugins/bakata-core"):
        return {ident: [{"Type": kind,
                         "Source": source or str(self.ROOT/"wp-content/plugins/bakata-core"),
                         "Destination": destination, "RW": rw}]}

    def test_unique_read_only_runtime_mount_selected(self):
        from intelligence.catalog_census_runtime import select_wordpress_container
        expected = "a"*64
        inventory = {**self.mounts("other",
                        source="/var/www/html/wp-content/plugins/commercial"),
                     **self.mounts(expected)}
        self.assertEqual(select_wordpress_container(inventory, self.ROOT), expected)

    def test_ambiguous_or_wrong_mounts_rejected(self):
        from intelligence.catalog_census_runtime import select_wordpress_container
        for inventory in ({}, self.mounts("a", rw=True),
                          self.mounts("a", destination="/var/www/html/wp-content/themes/bakata"),
                          self.mounts("a", kind="volume"),
                          self.mounts("a", source="/srv/bakata/releases/other/wp-content/plugins/bakata-core"),
                          {**self.mounts("a"), **self.mounts("b")}):
            with self.subTest(inventory=inventory), self.assertRaises(ValueError):
                select_wordpress_container(inventory, self.ROOT)
        with self.assertRaises(ValueError):
            select_wordpress_container(self.mounts("a"), Path("relative"))

    def test_wordpress_container_uses_docker_inventory(self):
        from types import SimpleNamespace
        from intelligence import catalog_census_runtime as runtime
        release = str(self.ROOT)
        manifest = release + "/runtime-manifest.json"
        def fake(command, **kwargs):
            if "ps" in command:
                return SimpleNamespace(stdout=b"aaa\nbbb\n", returncode=0)
            if "inspect" in command:
                ident = command[-1]
                mounts = ([{"Type": "bind",
                            "Source": release + "/wp-content/plugins/bakata-core",
                            "Destination": "/var/www/html/wp-content/plugins/bakata-core",
                            "RW": False}] if ident == "aaa" else [])
                return SimpleNamespace(stdout=json.dumps(mounts).encode(), returncode=0)
            raise AssertionError(command)
        with patch.object(runtime.subprocess, "run", side_effect=fake), \
             patch("intelligence.reader_admission.read",
                   return_value={"composite_runtime": {"manifest": manifest}}):
            self.assertEqual(runtime.wordpress_container(), "aaa")


if __name__ == "__main__":
    unittest.main()
