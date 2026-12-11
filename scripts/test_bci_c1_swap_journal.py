import copy
import os
from pathlib import Path
import tempfile
import unittest

import bakata_c1_swap_journal as c1
import bakata_prod_release_executor as executor
from test_bakata_prod_release_executor import backup_fixture, release_fixture, NOW


def ident(n):
    return format(n, "064x")


def record():
    return {"schema": c1.SCHEMA, "transaction": ident(1), "phase": "prepared",
            "old_release": "a"*40+"-"+"b"*64, "new_release": "c"*40+"-"+"d"*64,
            "old_policy": {"schema": "bakata-c1-wordpress-topology-v1",
                           "wordpress_id": ident(2), "gateway_id": ident(3),
                           "gateway_image": "sha256:"+ident(4), "app_network_id": ident(5),
                           "outbound_network_id": ident(6)},
            "candidate_id": None, "base_ip": "172.20.0.3",
            "base_network_id": ident(7), "database_id": ident(8)}


def outer_receipt(row, state="verifying"):
    return {"schema": executor.RECEIPT_SCHEMA, "c1_transaction": row["transaction"],
            "target": str(c1.up.RELEASES / row["new_release"]),
            "previous": str(c1.up.RELEASES / row["old_release"]),
            "runtime_required": True, "migration_policy": "no-data-change", "state": state}


def plan(row, slots=None, policy=None, **overrides):
    p = row["old_policy"]
    args = dict(slots=slots if slots is not None else
                {"canonical": p["wordpress_id"], "previous": None, "next": None},
                policy=p if policy is None else policy, pointer_release=row["old_release"],
                database_id=row["database_id"], gateway_id=p["gateway_id"],
                base_network_id=row["base_network_id"], app_network_id=p["app_network_id"],
                outbound_network_id=p["outbound_network_id"],
                outer=outer_receipt(row, "succeeded" if row["phase"] == "committed" else "verifying"))
    args.update(overrides)
    return c1.recovery_plan(row, **args)


class RecoveryPlanTests(unittest.TestCase):
    def test_prepared_retains_original(self):
        row = record()
        result = plan(row)
        self.assertEqual(result["state"], "rollback-required")
        self.assertNotIn("remove-verified-candidate", [x["action"] for x in result["actions"]])

    def test_unknown_candidate_after_create_before_journal_is_never_removed(self):
        row = record()
        result = plan(row, {"canonical": None, "previous": ident(2), "next": ident(9)})
        self.assertEqual(result, {"state": "reconciliation-required",
                                  "reason": "unknown-container", "actions": []})

    def test_candidate_recorded_rollback_exact_identity(self):
        row = c1.advance(record(), "candidate-recorded", ident(9))
        result = plan(row, {"canonical": None, "previous": ident(2), "next": ident(9)})
        self.assertEqual(result["state"], "rollback-required")
        self.assertIn({"action": "remove-verified-candidate", "id": ident(9)}, result["actions"])

    def test_policy_landed_before_journal_advance(self):
        row = c1.advance(record(), "candidate-recorded", ident(9))
        result = plan(row, {"canonical": ident(9), "previous": ident(2), "next": None},
                      dict(row["old_policy"], wordpress_id=ident(9)),
                      pointer_release=row["new_release"])
        self.assertEqual(result["state"], "rollback-required")
        self.assertEqual(result["actions"][0]["release"], row["old_release"])

    def test_verified_not_committed_still_rolls_back(self):
        row = c1.advance(c1.advance(c1.advance(record(), "candidate-recorded", ident(9)),
                                    "policy-updated"), "verified")
        result = plan(row, {"canonical": ident(9), "previous": ident(2), "next": None},
                      dict(row["old_policy"], wordpress_id=ident(9)),
                      pointer_release=row["new_release"])
        self.assertEqual(result["state"], "rollback-required")

    def test_committed_only_retires_exact_previous_after_verification(self):
        verified = c1.advance(c1.advance(c1.advance(record(), "candidate-recorded", ident(9)),
                              "policy-updated"), "verified")
        row = c1.advance(verified, "committed", outer=outer_receipt(verified, "succeeded"),
                         pointer_release=verified["new_release"])
        result = plan(row, {"canonical": ident(9), "previous": ident(2), "next": None},
                      dict(row["old_policy"], wordpress_id=ident(9)),
                      pointer_release=row["new_release"])
        self.assertEqual(result["state"], "verify-committed")
        self.assertEqual(result["actions"][0]["id"], ident(9))
        self.assertEqual(result["actions"][1], {"action":"retire-verified-previous", "id":ident(2)})
        self.assertEqual(plan(row)["state"], "reconciliation-required")

    def test_outer_commit_after_inner_verified_never_rolls_back(self):
        row = c1.advance(c1.advance(c1.advance(record(), "candidate-recorded", ident(9)),
                                    "policy-updated"), "verified")
        slots = {"canonical": ident(9), "previous": ident(2), "next": None}
        policy = dict(row["old_policy"], wordpress_id=ident(9))
        result = plan(row, slots, policy, pointer_release=row["new_release"],
                      outer=outer_receipt(row, "succeeded"))
        self.assertEqual(result["state"], "finalize-commit")
        self.assertEqual([x["action"] for x in result["actions"]],
                         ["verify-canonical-and-upstream", "persist-inner-commit",
                          "retire-verified-previous", "record-terminal-evidence"])
        self.assertEqual(plan(row, {**slots, "previous": None}, policy,
                             pointer_release=row["new_release"],
                             outer=outer_receipt(row, "succeeded"))["actions"], [])

    def test_missing_stale_or_failed_outer_evidence_blocks(self):
        row = record()
        for evidence in (None, {**outer_receipt(row), "c1_transaction": ident(99)},
                         outer_receipt(row, "reconciliation-required"),
                         {**outer_receipt(row), "target": "/foreign"}):
            self.assertEqual(plan(row, outer=evidence)["actions"], [])

    def test_commit_requires_outer_success_and_target_pointer(self):
        row = c1.advance(c1.advance(c1.advance(record(), "candidate-recorded", ident(9)),
                                    "policy-updated"), "verified")
        for outer, pointer in ((None, row["new_release"]),
                               (outer_receipt(row), row["new_release"]),
                               (outer_receipt(row, "succeeded"), row["old_release"])):
            with self.assertRaisesRegex(ValueError, "outer-release-commit-unverified"):
                c1.advance(row, "committed", outer=outer, pointer_release=pointer)

    def test_drift_blocks_without_actions(self):
        row = record()
        for change in ({"database_id": ident(10)}, {"gateway_id": ident(10)},
                       {"base_network_id": ident(10)}, {"app_network_id": ident(10)},
                       {"outbound_network_id": ident(10)}, {"pointer_release": "foreign"}):
            with self.subTest(change=change):
                self.assertEqual(plan(row, **change)["actions"], [])
        self.assertEqual(plan(row, {"canonical": None, "previous": None, "next": None})["actions"], [])

    def test_phase_and_identity_cannot_be_skipped_or_replaced(self):
        with self.assertRaises(ValueError):
            c1.advance(record(), "verified")
        row = c1.advance(record(), "candidate-recorded", ident(9))
        with self.assertRaises(ValueError):
            c1.advance(row, "policy-updated", ident(10))
        for change in ({"base_ip":"172.30.246.3"}, {"candidate_id":ident(2)},
                       {"old_release": "../foreign"}):
            with self.assertRaises(ValueError):
                c1.validate(dict(row, **change))


