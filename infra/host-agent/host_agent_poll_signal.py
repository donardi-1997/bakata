"""Signal-only poller for the Host Agent split (offline implementation).

The poller session (``BakataHostAgentPoller``) may read exactly one S3 key:
this host's slot. This module reads that slot with the injected client and
nothing else. It never processes a delivery, never writes a claim or a
receipt, never reads approvals or artifacts and never assumes the executor
role. Its only outputs are two local files under the state directory:

- ``signal.json`` -- the durable signal record. It is written when a
  ``ready`` delivery first appears and *re-written* (same identity)
  on later cycles while that identity is still current and the
  executor's consumed-signal confirmation does not name it.
  Rewriting is the rearm: ``PathChanged`` only fires on a change
  after the watcher is armed, so a signal that pre-existed at arm
  time, arrived while an executor oneshot was running, or whose
  executor attempt failed recoverably (transport timeout, waiting
  for ``not_before``) would otherwise never trigger again. It
  carries identifiers and hashes only, never operation parameters.
- ``poller-signal.json`` -- durable last-seen / last-signaled custody,
  written atomically (0600, file fsync, directory fsync) through
  ``host_agent_state.LocalState``.

An invalid or unavailable slot is a local ``blocked`` outcome: no S3
write, no local signal, and the last-signaled identity is preserved so a
later recovery of the same version does not re-signal. The executor
re-reads and re-validates the slot under its own session; a poller signal
is never proof of anything.
"""
import math
import random
import time

import host_agent_slot as slot
import host_agent_state as state_module


def _blank():
    return {"version_id": None, "etag": None, "sha256": None,
            "host_epoch": None, "sequence": None, "operation_id": None}


def _signaled_blank():
    return {"signaled_version_id": None, "signaled_etag": None,
            "signaled_sha256": None, "signaled_host_epoch": None,
            "signaled_sequence": None, "signaled_operation_id": None}


def _preserved_signaled(prev):
    row = _signaled_blank()
    if prev:
        for name in row:
            row[name] = prev.get(name)
    return row


class PollSignaler:
    """One injected slot reader + one local state -> local signals only."""

    def __init__(self, reader, local_state, *, now):
        self.reader = reader
        self.local = local_state
        self._now = now
        self.host_id = getattr(reader, "host_id", None)

    def _stamp(self):
        wall = self._now()
        return wall.isoformat()

    def _outcome(self, state_name, *, signaled, reason, seen, rearmed=False):
        row = {"state": state_name, "signaled": signaled,
               "rearmed": rearmed, "reason": reason}
        row.update(seen)
        return row

    def _persist(self, *, state_name, reason, seen, signaled_row, stamp):
        row = {"host_id": self.host_id, "state": state_name,
               "reason": reason, "updated_at": stamp}
        row.update(seen)
        row.update(signaled_row)
        self.local.record_poller_signal(row)

    def _blocked_local(self, seen):
        return self._outcome("blocked", signaled=False,
                             reason="local-state-invalid", seen=seen)

    def signal_once(self):
        """One slot read; returns a JSON-serializable closed outcome."""
        try:
            prev = self.local.poller_signal()
            stamp = self._stamp()
        except state_module.StateError:
            return self._blocked_local(_blank())
        except Exception:
            return self._blocked_local(_blank())
        preserved = _preserved_signaled(prev)
        preserved_seen = _blank()
        if prev:
            for name in preserved_seen:
                preserved_seen[name] = prev.get(name)
        try:
            current = self.reader.read()
        except slot.SlotInvalid as exc:
            seen = {"version_id": exc.version_id, "etag": None,
                    "sha256": exc.sha256, "host_epoch": None,
                    "sequence": None, "operation_id": None}
            if exc.version_id is None and exc.sha256 is None:
                seen = dict(preserved_seen)
            try:
                self._persist(state_name="blocked", reason=exc.reason,
                              seen=seen, signaled_row=preserved, stamp=stamp)
            except state_module.StateError:
                return self._blocked_local(seen)
            return self._outcome("blocked", signaled=False,
                                 reason=exc.reason, seen=seen)
        except slot.SlotUnavailable:
            seen = dict(preserved_seen)
            try:
                self._persist(state_name="blocked", reason="slot-unavailable",
                              seen=seen, signaled_row=preserved, stamp=stamp)
            except state_module.StateError:
                return self._blocked_local(seen)
            return self._outcome("blocked", signaled=False,
                                 reason="slot-unavailable", seen=seen)
        except Exception:
            # Any other reader failure is unavailability, never execution.
            seen = dict(preserved_seen)
            try:
                self._persist(state_name="blocked", reason="slot-unavailable",
                              seen=seen, signaled_row=preserved, stamp=stamp)
            except state_module.StateError:
                return self._blocked_local(seen)
            return self._outcome("blocked", signaled=False,
                                 reason="slot-unavailable", seen=seen)

        if isinstance(current, slot.Delivery):
            operation = current.operation
            seen = {"version_id": current.version_id, "etag": current.etag,
                    "sha256": current.sha256,
                    "host_epoch": operation.get("host_epoch"),
                    "sequence": operation.get("sequence"),
                    "operation_id": operation.get("operation_id")}
            already = (
                preserved["signaled_version_id"] == current.version_id
                and preserved["signaled_etag"] == current.etag
                and preserved["signaled_sha256"] == current.sha256
                and preserved["signaled_host_epoch"] == seen["host_epoch"]
                and preserved["signaled_sequence"] == seen["sequence"]
                and preserved["signaled_operation_id"] == seen["operation_id"])
            signal_row = {
                "host_id": self.host_id,
                "host_epoch": seen["host_epoch"],
                "sequence": seen["sequence"],
                "operation_id": seen["operation_id"],
                "version_id": current.version_id,
                "etag": current.etag, "sha256": current.sha256,
                "signaled_at": stamp}
            signaled_row = {
                "signaled_version_id": current.version_id,
                "signaled_etag": current.etag,
                "signaled_sha256": current.sha256,
                "signaled_host_epoch": seen["host_epoch"],
                "signaled_sequence": seen["sequence"],
                "signaled_operation_id": seen["operation_id"]}
            # The executor's durable consumed confirmation is the
            # only thing that stops the rearm: while it does not name
            # this exact identity, every cycle re-writes signal.json
            # (run_poll_signal backs those rewrites off) so a lost
            # PathChanged -- pre-existing at arm time, fired during
            # a running oneshot, or a recoverable executor failure
            # that left the signal pending -- always re-triggers.
            try:
                consumed_reader = getattr(
                    self.local, "consumed_signal", None)
                consumed = consumed_reader() if callable(
                    consumed_reader) else None
            except state_module.StateError:
                return self._blocked_local(seen)
            consumed_match = consumed is not None and all(
                consumed.get(name) == signal_row.get(name) for name in (
                    "host_id", "host_epoch", "sequence", "operation_id",
                    "version_id", "etag", "sha256"))
            if consumed_match:
                try:
                    self._persist(
                        state_name="ready", reason=None, seen=seen,
                        signaled_row=preserved if already else signaled_row,
                        stamp=stamp)
                except state_module.StateError:
                    return self._blocked_local(seen)
                return self._outcome("ready", signaled=False, reason=None,
                                     seen=seen)
            # Signal first, custody second: a crash between the two leaves
            # the signaled identity unmarked, so the next cycle re-writes
            # the same signal file instead of losing the signal.
            try:
                self.local.record_local_signal(signal_row)
            except state_module.StateError:
                return self._blocked_local(seen)
            try:
                self._persist(
                    state_name="ready", reason=None, seen=seen,
                    signaled_row=signaled_row if not already else preserved,
                    stamp=stamp)
            except state_module.StateError:
                return self._blocked_local(seen)
            return self._outcome("ready", signaled=not already, reason=None,
                                 seen=seen, rearmed=already)

        if isinstance(current, dict) and current.get("state") in ("idle", "suspended"):
            seen = {"version_id": current.get("version_id"),
                    "etag": current.get("etag"),
                    "sha256": current.get("sha256"),
                    "host_epoch": current.get("host_epoch"),
                    "sequence": current.get("sequence"),
                    "operation_id": None}
            try:
                self._persist(state_name=current["state"], reason=None,
                              seen=seen, signaled_row=preserved, stamp=stamp)
            except state_module.StateError:
                return self._blocked_local(seen)
            return self._outcome(current["state"], signaled=False,
                                 reason=None, seen=seen)

        seen = dict(preserved_seen)
        try:
            self._persist(state_name="blocked", reason="invalid-slot-object",
                          seen=seen, signaled_row=preserved, stamp=stamp)
        except state_module.StateError:
            return self._blocked_local(seen)
        return self._outcome("blocked", signaled=False,
                             reason="invalid-slot-object", seen=seen)


