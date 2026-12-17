"""Durable-grant gate and exact page/detail accounting (contract v3.5 + C-8).

C-1: detail capture no longer reads the census page budget (no 40/day,
no 280/approval). Census pages keep their own budget elsewhere; this
module never receives a census policy. Provider limits are
``DESCONOCIDO`` until Dropi communicates them through response headers,
so ``provider_limit_status`` starts and stays ``unknown`` until the
regulator learns one.

C-4/C-8: authorization is the signed durable grant verified in
``media_authorization.py`` against a sealed, anchored population (see
``media_population.py``). Local guards are preserved: derived slice
bound (C-3), D-5 capacity projection, single-pulse lock, fail-closed.
This module performs no network I/O itself; the injected transport in
``media_references`` is simulated in tests.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import random
import re
import threading
import time

from . import media_authorization as auth
from . import media_population as population
from . import media_references as media_refs
from .adaptive_rate_regulator import RegulatorConfig
from .media_references import capture_details

KIND_PAGE = "page"
KIND_DETAIL = "detail"
KINDS = (KIND_PAGE, KIND_DETAIL)

LEDGER_SCHEMA = "bakata-media-ledger-v1"
COUNTER_FIELDS = ("sent", "answered_2xx", "answered_429", "answered_5xx",
                  "uncertain", "retries_sent", "reused", "failed",
                  "breaker_opens")

_SHA256 = re.compile(r"[a-f0-9]{64}")

# Explicit local technical policy (C-5, A3 review). These are protection
# bounds chosen locally — never provider limits and never request quotas:
# the grant's regulator parameters may only tighten the concurrency cap.
# C-6 PRE-08 is a *window* precondition (>= 10 s since the last call), so the
# burst starts at 10 s; the 1 s floor is the intra-burst AIMD minimum after
# sustained successes, never a window start.
LOCAL_MIN_INTERVAL_SECONDS = 1.0
LOCAL_INITIAL_INTERVAL_SECONDS = 10.0
LOCAL_MAX_INTERVAL_SECONDS = 120.0
LOCAL_CONCURRENCY_CEILING = 4
LOCAL_SUCCESS_THRESHOLD = 8
LOCAL_BREAKER_FAILURE_THRESHOLD = 3
LOCAL_MAX_BREAKER_COOLDOWN_SECONDS = 300.0
LOCAL_BURST_DEADLINE_SECONDS = 900.0
LOCAL_MAX_CLOCK_STALENESS_SECONDS = 30.0

# Host memory guard (contract v3.4 §1.1, local protection): a 4 GB host with
# DB+proxy keeps a 576 MiB reserve. MemAvailable itself is a host fact read by
# the runtime caller; this module never invents or inspects it.
HOST_MEMORY_RESERVE_BYTES = 576 * 1024 * 1024
STOP_MEDIA_MEMORY = "STOP-MEDIA-MEMORY"

# D-5 capacity (mirrors VisibleCatalogMedia; STOP at 90%).
MAX_ROWS = 200000
MAX_BYTES = 67108864
CAPACITY_STOP_FRACTION = 0.9


def build_regulator_from_grant(grant, *, monotonic_clock=time.monotonic,
                               wall_clock=time.time, rng=random.random,
                               already_captured=None):
    """Regulator from the signed grant params under the local policy caps.

    The grant's ``max_concurrency`` is the cap (only tightened by local
    policy); ``initial_concurrency`` is the starting point of the adaptive
    concurrency, which moves inside ``[1, max_concurrency]``.
    """
    from .adaptive_rate_regulator import AdaptiveRateRegulator
    params = auth.regulator_params(grant)
    cooldown = float(params["breaker_base_seconds"])
    maximum = min(params["max_concurrency"], LOCAL_CONCURRENCY_CEILING)
    initial = min(params["initial_concurrency"], maximum)
    config = RegulatorConfig(
        initial_interval_seconds=LOCAL_INITIAL_INTERVAL_SECONDS,
        conservative_min_interval_seconds=LOCAL_MIN_INTERVAL_SECONDS,
        max_interval_seconds=LOCAL_MAX_INTERVAL_SECONDS,
        provider_window_seconds=None,
        max_concurrency=maximum,
        failure_threshold=LOCAL_BREAKER_FAILURE_THRESHOLD,
        breaker_cooldown_seconds=cooldown,
        max_breaker_cooldown_seconds=max(
            LOCAL_MAX_BREAKER_COOLDOWN_SECONDS, cooldown),
        backoff_base_seconds=float(params["backoff_base_seconds"]),
        backoff_cap_seconds=float(params["backoff_cap_seconds"]),
        success_threshold=LOCAL_SUCCESS_THRESHOLD,
    )
    return AdaptiveRateRegulator(
        config, monotonic_clock=monotonic_clock, wall_clock=wall_clock,
        rng=rng, already_captured=already_captured,
        initial_concurrency=initial)


def memory_budget_guard(*, available_bytes, requested_bytes,
                        reserve_bytes=HOST_MEMORY_RESERVE_BYTES):
    """Fail-closed host-memory guard for one execution slice.

    ``available_bytes`` is the host MemAvailable supplied by the runtime
    caller; ``reserve_bytes`` is the contract's 576 MiB floor for DB+proxy.
    The module performs no host I/O, so it enforces the guard only from a
    caller-supplied reading, never by inventing one; the internal window
    reserve (1 MiB) bounds the slice independently when no reading exists.
    """
    for value in (available_bytes, requested_bytes, reserve_bytes):
        if type(value) is not int or value < 0:
            raise ValueError("memory budget counters")
    if available_bytes < reserve_bytes:
        return False, STOP_MEDIA_MEMORY
    if available_bytes - reserve_bytes < requested_bytes:
        return False, STOP_MEDIA_MEMORY
    return True, "OK"


def within_capacity(*, current_rows, current_bytes, added_rows,
                    added_bytes) -> bool:
    """D-5 projection: rows and bytes are checked separately at 90%."""
    for value in (current_rows, current_bytes, added_rows, added_bytes):
        if type(value) is not int or value < 0:
            raise ValueError("capacity counters")
    row_limit = int(MAX_ROWS * CAPACITY_STOP_FRACTION)
    byte_limit = int(MAX_BYTES * CAPACITY_STOP_FRACTION)
    return (current_rows + added_rows <= row_limit
            and current_bytes + added_bytes <= byte_limit)


def _empty_counters() -> dict:
    return {name: 0 for name in COUNTER_FIELDS}


class MediaRequestLedger:
    """Exact accounting, separated by kind; counters are never a quota."""

    def __init__(self, *, max_events: int = 10000):
        if type(max_events) is not int or max_events < 1:
            raise ValueError("ledger event bound")
        self.max_events = max_events
        self._counters = {kind: _empty_counters() for kind in KINDS}
        self._events = []
        self._reconciled = set()
        self._provider_limit_status = "unknown"

    @property
    def provider_limit_status(self) -> str:
        return self._provider_limit_status

    def mark_provider_limit_communicated(self) -> None:
        self._provider_limit_status = "communicated"

    @staticmethod
    def _check_kind(kind) -> None:
        if kind not in KINDS:
            raise ValueError("ledger kind")

    @staticmethod
    def _check_identity(identity) -> None:
        if identity is not None and not (
                isinstance(identity, str) and _SHA256.fullmatch(identity)):
            raise ValueError("ledger identity")

    def record_send(self, kind, identity, *, attempt_no: int = 1) -> None:
        self._check_kind(kind)
        if type(attempt_no) is not int or attempt_no < 1:
            raise ValueError("ledger attempt")
        self._check_identity(identity)
        counters = self._counters[kind]
        counters["sent"] += 1
        if attempt_no > 1:
            counters["retries_sent"] += 1
        self._append(kind, identity, "sent", attempt_no)

    def record_result(self, kind, identity, result_class: str, *,
                      attempt_no: int = 1) -> None:
        self._check_kind(kind)
        if result_class not in ("answered_2xx", "answered_429", "answered_5xx",
                                "uncertain", "reused", "failed",
                                "breaker_open"):
            raise ValueError("ledger result class")
        self._check_identity(identity)
        counters = self._counters[kind]
        if result_class == "breaker_open":
            counters["breaker_opens"] += 1
        else:
            counters[result_class] += 1
        self._append(kind, identity, result_class, attempt_no)

    def _append(self, kind, identity, result_class, attempt_no) -> None:
        if len(self._events) >= self.max_events:
            raise ValueError("ledger event bound exceeded")
        self._events.append({
            "kind": kind,
            "identity": identity,
            "attempt_no": attempt_no,
            "result_class": result_class,
            "provider_limit_status": self._provider_limit_status,
        })

    def pending_identities(self, kind=KIND_DETAIL):
        """Identities with a send reserved but never closed (crash seam)."""
        self._check_kind(kind)
        sent = {}
        closed = {}
        for event in self._events:
            if event["kind"] != kind or event["identity"] is None:
                continue
            if event["result_class"] == "sent":
                sent[event["identity"]] = sent.get(event["identity"], 0) + 1
            elif event["result_class"] in (
                    "answered_2xx", "answered_429", "answered_5xx",
                    "uncertain", "failed"):
                closed[event["identity"]] = closed.get(event["identity"], 0) + 1
        return sorted(identity for identity, count in sent.items()
                      if count > closed.get(identity, 0))

    def reconcile(self, identity, evidence_digest: str) -> dict:
        """Exactly-once reconciliation of one uncertain identity."""
        self._check_identity(identity)
        if identity is None or not _SHA256.fullmatch(str(evidence_digest)):
            raise ValueError("reconciliation evidence")
        if identity in self._reconciled:
            raise ValueError("already reconciled")
        if identity not in self.pending_identities():
            raise ValueError("identity not pending")
        self._reconciled.add(identity)
        self._append(KIND_DETAIL, identity, "reconciled", 1)
        return {"identity": identity, "evidence": evidence_digest}

    def counters(self, kind) -> dict:
        self._check_kind(kind)
        return dict(self._counters[kind])

    def reconciles(self, kind) -> bool:
        self._check_kind(kind)
        c = self._counters[kind]
        answered = c["answered_2xx"] + c["answered_429"] + c["answered_5xx"]
        return c["sent"] == answered + c["uncertain"]

    def snapshot(self) -> dict:
        return {
            "schema": LEDGER_SCHEMA,
            "provider_limit_status": self._provider_limit_status,
            "counters": {kind: dict(self._counters[kind]) for kind in KINDS},
            "events": copy.deepcopy(self._events),
            "reconciled": sorted(self._reconciled),
        }


class InMemoryRunLock:
    """Offline seam for the single-pulse guard (host lock lives at runtime)."""

    def __init__(self):
        self._lock = threading.Lock()

    def acquire_nowait(self) -> bool:
        return self._lock.acquire(blocking=False)

    def release(self) -> None:
        if self._lock.locked():
            self._lock.release()

    @property
    def locked(self) -> bool:
        return self._lock.locked()


def detail_allowed(grant, product, *, public_keys, now: int,
                   watermark=None, clock_watermark=None,
                   expected_release_digest=None, expected_contract_digest=None,
                   expected_priority_binding_digest=None,
                   expected_scope_digest=None, expected_executor_id=None,
                   population_external_ids=None):
    """Verified durable grant + identity in the sealed population."""
    result = auth.verify_grant(
        grant, public_keys=public_keys, now=now,
        expected_release_digest=expected_release_digest,
        expected_contract_digest=expected_contract_digest,
        expected_priority_binding_digest=expected_priority_binding_digest,
        expected_scope_digest=expected_scope_digest,
        expected_executor_id=expected_executor_id,
        watermark=watermark, clock_watermark=clock_watermark)
    if not result.ok:
        return False, result.code, result
    allowed, code = auth.identity_in_scope(
        result.grant, product,
        population_external_ids=population_external_ids)
    return allowed, code, result


def _digest_of(value) -> str:
    return hashlib.sha256(auth.canonical_bytes(value)).hexdigest()


def make_checkpoint(*, authorization_id, sequence, grant_digest_value,
                    scope_digest_value=None, population_sha256=None,
                    cursor_identity=None, ledger=None, regulator=None,
                    watermark=None, previous_digest=None) -> dict:
    payload = {
        "authorization_id": authorization_id,
        "sequence": sequence,
        "grant_digest": grant_digest_value,
        "scope_digest": scope_digest_value,
        "population_sha256": population_sha256,
        "cursor_identity": cursor_identity,
        "ledger_digest": _digest_of(ledger.snapshot()["counters"])
        if ledger is not None else None,
        "regulator_digest": _digest_of(regulator.snapshot())
        if regulator is not None else None,
        "watermark_sequence": watermark.sequence if watermark else None,
        "watermark_digest": watermark.digest if watermark else None,
        # Full multi-lineage map (#799 residual 4): persisting only the
        # primary lineage let a rollback of any other lineage pass the
        # checkpoint component check unnoticed.
        "watermark_lineages": watermark.to_dict()["lineages"]
        if watermark else None,
        "previous_digest": previous_digest,
    }
    checkpoint = dict(payload)
    checkpoint["digest"] = _digest_of(payload)
    return checkpoint


def checkpoint_is_head(checkpoint, expected_digest) -> bool:
    if not isinstance(checkpoint, dict) or "digest" not in checkpoint:
        return False
    if not isinstance(expected_digest, str) \
            or not _SHA256.fullmatch(expected_digest):
        return False
    payload = {key: value for key, value in checkpoint.items()
               if key != "digest"}
    return hmac.compare_digest(_digest_of(payload), checkpoint["digest"]) \
        and hmac.compare_digest(checkpoint["digest"], expected_digest)


def _checkpoint_components_match(checkpoint, *, ledger, regulator,
                                 watermark) -> bool:
    """Joint rollback check: components must match the checkpoint copies."""
    if ledger is not None and checkpoint.get("ledger_digest") is not None \
            and not hmac.compare_digest(
                checkpoint["ledger_digest"],
                _digest_of(ledger.snapshot()["counters"])):
        return False
    if regulator is not None \
            and checkpoint.get("regulator_digest") is not None \
            and not hmac.compare_digest(
                checkpoint["regulator_digest"],
                _digest_of(regulator.snapshot())):
        return False
    if watermark is None:
        return True
    if checkpoint.get("watermark_lineages") is not None:
        return watermark.to_dict()["lineages"] == \
            checkpoint["watermark_lineages"]
    return not (checkpoint.get("watermark_sequence") is not None
                and (watermark.sequence != checkpoint["watermark_sequence"]
                     or watermark.digest != checkpoint["watermark_digest"]))


def _zero_result(products, code, *, auth_result=None, slice_size=0) -> dict:
    from .media_references import plan_details
    plan = plan_details(products, slice_size=slice_size)
    result = {"plan": plan, "results": [], "stop_code": code,
              "kind": "detail", "checkpoint_sealed": True}
    if auth_result is not None:
        result["auth"] = {
            "authorization_id": auth_result.authorization_id,
            "sequence": auth_result.sequence,
            "digest": auth_result.digest,
            "code": auth_result.code,
        }
    return result


def capture_authorized(products, fetch, grant, *, public_keys, now: int,
                       regulator=None, watermark=None, clock_watermark=None,
                       expected_release_digest=None,
                       expected_contract_digest=None,
                       expected_priority_binding_digest=None,
                       expected_scope_digest=None, expected_executor_id=None,
                       sealed_population=None, population_ledger=None,
                       anchor_record=None, anchor_public_keys=None,
                       anchor_max_age_seconds=86400,
                       slice_size=None, slice_memory_budget_bytes=None,
                       host_available_memory_bytes=None,
                       known=None, ledger=None, run_lock=None,
                       grant_refresher=None, capacity_ok=None,
                       checkpoint=None, expected_checkpoint_digest=None,
                       max_attempts_per_product=None,
                       burst_deadline_seconds=LOCAL_BURST_DEADLINE_SECONDS,
                       now_refresher=None,
                       max_clock_staleness_seconds=LOCAL_MAX_CLOCK_STALENESS_SECONDS,
                       monotonic_clock=None, wall_clock=None,
                       rng=None) -> dict:
    """Grant-gated capture over a sealed, anchored population.

    Zero calls unless the durable grant verifies, the sealed population
    artifact recomputes, the external anchor agrees with the local head
    (the anchor is a precondition, never optional), and the checkpoint
    (when given) is exactly at the head for this grant lineage and matches
    the signed scope, the sealed population and the current
    watermark/ledger/regulator components. The grant is re-verified before
    every send with a bounded-staleness clock reading; ``grant_refresher``
    may supply the current signed document (e.g. a revocation mid-burst).
    """
    lock_acquired = False
    if run_lock is not None:
        lock_acquired = run_lock.acquire_nowait()
        if not lock_acquired:
            return _zero_result(products, "STOP-RUN-LOCK-HELD")
    try:
        population_ids = None
        current = grant_refresher() if grant_refresher is not None else grant
        allowed, code, auth_result = detail_allowed(
            current, {"supplier_store_id": _grant_store(current),
                      "external_id": None},
            public_keys=public_keys, now=now, watermark=watermark,
            clock_watermark=clock_watermark,
            expected_release_digest=expected_release_digest,
            expected_contract_digest=expected_contract_digest,
            expected_priority_binding_digest=expected_priority_binding_digest,
            expected_scope_digest=expected_scope_digest,
            expected_executor_id=expected_executor_id,
            population_external_ids=population_ids)
        if not allowed and code not in (auth.STOP_SCOPE_CHECKPOINT,
                                        auth.STOP_SCOPE):
            return _zero_result(products, code, auth_result=auth_result)
        if sealed_population is None:
            return _zero_result(products, auth.STOP_SCOPE_CHECKPOINT)
        if not population.verify_population_artifact(sealed_population):
            return _zero_result(products, population.STOP_LEDGER)
        population_ids = list(sealed_population["identities"])
        population_sha = sealed_population["population_sha256"]
        if population_ledger is None:
            return _zero_result(products, population.STOP_ANCHOR_UNAVAILABLE)
        anchor_ok, anchor_code = population.verify_anchor(
            population_ledger.head, anchor_record,
            anchor_public_keys=anchor_public_keys, now=now,
            max_anchor_age_seconds=anchor_max_age_seconds)
        if not anchor_ok:
            return _zero_result(products, anchor_code)
        bound = media_refs.derive_slice_bound(
            slice_memory_budget_bytes=slice_memory_budget_bytes)
        effective_slice = bound if slice_size is None else min(slice_size, bound)
        requested_bytes = min(
            media_refs.MAX_WINDOW_BYTES,
            effective_slice * (media_refs.MAX_DETAIL_BYTES
                               + media_refs.ITEM_OVERHEAD_BYTES))
        # The host MemAvailable reading is mandatory (#799 residual 3):
        # without it the 4 GB / 576 MiB-reserve guard cannot be evaluated,
        # and continuing on the 1 MiB internal bound alone would send
        # without ever verifying the host budget. Fail closed.
        if type(host_available_memory_bytes) is not int \
                or host_available_memory_bytes < 0:
            return _zero_result(products, STOP_MEDIA_MEMORY)
        memory_ok, memory_code = memory_budget_guard(
            available_bytes=host_available_memory_bytes,
            requested_bytes=requested_bytes)
        if not memory_ok:
            return _zero_result(products, memory_code)
        memory_status = "host_budget_verified"
        if checkpoint is not None:
            if expected_checkpoint_digest is None:
                return _zero_result(products, "STOP-CHECKPOINT-STALE")
            current_probe = grant_refresher() \
                if grant_refresher is not None else grant
            probe = auth.verify_grant(
                current_probe, public_keys=public_keys, now=now,
                expected_release_digest=expected_release_digest,
                expected_contract_digest=expected_contract_digest,
                expected_priority_binding_digest=expected_priority_binding_digest,
                expected_scope_digest=expected_scope_digest,
                expected_executor_id=expected_executor_id,
                watermark=watermark, clock_watermark=clock_watermark)
            if not probe.ok:
                return _zero_result(products, probe.code, auth_result=probe)
            lineage_mismatch = (
                checkpoint.get("scope_digest") is None
                or checkpoint.get("population_sha256") is None
                or checkpoint.get("grant_digest") is None
                or checkpoint.get("authorization_id") is None
                or checkpoint.get("sequence") is None
                or not hmac.compare_digest(
                    str(checkpoint["scope_digest"]),
                    probe.grant["scope_digest"])
                or not hmac.compare_digest(
                    str(checkpoint["population_sha256"]), str(population_sha))
                or not hmac.compare_digest(
                    str(checkpoint["grant_digest"]), str(probe.digest))
                or checkpoint["authorization_id"] != probe.authorization_id
                or type(checkpoint["sequence"]) is not int
                or not 1 <= checkpoint["sequence"] <= probe.sequence
                or (checkpoint.get("cursor_identity") is not None
                    and checkpoint["cursor_identity"] not in population_ids)
            )
            if lineage_mismatch:
                return _zero_result(products, auth.STOP_SCOPE_CHECKPOINT,
                                    auth_result=probe)
            if not checkpoint_is_head(checkpoint, expected_checkpoint_digest) \
                    or not _checkpoint_components_match(
                        checkpoint, ledger=ledger, regulator=regulator,
                        watermark=watermark):
                return _zero_result(products, "STOP-CHECKPOINT-STALE",
                                    auth_result=probe)
        if auth_result.ok and watermark is not None:
            watermark.advance(auth_result.authorization_id,
                              auth_result.sequence, auth_result.digest)
        attempts = max_attempts_per_product
        if attempts is None and auth_result.grant is not None:
            attempts = auth.regulator_params(auth_result.grant)[
                "max_attempts_per_product"]
        if attempts is None:
            attempts = 1
        if regulator is None and auth_result.grant is not None:
            regulator = build_regulator_from_grant(
                auth_result.grant,
                monotonic_clock=monotonic_clock or time.monotonic,
                wall_clock=wall_clock or time.time,
                rng=rng or random.random)

        if now_refresher is not None and not callable(now_refresher):
            raise ValueError("now refresher")
        refresher = now_refresher if now_refresher is not None else wall_clock
        if refresher is not None and not callable(refresher):
            raise ValueError("now refresher")
        if type(max_clock_staleness_seconds) not in (int, float) \
                or isinstance(max_clock_staleness_seconds, bool) \
                or not float(max_clock_staleness_seconds) > 0:
            raise ValueError("clock staleness")
        monotonic = monotonic_clock or time.monotonic
        last_now = now
        last_mono = monotonic()

        def current_now():
            """Bounded-staleness clock: never frozen across a long burst.

            ``last_mono`` anchors the last *wall change*, not the last
            check: frequent polls with a frozen wall must not reset the
            staleness budget (#799 residual 4). Without any refresher the
            initial ``now`` is likewise only fresh for one staleness
            window of monotonic time, after which the burst fails closed
            with ``STOP-REGULATOR-CLOCK`` instead of sending indefinitely
            on a frozen reading.
            """
            nonlocal last_now, last_mono
            mono = monotonic()
            if isinstance(mono, bool) or not isinstance(mono, (int, float)):
                return None
            mono = float(mono)
            if isinstance(last_mono, bool) \
                    or not isinstance(last_mono, (int, float)):
                return None
            if mono < float(last_mono):
                return None
            if refresher is None:
                if mono - last_mono > float(max_clock_staleness_seconds):
                    return None
                return last_now
            fresh = refresher()
            if isinstance(fresh, bool) \
                    or not isinstance(fresh, (int, float)):
                return None
            fresh = int(fresh)
            if fresh < last_now:
                return None
            if fresh == last_now:
                if mono - last_mono > float(max_clock_staleness_seconds):
                    return None
                return fresh
            last_now = fresh
            last_mono = mono
            return fresh

        def authorize(item):
            effective_now = current_now()
            if effective_now is None:
                return False, auth.STOP_CLOCK
            current_grant = grant_refresher() \
                if grant_refresher is not None else grant
            ok, item_code, _result = detail_allowed(
                current_grant, item, public_keys=public_keys,
                now=effective_now,
                watermark=watermark, clock_watermark=clock_watermark,
                expected_release_digest=expected_release_digest,
                expected_contract_digest=expected_contract_digest,
                expected_priority_binding_digest=expected_priority_binding_digest,
                expected_scope_digest=expected_scope_digest,
                expected_executor_id=expected_executor_id,
                population_external_ids=population_ids)
            if not ok:
                return False, item_code
            if capacity_ok is not None and not capacity_ok(item):
                return False, "STOP-MEDIA-CAPACITY"
            return True, "OK"

        result = capture_details(
            products, fetch, slice_size=slice_size, known=known,
            regulator=regulator, authorize=authorize, ledger=ledger,
            max_attempts_per_product=attempts,
            slice_memory_budget_bytes=slice_memory_budget_bytes,
            burst_deadline_seconds=burst_deadline_seconds,
            monotonic_clock=monotonic)
        result["kind"] = "detail"
        result["memory_guard"] = memory_status
        if auth_result.grant is not None:
            result["auth"] = {
                "authorization_id": auth_result.authorization_id,
                "sequence": auth_result.sequence,
                "digest": auth_result.digest,
                "code": "OK",
            }
        result["checkpoint_sealed"] = result.get("stop_code") is not None
        result["checkpoint"] = make_checkpoint(
            authorization_id=auth_result.authorization_id,
            sequence=auth_result.sequence,
            grant_digest_value=auth_result.digest,
            scope_digest_value=auth_result.grant["scope_digest"]
            if auth_result.grant else None,
            population_sha256=population_sha,
            cursor_identity=(result["results"][-1]["external_id"]
                             if result["results"] else None),
            ledger=ledger, regulator=regulator, watermark=watermark)
        return result
    finally:
        if lock_acquired and run_lock is not None:
            run_lock.release()


def _grant_store(grant):
    try:
        return grant["scope"]["store"]
    except Exception:  # noqa: BLE001 - malformed grant fails closed downstream
        return None
