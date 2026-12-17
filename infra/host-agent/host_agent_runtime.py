"""Single-use pull runtime for the Host Agent.

One delivery is admitted at most once: identity and window are checked, the
current slot version is re-read under the local guard, the approval is read at
its pinned VersionId, a create-only claim is won by verified CAS, local claim
custody and the durable entry mark are written, and only then does the fixed
observe profile run. A restart, a lost acknowledgement or a second poller can
never re-execute it (``sol-host-agent-design.md`` §4).

Executor execution additionally requires a per-operation narrowed client:
``session_policy_client_factory(operation)`` must return a client whose
session was imposed with the exact session policy for that operation
(``host_agent_session_policy.build_session_policy``). It is invoked after
the slot re-read and the supported-operation checks, before the receipt
read, approval read, claim, artifact read or receipt write. When the
factory is missing, returns ``None`` or fails, the delivery is ``blocked``
with reason ``session-policy-unavailable``, every executor store is
cleared of any previous delivery's narrowed client, and nothing is
claimed or executed -- the wider base client used for the exact slot
read is never silently reused for executor inputs/outputs. The poller
signal path never builds an Agent, so it never invokes the factory.
"""
import datetime as dt

import host_agent_catalog as catalog
import host_agent_envelope as envelope
import host_agent_observe as observe
import host_agent_receipt as receipt
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state_module


class ClockGuard:
    """Reject wall-clock jumps or loss of synchrony against a monotonic clock."""

    def __init__(self, now, monotonic, *, max_skew_seconds=5.0):
        self._now = now
        self._monotonic = monotonic
        self._max_skew = max_skew_seconds
        self._last = None

    def check(self):
        wall = self._now()
        if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
            raise envelope.Invalid("invalid-clock")
        wall = wall.astimezone(dt.timezone.utc)
        mono = float(self._monotonic())
        if self._last is not None:
            wall_delta = (wall - self._last[0]).total_seconds()
            mono_delta = mono - self._last[1]
            if wall_delta < 0 or abs(wall_delta - mono_delta) > self._max_skew:
                raise envelope.Invalid("clock-not-synchronized")
        self._last = (wall, mono)
        return wall


def _outcome(state, operation=None, *, reason=None, executed=False, receipt_row=None):
    return {"state": state,
            "operation_id": operation["operation_id"] if operation else None,
            "reason": reason, "executed": executed, "receipt": receipt_row}


def _not_yet_valid(exc):
    """True for the recoverable wait reason (``not_before`` in future).

    A future ``not_before`` is a wait, not invalidity: the same slot
    becomes admissible when the window opens, so it must stay pending
    (no quarantine, no consumption) instead of being sealed forever.
    """
    return str(exc) == "operation-not-yet-valid"


def _pending(operation, reason):
    """Recoverable outcome: no receipt, no quarantine, never consumed."""
    return _outcome("blocked", operation, reason=reason)


def _clock_not_synchronized(exc):
    return str(exc) == "clock-not-synchronized"


