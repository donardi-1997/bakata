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
import host_agent_claim as claim_module
from host_agent_clock import ClockGuard
import host_agent_envelope as envelope
import host_agent_install as install
import host_agent_observe as observe
import host_agent_receipt as receipt
import host_agent_signal_gate as gate
import host_agent_slot as slot
import host_agent_stage as stage
import host_agent_state as state_module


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
                 install_executor=None, stage_only=False, install_only=False,
                 skip_install=False,
                 session_policy_client_factory=None):
        self.identity = identity
        self.slot = slot_reader
        self.approvals = approval_reader
        self.claims = claim_store
        self.state = local_state
        self.receipts = receipt_store
        self.observe = observe_profile
        self.stage = stage_executor
        self.install = install_executor
        # Privileged units (--stage-only/--install-only): deliveries of any
        # other type are skipped before any claim, quarantine or entry mark.
        if stage_only and install_only:
            raise ValueError("stage-only-and-install-only")
        self.stage_only = stage_only
        self.install_only = install_only
        self.skip_install = skip_install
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

    def _entry_matches(self, operation, delivery, mark, *, legacy=False):
        # The FULL delivery binding, approval pins included: an
        # entry mark naming the same operation/slot but another
        # approval (or any other field) belongs to another delivery.
        approval = operation.get("approval") \
            if type(operation) is dict else None
        if type(approval) is not dict:
            approval = {}
        return (type(mark) is dict
                and mark.get("operation_id") == operation.get("operation_id")
                and mark.get("nonce") == operation.get("nonce")
                and mark.get("host_id") == operation.get("host_id")
                and mark.get("host_epoch") == operation.get("host_epoch")
                and mark.get("sequence") == operation.get("sequence")
                and mark.get("slot_version_id") == delivery.version_id
                and (legacy or mark.get("slot_etag") == delivery.etag)
                and mark.get("slot_sha256") == delivery.sha256
                and mark.get("approval_version_id")
                == approval.get("version_id")
                and mark.get("approval_sha256") == approval.get("sha256"))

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
            if type(mark) is dict and mark.get("schema") == state_module.ENTRY_SCHEMA_V1:
                # The old mark bars entry even if its binding is incomplete
                # or foreign. Only a guarded claim read may upgrade it.
                return mark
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
        reader = getattr(self.state, "effect_recorded", None)
        recorded = reader(operation_id) if callable(reader) else None
        if recorded:
            self._effect_unknown.discard(operation_id)
            return True
        if callable(reader) and recorded is None:
            # Tri-state reader: an unconfirmed/unknown mark is
            # unknown, never a confirmed False.
            return None
        # A confirmed durable no-mutation record (written before
        # sealing the explicit no-mutation receipt) supersedes
        # the pre-effect pending marker: the promotion provably
        # mutated nothing, so the diagnostic stays a durable
        # False across restarts instead of degrading to None.
        none_reader = getattr(self.state, "effect_none", None)
        if callable(none_reader) and none_reader(operation_id):
            self._effect_unknown.discard(operation_id)
            return False
        if operation_id in self._effect_unknown:
            return None
        if not callable(reader):
            return None
        # No confirmed effect mark: a durable effect-unknown marker
        # (written before the effect as the pending mark, or after
        # an effect returned but its mark failed) makes the answer
        # unknown even across a restart; without either marker the
        # absence is a confirmed False.
        unknown_reader = getattr(self.state, "effect_unknown", None)
        if callable(unknown_reader) and unknown_reader(operation_id):
            return None
        return False

    def _linked_effect_diag(self, operation_id, pre_own,
                            claim_binding=None):
        """Effect diagnostic linked to THIS delivery, or ``False``.

        The durable effect marks are keyed by operation_id alone,
        so they may only be credited to this delivery when an
        evidence source binds them to it: an own entry mark that
        fully matches this delivery (``pre_own`` truthy), or a
        remote claim validated in full against this delivery
        (``claim_binding`` from :meth:`_durable_claim_binding`).
        An absent/foreign entry with no validated claim never
        happened for this delivery: ``False`` -- never the other
        delivery's ``True``/``None``. ``StateError`` from linked
        custody propagates (callers answer pending/unknown).
        """
        if pre_own or claim_binding is not None:
            return self._effect_diagnostic(operation_id)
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

    def _entry_diagnostic(self, operation_id, mark):
        if type(mark) is dict and mark.get("schema") == state_module.ENTRY_SCHEMA_V1:
            return None  # the legacy mark is not yet bound to this delivery's ETag
        return self._effect_diagnostic_safe(operation_id) if mark else False

    def process(self, delivery):
        return self._process(delivery, guarded=False)

    def process_signal(self, snapshot, initial):
        """Adjudicate a single wakeup, with the guard held through confirmation."""
        try:
            if (type(snapshot) is not dict or set(snapshot) != state_module._signal_fields()
                    or snapshot["schema"] != state_module.SIGNAL_SCHEMA):
                raise state_module.StateInvalid("invalid-local-signal-record")
            state_module._validate_signal_row(snapshot)
            signal = gate.SignalIdentity.from_row(snapshot)
        except (envelope.Invalid, state_module.StateError):
            return {"state": "blocked", "reason": "invalid-local-signal-record",
                    "operation_id": None, "executed": None}
        try:
            with self.state.guard():
                current = self.state.local_signal()
                if current is None or gate.SignalIdentity.from_row(current) != signal:
                    return {"state": "blocked", "reason": "signal-changed",
                            "operation_id": signal.operation_id}
                if self.state.signal_consumed(snapshot):
                    return {"state": "skipped", "reason": "signal-already-consumed",
                            "operation_id": signal.operation_id, "executed": False}
                result = self._read_verdict(signal, initial)
                if result is None:
                    delivery = initial["delivery"]
                    result = self._read_verdict(
                        signal, slot.poll_once(self.slot), delivery=delivery)
                    if result is None:
                        result = self._process(delivery, guarded=True)
                if gate.consumes(result, snapshot):
                    try:
                        self.state.confirm_signal_locked(snapshot, self.clock.check().isoformat())
                    except (state_module.StateError, envelope.Invalid):
                        return dict(result, state="blocked", reason="signal-confirmation-unavailable")
                return result
        except state_module.GuardBusy:
            return {"state": "busy", "reason": "guard-busy",
                    "operation_id": signal.operation_id, "executed": None}
        except (state_module.StateError, envelope.Invalid):
            return {"state": "blocked", "reason": "signal-custody-unavailable",
                    "operation_id": signal.operation_id, "executed": None}

    def _process(self, delivery, *, guarded):
        if not isinstance(delivery, slot.Delivery):
            raise TypeError("delivery-required")
        operation = delivery.operation
        if self.stage_only and operation.get("type") != catalog.RELEASE_STAGE:
            # Out of scope for this unit: no claim, no quarantine, no mark.
            # The owning unit re-reads the slot on its own poll.
            return _outcome("skipped", operation,
                            reason="operation-type-filtered", delivery=delivery)
        is_install = operation.get("type") == catalog.RELEASE_INSTALL
        if (self.install_only and not is_install) or (self.skip_install and is_install):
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
            # Entry custody illegible is pending, never absence.
            # The entry is the evidence that links the op-id-keyed
            # effect marks to THIS delivery; while it cannot be
            # read, that linkage cannot be accredited, so the
            # diagnostic is unknown (None), never another
            # delivery's mark credited by operation_id alone.
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=None, delivery=delivery)
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                executed = self._entry_diagnostic(operation["operation_id"], own_mark)
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=executed, delivery=delivery)
            if own_mark:
                return _outcome(
                    "blocked", operation, reason=str(exc),
                    executed=self._entry_diagnostic(operation["operation_id"], own_mark),
                    delivery=delivery)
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
                    executed=self._entry_diagnostic(operation["operation_id"], own_mark),
                    delivery=delivery)
            return self._quarantine(str(exc), delivery)
        if guarded:
            # Reconcile a receipt/claim before attributing a replay or an
            # expired window to the signaled operation. The guarded path
            # checks the entry window before approval can lead to a claim.
            return self._locked(delivery, checked=True)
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
                executed=self._entry_diagnostic(operation["operation_id"], own_mark),
                delivery=delivery)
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
                executed=self._entry_diagnostic(operation["operation_id"], own_mark),
                delivery=delivery)
        except state_module.GuardUnavailable:
            return _outcome(
                "blocked", operation, reason="guard-unavailable",
                executed=self._entry_diagnostic(operation["operation_id"], own_mark),
                delivery=delivery)
        except state_module.StateInvalid:
            # Unopenable lock / unreadable custody is blocked local state,
            # never a raw exception escaping process() (crash-loop).
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=self._entry_diagnostic(operation["operation_id"], own_mark),
                delivery=delivery)

    def _executor_stores(self):
        stores = [self.approvals, self.claims, self.receipts]
        if self.stage is not None and hasattr(self.stage, "client"):
            stores.append(self.stage)
        if self.install is not None and hasattr(self.install, "client"):
            stores.append(self.install)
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

    def _narrowed_client(self, operation, delivery=None):
        """Swap executor stores to the per-operation narrowed client.

        Returns the client, or ``None`` (fail closed) when no factory is
        configured, the factory fails/returns ``None``, or a store cannot
        be pointed at the narrowed client. On every failure path the
        executor stores (including the stage and install executors)
        are cleared first, so no later use can touch the previous
        delivery's narrowed client by accident. The slot reader is
        deliberately not swapped: it serves only the exact slot reads
        already done.

        A broker-backed factory may expose ``bind_delivery(delivery)`` to
        bind the exact slot/approval pins of this delivery before the
        per-operation request (``host_agent_broker_client``). Failure to
        bind is fail-closed like a factory failure; legacy factories keep
        the one-argument contract unchanged.
        """
        factory = self.session_policy_client_factory
        if factory is None:
            self._clear_narrowed_clients()
            return None
        try:
            binder = getattr(factory, "bind_delivery", None)
            if callable(binder):
                binder(delivery)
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
        A ReceiptInvalid WITHOUT a complete version+digest pair can
        never produce a terminal quarantine: no quarantine is
        attempted and the outcome stays pending (blocked), so the
        gate cannot consume the signal over an identity this read
        never proved complete.
        """
        try:
            envelope.opaque_version(version_id)
            if not envelope._matches(sha256, envelope.HEX64):
                raise envelope.Invalid("invalid-receipt-digest")
        except envelope.Invalid:
            return _outcome("blocked", operation,
                            reason="receipt-unreadable", executed=diag,
                            delivery=delivery)
        try:
            qwall = self.clock.check()
        except envelope.Invalid as qexc:
            if _clock_not_synchronized(qexc):
                return _outcome("blocked", operation,
                                reason="clock-not-synchronized",
                                executed=diag, delivery=delivery)
            qwall = dt.datetime.now(dt.timezone.utc)
        try:
            # Normal return (created or duplicate accrediting exactly
            # this receipt class/version/digest pair, fsynced) is a
            # confirmed quarantine; anything else raises to pending.
            self.state.quarantine(
                "invalid-receipt-object", version_id=version_id,
                sha256=sha256, at=qwall, object_class="receipt")
        except Exception:
            return _outcome("blocked", operation,
                            reason="receipt-unreadable", executed=diag, delivery=delivery)
        return _outcome("quarantined", operation,
                        reason="invalid-receipt-object", executed=diag, delivery=delivery)

    def _durable_claim_binding(self, operation, delivery, pre_own):
        """Verifiable ``(claim_version_id, claim_sha256)`` or ``None``.

        Exactly two evidence sources may bind a claim to THIS
        delivery, end to end:

        (a) an own local entry mark already validated in full
        against this delivery by :meth:`_entry_matches` (the
        ``pre_own`` dict, approval pins included) carrying a clean
        claim version/digest pair; or
        (b) only when the entry is really absent (``pre_own`` is
        ``None`` -- or the legacy boolean ``True`` from a
        ``consumed()``-only fake, which carries no pair at all),
        the exact claim object read through the narrowed claims
        store, whose row must validate as a claim AND bind this
        complete delivery: operation/nonce/host/epoch/sequence/
        type, parameters digest, slot version/**ETag**/digest,
        approval version/digest pins, claimed-by and the window
        stamps.

        A foreign entry mark (``pre_own is False``) NEVER supplies
        its claim pair, and no source falls back to the other once
        an entry is present. A remote read without a verifiable
        row (missing row, transport/404 ``None``, invalid claim
        object, any field disagreement) is unverifiable: ``None``,
        and the caller answers ReceiptInvalid for the receipt it
        could not bind -- never ``done``, never a new claim.
        ``StateError`` from local custody propagates (pending).
        """
        def _clean_pair(version, digest):
            try:
                envelope.opaque_version(version)
            except Exception:
                return None
            if not envelope._matches(digest, envelope.HEX64):
                return None
            return version, digest

        if pre_own is False:
            return None
        if type(pre_own) is dict:
            pair = _clean_pair(pre_own.get("claim_version_id"),
                               pre_own.get("claim_sha256"))
            if pair is None:
                return None
            # ``pre_own`` reached here only through
            # ``_entry_matches`` (full delivery incl. approval
            # pins); re-cotejar defensively so a direct caller
            # can never smuggle an unvalidated mark through.
            if not self._entry_matches(operation, delivery, pre_own):
                return None
            confirmer = getattr(self.state, "confirm_entry", None)
            if not callable(confirmer):
                return None
            confirmer(operation["operation_id"], pre_own)
            return pair if self._local_claim_agrees(operation, delivery, pair) else None
        claim_reader = getattr(self.claims, "read", None)
        if not callable(claim_reader):
            return None
        try:
            claimed = claim_reader(operation["operation_id"])
        except Exception:
            return None
        return self._claim_pair(operation, delivery, claimed)

    @staticmethod
    def _claim_pair(operation, delivery, claimed):
        if type(claimed) is not dict:
            return None
        claim_version, claim_sha = claimed.get("version_id"), claimed.get("sha256")
        try:
            envelope.opaque_version(claim_version)
        except envelope.Invalid:
            return None
        if not envelope._matches(claim_sha, envelope.HEX64):
            return None
        row = claimed.get("row")
        if type(row) is not dict:
            return None
        try:
            claim_module.validate(row)
            if envelope.digest(envelope.canonical(row)) != claim_sha:
                return None
        except Exception:
            return None

        def _stamp_equal(value, expected):
            try:
                return envelope._stamp(value) == envelope._stamp(expected)
            except Exception:
                return False

        approval = operation.get("approval") \
            if type(operation.get("approval")) is dict else {}
        expected = {
            "operation_id": operation.get("operation_id"),
            "nonce": operation.get("nonce"),
            "host_id": operation.get("host_id"),
            "host_epoch": operation.get("host_epoch"),
            "sequence": operation.get("sequence"),
            "type": operation.get("type"),
            "parameters_sha256": operation.get("parameters_sha256"),
            "slot_version_id": delivery.version_id,
            "slot_etag": delivery.etag,
            "slot_sha256": delivery.sha256,
            "approval_version_id": approval.get("version_id"),
            "approval_sha256": approval.get("sha256"),
            "claimed_by": operation.get("host_id"),
        }
        if any(row.get(name) != value for name, value in expected.items()):
            return None
        if not (_stamp_equal(row.get("not_before"),
                             operation.get("not_before"))
                and _stamp_equal(row.get("claim_before"),
                                 operation.get("claim_before"))):
            return None
        return claim_version, claim_sha

    def _local_claim_agrees(self, operation, delivery, pair):
        reader = getattr(self.state, "read_claim", None)
        local = reader(operation["operation_id"]) if callable(reader) else None
        if local is None:
            return True
        row = dict(local, schema=claim_module.SCHEMA)
        return self._claim_pair(operation, delivery, {
            "row": row, "version_id": pair[0], "sha256": pair[1]}) == pair

    def _upgrade_legacy_entry(self, operation, delivery, previous):
        if not self._entry_matches(operation, delivery, previous, legacy=True):
            raise state_module.StateInvalid("legacy-entry-unbound")
        pair = self._durable_claim_binding(operation, delivery, None)
        if (pair != (previous["claim_version_id"], previous["claim_sha256"])
                or not self._local_claim_agrees(operation, delivery, pair)):
            raise state_module.StateInvalid("legacy-claim-unaccredited")
        return self.state.reconcile_entry(operation["operation_id"], previous, delivery.etag)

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

    def _read_verdict(self, signal, effective, *, delivery=None, discard=None):
        decision = gate.classify(signal, effective)
        if decision.kind == "ready":
            return None
        if discard is not None:
            discard()
        read = decision.read
        reason = effective.get("reason") or "stale-slot"
        op_id = signal.operation_id
        mark = None
        diag = False
        try:
            reader = getattr(self.state, "read_consumed", None)
            mark = reader(op_id) if callable(reader) else None
            if (mark is not None and all(mark.get(name) == getattr(signal, name)
                                         for name in ("operation_id", "host_id", "host_epoch", "sequence"))
                    and (mark["slot_version_id"], mark["slot_sha256"]) == (signal.version_id, signal.sha256)):
                diag = None
                if mark.get("slot_etag") == signal.etag:
                    diag = self._effect_diagnostic_safe(op_id)
        except state_module.StateError:
            diag = None
            mark = True  # illegible entry is not accredited absence
        if decision.kind == "replacement":
            state_name = "replaced" if read.state == "ready" else read.state
            replacement = effective.get("delivery")
            op = replacement.operation if replacement is not None else None
            result = _outcome(
                state_name, op, reason=reason, executed=diag,
                delivery={"version_id": read.version_id, "sha256": read.sha256, "etag": read.etag})
            if state_name == "invalid":
                result["quarantined"] = False
            result["diagnostic_for"] = {
                "operation_id": signal.operation_id, "version_id": signal.version_id,
                "sha256": signal.sha256}
            return gate.terminal(result, signal)
        operation = delivery.operation if delivery is not None else {
            "operation_id": op_id, "host_id": signal.host_id,
            "host_epoch": signal.host_epoch, "sequence": signal.sequence}
        source = {"version_id": signal.version_id, "sha256": signal.sha256, "etag": signal.etag}
        if decision.kind == "invalid" and mark is None:
            try:
                self._confirmed_slot_quarantine("slot-unreadable", signal)
            except (state_module.StateError, envelope.Invalid):
                reason = "quarantine-unavailable"
            else:
                result = _outcome("invalid", operation, reason=reason, executed=diag, delivery=source)
                result["quarantined"] = True
                return gate.terminal(result, signal)
        state_name = "unavailable" if delivery is None and effective.get("state") == "unavailable" else "blocked"
        return _outcome(state_name, operation, reason=reason, executed=diag, delivery=source)

    def _confirmed_slot_quarantine(self, reason, signal):
        confirmer = getattr(self.state, "confirm_quarantine", None)
        if not callable(confirmer):
            raise state_module.StateInvalid("quarantine-unverified")
        self.state.quarantine(reason, version_id=signal.version_id, sha256=signal.sha256,
                              at=self.clock.check(), object_class="slot")
        confirmer("slot", signal.version_id, signal.sha256)

    def _locked(self, delivery, *, checked=False):
        operation = delivery.operation
        signal = gate.SignalIdentity.from_delivery(delivery)
        if not checked:
            verdict = self._read_verdict(signal, slot.poll_once(self.slot), delivery=delivery)
            if verdict is not None:
                return verdict
        # Own-entry binding first (inside the guard): every
        # reconciliation exit below preserves its effect diagnostic.
        try:
            pre_own = self._own_entry_mark(operation, delivery)
        except state_module.StateError:
            # Entry custody illegible: the linkage evidence itself
            # is unreadable, so no op-id-keyed effect mark may be
            # credited to this delivery -- unknown (None), pending.
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=None, delivery=delivery)

        def _own_diag():
            return self._entry_diagnostic(operation["operation_id"], pre_own)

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
        # release.install requires the same explicit prepare/promote
        # contract: a missing or partial installer is refused before any
        # claim, never executed halfway.
        install_split = (
            self.install is not None
            and callable(getattr(self.install, "prepare", None))
            and callable(getattr(self.install, "promote", None)))
        if operation["type"] == catalog.OBSERVE:
            if not catalog.profile_supported(profile):
                # bcs and scheduler-counts are declared contracts only.
                return self._quarantine("operation-declared-not-implemented", delivery)
        elif operation["type"] == catalog.RELEASE_STAGE:
            if not catalog.operation_supported(operation["type"]) or not stage_split:
                return self._quarantine("operation-declared-not-implemented", delivery)
        elif operation["type"] == catalog.RELEASE_INSTALL:
            if not catalog.operation_supported(operation["type"]) or not install_split:
                return self._quarantine("operation-declared-not-implemented", delivery)
        else:
            return self._quarantine("operation-declared-not-implemented", delivery)
        if self._narrowed_client(operation, delivery=delivery) is None:
            return _outcome("blocked", operation,
                            reason="session-policy-unavailable",
                            executed=_own_diag(), delivery=delivery)
        if type(pre_own) is dict and pre_own.get("schema") == state_module.ENTRY_SCHEMA_V1:
            try:
                pre_own = self._upgrade_legacy_entry(operation, delivery, pre_own)
            except state_module.StateError:
                return _outcome("blocked", operation, reason="legacy-entry-unverified",
                                executed=None, delivery=delivery)
        try:
            existing = self.receipts.read(operation["operation_id"])
        except receipt.ReceiptInvalid as exc:
            # Definitively invalid complete receipt object: quarantine
            # exactly that version/digest, preserve the effect
            # diagnostic, and enable no other claim (the durable
            # entry, when present, still bars re-execution).
            try:
                diag = self._linked_effect_diag(
                    operation["operation_id"], pre_own)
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
                diag = self._linked_effect_diag(
                    operation["operation_id"], pre_own)
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None, delivery=delivery)
            return _outcome("blocked", operation,
                            reason="receipt-unreadable", executed=diag, delivery=delivery)
        absent_access_denied = (
            isinstance(existing, dict)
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
                                executed=None, delivery=delivery)
            row_obj = existing.get("row") if isinstance(existing, dict) else None
            matched = (
                type(row_obj) is dict and claim_binding is not None
                and receipt.accredited(existing, row_obj)
                and receipt.matches_delivery(
                    row_obj, operation,
                    slot_version_id=delivery.version_id,
                    slot_sha256=delivery.sha256,
                    claim_version_id=claim_binding[0],
                    claim_sha256=claim_binding[1]))
            if not matched:
                version_id = existing.get("version_id") \
                    if isinstance(existing, dict) else None
                digest = existing.get("sha256") \
                    if isinstance(existing, dict) else None
                # THIS delivery's diagnostic only: linked through
                # its own entry mark or its validated remote claim,
                # never the other delivery's op-id-keyed marks.
                try:
                    diag = self._linked_effect_diag(
                        operation["operation_id"], pre_own, claim_binding)
                except state_module.StateError:
                    diag = None
                return self._invalid_receipt_outcome(
                    operation, delivery,
                    version_id=version_id if isinstance(
                        version_id, str) and version_id else None,
                    sha256=digest if isinstance(digest, str)
                    and envelope._matches(digest, envelope.HEX64) else None,
                    diag=diag)
            # Reconcile the existing receipt without claiming or
            # executing again; the effect diagnostic says whether the
            # effect already happened before this receipt was sealed
            # (None = durable confirmation missing in this process).
            # It is linked through the own entry mark or the
            # validated remote claim that just bound the receipt.
            try:
                diag = self._linked_effect_diag(
                    operation["operation_id"], pre_own, claim_binding)
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None, delivery=delivery)
            return gate.terminal(
                _outcome("done", operation, reason="receipt-exists",
                         executed=diag, receipt_row=existing, delivery=delivery), signal)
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
                executed=None, delivery=delivery)
        if own_mark is not None:
            if own_mark is False:
                return self._quarantine("replay-or-regression", delivery)
            return self._blocked_from_mark(operation, delivery)
        if checked:
            local_claim_reader = getattr(self.state, "read_claim", None)
            if callable(local_claim_reader) and local_claim_reader(operation["operation_id"]) is not None:
                return _outcome("blocked", operation, reason="claim-reconciliation-required",
                                executed=None, delivery=delivery)
            try:
                envelope.valid_at(operation, self.clock.check(), self.skew)
            except envelope.Invalid as exc:
                if _not_yet_valid(exc) or _clock_not_synchronized(exc):
                    return _pending(operation, str(exc), delivery=delivery)
                return self._quarantine(str(exc), delivery)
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
        preparer = None
        if operation["type"] == catalog.RELEASE_STAGE and split_stage:
            preparer = self.stage
        elif operation["type"] == catalog.RELEASE_INSTALL and install_split:
            preparer = self.install
        install_operation = operation["type"] == catalog.RELEASE_INSTALL
        reasons = install if install_operation else stage
        pending_reason = "install-blocked" if install_operation else "artifact-unavailable"

        def _discard_prepared():
            if prepared is not None:
                discard = (getattr(preparer, "discard", None)
                           if preparer is not None else None)
                if callable(discard):
                    try:
                        discard(prepared)
                    except Exception:
                        pass

        if preparer is not None:
            try:
                if install_operation:
                    prepared = preparer.prepare(operation, approval=approval)
                else:
                    prepared = preparer.prepare(operation)
            except stage.StageUnavailable as exc:
                reason = str(exc)
                return _pending(
                    operation,
                    reason if reason in reasons.BLOCKED_REASONS
                    else pending_reason, delivery=delivery)
            except stage.StageBlocked as exc:
                reason = str(exc)
                if reason in reasons.PREPARE_INVALID_REASONS:
                    return self._quarantine(reason, delivery)
                return _pending(
                    operation,
                    reason if reason in reasons.BLOCKED_REASONS
                    else pending_reason, delivery=delivery)
            except Exception:
                return _pending(operation, pending_reason, delivery=delivery)
            # Re-read and cotejar the slot AFTER preparation: the
            # delivery may have been replaced while the artifact was
            # downloading. A changed version/ETag/digest discards the
            # preparation -- no claim, no promotion of stale bytes.
            verdict = self._read_verdict(
                signal, slot.poll_once(self.slot), delivery=delivery, discard=_discard_prepared)
            if verdict is not None:
                return verdict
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
        if self._claim_pair(operation, delivery, claim) is None:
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
            "slot_etag": delivery.etag,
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
        if install_operation and install_split and prepared is not None:
            # The fixed installer may or may not have run when an error is
            # raised: InstallBlocked before the invocation is a durable
            # False, InstallFailed after it is True/None, never a guess.
            try:
                installed = self.install.promote(prepared)
            except install.InstallFailed as exc:
                reason = (str(exc) if str(exc) in install.FAILED_REASONS
                          else "install-failed")
                return self._receipt(operation, binding, "failed", reason,
                                     started, executed=exc.executed,
                                     delivery=delivery)
            except install.InstallBlocked as exc:
                reason = (str(exc) if str(exc) in install.BLOCKED_REASONS
                          else "install-blocked")
                return self._receipt(
                    operation, binding, "blocked", reason, started,
                    executed=exc.executed,
                    effect_no_mutation=(exc.executed is False),
                    delivery=delivery)
            except Exception:
                return self._receipt(operation, binding, "failed",
                                     "install-failed", started,
                                     executed=None, delivery=delivery)
            return self._receipt(
                operation, binding, "succeeded", None, started,
                observation=installed.accreditation,
                release_name=installed.accreditation["release_name"],
                release_digest=installed.accreditation["release_digest"],
                executed=True, delivery=delivery)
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
                                     started, executed=self._promotion_diag(exc),
                                     effect_no_mutation=(
                                         getattr(exc, "promotion", None)
                                         == stage.PROMOTION_NO_MUTATION),
                                     delivery=delivery)
            except stage.StageBlocked as exc:
                reason = str(exc) if str(exc) in stage.BLOCKED_REASONS else "stage-blocked"
                return self._receipt(operation, binding, "blocked", reason,
                                     started, executed=self._promotion_diag(exc),
                                     effect_no_mutation=(
                                         getattr(exc, "promotion", None)
                                         == stage.PROMOTION_NO_MUTATION),
                                     delivery=delivery)
            except Exception:
                return self._receipt(operation, binding, "failed",
                                     "stage-failed", started, executed=None, delivery=delivery)
            return self._receipt(operation, binding, "succeeded", None, started,
                                 observation=staged.accreditation,
                                 release_name=staged.release_name,
                                 release_digest=staged.release_digest,
                                 executed=self._promotion_diag(staged),
                                 effect_no_mutation=(
                                     getattr(staged, "promotion", None)
                                     == stage.PROMOTION_NO_MUTATION),
                                 delivery=delivery)
        # Unreachable by construction (the split executor is required
        # before the claim); fail closed without a legacy run() path
        # that would download after authority already exists. The
        # effect provably never dispatched: explicit no-mutation.
        _discard_prepared()
        return self._receipt(
            operation, binding, "blocked",
            "install-blocked" if install_operation else "stage-blocked",
            started, executed=False, effect_no_mutation=True, delivery=delivery)

    def _effect_recorded(self, operation_id):
        # Compatibility wrapper: True/False/None (unknown).
        return self._effect_diagnostic(operation_id)

    def _blocked_from_mark(self, operation, delivery=None):
        try:
            mark = self.state.read_consumed(operation["operation_id"])
        except state_module.StateError:
            # Illegible entry custody is pending, never absence; a
            # durably readable effect diagnostic is still preserved.
            # (The caller reached here only through its own fully
            # validated entry read under the same guard, which is
            # the linkage evidence for the diagnostic.)
            return _outcome(
                "blocked", operation, reason="local-state-invalid",
                executed=self._effect_diagnostic_safe(
                    operation["operation_id"]), delivery=delivery)
        # Re-validate the re-read mark in full against this
        # delivery before building any binding from it: a mark for
        # another delivery (or with foreign approval pins) is a
        # replay, never this delivery's reconciliation receipt.
        if isinstance(delivery, slot.Delivery) and not self._entry_matches(
                operation, delivery, mark):
            return self._quarantine("replay-or-regression", delivery)
        try:
            pair = self._durable_claim_binding(operation, delivery, mark)
            if pair is None:
                raise state_module.StateInvalid("entry-claim-unverified")
        except state_module.StateError:
            return _outcome("blocked", operation, reason="local-state-invalid",
                            executed=None, delivery=delivery)
        try:
            diag = self._effect_diagnostic(operation["operation_id"])
        except state_module.StateError:
            # Doubtful publication (a previous writer failed between
            # the record/confirmation/acceptance phases): complete
            # and sync it HERE, under the guard this sealing path
            # already holds, then re-read the diagnostic. Only a
            # successfully completed+synced mark may be sealed; any
            # remaining doubt stays pending (executed=None), never
            # a receipt over an unaccepted mark.
            completer = getattr(self.state, "complete_effect_marks", None)
            completed = False
            if callable(completer):
                try:
                    completed = bool(completer(operation["operation_id"]))
                except Exception:
                    completed = False
            if not completed:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None,
                                delivery=delivery)
            try:
                diag = self._effect_diagnostic(operation["operation_id"])
            except state_module.StateError:
                return _outcome("blocked", operation,
                                reason="local-state-invalid", executed=None,
                                delivery=delivery)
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
            "slot_etag": mark["slot_etag"],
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
                 executed=False, delivery=None, effect_no_mutation=False):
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
        # Normalize ``started`` itself (never leave a null/malformed
        # stamp to explode as a TypeError on comparison below): a
        # string stamp must parse canonically, anything else that is
        # not an aware datetime falls back to the current instant.
        if isinstance(started, dt.datetime) \
                and started.tzinfo is not None:
            started_dt = started.astimezone(dt.timezone.utc)
        elif isinstance(started, str):
            try:
                started_dt = envelope._stamp(started, "started-at")
            except envelope.Invalid:
                return _outcome("blocked", operation,
                                reason="local-state-invalid",
                                executed=executed, delivery=delivery)
        else:
            started_dt = dt.datetime.now(dt.timezone.utc)
        stamp = started_dt.isoformat()
        if effect_no_mutation and not executed:
            # Explicit no-mutation (promotion proved it mutated
            # nothing) must be persisted in the same local state
            # BEFORE sealing the receipt: the pre-effect pending
            # marker alone would let a later reconciliation
            # degrade this False to None. If the confirmation
            # cannot be persisted (or the state predates the
            # recorder), the explicit result is never lost and
            # never degraded to False -- it stays unknown (None)
            # and no receipt is sealed.
            none_recorder = getattr(self.state, "record_effect_none", None)
            try:
                if not callable(none_recorder):
                    raise state_module.StateInvalid(
                        "local-custody-failed")
                none_recorder(operation["operation_id"], stamp)
            except Exception:
                self._effect_unknown.add(operation["operation_id"])
                return _outcome("blocked", operation,
                                reason="receipt-reconciliation-required",
                                executed=None, delivery=delivery)
            self._effect_unknown.discard(operation["operation_id"])
        effect_confirmed = True
        if executed:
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
        if started_dt > now:
            started_dt = now
        try:
            row = receipt.build(operation, binding, state=state, reason=reason,
                                started_at=started_dt, completed_at=now,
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
        outcome = _outcome(row["state"], operation, reason=row["reason"],
                           executed=executed, receipt_row=published, delivery=delivery)
        if (isinstance(delivery, slot.Delivery)
                and binding.get("slot_etag") == delivery.etag
                and receipt.accredited(published, row)
                and receipt.matches_delivery(
                    row, operation, slot_version_id=delivery.version_id, slot_sha256=delivery.sha256,
                    claim_version_id=binding["claim_version_id"],
                    claim_sha256=binding["claim_sha256"])):
            return gate.terminal(outcome, gate.SignalIdentity.from_delivery(delivery))
        return outcome

    def quarantine_invalid(self, outcome):
        """Record a poller-level invalid slot by version/hash; never reparse it."""
        read = slot.accredited_read(outcome)
        if read is None or read.state != "invalid":
            return False
        try:
            wall = self.clock.check()
        except envelope.Invalid as exc:
            if _clock_not_synchronized(exc):
                # Pending, never a consumable quarantine over an
                # unsynchronized clock.
                return False
            wall = dt.datetime.now(dt.timezone.utc)
        try:
            # True (created) and False (duplicate accrediting exactly
            # this slot class/version/digest pair after fsync) both
            # mean the pair is durably quarantined; any unaccredited
            # duplicate or custody failure raises and stays pending
            # (False -- the poll gate must not consume the signal).
            self.state.quarantine(outcome.get("reason") or "invalid-slot",
                                  version_id=outcome.get("version_id"),
                                  sha256=outcome.get("sha256"), at=wall,
                                  object_class="slot")
        except Exception:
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
                # consumable quarantine may be sealed over it. The
                # entry is the linkage evidence for the op-id-keyed
                # effect marks, so the diagnostic is unknown (None).
                return _outcome(
                    "blocked", operation, reason="local-state-invalid",
                    executed=None, delivery=delivery)
        diag = self._entry_diagnostic(operation["operation_id"], own_mark) if operation else False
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
            # A normal return means this exact slot
            # version/digest pair is durably quarantined (created,
            # or an accredited fsynced duplicate); a duplicate that
            # does not accredit this pair raises and the outcome
            # stays pending, never "quarantined"/consumed.
            self.state.quarantine(reason, version_id=delivery.version_id,
                                  sha256=delivery.sha256, at=wall,
                                  object_class="slot")
        except Exception:
            return _outcome("blocked", operation,
                            reason="quarantine-unavailable", executed=diag, delivery=delivery)
        result = _outcome("quarantined", operation, reason=reason,
                          executed=diag, delivery=delivery)
        if isinstance(delivery, slot.Delivery) and slot.accredited_delivery(delivery) is not None:
            try:
                self.state.confirm_quarantine("slot", delivery.version_id, delivery.sha256)
            except state_module.StateError:
                return _outcome("blocked", operation, reason="quarantine-unavailable",
                                executed=diag, delivery=delivery)
            return gate.terminal(result, gate.SignalIdentity.from_delivery(delivery))
        return result
