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


def _outcome(state, operation=None, *, reason=None, executed=False,
             receipt_row=None, delivery=None):
    """Closed poll outcome carrying the full delivery identity.

    ``operation_id`` alone cannot confirm signal consumption (the
    same id under another slot version/sequence/host must not close
    this signal), so outcomes for an operation also carry host,
    epoch, sequence and nonce from the operation and -- when the
    ``Delivery`` (or a binding-shaped identity dict) is known -- the
    slot version/etag/sha256. The CLI gate compares that complete
    identity against the signal it is about to consume.
    """
    row = {"state": state,
           "operation_id": operation["operation_id"] if operation else None,
           "reason": reason, "executed": executed, "receipt": receipt_row}
    if operation:
        row["host_id"] = operation.get("host_id")
        row["host_epoch"] = operation.get("host_epoch")
        row["sequence"] = operation.get("sequence")
        row["nonce"] = operation.get("nonce")
    source = delivery
    if isinstance(source, slot.Delivery):
        row["version_id"] = source.version_id
        row["etag"] = source.etag
        row["sha256"] = source.sha256
    elif type(source) is dict:
        row["version_id"] = source.get("version_id",
                                       source.get("slot_version_id"))
        row["etag"] = source.get("etag", source.get("slot_etag"))
        row["sha256"] = source.get("sha256", source.get("slot_sha256"))
    return row


def _not_yet_valid(exc):
    """True for the recoverable wait reason (``not_before`` in future).

    A future ``not_before`` is a wait, not invalidity: the same slot
    becomes admissible when the window opens, so it must stay pending
    (no quarantine, no consumption) instead of being sealed forever.
    """
    return str(exc) == "operation-not-yet-valid"


