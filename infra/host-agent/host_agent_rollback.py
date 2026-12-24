"""Offline Host execution of a pull rollback release.

The Control side closes a pull generation whose install did not end
``succeeded-verified`` with a ``bakata-control-pull-dispatch-rollback-release-v1``
record (``infra/ops-control/release_pull_closeout.py``). That record embeds the
digest of a human-attested ``bakata-control-pull-host-recovery-evidence-v1``
row: the marker is gone, the release journal is terminal and the Host points at
a verified release again. This module is the Host half that produces that
evidence from the real local state; Control remains the only verifier and
signer of the release itself.

Boundaries (the same ones as ``release.install``'s reconciliation):

- it runs under the shared persistent operations lock
  (``bakata_prod_release_executor.operations_lock``) and reuses that module's
  journal reader/writer, release verifier and atomic pointer switch;
- it never invokes the fixed installer, never reads or consumes a correlation
  id and never reads or writes the Control dispatch latch;
- it never promotes a new release: the only pointer move is *back* to the
  ``previous`` release recorded by the installer journal, after verifying it;
- every ambiguity (pointer on a third release, journal without a usable
  target/previous pair, contradictory terminal state, unreadable marker)
  refuses without further mutation and leaves the journal blocking.

The evidence schema is mirrored from Control on purpose: the Host runtime
must not import the Control package. ``scripts/test_bci_host_agent_rollback.py``
pins every mirrored constant and validates the produced row with Control's own
``validate_host_recovery`` and ``build_rollback_release``.
"""
import contextlib
import datetime as dt
import os
from dataclasses import dataclass
from pathlib import Path
import re

import host_agent_envelope as envelope
import host_agent_install as install
import host_agent_stage as stage

# --- mirrored Control contract ------------------------------------------------
#
# Source of truth: infra/ops-control/release_pull_closeout.py
# (HOST_RECOVERY_SCHEMA/HOST_RECOVERY_FIELDS/HOST_RECOVERY_JOURNAL/OBSERVER).
# release_receipt_admission.RELEASE_NAME is stage.RELEASE_NAME.

SCHEMA = "bakata-control-pull-host-recovery-evidence-v1"
FIELDS = frozenset((
    "schema", "correlation_id", "operation_id", "host_id", "journal_state",
    "installation_marker", "current_release", "observed_at", "observer"))
# Journal states Control admits as terminal/non-blocking evidence. ``clean``
# is an absent journal, the other two are the executor's terminal states.
JOURNAL_STATES = ("clean", "rolled-back", "succeeded")
OBSERVER = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")

# Journal states this module knows how to finish. ``switching``/``verifying``
# are the executor's recoverable mid-transaction states; the others are
# terminal or were latched for manual procedure.
RECONCILABLE = frozenset(("switching", "verifying"))
LATCHED = "reconciliation-required"


class RollbackBlocked(RuntimeError):
    """A contract gate refused; nothing was sealed. The caller reports it."""


@dataclass(frozen=True)
class Recovery:
    """Closed result: the Control evidence row and what the Host really did."""

    evidence: dict
    journal_state: str
    pointer_reverted: bool
    marker_removed: bool


def validate_evidence(row):
    """Closed evidence schema (mirror of Control's ``validate_host_recovery``)."""
    if (type(row) is not dict or set(row) != FIELDS
            or row.get("schema") != SCHEMA
            or row.get("journal_state") not in JOURNAL_STATES
            or row.get("installation_marker") != "absent"
            or not envelope._matches(row.get("current_release"),
                                     stage.RELEASE_NAME)
            or not isinstance(row.get("observer"), str)
            or OBSERVER.fullmatch(row["observer"]) is None
            or not envelope._matches(row.get("host_id"), envelope.HOST_ID)
            or not install._hex(row.get("correlation_id"))
            or not install._hex(row.get("operation_id"))):
        raise ValueError("invalid-host-recovery")
    try:
        stamp = dt.datetime.fromisoformat(row.get("observed_at"))
        if stamp.tzinfo is None or stamp.astimezone(
                dt.timezone.utc).isoformat() != row["observed_at"]:
            raise ValueError("noncanonical")
    except (TypeError, ValueError, OverflowError):
        raise ValueError("invalid-host-recovery") from None
    return row


