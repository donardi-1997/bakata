"""Offline tests for the Host side of a pull rollback release.

No AWS, no network, no installer, no SSM, no latch. A real temporary
filesystem holds the binding, releases, journal and marker; the pointer and the
atomic switch are injected so every scenario is deterministic on Windows, and
the real symlink switch is exercised on POSIX only (skipped elsewhere with an
explicit reason). The produced evidence is validated with the *Control*
library (``release_pull_closeout``), which is the schema's source of truth.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import types
import unittest
from unittest import mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_prod_release_executor as prod_executor  # noqa: E402
import host_agent_cli as cli  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_install as install  # noqa: E402
import host_agent_rollback as rollback  # noqa: E402
import release_pull_closeout as control  # noqa: E402

import test_bci_host_agent as fixture  # noqa: E402
from test_bci_host_agent_install import InstallHarness  # noqa: E402

HOST = fixture.HOST
NOW = fixture.NOW
CID = "7" * 64
OP = "a" * 64
OBSERVER = "operator.rollback-1"
THIRD = "c" * 40 + "-" + "d" * 64


@contextlib.contextmanager
def install_primitives():
    """Cross-platform stand-in for the POSIX-only journal primitives."""
    patches = [mock.patch.object(prod_executor, "_sync_directory",
                                 lambda path: None)]
    if not hasattr(os, "O_NOFOLLOW"):
        patches.append(mock.patch.object(os, "O_NOFOLLOW", 0, create=True))
    with contextlib.ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        yield


class RollbackHarness:
    """Install fixtures + an injectable pointer/switch, never a real installer."""

    def __init__(self, test):
        self.h = InstallHarness(test)
        self.root = self.h.h.root
        self.releases = self.h.h.releases
        self.current = self.h.h.current
        self.marker = self.h.marker
        self.previous = self.h.h.previous
        self.target = self.h.staged
        self.pointer = ("link", str(self.target))
        self.switches = []
        self.recover_calls = []

    @property
    def lock_events(self):
        return self.h.h.lock_events

    @property
    def lock_held(self):
        return self.h.h.lock_held

    # -- world -------------------------------------------------------------

    def write_journal(self, state_name, **extra):
        row = {"schema": install.JOURNAL_SCHEMA, "state": state_name,
               "target": str(self.target), "previous": str(self.previous)}
        row.update(extra)
        self.h.journal.parent.mkdir(parents=True, exist_ok=True)
        self.h.journal.write_bytes(envelope.canonical(row))
        return row

    def journal_row(self):
        return prod_executor.read_journal(self.h.journal)

    def journal_bytes(self):
        return self.h.journal.read_bytes()

    def leave_marker(self):
        self.h.marker.parent.mkdir(parents=True, exist_ok=True)
        self.h.marker.write_bytes(b"")

    # -- seams -------------------------------------------------------------

    def switch(self, current, previous):
        self.switches.append(
            (str(current), str(previous), self.h.h.lock_held))
        self.pointer = ("link", str(previous))
        return str(previous)

    def recover(self, **kwargs):
        self.recover_calls.append((kwargs, self.h.h.lock_held))
        row = prod_executor.read_journal(kwargs["journal"])
        prod_executor.write_journal(kwargs["journal"], dict(
            row, state="rolled-back", recovered=True,
            recovery_scope="pointer-only", commercial_recovery_verified=False))
        self.pointer = ("link", str(self.previous))
        return {"state": "rolled-back", "recovery_scope": "pointer-only",
                "commercial_recovery_verified": False}

    def executor(self, **overrides):
        options = dict(
            binding_path=self.h.binding_path,
            utcnow=self.h.h.clock.now,
            fsync_dir=lambda path: None,
            pointer=lambda path: self.pointer,
            switch=self.switch,
            recover=self.recover,
            custody_uid=self.h.h.custody_uid,
            operations_lock=self.h.h.fake_operations_lock,
            verify_runtime=self.h.h.verifier)
        options.update(overrides)
        return rollback.RollbackExecutor(HOST, **options)

    def execute(self, executor=None, **overrides):
        arguments = dict(correlation_id=CID, operation_id=OP, observer=OBSERVER)
        arguments.update(overrides)
        with install_primitives():
            return (executor or self.executor()).execute(**arguments)


class SchemaMirrorTests(unittest.TestCase):
    """The Host mirrors Control exactly; Control is the consumer."""

    def test_mirrored_constants_match_release_pull_closeout(self):
        self.assertEqual(rollback.SCHEMA, control.HOST_RECOVERY_SCHEMA)
        self.assertEqual(rollback.FIELDS, control.HOST_RECOVERY_FIELDS)
        self.assertEqual(set(rollback.JOURNAL_STATES),
                         set(control.HOST_RECOVERY_JOURNAL))
        self.assertEqual(rollback.OBSERVER.pattern, control.OBSERVER.pattern)

    def test_evidence_is_accepted_by_control_and_builds_a_rollback_release(self):
        harness = RollbackHarness(self)
        harness.write_journal("reconciliation-required")
        harness.leave_marker()
        evidence = harness.execute().evidence
        control.validate_host_recovery(
            evidence, correlation_id=CID, operation_id=OP, host_id=HOST)
        record, payload = control.build_rollback_release(
            plan={"correlation_id": CID}, operation_id=OP,
            latch_claim={"row": {"generation": 3}, "version_id": "v-1",
                         "etag": '"0123456789abcdef0123456789abcdef"'},
            receipt_state="absent", receipt_reference=None,
            host_recovery=evidence,
            successor={"correlation_id": "a" * 64,
                       "request_sha256": "b" * 64},
            now=NOW)
        self.assertEqual(record["schema"], control.ROLLBACK_SCHEMA)
        self.assertEqual(record["host_recovery_sha256"],
                         control._sha(evidence))
        self.assertEqual(payload, control.dual.payload_sha256(record))

    def test_validate_evidence_rejects_tampering(self):
        harness = RollbackHarness(self)
        harness.write_journal("rolled-back")
        harness.pointer = ("link", str(harness.previous))
        evidence = harness.execute().evidence
        self.assertEqual(rollback.validate_evidence(evidence), evidence)
        for mutate in (
                dict(evidence, installation_marker="present"),
                dict(evidence, journal_state="reconciliation-required"),
                dict(evidence, current_release="short"),
                dict(evidence, observer="UPPER"),
                dict(evidence, observed_at="2026-12-16T12:00:00"),
                dict(evidence, schema="other"),
                dict(evidence, extra="x")):
            with self.subTest(mutate=mutate):
                with self.assertRaises(ValueError):
                    rollback.validate_evidence(mutate)
        missing = dict(evidence)
        missing.pop("operation_id")
        with self.assertRaises(ValueError):
            rollback.validate_evidence(missing)


class RollbackExecutionTests(unittest.TestCase):
    def setUp(self):
        self.h = RollbackHarness(self)

    # -- helpers -----------------------------------------------------------

    def assert_no_install_cid_latch_or_runner(self):
        self.assertIsNone(self.h.h.local.read_install_cid(CID))
        self.assertEqual(self.h.h.latch_client.puts, [])
        self.assertEqual(self.h.h.runner.calls, [])

    def assert_refused(self, **overrides):
        with self.assertRaises(rollback.RollbackBlocked):
            self.h.execute(**overrides)

    # -- positive ----------------------------------------------------------

    def test_latched_pointer_at_target_reverts_to_verified_previous(self):
        self.h.write_journal("reconciliation-required")
        self.h.leave_marker()
        events = len(self.h.lock_events)
        result = self.h.execute()
        self.assertEqual(result.journal_state, "rolled-back")
        self.assertTrue(result.pointer_reverted)
        self.assertTrue(result.marker_removed)
        self.assertEqual(self.h.pointer, ("link", str(self.h.previous)))
        self.assertEqual(len(self.h.switches), 1)
        # The switch ran while the shared operations lock was held.
        self.assertTrue(self.h.switches[0][2])
        self.assertEqual(self.h.lock_events[events:],
                         ["acquired", "released"])
        self.assertEqual(self.h.journal_row()["state"], "rolled-back")
        self.assertIs(self.h.journal_row()["commercial_recovery_verified"],
                      False)
        self.assertFalse(self.h.marker.exists())
        self.assertEqual(result.evidence, {
            "schema": rollback.SCHEMA, "correlation_id": CID,
            "operation_id": OP, "host_id": HOST,
            "journal_state": "rolled-back", "installation_marker": "absent",
            "current_release": self.h.previous.name,
            "observed_at": NOW.isoformat(), "observer": OBSERVER})
        self.assert_no_install_cid_latch_or_runner()

    def test_latched_pointer_already_previous_only_terminalizes_journal(self):
        self.h.write_journal("reconciliation-required")
        self.h.pointer = ("link", str(self.h.previous))
        result = self.h.execute()
        self.assertFalse(result.pointer_reverted)
        self.assertEqual(self.h.switches, [])
        self.assertEqual(self.h.journal_row()["state"], "rolled-back")

    def test_switching_journal_reuses_recover_under_lock(self):
        self.h.write_journal("switching")
        self.h.leave_marker()
        result = self.h.execute()
        self.assertEqual(result.journal_state, "rolled-back")
        self.assertEqual(len(self.h.recover_calls), 1)
        self.assertTrue(self.h.recover_calls[0][1])
        self.assertEqual(self.h.journal_row()["state"], "rolled-back")
        self.assertFalse(self.h.marker.exists())

    def test_succeeded_journal_attests_current_release_without_switch(self):
        self.h.write_journal("succeeded")
        result = self.h.execute()
        self.assertEqual(result.journal_state, "succeeded")
        self.assertFalse(result.pointer_reverted)
        self.assertEqual(self.h.switches, [])
        self.assertEqual(self.h.recover_calls, [])
        self.assertEqual(result.evidence["current_release"],
                         self.h.target.name)
        self.assertEqual(self.h.journal_row()["state"], "succeeded")

    def test_rolled_back_journal_is_idempotent(self):
        self.h.write_journal("rolled-back")
        self.h.pointer = ("link", str(self.h.previous))
        before = self.h.journal_bytes()
        result = self.h.execute()
        self.assertEqual(result.journal_state, "rolled-back")
        self.assertEqual(self.h.journal_bytes(), before)
        self.assertEqual(self.h.switches, [])

    def test_clean_host_attests_without_mutation(self):
        self.h.pointer = ("link", str(self.h.previous))
        result = self.h.execute()
        self.assertEqual(result.journal_state, "clean")
        self.assertEqual(result.evidence["current_release"],
                         self.h.previous.name)
        self.assertFalse(self.h.h.journal.exists())

    def test_second_execution_never_switches_again(self):
        self.h.write_journal("reconciliation-required")
        self.h.leave_marker()
        first = self.h.execute()
        after_first = self.h.journal_bytes()
        second = self.h.execute()
        self.assertEqual(len(self.h.switches), 1)
        self.assertEqual(self.h.journal_bytes(), after_first)
        self.assertEqual(first.journal_state, second.journal_state)
        self.assertTrue(first.pointer_reverted)
        self.assertFalse(second.pointer_reverted)
        self.assertEqual(second.evidence["current_release"],
                         self.h.previous.name)

    # -- fail-closed -------------------------------------------------------

    def test_ambiguous_pointer_is_refused_without_mutation(self):
        for state_name in ("reconciliation-required", "switching", "rolled-back",
                           "succeeded"):
            with self.subTest(state=state_name):
                self.h.write_journal(state_name)
                self.h.leave_marker()
                self.h.pointer = ("link", str(self.h.releases / THIRD))
                before = self.h.journal_bytes()
                self.assert_refused()
                self.assertEqual(self.h.journal_bytes(), before)
                self.assertTrue(self.h.marker.exists())
                self.assertEqual(self.h.switches, [])
                self.assertEqual(self.h.recover_calls, [])

    def test_invalid_pointer_kind_is_refused(self):
        self.h.write_journal("reconciliation-required")
        for pointer in (("invalid", None), ("absent", None)):
            with self.subTest(pointer=pointer):
                self.h.pointer = pointer
                self.assert_refused()
                self.assertEqual(self.h.journal_row()["state"],
                                 "reconciliation-required")

    def test_undeterminable_journal_is_refused(self):
        cases = {
            "invalid-json": b"{not json",
            "foreign-schema": envelope.canonical(
                {"schema": "other", "state": "switching"}),
            "no-previous": envelope.canonical(
                {"schema": install.JOURNAL_SCHEMA,
                 "state": "reconciliation-required",
                 "target": str(self.h.target), "previous": None}),
            "relative-target": envelope.canonical(
                {"schema": install.JOURNAL_SCHEMA,
                 "state": "reconciliation-required",
                 "target": "releases/x", "previous": str(self.h.previous)}),
            "foreign-release": envelope.canonical(
                {"schema": install.JOURNAL_SCHEMA,
                 "state": "reconciliation-required",
                 "target": str(self.h.target),
                 "previous": str(self.h.root / ("9" * 40 + "-" + "8" * 64))}),
            "same-release": envelope.canonical(
                {"schema": install.JOURNAL_SCHEMA,
                 "state": "reconciliation-required",
                 "target": str(self.h.target),
                 "previous": str(self.h.target)}),
            "unknown-state": envelope.canonical(
                {"schema": install.JOURNAL_SCHEMA, "state": "starting",
                 "target": str(self.h.target),
                 "previous": str(self.h.previous)}),
        }
        for name, raw in cases.items():
            with self.subTest(case=name):
                self.h.h.journal.parent.mkdir(parents=True, exist_ok=True)
                self.h.h.journal.write_bytes(raw)
                self.h.pointer = ("link", str(self.h.target))
                self.assert_refused()
                self.assertEqual(self.h.switches, [])
                self.assertEqual(self.h.recover_calls, [])

    def test_absent_journal_with_a_marker_is_refused(self):
        self.h.leave_marker()
        self.assert_refused()
        self.assertTrue(self.h.marker.exists())

    def test_previous_release_that_does_not_verify_is_refused(self):
        self.h.write_journal("reconciliation-required")
        broken = self.h.releases / ("9" * 40 + "-" + "8" * 64)
        broken.mkdir()
        (broken / "runtime-manifest.json").write_bytes(b"{}")
        row = self.h.journal_row()
        self.h.h.journal.write_bytes(envelope.canonical(dict(
            row, previous=str(broken))))
        self.assert_refused()
        self.assertEqual(self.h.switches, [])

    def test_recover_that_stays_ambiguous_is_refused(self):
        self.h.write_journal("switching")
        self.h.leave_marker()

        def stuck(**kwargs):
            self.h.recover_calls.append((kwargs, self.h.h.lock_held))
            return {"state": "reconciliation-required"}

        with self.assertRaises(rollback.RollbackBlocked):
            self.h.execute(executor=self.h.executor(recover=stuck))
        self.assertTrue(self.h.marker.exists())

    def test_runtime_transaction_without_adapter_is_refused_before_recover(self):
        self.h.write_journal("verifying", runtime_required=True,
                       migration_policy="backward-compatible")
        self.assert_refused()
        self.assertEqual(self.h.recover_calls, [])

    def test_invalid_arguments_are_refused(self):
        for kwargs in ({"correlation_id": "short"},
                       {"operation_id": "Z" * 64},
                       {"observer": "with space"},
                       {"observer": ""}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(rollback.RollbackBlocked):
                    self.h.execute(**kwargs)
        self.assertEqual(self.h.switches, [])

    def test_foreign_marker_is_refused(self):
        self.h.write_journal("rolled-back")
        self.h.pointer = ("link", str(self.h.previous))
        self.h.marker.mkdir()
        self.assert_refused()
        self.assertTrue(self.h.marker.exists())


@unittest.skipUnless(os.name == "posix",
                     "atomic symlink switch needs POSIX symlinks")
class RealPointerSwitchTests(unittest.TestCase):
    """The real ``_point`` transaction, as a non-root user in a temp tree."""

    def test_real_switch_moves_current_to_previous(self):
        harness = RollbackHarness(self)
        harness.write_journal("reconciliation-required")
        harness.leave_marker()
        os.symlink(harness.target, harness.current)
        executor = harness.executor(switch=None, pointer=None)
        with install_primitives():
            result = executor.execute(correlation_id=CID, operation_id=OP,
                                      observer=OBSERVER)
        self.assertTrue(result.pointer_reverted)
        self.assertEqual(os.readlink(harness.current),
                         str(harness.previous))
        self.assertEqual(harness.journal_row()["state"], "rolled-back")
        self.assertFalse(harness.marker.exists())


class RollbackCliTests(unittest.TestCase):
    def setUp(self):
        self.h = RollbackHarness(self)
        self.h.write_journal("rolled-back")
        self.h.pointer = ("link", str(self.h.previous))

    def _args(self):
        return types.SimpleNamespace(
            registry="unused", state_dir=self.h.h.local.root,
            deploy_binding=self.h.h.binding_path,
            correlation_id=CID, operation_id=OP, observer=OBSERVER)

    def test_cli_rollback_release_is_local_only_and_exit_codes_are_closed(self):
        out = io.StringIO()
        with patch.object(cli.identity.HostIdentity, "load",
                          return_value=cli.identity.HostIdentity(HOST, 1)), \
                patch.object(cli.rollback.RollbackExecutor, "execute",
                             wraps=self.h.executor().execute), \
                patch.object(cli, "_build_client") as build, \
                patch("sys.stdout", out):
            self.assertEqual(cli._run_rollback_release(self._args()), 0)
            build.assert_not_called()
        row = json.loads(out.getvalue())
        self.assertEqual(row["state"], "recovered")
        self.assertEqual(row["evidence"]["journal_state"], "rolled-back")
        out = io.StringIO()
        with patch.object(cli.identity.HostIdentity, "load",
                          return_value=cli.identity.HostIdentity(HOST, 1)), \
                patch.object(cli.rollback.RollbackExecutor, "execute",
                             side_effect=rollback.RollbackBlocked(
                                 "rollback-pointer-ambiguous")), \
                patch("sys.stdout", out):
            self.assertEqual(cli._run_rollback_release(self._args()), 2)
        self.assertEqual(json.loads(out.getvalue()),
                         {"state": "blocked",
                          "reason": "rollback-pointer-ambiguous"})

    def test_cli_rollback_release_requires_registry_and_no_executor_mode(self):
        for argv in (["rollback-release", "--correlation-id", CID,
                      "--operation-id", OP, "--observer", OBSERVER],
                     ["--registry", "r", "rollback-release", "--install-only",
                      "--correlation-id", CID, "--operation-id", OP,
                      "--observer", OBSERVER]):
            with self.subTest(argv=argv), patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    cli.main(argv)
                self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
