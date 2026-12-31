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
from intelligence.dropify_capture import approval, policy
from intelligence.research_live_pilot import PilotLedger, run
from intelligence.storage import encode
from test_research_live_pilot import LivePilotTests


def private_checkpoint(root):
    """Private checkpoint state: the only place delta identities/values live."""
    from intelligence.catalog_census_coordinator import KEY, ledger
    with ledger(root) as receipts:
        return receipts._read(KEY)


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
        if claim.get("predecessor_ledger") is None:
            ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                            now=self.now, predecessor=None)
        else:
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


def catalog_row(i, *, price="7000", suggested=None, stock=5, title="Fixture"):
    return {"external_id": str(i), "sku": str(i), "title": title, "type": "simple",
            "base_price": price, "suggested_price": suggested,
            "simple_stock": stock, "categories": [], "warehouse": "Fixture"}


class CatalogRuntime(OfflineRuntime):
    """Serves a mutable catalog by identity order; page offsets drift with it."""
    def __init__(self, rows):
        super().__init__()
        self.catalog = sorted((dict(r) for r in rows),
                              key=lambda r: int(r["external_id"]))

    def raw(self, scope):
        page = scope["page"]
        chunk = [dict(r) for r in self.catalog[(page - 1) * 10:page * 10]]
        return json.dumps({
            "schema": "bakata-dropify-bridge-v1",
            "captured_at": datetime.fromtimestamp(self.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "store_id": scope["store"], "page": page, "page_size": 10,
            "offset": (page - 1) * 10, "possible_next": len(chunk) == 10,
            "approval_ref": approval(scope["run"], page),
            "query_sha256": hashlib.sha256(b"").hexdigest(),
            "rows": chunk}).encode()


class FailingRuntime(OfflineRuntime):
    """Fails before writing runtime-receipt.json, as a disabled identity does."""
    def execute(self, *, root, claim, archive, policy_path):
        self.executions += 1
        directory = Path(root)/claim["directory"]
        directory.mkdir(mode=0o700, exist_ok=True)
        manifest = directory/"run.json"
        manifest.write_bytes(encode(claim["plan"]).encode())
        manifest.chmod(0o600)
        if claim.get("predecessor_ledger") is None:
            ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                            now=self.now, predecessor=None)
        else:
            with closing(PilotLedger(claim["predecessor_ledger"])) as predecessor:
                ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                               now=self.now, predecessor=predecessor)
        ledger.close()
        raise RuntimeError("controller identity unavailable")


class SavedNotArchivedRuntime(OfflineRuntime):
    """Fails after ledger.save, before archive_saved (page only in pilot ledger)."""
    def execute(self, *, root, claim, archive, policy_path):
        self.executions += 1
        directory = Path(root)/claim["directory"]
        directory.mkdir(mode=0o700)
        if claim.get("predecessor_ledger") is None:
            ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                            now=self.now, predecessor=None)
        else:
            with closing(PilotLedger(claim["predecessor_ledger"])) as predecessor:
                ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                               now=self.now, predecessor=predecessor)
        with closing(ledger):
            scope = ledger.start_page(now=self.now)
            ledger.save(scope, self.raw(scope), now=self.now)
        raise RuntimeError("injected after save before archive")