def run_poll_signal(signaler, *, cycles=1, interval=None, sleeper=time.sleep,
                    rand=random.uniform, stop=lambda: False,
                    before_cycle=None, emit=None):
    """Bounded or endless signal loop with poll-compatible cadence.

    ``cycles=None`` runs until ``stop()`` (the systemd poller unit).
    ``interval`` (seconds) overrides the successful-cycle cadence; the
    default is ``slot.poll_interval`` (120 s +/- 15 s). Blocked cycles
    back off exactly like ``slot.run_poll``. ``before_cycle`` (used by the
    CLI to refresh provisioned credentials and rebuild the S3 client when
    they rotated) runs before each read; its failure is a blocked cycle
    with reason ``credentials-unavailable`` and no slot read that cycle.
    ``emit`` receives each outcome as it happens (CLI journal output).
    """
    if interval is not None and not (isinstance(interval, (int, float))
                                     and not isinstance(interval, bool)
                                     and math.isfinite(interval)
                                     and interval > 0):
        raise ValueError("invalid-interval")
    attempt = 0
    results = []
    completed = 0
    while cycles is None or completed < cycles:
        if stop():
            break
        completed += 1
        outcome = None
        credentials_failed = False
        if before_cycle is not None:
            try:
                before_cycle()
            except Exception:
                credentials_failed = True
                outcome = {"state": "blocked", "signaled": False,
                           "rearmed": False,
                           "reason": "credentials-unavailable",
                           "version_id": None, "etag": None, "sha256": None,
                           "host_epoch": None, "sequence": None,
                           "operation_id": None}
        if outcome is None:
            outcome = signaler.signal_once()
        results.append(outcome)
        if emit is not None:
            emit(outcome)
        if outcome["state"] in ("ready", "idle", "suspended"):
            if outcome.get("rearmed"):
                # Same identity still pending consumption: rearm
                # again after backoff, not on the normal cadence, so
                # a persistently failing executor attempt is retried
                # with growing spacing instead of hammering.
                delay = slot.backoff_delay(attempt, rand)
                attempt += 1
            else:
                attempt = 0
                delay = slot.poll_interval(rand) if interval is None else interval
        elif credentials_failed:
            # H-1: a failed credential renewal retries within 120 s, never
            # the generic 900 s curve (the session itself lives 900 s).
            delay = slot.credential_backoff_delay(attempt, rand)
            attempt += 1
        else:
            delay = slot.backoff_delay(attempt, rand)
            attempt += 1
        if cycles is None or completed < cycles:
            sleeper(delay)
    return results