class Agent:
    def __init__(self, identity, slot_reader, approval_reader, claim_store,
                 local_state, receipt_store, observe_profile, *, now, monotonic,
                 skew=dt.timedelta(0), max_skew_seconds=5.0, stage_executor=None,
                 stage_only=False, session_policy_client_factory=None):
        self.identity = identity
        self.slot = slot_reader
        self.approvals = approval_reader
        self.claims = claim_store
        self.state = local_state
        self.receipts = receipt_store
        self.observe = observe_profile
        self.stage = stage_executor
        # Privileged staging unit (--stage-only): deliveries of any other
        # type are skipped before any claim, quarantine or entry mark.
        self.stage_only = stage_only
        # Required for any claimed/executed delivery (fail closed when
        # absent or failing); see module docstring. Injected so offline
        # tests can record the exact policy handed to the provider.
        self.session_policy_client_factory = session_policy_client_factory
        self.clock = ClockGuard(now, monotonic, max_skew_seconds=max_skew_seconds)
        self.skew = skew
        # Operation ids whose post-effect durable mark could not be
        # confirmed in this process. Absence of the durable file is
        # then *unknown*, never silently ``False`` on a later pass of
        # the same Agent; a durable effect-unknown marker (written on
        # that failure) carries the same distinction across a restart.
        self._effect_unknown = set()

    def _entry_matches(self, operation, delivery, mark):
        return (type(mark) is dict
                and mark.get("operation_id") == operation.get("operation_id")
                and mark.get("nonce") == operation.get("nonce")
                and mark.get("host_id") == operation.get("host_id")
                and mark.get("host_epoch") == operation.get("host_epoch")
                and mark.get("sequence") == operation.get("sequence")
                and mark.get("slot_version_id") == delivery.version_id
                and mark.get("slot_sha256") == delivery.sha256)

    def _own_entry_mark(self, operation, delivery):
        """Own entry mark matching this delivery, else ``None``/``False``.

        Returns the mark when a durable entry mark exists *and*
        matches this exact delivery (own consumed operation),
        ``None`` when no mark exists, and ``False`` when a mark for
        this operation id exists but binds a different delivery.
        ``StateError`` from custody propagates to the caller, which
        answers blocked/local-state-invalid. Legacy fakes without
        ``read_consumed`` fall back to the boolean ``consumed``.
        """
        reader = getattr(self.state, "read_consumed", None)
        if callable(reader):
            mark = reader(operation["operation_id"])
            if mark is None:
                return None
            return mark if self._entry_matches(
                operation, delivery, mark) else False
        consumed = getattr(self.state, "consumed", None)
        if callable(consumed):
            return True if consumed(operation["operation_id"]) else None
        return None

    def _effect_diagnostic(self, operation_id):
        """Executed diagnostic: True/False, or ``None`` when unknown.

        Unknown means the durable post-effect mark cannot prove the
        answer in this process: the mark write was unconfirmed
        earlier (same Agent), the state has no effect reader, or --
        handled by callers as local-state-invalid -- the mark cannot
        be read. A confirmed durable absence (reader present, no
        unconfirmed write in this process) is ``False``.
        """
        if operation_id in self._effect_unknown:
            return None
        reader = getattr(self.state, "effect_recorded", None)
        if not callable(reader):
            return None
        if reader(operation_id):
            return True
        # No confirmed effect mark: a durable effect-unknown marker
        # (written after an effect returned but its mark failed)
        # makes the answer unknown even across a restart; without
        # either marker the absence is a confirmed False.
        unknown_reader = getattr(self.state, "effect_unknown", None)
        if callable(unknown_reader) and unknown_reader(operation_id):
            return None
        return False

    def _effect_diagnostic_safe(self, operation_id):
        try:
            return self._effect_diagnostic(operation_id)
        except Exception:
            return None

    def process(self, delivery):
        if not isinstance(delivery, slot.Delivery):
            raise TypeError("delivery-required")
        operation = delivery.operation
        if self.stage_only and operation.get("type") != catalog.RELEASE_STAGE:
            # Out of scope for this unit: no claim, no quarantine, no mark.
            # The owning unit re-reads the slot on its own poll.
            return _outcome("skipped", operation,
                            reason="operation-type-filtered")
        # Bind the delivery to its own durable entry first, before
        # any clock/identity verdict: a wall-clock jump in this same
        # process must never quarantine (and thereby consume) an
        # operation whose effect already happened, losing the
        # executed diagnostic on every later pass. Clock loss of
        # synchrony is pending, never a consumable quarantine.
        try:
            own_mark = self._own_entry_mark(operation, delivery)
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="local-state-invalid", executed=None)
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                executed = (self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False)
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=executed)
            if own_mark:
                return _outcome(
                    "blocked", operation, reason=str(exc),
                    executed=self._effect_diagnostic_safe(
                        operation["operation_id"]))
            return self._quarantine(str(exc), delivery)
        try:
            envelope.check_identity(operation, self.identity.host_id,
                                    self.identity.epoch)
        except envelope.Invalid as exc:
            if _not_yet_valid(exc):
                return _pending(operation, "operation-not-yet-valid")
            if own_mark:
                return _outcome(
                    "blocked", operation, reason=str(exc),
                    executed=self._effect_diagnostic_safe(
                        operation["operation_id"]))
            return self._quarantine(str(exc), delivery)
        # Reconciliation precedes the entry deadline: an operation
        # whose own durable entry mark matches this delivery is
        # reconciled (existing receipt, or entry-mark receipt) even
        # after claim_before has passed -- it must never be consumed
        # as operation-expired when its effect already happened, nor
        # left as effect-without-receipt undiagnosed. Only a delivery
        # with no own matching mark is subject to the new-entry
        # window here.
        if not own_mark:
            try:
                envelope.valid_at(operation, wall, self.skew)
            except envelope.Invalid as exc:
                if _not_yet_valid(exc):
                    return _pending(operation, "operation-not-yet-valid")
                return self._quarantine(str(exc), delivery)
        try:
            mark = self.state.high_water()
        except state_module.StateError:
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False))
        if mark is not None and not envelope.newer(operation, *mark):
            # Replay of an operation this host already consumed is
            # not a fresh replay: fall through to the guard, where
            # the existing receipt / entry mark is reconciled first
            # (never a second claim or effect). Only an older
            # operation with no own entry mark is quarantined here.
            if not own_mark:
                return self._quarantine("replay-or-regression", delivery)
        try:
            with self.state.guard():
                return self._locked(delivery)
        except state_module.GuardBusy:
            return _outcome(
                "busy", operation, reason="guard-busy",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False))
        except state_module.GuardUnavailable:
            return _outcome(
                "blocked", operation, reason="guard-unavailable",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False))
        except state_module.StateInvalid:
            # Unopenable lock / unreadable custody is blocked local state,
            # never a raw exception escaping process() (crash-loop).
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else None))

    def _executor_stores(self):
        stores = [self.approvals, self.claims, self.receipts]
        if self.stage is not None and hasattr(self.stage, "client"):
            stores.append(self.stage)
        return stores

    def _clear_narrowed_clients(self):
        """Drop any previously narrowed client from every executor store.

        Best effort per store: a store that refuses the assignment cannot
        be pointed anywhere, and the delivery is blocked regardless.
        """
        for store in self._executor_stores():
            try:
                store.client = None
            except Exception:
                pass

    def _narrowed_client(self, operation):
        """Swap executor stores to the per-operation narrowed client.

        Returns the client, or ``None`` (fail closed) when no factory is
        configured, the factory fails/returns ``None``, or a store cannot
        be pointed at the narrowed client. On every failure path the
        executor stores (and the stage executor, when it has a client)
        are cleared first, so no later use can touch the previous
        delivery's narrowed client by accident. The slot reader is
        deliberately not swapped: it serves only the exact slot reads
        already done.
        """
        factory = self.session_policy_client_factory
        if factory is None:
            self._clear_narrowed_clients()
            return None
        try:
            client = factory(operation)
        except Exception:
            self._clear_narrowed_clients()
            return None
        if client is None:
            self._clear_narrowed_clients()
            return None
        try:
            for store in self._executor_stores():
                store.client = client
        except Exception:
            self._clear_narrowed_clients()
            return None
        return client

    def _locked(self, delivery):
        operation = delivery.operation
        # Own-entry binding first (inside the guard): every
        # reconciliation exit below preserves its effect diagnostic.
        try:
            pre_own = self._own_entry_mark(operation, delivery)
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="local-state-invalid", executed=None)

        def _own_diag():
            return (self._effect_diagnostic_safe(operation["operation_id"])
                    if pre_own else False)

        try:
            fresh = self.slot.read()
        except slot.SlotUnavailable:
            # Transport re-read failure is recoverable: stay pending,
            # with the own-mark effect diagnostic preserved.
            return _outcome("blocked", operation,
                            reason="slot-unavailable", executed=_own_diag())
        except slot.SlotInvalid:
            return self._quarantine("slot-unreadable", delivery)
        if (not isinstance(fresh, slot.Delivery)
                or fresh.version_id != delivery.version_id
                or fresh.sha256 != delivery.sha256
                or fresh.etag != delivery.etag):
            return self._quarantine("stale-slot", delivery)
        try:
            mark = self.state.high_water()
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="local-state-invalid", executed=None)
        # The replay check itself is deferred until after the
        # existing-receipt / entry-mark reconciliation below: an own
        # consumed operation reconciles its receipt instead of being
        # quarantined as a replay (the high-water was legitimately
        # advanced by its own first attempt).
        profile = operation["parameters"].get("profile")
        if operation["type"] == catalog.OBSERVE:
            if not catalog.profile_supported(profile):
                # bcs and scheduler-counts are declared contracts only.
                return self._quarantine("operation-declared-not-implemented", delivery)
        elif (not catalog.operation_supported(operation["type"])
                or self.stage is None):
            # release.install, backup.publish and an unwired release.stage:
            # declared contracts only. Refuse before any claim exists.
            return self._quarantine("operation-declared-not-implemented", delivery)
        if self._narrowed_client(operation) is None:
            return _outcome("blocked", operation,
                            reason="session-policy-unavailable",
                            executed=_own_diag())
        try:
            existing = self.receipts.read(operation["operation_id"])
        except receipt.ReceiptInvalid as exc:
            # Definitively invalid complete receipt object: quarantine
            # exactly that version/digest, preserve the effect
            # diagnostic, and enable no other claim (the durable
            # entry, when present, still bars re-execution).
            try:
                diag = self._effect_diagnostic(operation["operation_id"])
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None)
            try:
                qwall = self.clock.check()
            except envelope.Invalid as qexc:
                if _clock_not_synchronized(qexc):
                    return _outcome("blocked", operation,
                                    reason="clock-not-synchronized",
                                    executed=diag)
                qwall = dt.datetime.now(dt.timezone.utc)
            try:
                self.state.quarantine(
                    "invalid-receipt-object", version_id=exc.version_id,
                    sha256=exc.sha256, at=qwall)
            except Exception:
                return _outcome("blocked", operation,
                                reason="receipt-unreadable", executed=diag)
            return _outcome("quarantined", operation,
                            reason="invalid-receipt-object", executed=diag)
        except (receipt.ReceiptUnavailable, ValueError):
            # Transport (timeout/EOF/reset) or legacy plain-ValueError
            # receipt read: pending, never a silent miss that proceeds
            # to claim/execute and never a quarantine over a read that
            # never completed. The effect diagnostic is preserved
            # (True / False / unknown=None).
            try:
                diag = self._effect_diagnostic(operation["operation_id"])
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None)
            return _outcome("blocked", operation,
                            reason="receipt-unreadable", executed=diag)
        absent_access_denied = (
            type(existing) is dict
            and existing.get("absent_access_denied") is True)
        if existing is not None and not absent_access_denied:
            # Reconcile the existing receipt without claiming or
            # executing again; the effect diagnostic says whether the
            # effect already happened before this receipt was sealed
            # (None = durable confirmation missing in this process).
            try:
                diag = self._effect_diagnostic(operation["operation_id"])
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None)
            return _outcome("done", operation, reason="receipt-exists",
                            executed=diag, receipt_row=existing)
        # No receipt yet: definite 404, or the 403-absent sentinel of
        # a narrowed client without ListBucket. The sentinel may
        # proceed only through the gates below -- pinned approval
        # validation and a *confirmed* create-only claim -- and a
        # claim conflict or ambiguous claim ACK still transfers no
        # authority (claim-not-owned, no execution). Backstop for
        # stores/fakes whose read reports a transport miss as None:
        # the entry-mark check still prevents any second claim or
        # effect on a later attempt.
        try:
            own_mark = self._own_entry_mark(operation, delivery)
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="local-state-invalid", executed=None)
        if own_mark is not None:
            if own_mark is False:
                return self._quarantine("replay-or-regression", delivery)
            return self._blocked_from_mark(operation)
        if mark is not None and not envelope.newer(operation, *mark):
            return self._quarantine("replay-or-regression", delivery)
        try:
            approval = self.approvals.read(operation)
        except slot.ApprovalUnavailable:
            # Transport timeout reading the approval: pending, no
            # claim/quarantine/consumption; a later attempt retries.
            return _pending(operation, "approval-unavailable")
        except slot.ApprovalInvalid:
            return self._quarantine("approval-unverified", delivery)
        try:
            wall = self.clock.check()
            envelope.valid_at(operation, wall, self.skew)
        except envelope.Invalid as exc:
            if _not_yet_valid(exc):
                return _pending(operation, "operation-not-yet-valid")
            return self._quarantine(str(exc), delivery)
        # release.stage: download + verify the pinned artifact BEFORE
        # any claim or durable entry mark. Transport/timeout/short
        # EOF stays pending without consumption; complete content
        # that is definitively invalid quarantines -- again without
        # consumption. Validity is re-checked after preparation,
        # immediately before the claim (the download may have taken
        # the operation out of its window).
        prepared = None
        split_stage = (
            self.stage is not None
            and callable(getattr(self.stage, "prepare", None))
            and callable(getattr(self.stage, "promote", None)))

        def _discard_prepared():
            if prepared is not None:
                discard = getattr(self.stage, "discard", None)
                if callable(discard):
                    try:
                        discard(prepared)
                    except Exception:
                        pass

        if split_stage and operation["type"] == catalog.RELEASE_STAGE:
            try:
                prepared = self.stage.prepare(operation)
            except stage.StageUnavailable as exc:
                reason = str(exc)
                return _pending(
                    operation,
                    reason if reason in stage.BLOCKED_REASONS
                    else "artifact-unavailable")
            except stage.StageBlocked as exc:
                reason = str(exc)
                if reason in stage.PREPARE_INVALID_REASONS:
                    return self._quarantine(reason, delivery)
                return _pending(
                    operation,
                    reason if reason in stage.BLOCKED_REASONS
                    else "artifact-unavailable")
            except Exception:
                return _pending(operation, "artifact-unavailable")
            try:
                wall = self.clock.check()
                envelope.valid_at(operation, wall, self.skew)
            except envelope.Invalid as exc:
                _discard_prepared()
                if _not_yet_valid(exc):
                    return _pending(operation, "operation-not-yet-valid")
                return self._quarantine(str(exc), delivery)
        try:
            claim = self.claims.claim(operation, delivery, approval, wall)
        except Exception:
            # Lost CAS, timeout and lost ACK are identical: no authority.
            _discard_prepared()
            return _outcome("blocked", operation, reason="claim-not-owned")
        binding = dict(claim["row"], claim_version_id=claim["version_id"],
                       claim_sha256=claim["sha256"])
        started = wall
        try:
            self.state.record_claim(operation["operation_id"], claim["row"])
        except state_module.AlreadyConsumed:
            _discard_prepared()
            return _outcome("blocked", operation, reason="claim-custody-conflict")
        except state_module.StateError:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "local-custody-failed", started)
        try:
            self.state.advance_high_water(operation["host_epoch"],
                                          operation["sequence"])
        except state_module.StateError:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "local-custody-failed", started)
        marked = wall.isoformat()
        entry = {
            "operation_id": operation["operation_id"],
            "nonce": operation["nonce"],
            "host_id": operation["host_id"],
            "host_epoch": operation["host_epoch"],
            "sequence": operation["sequence"],
            "slot_version_id": delivery.version_id,
            "slot_sha256": delivery.sha256,
            "claim_version_id": claim["version_id"],
            "claim_sha256": claim["sha256"],
            "approval_version_id": operation["approval"]["version_id"],
            "approval_sha256": operation["approval"]["sha256"],
            "marked_at": marked,
        }
        try:
            self.state.record_consumed(operation["operation_id"], entry)
        except state_module.AlreadyConsumed:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "entry-already-consumed", started)
        except state_module.StateError:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "local-custody-failed", started)
        # Final freshness check immediately before the effect.
        try:
            wall = self.clock.check()
            envelope.valid_at(operation, wall, self.skew)
        except envelope.Invalid:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "execution-deadline-exceeded", started)
        if wall > envelope._stamp(claim["row"]["execution_deadline"],
                                  "execution-deadline"):
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "execution-deadline-exceeded", started)
        if operation["type"] == catalog.OBSERVE:
            try:
                observation = self.observe(operation)
            except observe.ObserveBlocked as exc:
                reason = str(exc) if str(exc) in receipt.BLOCKED_REASONS else "observe-blocked"
                return self._receipt(operation, binding, "blocked", reason, started,
                                     executed=True)
            except observe.ObserveFailed as exc:
                reason = str(exc) if str(exc) in receipt.FAILED_REASONS else "observe-failed"
                return self._receipt(operation, binding, "failed", reason, started,
                                     executed=True)
            except Exception:
                return self._receipt(operation, binding, "failed", "observe-failed",
                                     started, executed=True)
            return self._receipt(operation, binding, "succeeded", None, started,
                                 observation=observation, executed=True)
        if split_stage and prepared is not None:
            # Promote only the bytes verified before the claim, and
            # only now that the claim/entry are confirmed. executed
            # is True only when promotion actually happened
            # (StageFailed after the rename) -- never for a blocked
            # promotion that promoted nothing.
            try:
                staged = self.stage.promote(prepared)
            except stage.StageFailed as exc:
                reason = str(exc) if str(exc) in stage.FAILED_REASONS else "stage-failed"
                return self._receipt(operation, binding, "failed", reason,
                                     started, executed=True)
            except stage.StageBlocked as exc:
                reason = str(exc) if str(exc) in stage.BLOCKED_REASONS else "stage-blocked"
                return self._receipt(operation, binding, "blocked", reason,
                                     started, executed=False)
            except Exception:
                return self._receipt(operation, binding, "failed",
                                     "stage-failed", started, executed=False)
            return self._receipt(operation, binding, "succeeded", None, started,
                                 observation=staged.accreditation,
                                 release_name=staged.release_name,
                                 release_digest=staged.release_digest,
                                 executed=True)
        try:
            staged = self.stage.run(operation)
        except stage.StageBlocked as exc:
            reason = str(exc) if str(exc) in stage.BLOCKED_REASONS else "stage-blocked"
            return self._receipt(operation, binding, "blocked", reason, started,
                                 executed=True)
        except stage.StageFailed as exc:
            reason = str(exc) if str(exc) in stage.FAILED_REASONS else "stage-failed"
            return self._receipt(operation, binding, "failed", reason, started,
                                 executed=True)
        except Exception:
            return self._receipt(operation, binding, "failed", "stage-failed",
                                 started, executed=True)
        return self._receipt(operation, binding, "succeeded", None, started,
                             observation=staged.accreditation,
                             release_name=staged.release_name,
                             release_digest=staged.release_digest, executed=True)

    def _effect_recorded(self, operation_id):
        # Compatibility wrapper: True/False/None (unknown).
        return self._effect_diagnostic(operation_id)

    def _blocked_from_mark(self, operation):
        try:
            mark = self.state.read_consumed(operation["operation_id"])
            diag = self._effect_diagnostic(operation["operation_id"])
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="local-state-invalid", executed=None)
        if diag is None:
            # Durable absence cannot prove "not executed" here (the
            # mark write was unconfirmed in this process): never
            # seal a receipt carrying that false diagnostic. The
            # entry mark still bars any second claim/effect.
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=None)
        binding = {
            "operation_id": mark["operation_id"], "nonce": mark["nonce"],
            "host_id": mark["host_id"], "host_epoch": mark["host_epoch"],
            "sequence": mark["sequence"],
            "slot_version_id": mark["slot_version_id"],
            "slot_sha256": mark["slot_sha256"],
            "claim_version_id": mark["claim_version_id"],
            "claim_sha256": mark["claim_sha256"],
            "approval_version_id": mark["approval_version_id"],
            "approval_sha256": mark["approval_sha256"],
        }
        # Reconciliation receipt, never a second claim or effect.
        # ``executed`` mirrors the durable post-effect mark: True
        # only when a previous attempt really ran the effect.
        return self._receipt(operation, binding, "blocked",
                             "entry-already-consumed", mark["marked_at"],
                             executed=diag)

    def _receipt(self, operation, binding, state, reason, started, *,
                 observation=None, release_name=None, release_digest=None,
                 executed=False):
        # Durable post-effect mark *before* any clock-based exit (and
        # before publishing): a wall-clock jump detected here must
        # not lose the proof that the effect already happened, or a
        # restart would reconcile with executed=False over a real
        # effect. The stamp is the pre-effect ``started`` instant,
        # never the (possibly jumped) clock being checked below. If
        # the write cannot be confirmed, the receipt is not sealed:
        # the outcome stays pending/unknown with executed inherited
        # from this attempt, no re-execution happens (the entry
        # mark still guards it) and the signal is not consumed.
        if executed is None:
            # Unknown effect confirmation: sealing any receipt now
            # would freeze a diagnostic we do not have. Stay pending;
            # the entry mark still bars re-execution.
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=None)
        effect_confirmed = True
        if executed:
            recorder = getattr(self.state, "record_effect", None)
            if callable(recorder):
                if isinstance(started, dt.datetime) \
                        and started.tzinfo is not None:
                    stamp = started.astimezone(
                        dt.timezone.utc).isoformat()
                elif isinstance(started, str):
                    stamp = started
                else:
                    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
                try:
                    recorder(operation["operation_id"], stamp)
                except Exception:
                    # Any recorder failure (StateError from real
                    # custody, or an fsync/OSError escaping a fake)
                    # means the write is unconfirmed, never a crash.
                    # Remember it in this process: durable absence
                    # from now on is unknown (None), not False.
                    effect_confirmed = False
                    self._effect_unknown.add(operation["operation_id"])
                    # Durable unknown marker (best effort): makes
                    # the same distinction survive a restart. Its
                    # own failure leaves only the in-process memory.
                    unknown_recorder = getattr(
                        self.state, "record_effect_unknown", None)
                    if callable(unknown_recorder):
                        try:
                            unknown_recorder(
                                operation["operation_id"], stamp)
                        except Exception:
                            pass
                else:
                    self._effect_unknown.discard(
                        operation["operation_id"])
        try:
            now = self.clock.check()
        except envelope.Invalid:
            return _outcome("blocked", operation,
                            reason="clock-not-synchronized", executed=executed)
        if executed and not effect_confirmed:
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=True)
        if isinstance(started, str):
            started = envelope._stamp(started)
        if started > now:
            started = now
        try:
            row = receipt.build(operation, binding, state=state, reason=reason,
                                started_at=started, completed_at=now,
                                observation=observation,
                                release_name=release_name,
                                release_digest=release_digest)
        except ValueError:
            return _outcome("blocked", operation, reason="receipt-invalid",
                            executed=executed)
        try:
            published = self.receipts.publish(row)
        except receipt.ReceiptConflict:
            return _outcome("blocked", operation, reason="receipt-conflict",
                            executed=executed)
        except receipt.ReceiptReconciliationRequired:
            # Ambiguous publish after a real effect: the diagnostic
            # keeps executed=True; the signal stays pending so the
            # poller rearms and reconciliation (existing receipt or
            # entry-mark receipt) closes it without re-executing.
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=executed)
        return _outcome(row["state"], operation, reason=row["reason"],
                        executed=executed, receipt_row=published)

    def quarantine_invalid(self, outcome):
        """Record a poller-level invalid slot by version/hash; never reparse it."""
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                # Pending, never a consumable quarantine over an
                # unsynchronized clock.
                return False
            wall = dt.datetime.now(dt.timezone.utc)
        try:
            self.state.quarantine(outcome.get("reason") or "invalid-slot",
                                  version_id=outcome.get("version_id"),
                                  sha256=outcome.get("sha256"), at=wall)
        except state_module.StateError:
            return False
        return True

    def _quarantine(self, reason, delivery):
        operation = delivery.operation if isinstance(delivery, slot.Delivery) else None
        # Clock loss of synchrony is pending, never a consumable
        # quarantine; an own consumed delivery is reconciled, never
        # quarantined away with its effect diagnostic.
        own_mark = None
        if operation is not None:
            try:
                own_mark = self._own_entry_mark(operation, delivery)
            except Exception:
                own_mark = None
        diag = (self._effect_diagnostic_safe(operation["operation_id"])
                if own_mark else False)
        if reason == "clock-not-synchronized":
            return _outcome("blocked", operation,
                            reason="clock-not-synchronized", executed=diag)
        if own_mark:
            return _outcome("blocked", operation, reason=reason,
                            executed=diag)
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=False)
            wall = dt.datetime.now(dt.timezone.utc)
        try:
            self.state.quarantine(reason, version_id=delivery.version_id,
                                  sha256=delivery.sha256, at=wall)
        except state_module.StateError:
            return _outcome("blocked", operation, reason="quarantine-unavailable")
        return _outcome("quarantined", operation, reason=reason)
