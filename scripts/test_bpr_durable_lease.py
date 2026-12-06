#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from bpr_durable_lease import (
    DurableLeaseStore,
    LeaseBusy,
    LeaseError,
    LeaseReconciliationRequired,
    LeaseStateInvalid,
)


PREVIOUS = "1" * 64
CANDIDATE = "2" * 64
UNKNOWN = "3" * 64
TARGET = "4" * 64


@unittest.skipUnless(
    os.name == "posix" and hasattr(os, "getuid"),
    "durable host lease uses POSIX flock and ownership checks",
)
class DurableLeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bpr-lease-")
        self.root = Path(self.temp.name) / "state"
        self.root.mkdir(mode=0o700)
        os.chmod(self.root, 0o700)
        self.store = DurableLeaseStore(
            self.root, TARGET, required_uid=os.getuid()
        )

    def tearDown(self):
        self.temp.cleanup()

    def acquire(self, store=None, *, run_ref="github:actions/12345"):
        return (store or self.store).acquire(
            release_ref="release:qa-2026-12-06",
            run_ref=run_ref,
            previous_fingerprint=PREVIOUS,
            candidate_fingerprint=CANDIDATE,
        )

    def test_crash_persists_active_lease_until_explicit_reconciliation(self):
        handle = self.acquire()
        handle.checkpoint("preflight")
        handle.close()  # Same safety condition as process teardown.

        journal = self.store.inspect()
        self.assertEqual(journal["status"], "active")
        self.assertEqual(journal["phase"], "preflight")
        self.assertNotIn("token_sha256", journal)
        with self.assertRaises(LeaseReconciliationRequired):
            self.acquire()

        with self.assertRaises(LeaseReconciliationRequired):
            self.store.reconcile(
                observed_fingerprint=UNKNOWN, operator_ref="operator:qa-1"
            )
        self.assertEqual(self.store.inspect()["status"], "active")

        reconciled = self.store.reconcile(
            observed_fingerprint=PREVIOUS, operator_ref="operator:qa-1"
        )
        self.assertEqual(reconciled["status"], "reconciled-rolled-back")
        self.assertEqual(reconciled["observed_fingerprint"], PREVIOUS)

        second = self.acquire(run_ref="github:actions/12345/attempt/2")
        self.assertEqual(second.generation, 2)
        for phase in ("preflight", "backup", "deploy", "smoke"):
            second.checkpoint(phase)
        result = second.finish(observed_fingerprint=CANDIDATE)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.store.inspect()["observed_fingerprint"], CANDIDATE)
        with self.assertRaisesRegex(LeaseError, "lease-run-already-seen"):
            self.acquire(run_ref="github:actions/12345/attempt/2")

    def test_process_exit_keeps_journal_and_releases_only_live_flock(self):
        child_code = """
import os, sys
from pathlib import Path
from bpr_durable_lease import DurableLeaseStore
root = Path(sys.argv[1])
store = DurableLeaseStore(root, sys.argv[2], required_uid=os.getuid())
store.acquire(
    release_ref='release:qa-child',
    run_ref='github:actions/child',
    previous_fingerprint=sys.argv[3],
    candidate_fingerprint=sys.argv[4],
)
os._exit(23)
"""
        env = os.environ.copy()
        scripts_dir = str(Path(__file__).resolve().parent)
        env["PYTHONPATH"] = scripts_dir + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                child_code,
                str(self.root),
                TARGET,
                PREVIOUS,
                CANDIDATE,
            ],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(self.store.inspect()["status"], "active")
        with self.assertRaises(LeaseReconciliationRequired):
            self.acquire()

    def test_live_lock_is_exclusive_and_released_on_handle_close(self):
        handle = self.acquire()
        with self.assertRaises(LeaseBusy):
            self.acquire()
        handle.close()
        # The journal still blocks; dropping flock alone cannot authorize work.
        with self.assertRaises(LeaseReconciliationRequired):
            self.acquire()

    def test_finish_rejects_unknown_target_and_keeps_lease_active(self):
        handle = self.acquire()
        with self.assertRaises(LeaseReconciliationRequired):
            handle.finish(observed_fingerprint=UNKNOWN)
        self.assertEqual(self.store.inspect()["status"], "active")
        handle.close()

    def test_completion_requires_smoke_and_rollback_requires_rollback_phase(self):
        handle = self.acquire()
        with self.assertRaisesRegex(LeaseError, "candidate-requires-verified-smoke"):
            handle.finish(observed_fingerprint=CANDIDATE)
        with self.assertRaisesRegex(LeaseError, "lease-phase-transition-invalid"):
            handle.checkpoint("deploy")
        for phase in ("preflight", "backup", "deploy", "smoke", "rollback"):
            handle.checkpoint(phase)
        result = handle.finish(observed_fingerprint=PREVIOUS)
        self.assertEqual(result["status"], "rolled-back")

    def test_corrupt_or_duplicate_json_fails_closed(self):
        self.root.joinpath("lease.json").write_text(
            '{"schema":"wrong","schema":"duplicate"}\n', encoding="utf-8"
        )
        os.chmod(self.root / "lease.json", 0o600)
        with self.assertRaises(LeaseStateInvalid):
            self.store.inspect()
        with self.assertRaises(LeaseStateInvalid):
            self.acquire()

    def test_unsafe_state_permissions_fail_closed(self):
        handle = self.acquire()
        handle.close()
        os.chmod(self.root / "lease.json", 0o644)
        with self.assertRaises(LeaseStateInvalid):
            self.store.inspect()

    def test_writable_nonsticky_state_parent_is_rejected(self):
        parent = self.root.parent / "writable-parent"
        parent.mkdir(mode=0o700)
        os.chmod(parent, 0o777)
        state_root = parent / "state"
        state_root.mkdir(mode=0o700)
        os.chmod(state_root, 0o700)
        with self.assertRaisesRegex(
            LeaseError, "lease-root-parent-permissions-invalid"
        ):
            DurableLeaseStore(
                state_root, TARGET, required_uid=os.getuid()
            )

    @unittest.skipUnless(
        hasattr(os, "geteuid") and os.geteuid() == 0,
        "requires root to model foreign owner",
    )
    def test_foreign_owner_writable_state_parent_is_rejected(self):
        parent = self.root.parent / "foreign-owner-parent"
        parent.mkdir(mode=0o700)
        state_root = parent / "state"
        state_root.mkdir(mode=0o700)
        os.chown(parent, 65534, 65534)
        with self.assertRaisesRegex(
            LeaseError, "lease-root-parent-owner-invalid"
        ):
            DurableLeaseStore(state_root, TARGET, required_uid=0)

    def test_active_reconciled_phase_is_corrupt(self):
        handle = self.acquire()
        handle.close()
        journal = self.root / "lease.json"
        state = json.loads(journal.read_text(encoding="utf-8"))
        state["phase"] = "reconciled"
        journal.write_text(json.dumps(state), encoding="utf-8")
        with self.assertRaises(LeaseStateInvalid):
            self.store.inspect()

    def test_symlink_journal_fails_closed(self):
        external = self.root.parent / "external.json"
        external.write_text(json.dumps({"status": "inactive"}), encoding="utf-8")
        os.symlink(external, self.root / "lease.json")
        with self.assertRaises(LeaseStateInvalid):
            self.store.inspect()
        with self.assertRaises(LeaseStateInvalid):
            self.acquire()

    def test_invalid_claims_are_rejected_before_lock_or_state_creation(self):
        with self.assertRaises(LeaseError):
            self.store.acquire(
                release_ref="../release",
                run_ref="github:actions/12345",
                previous_fingerprint=PREVIOUS,
                candidate_fingerprint=CANDIDATE,
            )
        with self.assertRaises(LeaseError):
            self.store.acquire(
                release_ref="release:qa",
                run_ref="github:actions/12345",
                previous_fingerprint=PREVIOUS,
                candidate_fingerprint=PREVIOUS,
            )
        self.assertIsNone(self.store.inspect())
        self.assertFalse((self.root / "lease.lock").exists())


if __name__ == "__main__":
    unittest.main()