def _pending(operation, reason, delivery=None):
    """Recoverable outcome: no receipt, no quarantine, never consumed."""
    return _outcome("blocked", operation, reason=reason, delivery=delivery)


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

        Unknown means the durable marks cannot prove the answer in
        this process: the pre-effect pending mark (written before
        the effect, same durable file as the effect-unknown marker)
        proves the effect *may* have happened while no confirmed
        effect mark exists, a mark write was unconfirmed earlier
        (same Agent), the state has no effect reader, or -- handled
        by callers as local-state-invalid -- a mark cannot be read.
        A confirmed durable absence of both marks (reader present,
        no unconfirmed write in this process) is ``False``: with the
        pre-effect mark preceding the effect, absence proves the
        effect never started.
        """
        if operation_id in self._effect_unknown:
            return None
        reader = getattr(self.state, "effect_recorded", None)
        if not callable(reader):
            return None
        if reader(operation_id):
            return True
        # No confirmed effect mark: a durable effect-unknown marker
        # (written before the effect as the pending mark, or after
        # an effect returned but its mark failed) makes the answer
        # unknown even across a restart; without either marker the
        # absence is a confirmed False.
        unknown_reader = getattr(self.state, "effect_unknown", None)
        if callable(unknown_reader) and unknown_reader(operation_id):
            return None
        return False

    def _record_effect_pending(self, operation_id, stamp):
        """Persist *before* the effect that it may now happen.

        Returns ``True`` when the pre-effect durable mark is in
        place (or the state predates it entirely -- a legacy fake
        with neither pending nor unknown recorder, whose diagnostic
        already degrades to ``None`` without an effect reader).
        A failed write returns ``False``: the caller must not run
        the effect at all, and the outcome stays unknown (``None``)
        rather than being sealed over an unpersisted possibility.
        """
        recorder = getattr(self.state, "record_effect_pending", None)
        if not callable(recorder):
            recorder = getattr(self.state, "record_effect_unknown", None)
        if not callable(recorder):
            return True
        try:
            recorder(operation_id, stamp)
        except Exception:
            self._effect_unknown.add(operation_id)
            return False
        return True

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
                            reason="operation-type-filtered", delivery=delivery)
        # Bind the delivery to its own durable entry first, before
        # any clock/identity verdict: a wall-clock jump in this same
        # process must never quarantine (and thereby consume) an
        # operation whose effect already happened, losing the
        # executed diagnostic on every later pass. Clock loss of
        # synchrony is pending, never a consumable quarantine.
        try:
            own_mark = self._own_entry_mark(operation, delivery)
        except state_module.StateError:
            # Entry custody illegible is pending, never absence; the
            # effect diagnostic is still preserved when durably
            # readable (never degraded by an unrelated custody read).
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=self._effect_diagnostic_safe(
                    operation["operation_id"]), delivery=delivery)
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                executed = (self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False)
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=executed, delivery=delivery)
            if own_mark:
                return _outcome(
                    "blocked", operation, reason=str(exc),
                    executed=self._effect_diagnostic_safe(
                        operation["operation_id"]), delivery=delivery)
            return self._quarantine(str(exc), delivery)
        try:
            envelope.check_identity(operation, self.identity.host_id,
                                    self.identity.epoch)
        except envelope.Invalid as exc:
            if _not_yet_valid(exc):
                return _pending(operation, "operation-not-yet-valid", delivery=delivery)
            if own_mark:
                return _outcome(
                    "blocked", operation, reason=str(exc),
                    executed=self._effect_diagnostic_safe(
                        operation["operation_id"]), delivery=delivery)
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
                    return _pending(operation, "operation-not-yet-valid", delivery=delivery)
                return self._quarantine(str(exc), delivery)
        try:
            mark = self.state.high_water()
        except state_module.StateError:
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False), delivery=delivery)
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
                    operation["operation_id"]) if own_mark else False), delivery=delivery)
        except state_module.GuardUnavailable:
            return _outcome(
                "blocked", operation, reason="guard-unavailable",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False), delivery=delivery)
        except state_module.StateInvalid:
            # Unopenable lock / unreadable custody is blocked local state,
            # never a raw exception escaping process() (crash-loop).
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=(self._effect_diagnostic_safe(
                    operation["operation_id"]) if own_mark else False), delivery=delivery)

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

    def _invalid_receipt_outcome(self, operation, delivery, *, version_id,
                                 sha256, diag):
        """Quarantine exactly this receipt version/digest; keep ``diag``.

        Shared by the definitively-invalid receipt read and by a
        well-formed receipt that does not bind this delivery: either
        way the outcome is quarantined (never ``done``), the linked
        effect diagnostic is preserved, and no other claim opens.
        """
        try:
            qwall = self.clock.check()
        except envelope.Invalid as qexc:
            if _clock_not_synchronized(qexc):
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=diag, delivery=delivery)
            qwall = dt.datetime.now(dt.timezone.utc)
        try:
            self.state.quarantine(
                "invalid-receipt-object", version_id=version_id,
                sha256=sha256, at=qwall)
        except Exception:
            return _outcome("blocked", operation,
                            reason="receipt-unreadable", executed=diag, delivery=delivery)
        return _outcome("quarantined", operation,
                        reason="invalid-receipt-object", executed=diag, delivery=delivery)

    def _durable_claim_binding(self, operation, delivery, pre_own):
        """Verifiable ``(claim_version_id, claim_sha256)`` or ``None``.

        Evidence, in order: the durable local entry mark for this
        operation (own matching mark, else the raw mark read back --
        it binds the claim that consumed the operation), then the
        exact own-claim object read through the narrowed claims
        store, whose row must itself bind this delivery. ``None``
        means no claim evidence could be verified; the caller must
        not close a receipt on unverifiable claim fields.
        ``StateError`` from local custody propagates (pending).
        """
        def _pair(row):
            if type(row) is not dict:
                return None
            version = row.get("claim_version_id")
            digest = row.get("claim_sha256")
            if isinstance(version, str) and version \
                    and isinstance(digest, str) and digest:
                return version, digest
            return None

        pair = _pair(pre_own)
        if pair is not None:
            return pair
        reader = getattr(self.state, "read_consumed", None)
        if callable(reader):
            pair = _pair(reader(operation["operation_id"]))
            if pair is not None:
                return pair
        claim_reader = getattr(self.claims, "read", None)
        if callable(claim_reader):
            try:
                claimed = claim_reader(operation["operation_id"])
            except Exception:
                claimed = None
            if type(claimed) is dict and claimed.get("version_id") \
                    and claimed.get("sha256"):
                row = claimed.get("row")
                if type(row) is dict and (
                        row.get("operation_id") != operation.get("operation_id")
                        or row.get("nonce") != operation.get("nonce")
                        or row.get("host_id") != operation.get("host_id")
                        or row.get("host_epoch") != operation.get("host_epoch")
                        or row.get("sequence") != operation.get("sequence")
                        or row.get("type") != operation.get("type")
                        or row.get("slot_version_id") != delivery.version_id
                        or row.get("slot_sha256") != delivery.sha256
                        or row.get("approval_version_id")
                        != operation["approval"]["version_id"]
                        or row.get("approval_sha256")
                        != operation["approval"]["sha256"]):
                    return None
                return claimed["version_id"], claimed["sha256"]
        return None

    def _promotion_diag(self, result):
        """Executed diagnostic from promotion's explicit outcome.

        Never from the exception type: no-mutation is ``False``,
        confirmed mutation is ``True``, and unconfirmed mutation
        (or a legacy result carrying no explicit outcome) is
        ``None`` -- unknown, preserved, never sealed as an answer.
        """
        promotion = getattr(result, "promotion", None)
        if promotion == stage.PROMOTION_NO_MUTATION:
            return False
        if promotion == stage.PROMOTION_MUTATION_CONFIRMED:
            return True
        return None

    def _locked(self, delivery):
        operation = delivery.operation
        # Own-entry binding first (inside the guard): every
        # reconciliation exit below preserves its effect diagnostic.
        try:
            pre_own = self._own_entry_mark(operation, delivery)
        except state_module.StateError:
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=self._effect_diagnostic_safe(
                    operation["operation_id"]), delivery=delivery)

        def _own_diag():
            return (self._effect_diagnostic_safe(operation["operation_id"])
                    if pre_own else False)

        try:
            fresh = self.slot.read()
        except slot.SlotUnavailable:
            # Transport re-read failure is recoverable: stay pending,
            # with the own-mark effect diagnostic preserved.
            return _outcome("blocked", operation,
                            reason="slot-unavailable", executed=_own_diag(), delivery=delivery)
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
            # A failed high-water read never degrades a durable
            # executed=True (or any other linked diagnostic) to None.
            return _outcome("blocked", operation,
                            reason="local-state-invalid",
                            executed=_own_diag(), delivery=delivery)
        # The replay check itself is deferred until after the
        # existing-receipt / entry-mark reconciliation below: an own
        # consumed operation reconciles its receipt instead of being
        # quarantined as a replay (the high-water was legitimately
        # advanced by its own first attempt).
        profile = operation["parameters"].get("profile")
        # release.stage requires the split prepare/promote executor:
        # a legacy run-only (or missing) stage executor is a declared
        # contract only, refused before any claim -- never a
        # post-claim fallback that downloads after authority exists.
        stage_split = (
            self.stage is not None
            and callable(getattr(self.stage, "prepare", None))
            and callable(getattr(self.stage, "promote", None)))
        if operation["type"] == catalog.OBSERVE:
            if not catalog.profile_supported(profile):
                # bcs and scheduler-counts are declared contracts only.
                return self._quarantine("operation-declared-not-implemented", delivery)
        elif (not catalog.operation_supported(operation["type"])
                or not stage_split):
            # release.install, backup.publish and an unwired or
            # run-only release.stage: declared contracts only.
            # Refuse before any claim exists.
            return self._quarantine("operation-declared-not-implemented", delivery)
        if self._narrowed_client(operation) is None:
            return _outcome("blocked", operation,
                            reason="session-policy-unavailable",
                            executed=_own_diag(), delivery=delivery)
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
                                reason="local-state-invalid", executed=None, delivery=delivery)
            return self._invalid_receipt_outcome(
                operation, delivery, version_id=exc.version_id,
                sha256=exc.sha256, diag=diag)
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
                                reason="local-state-invalid", executed=None, delivery=delivery)
            return _outcome("blocked", operation,
                            reason="receipt-unreadable", executed=diag, delivery=delivery)
        absent_access_denied = (
            type(existing) is dict
            and existing.get("absent_access_denied") is True)
        if existing is not None and not absent_access_denied:
            # Reconcile only a receipt that binds THIS delivery: a
            # well-formed receipt of another slot version (same
            # operation id, other nonce/epoch/sequence/slot/approval/
            # claim binding) must never close this delivery as done.
            # Any disagreement -- or claim evidence that cannot be
            # verified durably -- is a ReceiptInvalid outcome:
            # quarantined by receipt version/digest, this delivery's
            # effect diagnostic preserved, and no other claim opens.
            try:
                claim_binding = self._durable_claim_binding(
                    operation, delivery, pre_own)
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid",
                                executed=self._effect_diagnostic_safe(
                                    operation["operation_id"]), delivery=delivery)
            row_obj = existing.get("row") if type(existing) is dict else None
            if type(row_obj) is not dict and type(existing) is dict \
                    and "slot_version_id" in existing:
                row_obj = existing
            matched = (
                type(row_obj) is dict and claim_binding is not None
                and receipt.matches_delivery(
                    row_obj, operation,
                    slot_version_id=delivery.version_id,
                    slot_sha256=delivery.sha256,
                    claim_version_id=claim_binding[0],
                    claim_sha256=claim_binding[1]))
            if not matched:
                version_id = existing.get("version_id") \
                    if type(existing) is dict else None
                digest = existing.get("sha256") \
                    if type(existing) is dict else None
                return self._invalid_receipt_outcome(
                    operation, delivery,
                    version_id=version_id if isinstance(
                        version_id, str) and version_id else None,
                    sha256=digest if isinstance(digest, str)
                    and envelope._matches(digest, envelope.HEX64) else None,
                    diag=_own_diag())
            # Reconcile the existing receipt without claiming or
            # executing again; the effect diagnostic says whether the
            # effect already happened before this receipt was sealed
            # (None = durable confirmation missing in this process).
            try:
                diag = self._effect_diagnostic(operation["operation_id"])
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None, delivery=delivery)
            return _outcome("done", operation, reason="receipt-exists",
                            executed=diag, receipt_row=existing, delivery=delivery)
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
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=self._effect_diagnostic_safe(
                    operation["operation_id"]), delivery=delivery)
        if own_mark is not None:
            if own_mark is False:
                return self._quarantine("replay-or-regression", delivery)
            return self._blocked_from_mark(operation, delivery)
        if mark is not None and not envelope.newer(operation, *mark):
            return self._quarantine("replay-or-regression", delivery)
        try:
            approval = self.approvals.read(operation)
        except slot.ApprovalUnavailable:
            # Transport timeout reading the approval: pending, no
            # claim/quarantine/consumption; a later attempt retries.
            return _pending(operation, "approval-unavailable", delivery=delivery)
        except slot.ApprovalInvalid:
            return self._quarantine("approval-unverified", delivery)
        try:
            wall = self.clock.check()
            envelope.valid_at(operation, wall, self.skew)
        except envelope.Invalid as exc:
            if _not_yet_valid(exc):
                return _pending(operation, "operation-not-yet-valid", delivery=delivery)
            return self._quarantine(str(exc), delivery)
        # release.stage: download + verify the pinned artifact BEFORE
        # any claim or durable entry mark. Transport/timeout/short
        # EOF stays pending without consumption; complete content
        # that is definitively invalid quarantines -- again without
        # consumption. Validity is re-checked after preparation,
        # immediately before the claim (the download may have taken
        # the operation out of its window).
        prepared = None
        split_stage = stage_split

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
                    else "artifact-unavailable", delivery=delivery)
            except stage.StageBlocked as exc:
                reason = str(exc)
                if reason in stage.PREPARE_INVALID_REASONS:
                    return self._quarantine(reason, delivery)
                return _pending(
                    operation,
                    reason if reason in stage.BLOCKED_REASONS
                    else "artifact-unavailable", delivery=delivery)
            except Exception:
                return _pending(operation, "artifact-unavailable", delivery=delivery)
            # Re-read and cotejar the slot AFTER preparation: the
            # delivery may have been replaced while the artifact was
            # downloading. A changed version/ETag/digest discards the
            # preparation -- no claim, no promotion of stale bytes.
            try:
                fresh_after = self.slot.read()
            except slot.SlotUnavailable:
                _discard_prepared()
                return _outcome("blocked", operation,
                                reason="slot-unavailable",
                                executed=_own_diag(), delivery=delivery)
            except slot.SlotInvalid:
                _discard_prepared()
                return self._quarantine("slot-unreadable", delivery)
            if (not isinstance(fresh_after, slot.Delivery)
                    or fresh_after.version_id != delivery.version_id
                    or fresh_after.sha256 != delivery.sha256
                    or fresh_after.etag != delivery.etag):
                _discard_prepared()
                return self._quarantine("stale-slot", delivery)
            try:
                wall = self.clock.check()
                envelope.valid_at(operation, wall, self.skew)
            except envelope.Invalid as exc:
                _discard_prepared()
                if _not_yet_valid(exc):
                    return _pending(operation, "operation-not-yet-valid", delivery=delivery)
                return self._quarantine(str(exc), delivery)
        try:
            claim = self.claims.claim(operation, delivery, approval, wall)
        except Exception:
            # Lost CAS, timeout and lost ACK are identical: no authority.
            _discard_prepared()
            return _outcome("blocked", operation, reason="claim-not-owned", delivery=delivery)
        binding = dict(claim["row"], claim_version_id=claim["version_id"],
                       claim_sha256=claim["sha256"])
        started = wall
        try:
            self.state.record_claim(operation["operation_id"], claim["row"])
        except state_module.AlreadyConsumed:
            _discard_prepared()
            return _outcome("blocked", operation, reason="claim-custody-conflict", delivery=delivery)
        except state_module.StateError:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "local-custody-failed", started, delivery=delivery)
        try:
            self.state.advance_high_water(operation["host_epoch"],
                                          operation["sequence"])
        except state_module.StateError:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "local-custody-failed", started, delivery=delivery)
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
                                 "entry-already-consumed", started, delivery=delivery)
        except state_module.StateError:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "local-custody-failed", started, delivery=delivery)
        # Final freshness check immediately before the effect.
        try:
            wall = self.clock.check()
            envelope.valid_at(operation, wall, self.skew)
        except envelope.Invalid:
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "execution-deadline-exceeded", started, delivery=delivery)
        if wall > envelope._stamp(claim["row"]["execution_deadline"],
                                  "execution-deadline"):
            _discard_prepared()
            return self._receipt(operation, binding, "blocked",
                                 "execution-deadline-exceeded", started, delivery=delivery)
        # Pre-effect durable mark, in the same local state and before
        # any effect can run: from here on a crash or a failed
        # post-effect mark can only ever answer "unknown" (None)
        # across a restart, never a sealed False over a real effect.
        # If the pending mark itself cannot be persisted, the effect
        # does not run at all.
        if not self._record_effect_pending(
                operation["operation_id"], wall.isoformat()):
            _discard_prepared()
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=None, delivery=delivery)
        if operation["type"] == catalog.OBSERVE:
            try:
                observation = self.observe(operation)
            except observe.ObserveBlocked as exc:
                reason = str(exc) if str(exc) in receipt.BLOCKED_REASONS else "observe-blocked"
                return self._receipt(operation, binding, "blocked", reason, started,
                                     executed=True, delivery=delivery)
            except observe.ObserveFailed as exc:
                reason = str(exc) if str(exc) in receipt.FAILED_REASONS else "observe-failed"
                return self._receipt(operation, binding, "failed", reason, started,
                                     executed=True, delivery=delivery)
            except Exception:
                return self._receipt(operation, binding, "failed", "observe-failed",
                                     started, executed=True, delivery=delivery)
            return self._receipt(operation, binding, "succeeded", None, started,
                                 observation=observation, executed=True, delivery=delivery)
        if split_stage and prepared is not None:
            # Promote only the bytes verified before the claim, and
            # only now that the claim/entry are confirmed. The
            # executed diagnostic comes from promotion's explicit
            # outcome (no-mutation / mutation-confirmed /
            # mutation-unconfirmed), never from the exception type:
            # a failed rename is False, a confirmed promotion True,
            # a rename whose confirmation failed stays None.
            try:
                staged = self.stage.promote(prepared)
            except stage.StageFailed as exc:
                reason = str(exc) if str(exc) in stage.FAILED_REASONS else "stage-failed"
                return self._receipt(operation, binding, "failed", reason,
                                     started, executed=self._promotion_diag(exc), delivery=delivery)
            except stage.StageBlocked as exc:
                reason = str(exc) if str(exc) in stage.BLOCKED_REASONS else "stage-blocked"
                return self._receipt(operation, binding, "blocked", reason,
                                     started, executed=self._promotion_diag(exc), delivery=delivery)
            except Exception:
                return self._receipt(operation, binding, "failed",
                                     "stage-failed", started, executed=None, delivery=delivery)
            return self._receipt(operation, binding, "succeeded", None, started,
                                 observation=staged.accreditation,
                                 release_name=staged.release_name,
                                 release_digest=staged.release_digest,
                                 executed=self._promotion_diag(staged), delivery=delivery)
        # Unreachable by construction (the split executor is required
        # before the claim); fail closed without a legacy run() path
        # that would download after authority already exists.
        _discard_prepared()
        return self._receipt(operation, binding, "blocked", "stage-blocked",
                             started, executed=False, delivery=delivery)

    def _effect_recorded(self, operation_id):
        # Compatibility wrapper: True/False/None (unknown).
        return self._effect_diagnostic(operation_id)

    def _blocked_from_mark(self, operation, delivery=None):
        try:
            mark = self.state.read_consumed(operation["operation_id"])
        except state_module.StateError:
            # Illegible entry custody is pending, never absence; a
            # durably readable effect diagnostic is still preserved.
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=self._effect_diagnostic_safe(
                    operation["operation_id"]), delivery=delivery)
        try:
            diag = self._effect_diagnostic(operation["operation_id"])
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="local-state-invalid", executed=None, delivery=delivery)
        if diag is None:
            # Durable absence cannot prove "not executed" here (the
            # mark write was unconfirmed in this process): never
            # seal a receipt carrying that false diagnostic. The
            # entry mark still bars any second claim/effect.
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=None, delivery=delivery)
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
                             executed=diag, delivery=delivery)

    def _receipt(self, operation, binding, state, reason, started, *,
                 observation=None, release_name=None, release_digest=None,
                 executed=False, delivery=None):
        if delivery is None and type(binding) is dict:
            delivery = {"version_id": binding.get("slot_version_id"),
                        "etag": binding.get("slot_etag"),
                        "sha256": binding.get("slot_sha256")}
        # Durable post-effect mark *before* any clock-based exit (and
        # before publishing): a wall-clock jump detected here must
        # not lose the proof that the effect already happened, or a
        # restart would reconcile with executed=False over a real
        # effect. The stamp is the pre-effect ``started`` instant,
        # never the (possibly jumped) clock being checked below.
        # The pre-effect pending mark (written before dispatch)
        # already bounds the worst case to "unknown"; this mark is
        # what upgrades the answer to a durable True.
        if executed is None:
            # Unknown effect confirmation: sealing any receipt now
            # would freeze a diagnostic we do not have. Stay pending;
            # the entry mark still bars re-execution.
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=None, delivery=delivery)
        effect_confirmed = True
        if executed:
            if isinstance(started, dt.datetime) \
                    and started.tzinfo is not None:
                stamp = started.astimezone(dt.timezone.utc).isoformat()
            elif isinstance(started, str):
                stamp = started
            else:
                stamp = dt.datetime.now(dt.timezone.utc).isoformat()
            recorder = getattr(self.state, "record_effect", None)
            if callable(recorder):
                try:
                    recorder(operation["operation_id"], stamp)
                except Exception:
                    # Any recorder failure (StateError from real
                    # custody, or an fsync/OSError escaping a fake)
                    # means the write is unconfirmed, never a crash.
                    effect_confirmed = False
                else:
                    self._effect_unknown.discard(
                        operation["operation_id"])
            else:
                # No recorder at all is a confirmation that cannot
                # succeed, never a silent True.
                effect_confirmed = False
            if not effect_confirmed:
                # Remember it in this process: durable absence from
                # now on is unknown (None), not False. The durable
                # pending/unknown marker (best effort -- the
                # pre-effect mark normally already wrote the same
                # file) carries the distinction across a restart;
                # its own failure leaves only the in-process memory.
                self._effect_unknown.add(operation["operation_id"])
                unknown_recorder = getattr(
                    self.state, "record_effect_unknown", None)
                if callable(unknown_recorder):
                    try:
                        unknown_recorder(operation["operation_id"], stamp)
                    except Exception:
                        pass
                # Failed confirmation returns None (unknown) from
                # the FIRST exit -- never True over a mark that is
                # not durably confirmed, and no receipt is sealed.
                # The pre-effect pending mark keeps the same answer
                # across a restart while no durable proof exists.
                return _outcome("blocked", operation,
                                reason="receipt-reconciliation-required",
                                executed=None, delivery=delivery)
        try:
            now = self.clock.check()
        except envelope.Invalid:
            return _outcome("blocked", operation,
                            reason="clock-not-synchronized", executed=executed, delivery=delivery)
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
                            executed=executed, delivery=delivery)
        try:
            published = self.receipts.publish(row)
        except receipt.ReceiptConflict:
            return _outcome("blocked", operation, reason="receipt-conflict",
                            executed=executed, delivery=delivery)
        except receipt.ReceiptReconciliationRequired:
            # Ambiguous publish after a real effect: the diagnostic
            # keeps executed=True; the signal stays pending so the
            # poller rearms and reconciliation (existing receipt or
            # entry-mark receipt) closes it without re-executing.
            return _outcome("blocked", operation,
                            reason="receipt-reconciliation-required",
                            executed=executed, delivery=delivery)
        return _outcome(row["state"], operation, reason=row["reason"],
                        executed=executed, receipt_row=published, delivery=delivery)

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
                # Illegible entry custody is pending, never absence:
                # it still bars any other claim/effect, and no
                # consumable quarantine may be sealed over it. A
                # durably readable effect diagnostic is preserved.
                return _outcome(
                    "blocked", operation, reason="local-state-invalid",
                    executed=self._effect_diagnostic_safe(
                        operation["operation_id"]), delivery=delivery)
        diag = (self._effect_diagnostic_safe(operation["operation_id"])
                if own_mark else False)
        if reason == "clock-not-synchronized":
            return _outcome("blocked", operation,
                            reason="clock-not-synchronized", executed=diag, delivery=delivery)
        if own_mark:
            return _outcome("blocked", operation, reason=reason,
                            executed=diag, delivery=delivery)
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=diag, delivery=delivery)
            wall = dt.datetime.now(dt.timezone.utc)
        try:
            self.state.quarantine(reason, version_id=delivery.version_id,
                                  sha256=delivery.sha256, at=wall)
        except state_module.StateError:
            return _outcome("blocked", operation,
                            reason="quarantine-unavailable", executed=diag, delivery=delivery)
        return _outcome("quarantined", operation, reason=reason,
                        executed=diag, delivery=delivery)