class UncertainAfterSendRuntime(OfflineRuntime):
    """Counts transport invocations; the second one is uncertain after send."""
    def __init__(self):
        super().__init__()
        self.invocations = 0

    def execute(self, *, root, claim, archive, policy_path):
        self.executions += 1
        directory = Path(root)/claim["directory"]
        directory.mkdir(mode=0o700)
        if claim.get("predecessor_ledger") is None:
            ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                            now=self.now, predecessor=None)
        else:
            with closing(PilotLedger(claim["predecessor_ledger"])) as predecessor:
                ledger = PilotLedger.initialize(directory/"ledger.sqlite", claim["plan"],
                                               now=self.now, predecessor=predecessor)
        with closing(ledger), closing(sqlite3.connect(archive)) as db:
            db.execute("PRAGMA synchronous=FULL")
            def launch(scope, timeout):
                self.invocations += 1
                if self.invocations == 2:
                    raise TimeoutError("uncertain after send")
                return self.raw(scope)
            run(ledger, BridgeArchive(db), launch, clock=lambda: self.now,
                sleep=self.sleep)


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

    def write_policy(self, *, total, pages=10, mode=None, goal=None,
                     approval_ref="offline-owner-approval", valid_until=None):
        data = {"schema": "bakata-real-census-policy-v1", "approved": True,
                "store": "1", "interval_seconds": 21600, "pages_per_window": pages,
                "max_requests_per_day": min(40, total), "total_request_budget": total,
                "max_catalog_page": 2000,
                "valid_until": self.now+180000 if valid_until is None else valid_until,
                "approval_ref": approval_ref}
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

    def test_private_delta_never_reaches_status_cli_or_journal_output(self):
        import contextlib
        import io
        import sys
        from intelligence import catalog_census_coordinator as coordinator
        from intelligence.catalog_census_coordinator import KEY, compare_snapshots, encode, ledger
        runtime = OfflineRuntime()
        tick(self.root, policy_path=self.policy, now=1795748600,
             adapter=runtime, clock=lambda: runtime.now)
        canaries = {"identity": "CANARY-EXTERNAL-ID-424242",
                    "title": "CANARY-PRIVATE-TITLE",
                    "sku": "CANARY-PRIVATE-SKU",
                    "warehouse": "CANARY-PRIVATE-WAREHOUSE",
                    "price": "CANARY-987654-PRICE"}
        delta = {"schema": "bakata-census-snapshot-delta-v1",
                 "previous_complete": True, "current_complete": True,
                 "absence_assessed": True, "new": [canaries["identity"]],
                 "removed": [], "unassessed_absences": [],
                 "modified": [{"external_id": canaries["identity"],
                               "changed_fields": ["base_price", "sku", "title", "warehouse"],
                               "fields": {name: {"old": canaries[name], "new": canaries[name]}
                                          for name in ("title", "sku", "warehouse", "price")},
                               "price_changes": {"base_price": {"old": canaries["price"],
                                                                "new": canaries["price"]}}}],
                 "unchanged": 0,
                 "counts": {"new": 1, "removed": 0, "modified": 1, "unchanged": 0,
                            "previous": 1, "current": 2, "duplicates_collapsed": 0,
                            "excluded_non_host": 0},
                 "duplicates_collapsed": 0, "excluded_non_host": 0}
        with ledger(self.root) as r:
            state = r._read(KEY)
            r._txn(r._put(KEY, state, dict(
                state, last_delta=delta,
                last_history={"new": 1, "updated": 0, "unchanged": 0,
                              "duplicates": 0, "absence_assessed": False})))
        public = coordinator.status(self.root, now=runtime.now)
        self.assertNotIn("last_delta", public)
        self.assertEqual(public["delta"]["counts"]["modified"], 1)
        rendered = encode(public)
        for value in canaries.values():
            self.assertNotIn(value, rendered)
        # The unit sends stdout to the journal: capture exactly what the CLI
        # would print for the status/reconciliation route.
        output = io.StringIO()
        with patch.object(sys, "argv", ["catalog_census_coordinator",
                                       "--root", str(self.root), "status"]), \
             contextlib.redirect_stdout(output):
            coordinator.main()
        self.assertEqual(json.loads(output.getvalue()), public)
        for value in canaries.values():
            self.assertNotIn(value, output.getvalue())
        # A pulse that opens no window returns the same aggregate-only view.
        pulse = tick(self.root, policy_path=self.policy, now=runtime.now,
                     adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(pulse["tick_state"], "not-due")
        self.assertNotIn("last_delta", pulse)
        for value in canaries.values():
            self.assertNotIn(value, encode(pulse))
        # Conflict errors never echo the identity involved.
        row = dict(catalog_row(1), external_id="424242424242")
        with self.assertRaises(ValueError) as caught:
            compare_snapshots([row], [dict(row, title="one"), dict(row, title="two")],
                              previous_complete=True, current_complete=True)
        self.assertNotIn("424242424242", str(caught.exception))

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

    def _complete_first_sweep(self):
        runtime = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        runtime.now = 1795748600
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual((result["tick_state"], result["state"], result["next_page"],
                          result["unique_products"]), ("window-reconciled",
                                                       "terminal-page-observed", None, 33))
        return runtime, result

    def test_completed_sweep_freezes_snapshot_and_renewal_starts_second_sweep_with_delta(self):
        from intelligence.catalog_census_coordinator import snapshot_rows
        first, result = self._complete_first_sweep()
        # Seed (3) + terminal page (1); reservation of 10 released to actual.
        self.assertEqual(result["budget_charged"], 4)
        self.assertEqual((result["sweep_number"], result["sweep_complete"]), (1, True))
        self.assertEqual(len(result["snapshots"]), 1)
        self.assertIsNone(result["delta"])
        self.assertIsNone(private_checkpoint(self.root)["last_delta"])
        s0 = result["snapshots"][0]
        self.assertEqual((s0["sweep"], s0["pages"], s0["unique_products"]), (1, 4, 33))
        self.assertEqual(len(s0["page_hashes"]), 4)
        # Same policy: no auto second sweep, no extra execution.
        again = tick(self.root, policy_path=self.policy, now=first.now,
                     adapter=first, clock=lambda: first.now)
        self.assertEqual(again["tick_state"], "terminal-page-observed")
        self.assertEqual(first.executions, 1)
        with closing(sqlite3.connect(self.archive)) as db:
            rows_s0 = snapshot_rows(db, s0)
        self.assertEqual(len(rows_s0), 33)
        self.assertTrue(all(r["plane"] == "v2" for r in rows_s0))
        self.assertEqual(next(r for r in rows_s0 if r["external_id"] == "7")["payload"]["simple_stock"], 5)
        # Renewal (new approval_ref => new digest): sweep 2 from page 1 with
        # drifted offsets (id 11 removed), new ids 34-35, price/stock changes,
        # and a Decimal-equal price rewrite on id 5.
        self.write_policy(total=23, approval_ref="renewal-approval-2")
        rows = []
        for i in range(1, 36):
            if i == 11:
                continue
            changes = {}
            if i == 5:
                changes["price"] = "7000.00"
            elif i == 7:
                changes["stock"] = 0
            elif i == 9:
                changes["price"] = "7500.50"
            rows.append(catalog_row(i, **changes))
        second = CatalogRuntime(rows)
        second.now = first.now + 21600
        result = tick(self.root, policy_path=self.policy, now=second.now,
                      adapter=second, clock=lambda: second.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(second.pages, [1, 2, 3, 4])
        self.assertEqual((result["sweep_number"], result["sweep_complete"]), (2, True))
        self.assertEqual(len(result["snapshots"]), 2)
        self.assertEqual(result["budget_baseline"], 4)  # preserved, not reset
        self.assertEqual(result["budget_charged"], 8)   # no double charge
        delta = private_checkpoint(self.root)["last_delta"]
        self.assertTrue(delta["absence_assessed"])
        self.assertEqual(delta["new"], ["34", "35"])
        self.assertEqual(delta["removed"], ["11"])
        self.assertEqual([m["external_id"] for m in delta["modified"]], ["7", "9"])
        self.assertEqual(delta["unchanged"], 30)
        modified = {m["external_id"]: m for m in delta["modified"]}
        self.assertEqual(modified["7"]["stock_changes"],
                         {"simple_stock": {"old": 5, "new": 0}})
        self.assertEqual(modified["9"]["price_changes"],
                         {"base_price": {"old": "7000", "new": "7500.50"}})
        # S0 stays bound to its sweep pages even after S1 advanced latest.
        with closing(sqlite3.connect(self.archive)) as db:
            rows_s0_again = snapshot_rows(db, result["snapshots"][0])
        self.assertEqual(next(r for r in rows_s0_again if r["external_id"] == "7")["payload"]["simple_stock"], 5)
        self.assertEqual(rows_s0, rows_s0_again)
        # No auto third sweep under the same renewed policy.
        again = tick(self.root, policy_path=self.policy, now=second.now,
                     adapter=second, clock=lambda: second.now)
        self.assertEqual(again["tick_state"], "terminal-page-observed")
        self.assertEqual(second.executions, 1)

    def test_partial_sweep_and_mid_sweep_renewal_no_double_charge_no_snapshot(self):
        first, _ = self._complete_first_sweep()
        catalog = [catalog_row(i) for i in range(1, 36) if i != 11]
        self.write_policy(total=23, pages=2, approval_ref="renewal-partial-1")
        partial = CatalogRuntime(catalog)
        partial.now = first.now + 21600
        result = tick(self.root, policy_path=self.policy, now=partial.now,
                      adapter=partial, clock=lambda: partial.now)
        self.assertEqual(partial.pages, [1, 2])
        self.assertEqual((result["next_page"], result["sweep_complete"]), (3, False))
        self.assertEqual(len(result["snapshots"]), 1)  # partial freezes nothing
        self.assertIsNone(result["delta"])
        self.assertIsNone(private_checkpoint(self.root)["last_delta"])
        self.assertEqual(result["budget_charged"], 6)
        # Renewal mid-sweep continues the SAME sweep from page 3.
        self.write_policy(total=23, approval_ref="renewal-partial-2")
        rest = CatalogRuntime(catalog)
        rest.now = partial.now + 21600
        result = tick(self.root, policy_path=self.policy, now=rest.now,
                      adapter=rest, clock=lambda: rest.now)
        self.assertEqual(rest.pages, [3, 4])
        self.assertEqual((result["sweep_number"], result["sweep_complete"]), (2, True))
        self.assertEqual(len(result["snapshots"]), 2)
        self.assertEqual(result["budget_baseline"], 6)
        self.assertEqual(result["budget_charged"], 8)  # 4 + 2 + 2, never recharged
        delta = private_checkpoint(self.root)["last_delta"]
        self.assertEqual(delta["removed"], ["11"])
        self.assertEqual(delta["new"], ["34", "35"])
        self.assertEqual(delta["modified"], [])

    def test_consumed_policy_is_rejected_after_renewal(self):
        first, _ = self._complete_first_sweep()
        old = self.policy.read_bytes()
        self.write_policy(total=23, approval_ref="renewal-anti-replay")
        renewed_policy = self.policy.read_bytes()
        second = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        second.now = first.now + 21600
        result = tick(self.root, policy_path=self.policy, now=second.now,
                      adapter=second, clock=lambda: second.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(result["policy_sequence"], 2)
        charged, baseline = result["budget_charged"], result["budget_baseline"]
        # Restoring the already consumed policy file is not a new grant.
        self.policy.write_bytes(old)
        replay = tick(self.root, policy_path=self.policy, now=second.now+10,
                      adapter=second, clock=lambda: second.now)
        self.assertEqual(replay["tick_state"], "awaiting-recurring-policy")
        self.assertEqual((replay["budget_charged"], replay["budget_baseline"],
                          replay["policy_sequence"]), (charged, baseline, 2))
        self.assertEqual(second.executions, 1)
        # Double pulse under the renewed policy never executes again.
        self.policy.write_bytes(renewed_policy)
        again = tick(self.root, policy_path=self.policy, now=second.now+10,
                     adapter=second, clock=lambda: second.now)
        self.assertEqual(again["tick_state"], "terminal-page-observed")
        self.assertEqual(second.executions, 1)

    def test_renewal_requires_new_approval_reference(self):
        first, _ = self._complete_first_sweep()
        before = private_checkpoint(self.root)
        data = json.loads(self.policy.read_text())
        data["valid_until"] += 60
        self.policy.write_text(json.dumps(data))
        runtime = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        runtime.now = first.now + 21600
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "awaiting-recurring-policy")
        self.assertEqual(runtime.executions, 0)
        self.assertEqual((result["budget_charged"], result["budget_baseline"],
                          result["policy_sequence"]),
                         (before["budget_charged"], before["budget_baseline"],
                          before["policy_sequence"]))
        # A genuinely new approval reference is a new authorization.
        self.write_policy(total=23, approval_ref="renewal-after-rejection")
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(result["policy_sequence"], 2)

    def test_restored_checkpoint_blocks_before_charging(self):
        from intelligence.catalog_census_coordinator import KEY, ledger
        first, _ = self._complete_first_sweep()
        old = private_checkpoint(self.root)
        self.write_policy(total=23, approval_ref="renewal-before-restore")
        second = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        second.now = first.now + 21600
        tick(self.root, policy_path=self.policy, now=second.now,
             adapter=second, clock=lambda: second.now)
        current = private_checkpoint(self.root)
        self.assertEqual(current["policy_sequence"], 2)
        with ledger(self.root) as r:
            r._txn(r._put(KEY, current, old))
        runtime = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        runtime.now = second.now + 10
        restored = tick(self.root, policy_path=self.policy, now=runtime.now,
                        adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(restored["tick_state"], "blocked-restored-checkpoint")
        self.assertEqual(runtime.executions, 0)
        self.assertEqual(restored["budget_charged"], old["budget_charged"])
        # Even without the floor, adopted receipts beyond the checkpoint block.
        (self.root/"policy-floor.json").unlink()
        with ledger(self.root) as r:
            state = r._read(KEY)
            r._txn(r._put(KEY, state, old))
        restored = tick(self.root, policy_path=self.policy, now=runtime.now,
                        adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(restored["tick_state"], "blocked-restored-checkpoint")
        self.assertEqual(runtime.executions, 0)

    def test_uncertain_transport_invocations_stay_charged(self):
        runtime = UncertainAfterSendRuntime()
        before = status(self.root, now=1795748600)["budget_charged"]
        with self.assertRaises(TimeoutError):
            tick(self.root, policy_path=self.policy, now=1795748600,
                 adapter=runtime, clock=lambda: runtime.now)
        claim = status(self.root, now=runtime.now)
        self.assertEqual((runtime.invocations, runtime.executions), (2, 1))
        # The uncertain invocation remains charged: nothing is refunded.
        self.assertEqual(claim["budget_charged"],
                         before + claim["active"]["reserved"])
        # Replay of the attempt or a second pulse never invokes transport.
        again = tick(self.root, policy_path=self.policy, now=runtime.now,
                     adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(again["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.invocations, 2)
        # A renewal cannot release the uncertain page either.
        self.write_policy(total=23, approval_ref="renewal-uncertain")
        renewed = tick(self.root, policy_path=self.policy, now=runtime.now+300,
                       adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(renewed["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.invocations, 2)
        with closing(PilotLedger(self.root/claim["active"]["directory"]/"ledger.sqlite")) as pilot:
            with self.assertRaises(ValueError):
                pilot.start_page(now=runtime.now+400)

    def test_regressive_utc_day_and_clock_never_reopen_a_pulse(self):
        from intelligence import catalog_census_coordinator as coordinator
        from intelligence.catalog_census_coordinator import KEY, ledger
        first, _ = self._complete_first_sweep()
        with ledger(self.root) as r:
            state = r._read(KEY)
            charged = max(day for day, count in state["budget_days"].items() if count)
            earlier = int(datetime.fromisoformat(charged+"T00:00:00+00:00").timestamp())-1
            self.assertEqual(coordinator._policy_guard(self.root, r, state, now=earlier),
                             "blocked-clock-regression")
        # A window that may cross UTC midnight charges both possible days.
        crossing = datetime(2026, 12, 10, 23, 59, 30, tzinfo=timezone.utc)
        self.write_policy(total=23, approval_ref="renewal-midnight",
                          valid_until=int(crossing.timestamp())+3600)
        runtime = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        runtime.now = int(crossing.timestamp())
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        days = private_checkpoint(self.root)["budget_days"]
        self.assertIn("2026-12-10", days)
        self.assertIn("2026-12-11", days)
        with ledger(self.root) as r:
            state = r._read(KEY)
            before_midnight = int(datetime(2026, 12, 10, 23, 0,
                                          tzinfo=timezone.utc).timestamp())
            self.assertEqual(coordinator._policy_guard(self.root, r, state,
                                                       now=before_midnight),
                             "blocked-clock-regression")

    def test_goal_before_terminal_freezes_no_snapshot(self):
        self.write_policy(total=13, mode="initial", goal=40, approval_ref="goal-approval")
        runtime = CatalogRuntime([catalog_row(i) for i in range(1, 61)])
        runtime.now = 1795748600
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(result["state"], "goal-reached")
        self.assertTrue(result["goal_reached"])
        self.assertFalse(result["sweep_complete"])
        self.assertEqual(result["snapshots"], [])
        self.assertIsNone(result["delta"])
        self.assertIsNone(private_checkpoint(self.root)["last_delta"])
        self.assertIsNotNone(result["next_page"])
        again = tick(self.root, policy_path=self.policy, now=runtime.now + 300,
                     adapter=runtime, clock=lambda: runtime.now)
        self.assertEqual(again["tick_state"], "goal-reached")
        self.assertEqual(runtime.executions, 1)

    def test_expired_policy_pauses_without_charging(self):
        first, _ = self._complete_first_sweep()
        self.write_policy(total=23, approval_ref="expired-approval",
                          valid_until=1795748500)
        probe = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        probe.now = first.now + 21600
        before = status(self.root, now=probe.now)
        result = tick(self.root, policy_path=self.policy, now=probe.now,
                      adapter=probe, clock=lambda: probe.now)
        self.assertEqual(result["tick_state"], "awaiting-recurring-policy")
        self.assertEqual(probe.executions, 0)
        self.assertEqual(result["budget_charged"], before["budget_charged"])
        self.assertEqual(len(result["snapshots"]), 1)

    def test_maintenance_tick_requires_admin_request(self):
        self.write_policy(total=40, mode="maintenance", approval_ref="maint-approval")
        runtime = CatalogRuntime([catalog_row(i) for i in range(1, 34)])
        runtime.now = 1795748600
        before = status(self.root, now=runtime.now)
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, request_check=lambda approved, now: False,
                      clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "awaiting-admin-request")
        self.assertEqual(runtime.executions, 0)
        self.assertEqual(status(self.root, now=runtime.now)["budget_charged"],
                         before["budget_charged"])
        result = tick(self.root, policy_path=self.policy, now=runtime.now,
                      adapter=runtime, request_check=lambda approved, now: True,
                      clock=lambda: runtime.now)
        self.assertEqual(result["tick_state"], "window-reconciled")
        self.assertEqual(runtime.executions, 1)

    def test_sweep_start_claim_reverified_and_closeable(self):
        from types import SimpleNamespace
        from intelligence import catalog_census_runtime as runtime_module
        from intelligence.catalog_census_coordinator import (
            KEY, ledger, verify_sweep_claim,
        )
        first, _ = self._complete_first_sweep()
        self.write_policy(total=23, approval_ref="renewal-claim")
        failing = FailingRuntime()
        failing.now = first.now + 21600
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            tick(self.root, policy_path=self.policy, now=failing.now,
                 adapter=failing, clock=lambda: failing.now)
        claim = status(self.root, now=failing.now)["active"]
        self.assertIsNotNone(claim)
        self.assertIsNone(claim["predecessor_ledger"])
        self.assertEqual(claim["plan"]["first"], 1)
        self.assertEqual(claim["sweep_start"]["previous_sweep"], 1)
        self.assertEqual(claim["sweep_start"]["sweep"], 2)
        digest = verify_sweep_claim(self.root, claim, now=failing.now)
        self.assertEqual(digest, claim["sweep_start"]["previous_snapshot_sha256"])
        tampered = json.loads(json.dumps(claim))
        tampered["sweep_start"]["previous_snapshot_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            verify_sweep_claim(self.root, tampered, now=failing.now)

        class FakeWindow:
            def __init__(self, **kwargs):
                self.state = Path(kwargs["root"])/kwargs["claim"]["directory"]/"live"
                self.binding = None
                self.stack = SimpleNamespace(close=lambda: None)
            def close(self):
                return True

        with patch.object(runtime_module, "controller_config", return_value={}), \
             patch.object(runtime_module, "HostWindow", FakeWindow):
            closed = runtime_module._close_active(self.root, self.root/"config.json")
            self.assertEqual(closed["state"], "active-window-closed-claim-retained")
            self.assertEqual(closed["run"], claim["plan"]["run"])
            with ledger(self.root) as r:
                state = r._read(KEY)
                bad = dict(state["active"])
                del bad["sweep_start"]
                r._txn(r._put(KEY, state, dict(state, active=bad)))
            with self.assertRaisesRegex(ValueError, "Unknown active claim"):
                runtime_module._close_active(self.root, self.root/"config.json")



class PristineCoordinatorTests(unittest.TestCase):
    """P1: page-1 PRISTINE bootstrap, failures and first-window close."""

    TICK_NOW = 1795748600
    # Fixture executing source: injected through tick's test-only seam so
    # the Docker fixture (no .git, no release dir) exercises P1 exactly
    # like a checked-out tree, without weakening production fail-closed.
    SOURCE_COMMIT = "0123456789abcdef0123456789abcdef01234567"

    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root, self.archive, self.policy = self.pristine_fixture("main")

    def pristine_fixture(self, name, *, nonempty=False):
        import os
        from datetime import datetime, timezone
        base = self.base/name
        base.mkdir(mode=0o700)
        archive = base/"bridge.sqlite"
        with closing(sqlite3.connect(archive)) as db:
            bridge = BridgeArchive(db)
            if nonempty:
                fixture = LivePilotTests(methodName="test_partial_stop_archive_and_no_replay")
                fixture.now = self.TICK_NOW
                scope = {"run": "pilot-ci", "store": "1", "page": 1}
                bridge.ingest(fixture.raw(scope), "ci",
                              datetime.fromtimestamp(self.TICK_NOW, timezone.utc))
        archive.chmod(0o600)
        root = base/"coordinator"
        root.mkdir(mode=0o700)
        initialize(root, name="catalog-pristine-ci", archive=archive, now=self.TICK_NOW-600)
        policy = base/"pristine-policy.json"
        self.write_pristine_policy(policy, total=1000)
        return root, archive, policy

    def write_pristine_policy(self, policy, *, total=1000, mode="initial", approved=True):
        import os
        data = {"schema": "bakata-real-census-policy-v2", "mode": mode,
                "approved": approved, "store": "1",
                "interval_seconds": 300 if mode == "initial" else 21600,
                "pages_per_window": 10,
                "max_requests_per_day": 100 if mode == "initial" else 40,
                "total_request_budget": total, "max_catalog_page": 2000,
                "valid_until": self.TICK_NOW+604800,
                "approval_ref": "catalog-"+"a"*32,
                "goal_unique_products": 20000 if mode == "initial" else None}
        if mode == "maintenance":
            data["total_request_budget"] = min(total, 280)
        policy.write_text(json.dumps(data))
        policy.chmod(0o600)
        if os.geteuid() != 0:
            info = policy.lstat()
            from types import SimpleNamespace
            fake = SimpleNamespace(st_uid=0, st_nlink=1, st_mode=info.st_mode, st_size=info.st_size)
            original = Path.lstat
            metadata = patch.object(Path, "lstat",
                lambda path: fake if path == policy else original(path))
            metadata.start()
            self.addCleanup(metadata.stop)

    def tick_pristine(self, runtime, root=None, policy=None, now=None, request_check=True,
                      source_commit=SOURCE_COMMIT):
        return tick(root or self.root, policy_path=policy or self.policy,
                    now=self.TICK_NOW if now is None else now, adapter=runtime,
                    request_check=(lambda approved, at: True) if request_check is True else request_check,
                    clock=lambda: runtime.now,
                    executing_source_commit=source_commit)

    def test_first_claim_page1_then_continuity_with_real_ledger(self):
        from intelligence import catalog_census_coordinator as coordinator
        import hashlib
        empty_sha = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        first = OfflineRuntime()
        result = self.tick_pristine(first)
        self.assertEqual((result["tick_state"], result["windows"], result["pages_completed"],
                          result["unique_products"], result["next_page"],
                          result["budget_charged"]),
                         ("window-reconciled", 1, 10, 100, 11, 10))
        self.assertEqual(first.pages, list(range(1, 11)))
        plan = json.loads((self.root/"window-0001"/"run.json").read_text())
        expected_ref = coordinator.pristine_source_ref(
            checkpoint_name="catalog-pristine-ci", archive_sha256=empty_sha,
            source_commit=self.SOURCE_COMMIT)
        self.assertEqual((plan["first"], plan["store"]), (1, "1"))
        self.assertEqual(plan["source_ref"], expected_ref)
        self.assertRegex(plan["source_ref"], r"\A[0-9a-f]{64}\Z")
        second = OfflineRuntime()
        second.now = first.now+1800
        result = self.tick_pristine(second, now=second.now)
        self.assertEqual((result["tick_state"], result["windows"], result["pages_completed"],
                          result["unique_products"], result["next_page"],
                          result["budget_charged"]),
                         ("window-reconciled", 2, 20, 200, 21, 20))
        self.assertEqual(second.pages, list(range(11, 21)))

    def test_rejections_before_reserve_then_retry_allowed(self):
        runtime = OfflineRuntime()
        before = status(self.root, now=self.TICK_NOW)
        self.assertEqual(before["budget_charged"], 0)
        rejected = self.tick_pristine(runtime, request_check=lambda approved, at: False)
        self.assertEqual(rejected["tick_state"], "awaiting-admin-request")
        with self.assertRaisesRegex(ValueError, "Adopt the verified predecessor"):
            self.tick_pristine(runtime, request_check=None)
        self.write_pristine_policy(self.policy, mode="maintenance")
        with self.assertRaisesRegex(ValueError, "Adopt the verified predecessor"):
            self.tick_pristine(runtime)
        self.write_pristine_policy(self.policy, approved=False)
        self.assertEqual(self.tick_pristine(runtime)["tick_state"], "awaiting-recurring-policy")
        self.write_pristine_policy(self.policy)
        after = status(self.root, now=self.TICK_NOW)
        self.assertEqual((after["budget_charged"], after["active"], after["windows"]),
                         (0, None, 0))
        self.assertEqual(runtime.executions, 0)
        self.assertFalse((self.root/"window-0001").exists())
        result = self.tick_pristine(runtime)
        self.assertEqual((result["tick_state"], result["next_page"]), ("window-reconciled", 11))
        self.assertEqual(runtime.executions, 1)

    def test_invalid_injected_source_commit_rejected_before_reserve(self):
        runtime = OfflineRuntime()
        for bad in ("not-hex", "A" * 40, "a" * 64, 123):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "Adopt the verified predecessor"):
                    self.tick_pristine(runtime, source_commit=bad)
        state = status(self.root, now=self.TICK_NOW)
        self.assertEqual((state["budget_charged"], state["active"], state["windows"]),
                         (0, None, 0))
        self.assertEqual(runtime.executions, 0)

    def test_rejects_nonempty_bridge_tampered_state_and_residue(self):
        from intelligence.catalog_census_coordinator import KEY, ledger
        for label, mutate in (
                ("nonempty", None), ("tampered", "counter"), ("residue", "directory")):
            with self.subTest(label=label):
                root, archive, policy = self.pristine_fixture(
                    label, nonempty=(label == "nonempty"))
                if mutate == "counter":
                    with ledger(root) as r:
                        state = r._read(KEY)
                        r._txn(r._put(KEY, state, dict(state, pages_completed=7)))
                elif mutate == "directory":
                    (root/"window-0001").mkdir(mode=0o700)
                runtime = OfflineRuntime()
                with self.assertRaisesRegex(ValueError, "Adopt the verified predecessor"):
                    self.tick_pristine(runtime, root=root, policy=policy)
                state = status(root, now=self.TICK_NOW)
                self.assertEqual((state["budget_charged"], state["active"], state["windows"]),
                                 (0, None, 0))
                self.assertEqual(runtime.executions, 0)

    def test_failure_after_reserve_retains_claim_and_close_active_first_window(self):
        from intelligence import catalog_census_runtime as runtime_module
        from types import SimpleNamespace
        runtime = FailingRuntime()
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            self.tick_pristine(runtime)
        claim = status(self.root, now=self.TICK_NOW)
        active = claim["active"]
        self.assertIsNotNone(active)
        self.assertEqual((active["plan"]["first"], active["predecessor_ledger"]),
                         (1, None))
        self.assertEqual(active["initial"]["schema"], "bakata-census-pristine-v1")
        self.assertEqual(active["initial"]["source_ref"], active["plan"]["source_ref"])
        self.assertEqual((claim["budget_charged"], claim["windows"], claim["next_page"],
                          claim["pages_completed"], claim["errors"]),
                         (active["reserved"], 0, 1, 0, 1))
        self.assertEqual(self.tick_pristine(runtime)["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.executions, 1)
        with closing(PilotLedger(self.root/"window-0001"/"ledger.sqlite")) as pilot:
            self.assertEqual((pilot.status()["state"], pilot.status()["next_page"]),
                             ("ready", 1))
            self.assertEqual(pilot.db.execute("SELECT COUNT(*) FROM pages").fetchone()[0], 0)

        class FakeWindow:
            def __init__(self, **kwargs):
                self.state = Path(kwargs["root"])/kwargs["claim"]["directory"]/"live"
                self.binding = None
                self.stack = SimpleNamespace(close=lambda: None)
            def close(self):
                return True

        with patch.object(runtime_module, "controller_config", return_value={}), \
             patch.object(runtime_module, "HostWindow", FakeWindow):
            closed = runtime_module._close_active(self.root, self.root/"config.json")
        self.assertEqual(closed["state"], "active-window-closed-claim-retained")
        self.assertEqual((closed["run"], closed["provider_calls_this_action"]),
                         (active["plan"]["run"], 0))
        self.assertIsNotNone(status(self.root, now=self.TICK_NOW)["active"])
        # A predecessor-bearing page-1 claim is not first-window membership.
        from intelligence.catalog_census_coordinator import KEY, ledger
        with ledger(self.root) as r:
            state = r._read(KEY)
            r._txn(r._put(KEY, state,
                          dict(state, active=dict(state["active"],
                                                  predecessor_ledger=str(self.archive)))))
        with patch.object(runtime_module, "controller_config", return_value={}), \
             patch.object(runtime_module, "HostWindow", FakeWindow):
            with self.assertRaisesRegex(ValueError, "Unknown active claim"):
                runtime_module._close_active(self.root, self.root/"config.json")

    def test_failure_after_save_before_archive_retains_and_never_retries(self):
        runtime = SavedNotArchivedRuntime()
        with self.assertRaisesRegex(RuntimeError, "injected after save"):
            self.tick_pristine(runtime)
        claim = status(self.root, now=self.TICK_NOW)
        self.assertIsNotNone(claim["active"])
        self.assertEqual((claim["windows"], claim["next_page"], claim["pages_completed"]),
                         (0, 1, 0))
        with closing(sqlite3.connect(self.archive)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        with closing(PilotLedger(self.root/"window-0001"/"ledger.sqlite")) as pilot:
            self.assertEqual(pilot.status()["state"], "saved")
        self.assertEqual(self.tick_pristine(runtime)["tick_state"], "blocked-active-claim")
        self.assertEqual(runtime.executions, 1)
        with self.assertRaises(ValueError):
            reconcile_active(self.root, adapter=runtime, now=self.TICK_NOW)
        self.assertEqual(status(self.root, now=self.TICK_NOW)["windows"], 0)

    def test_failure_after_archive_before_cas_reconciles_without_replay(self):
        runtime = OfflineRuntime()
        runtime.publish_error = True
        with self.assertRaisesRegex(RuntimeError, "offline publication"):
            self.tick_pristine(runtime)
        claim = status(self.root, now=self.TICK_NOW)
        self.assertIsNotNone(claim["active"])
        self.assertEqual((claim["windows"], claim["next_page"], claim["pages_completed"]),
                         (0, 1, 0))
        with closing(sqlite3.connect(self.archive)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 100)
        self.assertEqual(self.tick_pristine(runtime)["tick_state"], "blocked-active-claim")
        self.assertEqual((runtime.executions, runtime.pages), (1, list(range(1, 11))))
        runtime.publish_error = False
        result = reconcile_active(self.root, adapter=runtime, now=runtime.now+60)
        self.assertEqual((result["windows"], result["next_page"],
                          result["pages_completed"], result["unique_products"],
                          result["budget_charged"]), (1, 11, 10, 100, 10))
        self.assertEqual((runtime.executions, runtime.pages), (1, list(range(1, 11))))

    def test_close_active_old_continuity_range_unchanged(self):
        from intelligence import catalog_census_runtime as runtime_module
        from intelligence.catalog_census_coordinator import KEY, ledger
        from types import SimpleNamespace
        first = OfflineRuntime()
        self.tick_pristine(first)
        failing = FailingRuntime()
        failing.now = first.now+1800
        with self.assertRaisesRegex(RuntimeError, "controller identity"):
            self.tick_pristine(failing, now=failing.now)
        active = status(self.root, now=failing.now)["active"]
        self.assertEqual(active["plan"]["first"], 11)
        self.assertIsNotNone(active["predecessor_ledger"])

        class FakeWindow:
            def __init__(self, **kwargs):
                self.state = Path(kwargs["root"])/kwargs["claim"]["directory"]/"live"
                self.binding = None
                self.stack = SimpleNamespace(close=lambda: None)
            def close(self):
                return True

        with patch.object(runtime_module, "controller_config", return_value={}), \
             patch.object(runtime_module, "HostWindow", FakeWindow):
            closed = runtime_module._close_active(self.root, self.root/"config.json")
            self.assertEqual(closed["state"], "active-window-closed-claim-retained")
            with ledger(self.root) as r:
                state = r._read(KEY)
                bad = dict(state["active"], plan=dict(state["active"]["plan"], first=2))
                r._txn(r._put(KEY, state, dict(state, active=bad)))
            with self.assertRaisesRegex(ValueError, "Unknown active claim"):
                runtime_module._close_active(self.root, self.root/"config.json")

    def test_prepare_window_rejects_pristine_claim_before_effects(self):
        from intelligence import catalog_census_runtime as runtime_module
        host_root = self.base/"hostroot"
        host_root.mkdir(mode=0o700)
        archive = self.base/"nonempty-bridge.sqlite"
        with closing(sqlite3.connect(archive)) as db:
            BridgeArchive(db)
        archive.chmod(0o600)
        claim = {"kind": "runtime", "directory": "window-0001",
                 "predecessor_ledger": None,
                 "plan": policy("pilot-"+"a"*16, "1", 1, 10, self.TICK_NOW+600, "ci", "a"*64),
                 "initial": {"schema": "bakata-census-pristine-v1",
                             "checkpoint_name": "catalog-pristine-ci",
                             "archive": str(archive), "archive_sha256": "a"*64,
                             "source_ref": "a"*64}}
        window = runtime_module.HostWindow(
            root=host_root, claim=claim,
            config={"network_third_octet": 25, "provider_ipv4": "18.119.227.107"})
        import sys
        from types import ModuleType
        stubs = {"research_live_pki": ModuleType("research_live_pki"),
                 "research_live_guarded_service": ModuleType("research_live_guarded_service")}
        stubs["research_live_pki"].packages = lambda *a, **k: None
        stubs["research_live_guarded_service"].verify_host = lambda *a, **k: True
        with patch.dict(sys.modules, stubs), \
             patch.object(runtime_module, "production_admission", return_value=True), \
             patch.object(runtime_module, "require_capacity", return_value=True):
            with self.assertRaises(ValueError):
                runtime_module.prepare_window(window)
        self.assertFalse(window.directory.exists())

    def test_prepare_window_rejects_unverified_sweep_claim_before_effects(self):
        from intelligence import catalog_census_runtime as runtime_module
        host_root = self.base/"hostroot-sweep"
        host_root.mkdir(mode=0o700)
        claim = {"kind": "runtime", "directory": "window-0002",
                 "predecessor_ledger": None, "policy_digest": "b"*64,
                 "plan": policy("pilot-"+"b"*16, "1", 1, 10, self.TICK_NOW+600, "ci", "a"*64),
                 "sweep_start": {"schema": "bakata-census-sweep-start-v1",
                                 "sweep": 2, "previous_sweep": 1,
                                 "previous_snapshot_sha256": "a"*64,
                                 "policy_digest": "b"*64}}
        window = runtime_module.HostWindow(
            root=host_root, claim=claim,
            config={"network_third_octet": 25, "provider_ipv4": "18.119.227.107"})
        import sys
        from types import ModuleType
        stubs = {"research_live_pki": ModuleType("research_live_pki"),
                 "research_live_guarded_service": ModuleType("research_live_guarded_service")}
        stubs["research_live_pki"].packages = lambda *a, **k: None
        stubs["research_live_guarded_service"].verify_host = lambda *a, **k: True
        with patch.dict(sys.modules, stubs), \
             patch.object(runtime_module, "production_admission", return_value=True), \
             patch.object(runtime_module, "require_capacity", return_value=True):
            with self.assertRaises(ValueError):
                runtime_module.prepare_window(window)
        self.assertFalse(window.directory.exists())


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
        # P2/REC-1: no mode bypass — maintenance also fails closed when the
        # WP request cannot be read.
        from intelligence.catalog_census_runtime import require_admin_request
        with patch("intelligence.catalog_census_runtime.subprocess.run",side_effect=OSError):
            self.assertFalse(require_admin_request({"mode":"initial"},1795748600))
            self.assertFalse(require_admin_request({"mode":"maintenance"},1795748600))

    def test_maintenance_requires_bound_wp_request(self):
        from types import SimpleNamespace
        from intelligence.catalog_census_runtime import require_admin_request
        now = 1795748600
        request = dict(schema="bakata-catalog-census-request-v1",
                       request_id="catalog-"+"a"*32, operator_id=1,
                       requested_at=now, expires_at=now+604800)
        approved = {"mode": "maintenance", "approval_ref": request["request_id"],
                    "valid_until": now+3600}
        ok = SimpleNamespace(stdout=json.dumps(request).encode(), returncode=0)
        # The verified boot receipt is covered by its own tests; stub the WP
        # container binding here so this test exercises only the request gate.
        # create=True keeps the stub valid whether or not the boot-identity
        # chain (_receipt_wp_id) is present in this tree.
        with patch("intelligence.catalog_census_runtime._receipt_wp_id", return_value="wp", create=True), \
             patch("intelligence.catalog_census_runtime.wordpress_container", return_value="wp"), \
             patch("intelligence.catalog_census_runtime.subprocess.run", return_value=ok):
            self.assertTrue(require_admin_request(approved, now))
            self.assertFalse(require_admin_request(dict(approved, approval_ref="other"), now))
        paused = SimpleNamespace(stdout=b"null", returncode=0)
        with patch("intelligence.catalog_census_runtime._receipt_wp_id", return_value="wp", create=True), \
             patch("intelligence.catalog_census_runtime.wordpress_container", return_value="wp"), \
             patch("intelligence.catalog_census_runtime.subprocess.run", return_value=paused):
            self.assertFalse(require_admin_request(approved, now))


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
        # Exact-source binding: sub-binds, the release root itself and
        # traversal spellings under the root are not the admitted plugin.
        for source in (str(self.ROOT/"wp-content/plugins/bakata-core/extra"),
                       str(self.ROOT),
                       str(self.ROOT/"wp-content/plugins/../plugins/bakata-core")):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):
                    select_wordpress_container(self.mounts("a", source=source), self.ROOT)

    def test_expected_id_binds_the_unique_match(self):
        from intelligence.catalog_census_runtime import select_wordpress_container
        inventory = {**self.mounts("a"*64), "b"*64: []}
        self.assertEqual(
            select_wordpress_container(inventory, self.ROOT, expected_id="a"*64), "a"*64)
        for wrong in ("b"*64, "c"*64, ""):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ValueError):
                    select_wordpress_container(inventory, self.ROOT, expected_id=wrong)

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