@unittest.skipUnless(os.name == "posix", "POSIX release pointer")
class OuterJournalTests(unittest.TestCase):
    def test_real_executor_binds_every_receipt_to_transaction(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                old = release_fixture(root / "releases", "old")
                new = release_fixture(root / "releases", "new")
                backup = backup_fixture(root / "backups")
                pointer, journal, marker = (root / name for name in ("current", "journal", "marker"))
                executor._point(pointer, old)
                seen = []
                def apply(release):
                    seen.append(executor.read_journal(journal)["c1_transaction"])
                    if fail and release == new:
                        raise RuntimeError("injected")
                args = dict(release=new, backup=backup, current=pointer, journal=journal,
                            marker=marker, lock_factory=lambda: executor.operations_lock(root/"lock"),
                            smoke=lambda: None, now=NOW, runtime_apply=apply,
                            runtime_preflight=lambda: None, migration_policy="no-data-change",
                            c1_transaction=ident(1),
                            c1_finalize=lambda row: {"state": "committed" if row["state"] == "succeeded" else "rolled-back",
                                                     "transaction": row["c1_transaction"]})
                if fail:
                    with self.assertRaisesRegex(ValueError, "smoke-failed-rolled-back"):
                        executor.install(**args)
                else:
                    executor.install(**args)
                self.assertEqual(seen, [ident(1)] * (2 if fail else 1))
                receipt = executor.read_journal(journal)
                self.assertEqual(receipt["c1_transaction"], ident(1))
                self.assertEqual(receipt["state"], "rolled-back" if fail else "succeeded")
                self.assertEqual(pointer.resolve(), old if fail else new)


@unittest.skipUnless(os.name == "posix", "POSIX journal custody")
class JournalTests(unittest.TestCase):
    def test_reopen_after_each_durable_transition_and_cas(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"transaction.json"
            journal = c1.Journal(path)
            row = journal.begin(record())
            self.assertEqual(c1.Journal(path).read(), row)
            with self.assertRaises(ValueError):
                journal.begin(record())
            old = row
            for phase in c1.PHASES[1:]:
                row = journal.transition(row, phase, ident(9) if phase == "candidate-recorded" else None,
                                         outer=outer_receipt(row, "succeeded") if phase == "committed" else None,
                                         pointer_release=row["new_release"])
                self.assertEqual(c1.Journal(path).read(), row)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(ValueError):
                journal.transition(old, "candidate-recorded", ident(10))
            self.assertEqual(journal.read(), row)

    def test_insecure_mode_and_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"transaction.json"
            journal = c1.Journal(path)
            journal.begin(record())
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                journal.read()
            path.unlink()
            other = Path(folder)/"foreign"
            other.write_text("foreign")
            path.symlink_to(other)
            with self.assertRaises(ValueError):
                journal.read()
            self.assertEqual(other.read_text(), "foreign")


if __name__ == "__main__":
    unittest.main()