def _same(left, right):
    try:
        left, right = os.fspath(left), os.fspath(right)
    except TypeError:
        return False
    return (isinstance(left, str) and isinstance(right, str)
            and os.path.normpath(left) == os.path.normpath(right))


class RollbackExecutor(install.InstallExecutor):
    """Finish one rollback generation locally and seal the recovery evidence.

    It inherits the read-only binding, the shared operations custody and the
    pointer/marker helpers of the install executor; it adds no latch, no
    correlation custody and no installer invocation.
    """

    def __init__(self, host_id, *, switch=None, **options):
        # ``state`` is required by the install executor but never read here:
        # a rollback consumes no CID, so no local correlation custody exists.
        # The inherited seams cover pointer observation (``pointer``), journal
        # recovery (``recover``) and its runtime adapter (``runtime_apply``/
        # ``smoke``); only the atomic switch needs a new seam.
        options.setdefault("state", None)
        super().__init__(None, host_id, **options)
        self._rollback_switch = switch

    # -- entry -----------------------------------------------------------------

    def execute(self, *, correlation_id, operation_id, observer):
        """Recover the Host and return the ``Recovery`` evidence.

        The shared operations lock is held for every read and every mutation.
        A refusal raises :class:`RollbackBlocked` and never seals evidence.
        """
        if not install._hex(correlation_id) or not install._hex(operation_id):
            raise RollbackBlocked("rollback-invalid")
        if not isinstance(observer, str) or OBSERVER.fullmatch(observer) is None:
            raise RollbackBlocked("rollback-invalid")
        binding = self._binding()
        custody = self._custody(binding)
        try:
            with custody._operations_guard():
                return self._execute_locked(
                    custody, binding, correlation_id=correlation_id,
                    operation_id=operation_id, observer=observer)
        except RollbackBlocked:
            raise
        except stage.StageError as exc:
            reason = str(exc)
            raise RollbackBlocked(
                reason if reason in install.BLOCKED_REASONS
                else "rollback-unverified") from None
        except Exception:
            raise RollbackBlocked("rollback-unverified") from None

    # -- locked transaction ------------------------------------------------------

    def _execute_locked(self, custody, binding, *, correlation_id, operation_id,
                        observer):
        import bakata_prod_release_executor as executor

        marker = binding.coordination["installation_marker"]
        current = binding.coordination["current_pointer"]
        journal_path = custody.journal_path
        marker_kind = self._marker_kind(marker)
        if marker_kind == "invalid":
            raise RollbackBlocked("rollback-marker-invalid")
        try:
            row = executor.read_journal(journal_path)
        except Exception:
            raise RollbackBlocked("rollback-journal-unavailable") from None
        if row is None:
            # Nothing was journaled: the only honest evidence is a clean Host
            # whose pointer is a verified release and whose marker is absent.
            if marker_kind != "absent":
                raise RollbackBlocked("rollback-journal-absent")
            kind, observed = self._pointer(current)
            if kind != "link":
                raise RollbackBlocked("rollback-pointer-ambiguous")
            release = self._verified_release(custody, observed)
            return self._seal("clean", release, correlation_id=correlation_id,
                              operation_id=operation_id, observer=observer)
        if type(row) is not dict:
            raise RollbackBlocked("rollback-journal-undeterminable")
        state_name = row.get("state")
        if state_name in RECONCILABLE:
            return self._recover_mid_transaction(
                custody, row, marker=marker, marker_kind=marker_kind,
                journal_path=journal_path, current=current,
                correlation_id=correlation_id, operation_id=operation_id,
                observer=observer)
        if state_name == LATCHED:
            return self._recover_latched(
                custody, row, marker=marker, marker_kind=marker_kind,
                journal_path=journal_path, current=current,
                correlation_id=correlation_id, operation_id=operation_id,
                observer=observer)
        if state_name == "succeeded":
            # A verified install whose deployment degraded: the journal is
            # terminal and there is nothing to undo in it (closeout §4.3).
            # The evidence attests the still-current release; the rollback
            # itself is the successor generation.
            target = self._journal_release(custody, row.get("target"))
            if not self._pointer_matches(current, target):
                raise RollbackBlocked("rollback-pointer-ambiguous")
            self._verified_release(custody, target)
            removed = self._drop_stale_marker(marker, marker_kind)
            return self._seal("succeeded", target,
                              correlation_id=correlation_id,
                              operation_id=operation_id, observer=observer,
                              marker_removed=removed)
        if state_name == "rolled-back":
            previous = self._journal_release(custody, row.get("previous"))
            self._verified_release(custody, previous)
            if not self._pointer_matches(current, previous):
                raise RollbackBlocked("rollback-pointer-ambiguous")
            removed = self._drop_stale_marker(marker, marker_kind)
            # Idempotent replay: the pointer is already on the verified
            # previous release, so nothing is switched or rewritten again.
            return self._seal("rolled-back", previous,
                              correlation_id=correlation_id,
                              operation_id=operation_id, observer=observer,
                              marker_removed=removed)
        raise RollbackBlocked("rollback-journal-undeterminable")

    def _recover_mid_transaction(self, custody, row, *, marker, marker_kind,
                                 journal_path, current, correlation_id,
                                 operation_id, observer):
        """``switching``/``verifying``: reuse ``recover()``, verify its end."""
        import bakata_prod_release_executor as executor

        target = self._journal_release(custody, row.get("target"))
        previous = self._journal_release(custody, row.get("previous"))
        if _same(target, previous):
            raise RollbackBlocked("rollback-journal-undeterminable")
        self._verified_release(custody, previous)
        kind, observed = self._pointer(current)
        if kind != "link" or not (_same(observed, target)
                                  or _same(observed, previous)):
            raise RollbackBlocked("rollback-pointer-ambiguous")
        if row.get("runtime_required") and self._recover_runtime_apply is None:
            raise RollbackBlocked("rollback-runtime-adapter-required")
        recover_fn = self._recover or executor.recover
        try:
            result = recover_fn(
                current=Path(current), journal=Path(journal_path),
                smoke=self._recover_smoke, runtime_apply=self._recover_runtime_apply,
                # This method already holds the one real operations lock.
                lock_factory=contextlib.nullcontext)
            after = executor.read_journal(journal_path)
        except Exception:
            raise RollbackBlocked("rollback-recover-failed") from None
        if (type(result) is not dict or result.get("state") != "rolled-back"
                or type(after) is not dict or after.get("state") != "rolled-back"
                or not self._pointer_matches(current, previous)):
            raise RollbackBlocked("rollback-recover-ambiguous")
        removed = self._drop_stale_marker(marker, marker_kind)
        return self._seal("rolled-back", previous,
                          correlation_id=correlation_id,
                          operation_id=operation_id, observer=observer,
                          marker_removed=removed)

    def _recover_latched(self, custody, row, *, marker, marker_kind,
                         journal_path, current, correlation_id, operation_id,
                         observer):
        """``reconciliation-required``: the documented manual cleanup, as code.

        ``recover()`` never clears this state, so - exactly like the human
        procedure of ``docs/host-pull-closeout-and-recovery.md`` §4.3 and only
        with the rollback release as its GO - the pointer is first proven to be
        one of the journal's own releases, moved back to the verified previous
        one when needed, and only then is the journal rewritten terminal.
        """
        import bakata_prod_release_executor as executor

        target = self._journal_release(custody, row.get("target"))
        previous = self._journal_release(custody, row.get("previous"))
        if _same(target, previous):
            raise RollbackBlocked("rollback-journal-undeterminable")
        self._verified_release(custody, previous)
        kind, observed = self._pointer(current)
        if kind != "link":
            raise RollbackBlocked("rollback-pointer-ambiguous")
        if _same(observed, previous):
            reverted = False
        elif _same(observed, target):
            # Pointer first: a crash in between leaves the journal blocking
            # and the pointer on a proven release, which a rerun finishes.
            self._switch(current, previous)
            reverted = True
        else:
            raise RollbackBlocked("rollback-pointer-ambiguous")
        if not self._pointer_matches(current, previous):
            raise RollbackBlocked("rollback-pointer-ambiguous")
        try:
            executor.write_journal(journal_path, dict(
                row, state="rolled-back", recovered=True,
                recovery_scope="pointer-only",
                commercial_recovery_verified=False,
                recovered_from="reconciliation-required"))
            after = executor.read_journal(journal_path)
        except Exception:
            raise RollbackBlocked("rollback-journal-write-failed") from None
        if type(after) is not dict or after.get("state") != "rolled-back":
            raise RollbackBlocked("rollback-journal-write-failed")
        removed = self._drop_stale_marker(marker, marker_kind)
        return self._seal("rolled-back", previous,
                          correlation_id=correlation_id,
                          operation_id=operation_id, observer=observer,
                          pointer_reverted=reverted, marker_removed=removed)

    # -- local proofs --------------------------------------------------------------

    def _journal_release(self, custody, value):
        """One absolute release directory of this Host's releases root."""
        if not isinstance(value, str) or not value or "\x00" in value:
            raise RollbackBlocked("rollback-journal-undeterminable")
        path = Path(value)
        if (not path.is_absolute() or os.path.normpath(value) != value
                or path.parent != custody.releases_root
                or stage.RELEASE_NAME.fullmatch(path.name) is None):
            raise RollbackBlocked("rollback-journal-undeterminable")
        return path

    def _verified_release(self, custody, value):
        """The release named by the journal must verify before any switch."""
        path = self._journal_release(custody, str(value))
        if path.is_symlink() or not path.is_dir():
            raise RollbackBlocked("rollback-release-unverified")
        digest = path.name.split("-", 1)[1]
        try:
            custody._verify_release(path, digest)
        except stage.StageError:
            raise RollbackBlocked("rollback-release-unverified") from None
        return path

    def _switch(self, current, previous):
        """Atomic pointer move, delegated to the executor by default."""
        if self._rollback_switch is not None:
            return self._rollback_switch(current, previous)
        import bakata_prod_release_executor as executor
        return executor._point(Path(current), Path(previous))

    def _pointer_matches(self, current, expected):
        kind, observed = self._pointer(current)
        return kind == "link" and _same(observed, expected)

    def _drop_stale_marker(self, marker, marker_kind):
        """Remove a marker only after the journal/pointer already proved state."""
        if marker_kind == "absent":
            return False
        try:
            self._remove_marker(marker)
        except install.InstallBlocked:
            raise RollbackBlocked("rollback-marker-unverified") from None
        if self._marker_kind(marker) != "absent":
            raise RollbackBlocked("rollback-marker-unverified")
        return True

    # -- evidence --------------------------------------------------------------------

    def _seal(self, journal_state, release, *, correlation_id, operation_id,
              observer, pointer_reverted=False, marker_removed=False):
        try:
            observed_at = install._stamp(self.utcnow())
        except ValueError:
            raise RollbackBlocked("rollback-invalid-clock") from None
        row = {
            "schema": SCHEMA,
            "correlation_id": correlation_id,
            "operation_id": operation_id,
            "host_id": self.host_id,
            "journal_state": journal_state,
            "installation_marker": "absent",
            "current_release": release.name,
            "observed_at": observed_at,
            "observer": observer,
        }
        try:
            validate_evidence(row)
        except ValueError:
            raise RollbackBlocked("rollback-evidence-invalid") from None
        return Recovery(evidence=row, journal_state=journal_state,
                        pointer_reverted=pointer_reverted,
                        marker_removed=marker_removed)
