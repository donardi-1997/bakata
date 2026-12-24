"""Adaptive, provider-respecting request regulator for Dropi (offline/pure).

This module is deliberately *unwired*: it performs no I/O, no network access
and no credential handling. A future runtime adapter will call ``acquire``
before each provider request and ``record_response`` afterwards. Until such
an adapter is reviewed separately, nothing in production uses this code.

Regulation model
----------------
* AIMD over the inter-request interval: the interval only shrinks (the rate
  only rises) after a sustained streak of successful responses, and it is
  multiplied on 429 / 5xx / timeout. The absence of a 429 never raises the
  rate above the conservative ceiling.
* Adaptive concurrency bounded by ``[1, max_concurrency]``: it starts at the
  grant's ``initial_concurrency`` (never above the cap), rises additively by
  one only after a sustained success streak, and halves on 429 / 5xx /
  timeout. The cap itself is fixed by the grant and by local policy; no
  header, 200 response or absence of 429 can raise it.
* Provider ``RateLimit-*`` / ``X-RateLimit-*`` headers (limit, remaining,
  reset) are a hard ceiling/budget when present. They can only tighten the
  regulator relative to the conservative ceiling, never loosen it.
  Malformed values are ignored field-by-field and never widen anything.
* ``Retry-After`` (delta-seconds or HTTP-date) is respected literally: its
  deadline can only move later, never earlier, and internal backoff can only
  lengthen the wait beyond it, never shorten it.
* Full-jitter exponential backoff on transient failures, bounded concurrency,
  and a circuit breaker (closed/open/half-open, single probe) for persistent
  failures. 401/403 latch a stop that only an explicit operator
  ``clear_access_stop`` followed by a successful probe can release.
* Every granted, denied and duplicate-avoided attempt is counted, per
  request kind and in total. Keys are kept only as SHA-256 digests, so
  snapshots/checkpoints contain no URLs, secrets or PII.

Checkpoints are versioned and strictly validated. Restoring re-arms the
*remaining* monotonic waits from the saved monotonic reading and keeps the
absolute UTC reset instant, so a restore, a wall-clock regression or a
midnight crossing never grants fresh allowance early.
"""
import hashlib
import math
import random
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from enum import Enum

SCHEMA = "bakata-adaptive-rate-regulator-v1"
# v2: the snapshot gained concurrency_limit / concurrency_success_streak
# (adaptive-concurrency fields) after v1 checkpoints existed in the wild
# under the same VERSION=1. Bumping VERSION makes a pre-v2 snapshot fail
# with an explicit version rejection instead of a field-set mismatch, and
# keeps resume-from-checkpoint honest across the schema change (R-N-02).
VERSION = 2
MAX_PROVIDER_COUNT = 10 ** 12
MAX_RESET_DELTA_SECONDS = 31 * 86400
MAX_RETRY_AFTER_SECONDS = 31 * 86400
_EPOCH_MIN = 10 ** 9
_EPOCH_MAX = 4102444800  # 2100-01-01

_DIGITS = re.compile(r"[0-9]+")
_DIGEST = re.compile(r"[0-9a-f]{64}")

_LIMIT_HEADERS = ("ratelimit-limit", "x-ratelimit-limit", "x-rate-limit-limit")
_REMAINING_HEADERS = ("ratelimit-remaining", "x-ratelimit-remaining",
                     "x-rate-limit-remaining")
_RESET_HEADERS = ("ratelimit-reset", "x-ratelimit-reset", "x-rate-limit-reset")
_RETRY_AFTER_HEADERS = ("retry-after",)


class RequestKind(str, Enum):
    """Closed request-kind vocabulary."""

    CATALOG_PAGE = "catalog_page"
    PRODUCT_DETAIL = "product_detail"

    @classmethod
    def coerce(cls, value):
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            try:
                return cls(value)
            except ValueError:
                pass
        raise ValueError("Unknown request kind")


_KINDS = tuple(RequestKind)


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half-open"


_BREAKER_STATES = (BreakerState.CLOSED, BreakerState.OPEN, BreakerState.HALF_OPEN)


class StopReason(str, Enum):
    HTTP_401 = "http-401"
    HTTP_403 = "http-403"
    HTTP_429 = "http-429"
    PERSISTENT_TIMEOUT = "persistent-timeout"
    PERSISTENT_5XX = "persistent-5xx"
    RETRY_AFTER = "retry-after"
    PROVIDER_BUDGET_EXHAUSTED = "provider-budget-exhausted"
    HALF_OPEN_PROBE_IN_FLIGHT = "half-open-probe-in-flight"
    CONCURRENCY_LIMIT = "concurrency-limit"
    CADENCE_INTERVAL = "cadence-interval"
    BACKOFF = "backoff"
    DUPLICATE_CAPTURED = "duplicate-captured"


_ACCESS_STOPS = frozenset((StopReason.HTTP_401, StopReason.HTTP_403))
_BREAKER_OPEN_REASONS = frozenset((
    StopReason.HTTP_401, StopReason.HTTP_403, StopReason.HTTP_429,
    StopReason.PERSISTENT_TIMEOUT, StopReason.PERSISTENT_5XX))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _finite_float(value, name):
    if not _is_number(value) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


@dataclass(frozen=True)
class RegulatorConfig:
    """Bounded, validated configuration. Provider info can only tighten it."""

    initial_interval_seconds: float = 5.0
    conservative_min_interval_seconds: float = 1.0
    max_interval_seconds: float = 120.0
    provider_window_seconds: float | None = None
    max_concurrency: int = 1
    failure_threshold: int = 3
    breaker_cooldown_seconds: float = 30.0
    max_breaker_cooldown_seconds: float = 300.0
    backoff_base_seconds: float = 1.0
    backoff_cap_seconds: float = 120.0
    multiplicative_decrease_factor: float = 2.0
    success_threshold: int = 8
    increase_factor: float = 0.9

    def __post_init__(self):
        floats = ("initial_interval_seconds",
                  "conservative_min_interval_seconds", "max_interval_seconds",
                  "breaker_cooldown_seconds", "max_breaker_cooldown_seconds",
                  "backoff_base_seconds", "backoff_cap_seconds",
                  "multiplicative_decrease_factor", "increase_factor")
        for name in floats:
            object.__setattr__(self, name, _finite_float(getattr(self, name), name))
        if self.provider_window_seconds is not None:
            object.__setattr__(self, "provider_window_seconds",
                               _finite_float(self.provider_window_seconds,
                                             "provider_window_seconds"))
            if self.provider_window_seconds <= 0:
                raise ValueError("provider_window_seconds must be positive")
        if not (0 < self.conservative_min_interval_seconds
                <= self.initial_interval_seconds <= self.max_interval_seconds):
            raise ValueError("Interval ordering is incoherent")
        if type(self.max_concurrency) is not int or not 1 <= self.max_concurrency <= 4:
            raise ValueError("max_concurrency must be an integer in [1, 4]")
        if type(self.failure_threshold) is not int or self.failure_threshold < 1:
            raise ValueError("failure_threshold must be a positive integer")
        if type(self.success_threshold) is not int or self.success_threshold < 1:
            raise ValueError("success_threshold must be a positive integer")
        if not (0 < self.breaker_cooldown_seconds
                <= self.max_breaker_cooldown_seconds):
            raise ValueError("Breaker cooldown ordering is incoherent")
        if not (0 < self.backoff_base_seconds <= self.backoff_cap_seconds):
            raise ValueError("Backoff ordering is incoherent")
        if not 1 < self.multiplicative_decrease_factor <= 10:
            raise ValueError("multiplicative_decrease_factor must be in (1, 10]")
        if not 0 < self.increase_factor < 1:
            raise ValueError("increase_factor must be in (0, 1)")

    def as_dict(self):
        return {
            "initial_interval_seconds": self.initial_interval_seconds,
            "conservative_min_interval_seconds": self.conservative_min_interval_seconds,
            "max_interval_seconds": self.max_interval_seconds,
            "provider_window_seconds": self.provider_window_seconds,
            "max_concurrency": self.max_concurrency,
            "failure_threshold": self.failure_threshold,
            "breaker_cooldown_seconds": self.breaker_cooldown_seconds,
            "max_breaker_cooldown_seconds": self.max_breaker_cooldown_seconds,
            "backoff_base_seconds": self.backoff_base_seconds,
            "backoff_cap_seconds": self.backoff_cap_seconds,
            "multiplicative_decrease_factor": self.multiplicative_decrease_factor,
            "success_threshold": self.success_threshold,
            "increase_factor": self.increase_factor,
        }


_CONFIG_FIELDS = frozenset(RegulatorConfig().as_dict())


@dataclass(frozen=True)
class AcquireResult:
    allowed: bool
    reason: str | None  # closed StopReason code when denied, else None
    wait_seconds: float | None  # None when allowed or wait is indefinite
    kind: str


@dataclass(frozen=True)
class RecordResult:
    outcome: str  # success | completed | transient-failure | access-stop
    breaker_state: str
    stop_reason: str | None
    wait_seconds: float | None
    interval_seconds: float
    kind: str


@dataclass
class _ParsedHeaders:
    limit: int | None = None
    remaining: int | None = None
    reset_wall: float | None = None
    retry_after_seconds: float | None = None
    malformed: int = 0


def _digest(kind: RequestKind, key: str) -> str:
    material = (kind.value + "\x00" + key).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _validate_key(key):
    if key is None:
        return None
    if (not isinstance(key, str) or not key or len(key) > 2048
            or any(ord(char) < 32 or ord(char) == 127 for char in key)):
        raise ValueError("Invalid request key")
    return key


class AdaptiveRateRegulator:
    """Pure AIMD regulator with a provider budget, backoff and breaker.

    ``acquire`` grants (and counts) at most ``max_concurrency`` in-flight
    requests and enforces the adaptive cadence, provider budget,
    ``Retry-After``/backoff deadlines, the breaker and deduplication.
    ``record_response`` must be called once per granted request.
    """

    def __init__(self, config: RegulatorConfig | None = None, *,
                 monotonic_clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 rng: Callable[[], float] = random.random,
                 already_captured: Callable[[str], bool] | None = None,
                 initial_concurrency: int | None = None):
        if config is None:
            config = RegulatorConfig()
        if not isinstance(config, RegulatorConfig):
            raise TypeError("config must be a RegulatorConfig")
        if initial_concurrency is None:
            initial_concurrency = config.max_concurrency
        if type(initial_concurrency) is not int \
                or not 1 <= initial_concurrency <= config.max_concurrency:
            raise ValueError(
                "initial_concurrency must be an integer in [1, max_concurrency]")
        for name, clock in (("monotonic_clock", monotonic_clock),
                            ("wall_clock", wall_clock), ("rng", rng)):
            if not callable(clock):
                raise TypeError(f"{name} must be callable")
        if already_captured is not None and not callable(already_captured):
            raise TypeError("already_captured must be callable or None")
        self._config = config
        self._mono_clock = monotonic_clock
        self._wall_clock = wall_clock
        self._rng = rng
        self._already_captured = already_captured
        self._lock = threading.RLock()
        now_mono = self._read_mono()
        now_wall = self._read_wall()
        self._last_wall_seen = now_wall
        self._interval = config.initial_interval_seconds
        # Adaptive concurrency: bounded by [1, config.max_concurrency].
        self._concurrency_limit = initial_concurrency
        self._concurrency_success_streak = 0
        self._next_available_mono = now_mono
        self._retry_after_until_mono: float | None = None
        self._retry_after_source: str | None = None
        self._provider_limit: int | None = None
        self._provider_remaining: int | None = None
        self._provider_reset_wall: float | None = None
        self._provider_reset_mono: float | None = None
        self._issued_in_provider_window = 0
        self._breaker = BreakerState.CLOSED
        self._open_until_mono: float | None = None
        self._open_reason: str | None = None
        self._cooldown_current = config.breaker_cooldown_seconds
        self._probe_in_flight = False
        self._latched_stop: str | None = None
        self._consecutive_failures = 0
        self._success_streak = 0
        self._malformed_headers = 0
        self._captured: set = set()
        self._inflight = {kind: [] for kind in _KINDS}  # digest|None, FIFO
        self._issued = {kind: 0 for kind in _KINDS}
        self._denied = {kind: 0 for kind in _KINDS}
        self._duplicates_avoided = {kind: 0 for kind in _KINDS}
        self._successes = {kind: 0 for kind in _KINDS}
        self._completed = {kind: 0 for kind in _KINDS}
        self._transient_failures = {kind: 0 for kind in _KINDS}
        self._access_stops = {kind: 0 for kind in _KINDS}
        self._timeouts = {kind: 0 for kind in _KINDS}

    # -- clock helpers ---------------------------------------------------
    def _read_mono(self):
        value = self._mono_clock()
        if not _is_number(value) or not math.isfinite(float(value)):
            raise ValueError("Monotonic clock returned an invalid reading")
        return float(value)

    def _read_wall(self):
        value = self._wall_clock()
        if not _is_number(value) or not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError("Wall clock returned an invalid reading")
        return float(value)

    def _refresh_locked(self):
        now_mono = self._read_mono()
        now_wall = self._read_wall()
        self._last_wall_seen = max(self._last_wall_seen, now_wall)
        # Provider window expiry needs *both* clocks past the reset: a
        # forward wall jump (or midnight crossing) alone grants nothing.
        if (self._provider_reset_wall is not None
                and now_mono >= self._provider_reset_mono
                and now_wall >= self._provider_reset_wall):
            self._provider_limit = None
            self._provider_remaining = None
            self._provider_reset_wall = None
            self._provider_reset_mono = None
            self._issued_in_provider_window = 0
        if (self._retry_after_until_mono is not None
                and now_mono >= self._retry_after_until_mono):
            self._retry_after_until_mono = None
            self._retry_after_source = None
        if (self._breaker == BreakerState.OPEN and self._latched_stop is None
                and self._open_until_mono is not None
                and now_mono >= self._open_until_mono):
            self._breaker = BreakerState.HALF_OPEN
            self._probe_in_flight = False
            self._open_until_mono = None
        return now_mono, now_wall

    # -- derived provider state ------------------------------------------
    def _effective_remaining(self):
        candidates = []
        if self._provider_remaining is not None:
            candidates.append(self._provider_remaining)
        if self._provider_limit is not None:
            candidates.append(max(0, self._provider_limit
                                  - self._issued_in_provider_window))
        return min(candidates) if candidates else None

    def _effective_floor(self):
        floor = self._config.conservative_min_interval_seconds
        if self._provider_limit is not None and self._config.provider_window_seconds:
            if self._provider_limit == 0:
                derived = self._config.provider_window_seconds
            else:
                derived = (self._config.provider_window_seconds
                           / self._provider_limit)
            floor = max(floor, derived)
        return floor

    def _interval_cap(self):
        return max(self._config.max_interval_seconds, self._effective_floor())

    def _budget_exhausted(self):
        remaining = self._effective_remaining()
        return remaining == 0

    # -- header parsing ----------------------------------------------------
    @staticmethod
    def _parse_count(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            text = str(value)
        elif isinstance(value, str):
            text = value.strip()
        else:
            return None
        if not _DIGITS.fullmatch(text):
            return None
        number = int(text)
        return number if number <= MAX_PROVIDER_COUNT else None

    @staticmethod
    def _parse_instant(value, now_wall):
        """Return a wall epoch for epoch/delta/HTTP-date values, else None."""
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            number = value
        elif isinstance(value, str):
            text = value.strip()
            if _DIGITS.fullmatch(text):
                number = int(text)
            else:
                try:
                    parsed = parsedate_to_datetime(text)
                except (TypeError, ValueError, OverflowError):
                    return None
                if parsed is None:
                    return None
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                try:
                    epoch = parsed.timestamp()
                except (OverflowError, OSError, ValueError):
                    return None
                return epoch if 0 <= epoch <= _EPOCH_MAX else None
        else:
            return None
        if number < 0:
            return None
        if number >= _EPOCH_MIN:
            return float(number) if number <= _EPOCH_MAX else None
        if number > MAX_RESET_DELTA_SECONDS:
            return None
        return now_wall + number

    @classmethod
    def _parse_retry_after(cls, value, now_wall):
        """Delta-seconds or HTTP-date -> wait seconds (>= 0), else None."""
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            number = value
            if not 0 <= number <= MAX_RETRY_AFTER_SECONDS:
                return None
            return float(number)
        if not isinstance(value, str):
            return None
        text = value.strip()
        if _DIGITS.fullmatch(text):
            number = int(text)
            if number > MAX_RETRY_AFTER_SECONDS:
                return None
            return float(number)
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        try:
            delta = parsed.timestamp() - now_wall
        except (OverflowError, OSError, ValueError):
            return None
        if delta < 0:
            return 0.0
        if delta > MAX_RETRY_AFTER_SECONDS:
            return None
        return float(delta)

    def _parse_headers(self, headers, now_wall):
        parsed = _ParsedHeaders()
        if headers is None:
            return parsed
        if not isinstance(headers, Mapping):
            raise TypeError("headers must be a mapping or None")
        rows = {}
        for name, value in headers.items():
            if not isinstance(name, str):
                raise TypeError("header names must be strings")
            rows.setdefault(name.strip().lower(), []).append(value)

        def collect(names):
            return [value for name in names for value in rows.get(name, ())]

        for names, attr in ((_LIMIT_HEADERS, "limit"),
                            (_REMAINING_HEADERS, "remaining")):
            values = []
            for raw in collect(names):
                number = self._parse_count(raw)
                if number is None:
                    parsed.malformed += 1
                else:
                    values.append(number)
            if values:
                setattr(parsed, attr, min(values))  # most restrictive wins
        resets = []
        for raw in collect(_RESET_HEADERS):
            instant = self._parse_instant(raw, now_wall)
            if instant is None:
                parsed.malformed += 1
            else:
                resets.append(instant)
        if resets:
            parsed.reset_wall = min(resets)
        waits = []
        for raw in collect(_RETRY_AFTER_HEADERS):
            wait = self._parse_retry_after(raw, now_wall)
            if wait is None:
                parsed.malformed += 1
            else:
                waits.append(wait)
        if waits:
            # Conflicting aliases: respect the longest instruction.
            parsed.retry_after_seconds = max(waits)
        return parsed

    def _apply_provider_locked(self, parsed, now_mono, now_wall):
        if (parsed.limit is None and parsed.remaining is None
                and parsed.reset_wall is None):
            return
        new_reset_mono = None
        if parsed.reset_wall is not None:
            new_reset_mono = now_mono + max(0.0, parsed.reset_wall - now_wall)
        reset_wall = self._provider_reset_wall
        reset_mono = self._provider_reset_mono
        if (reset_wall is not None and parsed.reset_wall is not None
                and parsed.reset_wall > reset_wall):
            # A later reset while the current window is still active never
            # widens it; only the restrictive counts below are applied.
            parsed = _ParsedHeaders(limit=parsed.limit,
                                    remaining=parsed.remaining,
                                    malformed=parsed.malformed)
        elif parsed.reset_wall is not None:
            reset_wall = parsed.reset_wall
            reset_mono = new_reset_mono
        if parsed.limit is not None:
            self._provider_limit = (parsed.limit if self._provider_limit is None
                                    else min(self._provider_limit, parsed.limit))
        if parsed.remaining is not None:
            effective = self._effective_remaining()
            self._provider_remaining = (parsed.remaining if effective is None
                                        else min(effective, parsed.remaining))
        self._provider_reset_wall = reset_wall
        self._provider_reset_mono = reset_mono

    # -- internal gates ----------------------------------------------------
    def _inflight_total(self):
        return sum(len(rows) for rows in self._inflight.values())

    def _wait_hint_locked(self, now_mono, now_wall):
        waits = []
        if self._breaker == BreakerState.OPEN and self._open_until_mono is not None:
            waits.append(max(0.0, self._open_until_mono - now_mono))
        if self._retry_after_until_mono is not None:
            waits.append(max(0.0, self._retry_after_until_mono - now_mono))
        if self._next_available_mono > now_mono:
            waits.append(self._next_available_mono - now_mono)
        if self._provider_reset_mono is not None and self._budget_exhausted():
            waits.append(max(0.0, self._provider_reset_mono - now_mono))
            if self._provider_reset_wall is not None:
                waits.append(max(0.0, self._provider_reset_wall - now_wall))
        if self._latched_stop is not None:
            return None
        if self._budget_exhausted() and self._provider_reset_mono is None:
            return None
        return max(waits) if waits else 0.0

    def _blocking_reason_locked(self, now_mono, now_wall):
        """Closed stop/pacing reason, or None when a grant is possible."""
        if self._latched_stop is not None:
            return self._latched_stop
        if self._breaker == BreakerState.OPEN:
            return self._open_reason or StopReason.PERSISTENT_5XX.value
        if self._breaker == BreakerState.HALF_OPEN and self._probe_in_flight:
            return StopReason.HALF_OPEN_PROBE_IN_FLIGHT.value
        if self._retry_after_until_mono is not None:
            if self._retry_after_source == StopReason.HTTP_429.value:
                return StopReason.HTTP_429.value
            return StopReason.RETRY_AFTER.value
        if self._budget_exhausted():
            return StopReason.PROVIDER_BUDGET_EXHAUSTED.value
        if self._inflight_total() >= self._concurrency_limit:
            return StopReason.CONCURRENCY_LIMIT.value
        if now_mono < self._next_available_mono:
            return StopReason.CADENCE_INTERVAL.value
        return None

    def stop_reason(self):
        """Current stop code, or None when not stopped (pacing aside)."""
        with self._lock:
            now_mono, now_wall = self._refresh_locked()
            reason = self._blocking_reason_locked(now_mono, now_wall)
            if reason in (StopReason.CADENCE_INTERVAL.value,
                          StopReason.CONCURRENCY_LIMIT.value):
                return None
            return reason

    def wait_seconds(self):
        """Seconds until a grant may be possible; None when indefinite."""
        with self._lock:
            now_mono, now_wall = self._refresh_locked()
            if self._blocking_reason_locked(now_mono, now_wall) is None:
                return 0.0
            if self._inflight_total() >= self._concurrency_limit and \
                    self._breaker != BreakerState.HALF_OPEN:
                return None
            return self._wait_hint_locked(now_mono, now_wall)

    @property
    def breaker_state(self):
        with self._lock:
            self._refresh_locked()
            return self._breaker.value

    @property
    def current_interval_seconds(self):
        with self._lock:
            self._refresh_locked()
            return self._interval

    @property
    def config(self):
        return self._config

    @property
    def concurrency_limit(self):
        """Current adaptive concurrency limit in [1, max_concurrency]."""
        with self._lock:
            self._refresh_locked()
            return self._concurrency_limit

    def backoff_delay(self, attempt):
        """Full-jitter exponential backoff in [0, bounded ceiling]."""
        if type(attempt) is not int or attempt < 0:
            raise ValueError("attempt must be a non-negative integer")
        ceiling = self._config.backoff_cap_seconds
        if attempt < 63:
            ceiling = min(ceiling,
                          self._config.backoff_base_seconds * (2.0 ** attempt))
        factor = self._rng()
        if not _is_number(factor) or not math.isfinite(float(factor)) \
                or not 0 <= float(factor) <= 1:
            raise ValueError("rng must return a number in [0, 1]")
        return ceiling * float(factor)

    # -- acquire / dedupe --------------------------------------------------
    def _is_duplicate_locked(self, kind, key):
        if key is None:
            return False
        digest = _digest(kind, key)
        if digest in self._captured:
            return True
        if any(digest in rows for rows in self._inflight.values()):
            return True
        if self._already_captured is not None:
            return bool(self._already_captured(key))
        return False

    def can_request(self, kind=None, key=None):
        """Whether ``acquire`` would grant now; reserves and counts nothing."""
        coerced = RequestKind.coerce(kind) if kind is not None else None
        _validate_key(key)
        with self._lock:
            now_mono, now_wall = self._refresh_locked()
            if coerced is not None and self._is_duplicate_locked(coerced, key):
                return False
            if coerced is None and key is not None:
                for candidate in _KINDS:
                    if self._is_duplicate_locked(candidate, key):
                        return False
            return self._blocking_reason_locked(now_mono, now_wall) is None

    def acquire(self, kind, key=None):
        """Grant or deny one request slot. Denials are counted, never raise."""
        coerced = RequestKind.coerce(kind)
        _validate_key(key)
        with self._lock:
            now_mono, now_wall = self._refresh_locked()
            if self._is_duplicate_locked(coerced, key):
                self._duplicates_avoided[coerced] += 1
                self._denied[coerced] += 1
                return AcquireResult(False, StopReason.DUPLICATE_CAPTURED.value,
                                     0.0, coerced.value)
            reason = self._blocking_reason_locked(now_mono, now_wall)
            if reason is not None:
                self._denied[coerced] += 1
                wait = None
                if reason != StopReason.CONCURRENCY_LIMIT.value:
                    wait = self._wait_hint_locked(now_mono, now_wall)
                return AcquireResult(False, reason, wait, coerced.value)
            digest = _digest(coerced, key) if key is not None else None
            self._inflight[coerced].append(digest)
            self._issued[coerced] += 1
            if self._provider_remaining is not None:
                self._provider_remaining = max(0, self._provider_remaining - 1)
            if (self._provider_limit is not None
                    or self._provider_remaining is not None
                    or self._provider_reset_wall is not None):
                self._issued_in_provider_window += 1
            if self._breaker == BreakerState.HALF_OPEN:
                self._probe_in_flight = True
            base = max(now_mono, self._next_available_mono)
            self._next_available_mono = base + self._interval
            return AcquireResult(True, None, 0.0, coerced.value)

    # -- response recording ------------------------------------------------
    def _open_breaker_locked(self, reason, now_mono):
        self._breaker = BreakerState.OPEN
        self._open_reason = reason
        self._open_until_mono = now_mono + self._cooldown_current
        self._probe_in_flight = False
        self._cooldown_current = min(self._config.max_breaker_cooldown_seconds,
                                     self._cooldown_current * 2.0)

    def _close_breaker_locked(self):
        self._breaker = BreakerState.CLOSED
        self._open_reason = None
        self._open_until_mono = None
        self._probe_in_flight = False
        self._cooldown_current = self._config.breaker_cooldown_seconds

    def record_response(self, kind, *, status=None, headers=None, key=None,
                          elapsed_seconds=None, timeout=False):
        """Record the outcome of a previously granted request.

        ``status`` is the HTTP status; use ``timeout=True`` (with
        ``status=None``) for a request that produced no response.
        """
        coerced = RequestKind.coerce(kind)
        _validate_key(key)
        if not isinstance(timeout, bool):
            raise TypeError("timeout must be a boolean")
        if timeout:
            if status is not None:
                raise ValueError("A timeout carries no HTTP status")
        elif type(status) is not int or not 100 <= status <= 599:
            raise ValueError("status must be an integer in [100, 599] or a timeout")
        if elapsed_seconds is not None:
            _finite_float(elapsed_seconds, "elapsed_seconds")
            if float(elapsed_seconds) < 0:
                raise ValueError("elapsed_seconds must be >= 0")
        digest = _digest(coerced, key) if key is not None else None
        with self._lock:
            rows = self._inflight[coerced]
            if not rows:
                raise ValueError("record_response without an acquired request")
            if digest is not None and digest not in rows:
                raise ValueError("record_response key was not acquired")
            now_mono, now_wall = self._refresh_locked()
            # Remove this request from the in-flight FIFO.
            if digest is not None:
                rows.remove(digest)
                effective_digest = digest
            else:
                effective_digest = rows.pop(0)
            was_probe = (self._breaker == BreakerState.HALF_OPEN
                         and self._probe_in_flight)
            if was_probe:
                self._probe_in_flight = False
            parsed = self._parse_headers(headers, now_wall)
            self._malformed_headers += parsed.malformed
            self._apply_provider_locked(parsed, now_mono, now_wall)

            if parsed.retry_after_seconds is not None:
                deadline = now_mono + parsed.retry_after_seconds
                source = (StopReason.HTTP_429.value if status == 429
                          else StopReason.RETRY_AFTER.value)
                if (self._retry_after_until_mono is None
                        or deadline > self._retry_after_until_mono):
                    self._retry_after_until_mono = deadline
                    self._retry_after_source = source

            is_transient = timeout or status in (408, 429) or \
                (isinstance(status, int) and 500 <= status <= 599)
            is_access = status in (401, 403)
            is_success = isinstance(status, int) and 200 <= status <= 299

            if is_success:
                self._successes[coerced] += 1
            elif is_transient:
                self._transient_failures[coerced] += 1
                if timeout or status == 408:
                    self._timeouts[coerced] += 1
            elif is_access:
                self._access_stops[coerced] += 1
            else:
                self._completed[coerced] += 1

            outcome = ("success" if is_success else
                       "transient-failure" if is_transient else
                       "access-stop" if is_access else "completed")

            if is_success or outcome == "completed":
                self._consecutive_failures = 0
                if was_probe or self._breaker == BreakerState.HALF_OPEN:
                    self._close_breaker_locked()
                if is_success:
                    self._success_streak += 1
                    if self._success_streak >= self._config.success_threshold:
                        self._success_streak = 0
                        self._interval = max(
                            self._effective_floor(),
                            self._interval * self._config.increase_factor)
                    # Slow additive rise of the adaptive concurrency, only
                    # after a sustained success streak and never above cap.
                    if self._concurrency_limit < self._config.max_concurrency:
                        self._concurrency_success_streak += 1
                        if self._concurrency_success_streak >= \
                                self._config.success_threshold:
                            self._concurrency_success_streak = 0
                            self._concurrency_limit += 1
                else:
                    self._success_streak = 0
                if effective_digest is not None:
                    self._captured.add(effective_digest)
            else:
                self._consecutive_failures += 1
                self._success_streak = 0
                # 429 / 5xx / timeout: multiplicative decrease, floor 1.
                self._concurrency_success_streak = 0
                self._concurrency_limit = max(1, self._concurrency_limit // 2)
                self._interval = min(self._interval_cap(),
                                     self._interval
                                     * self._config.multiplicative_decrease_factor)
                jittered = self.backoff_delay(self._consecutive_failures - 1)
                wait = max(jittered, self._interval)
                if parsed.retry_after_seconds is not None:
                    wait = max(wait, parsed.retry_after_seconds)
                elif status == 429:
                    wait = max(wait, jittered)
                    deadline = now_mono + wait
                    if (self._retry_after_until_mono is None
                            or deadline > self._retry_after_until_mono):
                        self._retry_after_until_mono = deadline
                        self._retry_after_source = StopReason.HTTP_429.value
                self._next_available_mono = max(self._next_available_mono,
                                                now_mono + wait)
                if is_access:
                    reason = (StopReason.HTTP_401.value if status == 401
                              else StopReason.HTTP_403.value)
                    self._latched_stop = reason
                    self._open_breaker_locked(reason, now_mono)
                elif self._consecutive_failures >= self._config.failure_threshold:
                    if status == 429:
                        reason = StopReason.HTTP_429.value
                    elif timeout or status == 408:
                        reason = StopReason.PERSISTENT_TIMEOUT.value
                    else:
                        reason = StopReason.PERSISTENT_5XX.value
                    self._open_breaker_locked(reason, now_mono)
                elif was_probe:
                    # A failed probe re-opens even below the usual threshold.
                    reason = self._open_reason or StopReason.PERSISTENT_5XX.value
                    self._open_breaker_locked(reason, now_mono)

            # A provider floor learned from this response can only lengthen
            # the interval, never shorten it below the communicated ceiling.
            floor = self._effective_floor()
            self._interval = max(self._interval, floor)
            now_mono2, now_wall2 = self._refresh_locked()
            blocking = self._blocking_reason_locked(now_mono2, now_wall2)
            stop = None if blocking in (None, StopReason.CADENCE_INTERVAL.value,
                                        StopReason.CONCURRENCY_LIMIT.value) else blocking
            wait = 0.0 if blocking is None else self._wait_hint_locked(now_mono2, now_wall2)
            return RecordResult(outcome, self._breaker.value, stop, wait,
                                self._interval, coerced.value)

    def clear_access_stop(self):
        """Operator release of a latched 401/403 stop into half-open."""
        with self._lock:
            self._refresh_locked()
            if self._latched_stop is None:
                return False
            self._latched_stop = None
            self._breaker = BreakerState.HALF_OPEN
            self._probe_in_flight = False
            self._open_until_mono = None
            self._open_reason = None
            return True

    # -- observability / checkpoint ----------------------------------------
    def _per_kind(self, counters):
        return {kind.value: counters[kind] for kind in _KINDS}

    def observability(self):
        """Sanitized aggregates only: no keys, URLs, headers or secrets."""
        with self._lock:
            now_mono, now_wall = self._refresh_locked()
            return {
                "schema": SCHEMA,
                "version": VERSION,
                "breaker_state": self._breaker.value,
                "stop_reason": self.stop_reason(),
                "interval_seconds": self._interval,
                "effective_min_interval_seconds": self._effective_floor(),
                "concurrency_limit": self._concurrency_limit,
                "concurrency_max": self._config.max_concurrency,
                "concurrency_success_streak": self._concurrency_success_streak,
                "in_flight": self._inflight_total(),
                "issued": self._per_kind(self._issued),
                "total_issued": sum(self._issued.values()),
                "denied": self._per_kind(self._denied),
                "total_denied": sum(self._denied.values()),
                "duplicates_avoided": self._per_kind(self._duplicates_avoided),
                "total_duplicates_avoided": sum(self._duplicates_avoided.values()),
                "provider_limit": self._provider_limit,
                "provider_remaining": self._effective_remaining(),
                "provider_reset_wall_seconds": self._provider_reset_wall,
                "malformed_headers_ignored": self._malformed_headers,
                "wait_seconds": self._wait_hint_locked(now_mono, now_wall)
                if self._blocking_reason_locked(now_mono, now_wall) else 0.0,
            }

    def snapshot(self):
        """Versioned, JSON-serializable checkpoint (raw keys never stored)."""
        with self._lock:
            now_mono, now_wall = self._refresh_locked()

            def remaining(deadline):
                return None if deadline is None else max(0.0, deadline - now_mono)

            return {
                "schema": SCHEMA,
                "version": VERSION,
                "config": self._config.as_dict(),
                "saved_monotonic_seconds": now_mono,
                "saved_wall_seconds": now_wall,
                "last_wall_seen_seconds": self._last_wall_seen,
                "interval_seconds": self._interval,
                "concurrency_limit": self._concurrency_limit,
                "concurrency_success_streak": self._concurrency_success_streak,
                "next_available_in_seconds": max(
                    0.0, self._next_available_mono - now_mono),
                "retry_after_in_seconds": remaining(self._retry_after_until_mono),
                "retry_after_source": self._retry_after_source,
                "provider_limit": self._provider_limit,
                "provider_remaining": self._provider_remaining,
                "provider_effective_remaining": self._effective_remaining(),
                "provider_reset_wall_seconds": self._provider_reset_wall,
                "provider_reset_in_seconds": remaining(self._provider_reset_mono),
                "issued_in_provider_window": self._issued_in_provider_window,
                "breaker_state": self._breaker.value,
                "breaker_open_reason": self._open_reason,
                "breaker_open_in_seconds": remaining(self._open_until_mono),
                "breaker_cooldown_seconds": self._cooldown_current,
                "probe_in_flight": self._probe_in_flight,
                "latched_stop": self._latched_stop,
                "consecutive_failures": self._consecutive_failures,
                "success_streak": self._success_streak,
                "malformed_headers_ignored": self._malformed_headers,
                "issued": self._per_kind(self._issued),
                "denied": self._per_kind(self._denied),
                "duplicates_avoided": self._per_kind(self._duplicates_avoided),
                "successes": self._per_kind(self._successes),
                "completed": self._per_kind(self._completed),
                "transient_failures": self._per_kind(self._transient_failures),
                "access_stops": self._per_kind(self._access_stops),
                "timeouts": self._per_kind(self._timeouts),
                "in_flight": {kind.value: list(self._inflight[kind])
                             for kind in _KINDS},
                "captured_digests": sorted(self._captured),
            }

    def checkpoint(self):
        """Alias for :meth:`snapshot` (the checkpoint is the snapshot)."""
        return self.snapshot()

    # -- restore -------------------------------------------------------------
    _SNAPSHOT_FIELDS = frozenset({
        "schema", "version", "config", "saved_monotonic_seconds",
        "saved_wall_seconds", "last_wall_seen_seconds", "interval_seconds",
        "concurrency_limit", "concurrency_success_streak",
        "next_available_in_seconds", "retry_after_in_seconds",
        "retry_after_source", "provider_limit", "provider_remaining",
        "provider_effective_remaining", "provider_reset_wall_seconds",
        "provider_reset_in_seconds", "issued_in_provider_window",
        "breaker_state", "breaker_open_reason", "breaker_open_in_seconds",
        "breaker_cooldown_seconds", "probe_in_flight", "latched_stop",
        "consecutive_failures", "success_streak", "malformed_headers_ignored",
        "issued", "denied", "duplicates_avoided", "successes", "completed",
        "transient_failures", "access_stops", "timeouts", "in_flight",
        "captured_digests",
    })

    @classmethod
    def _validated_snapshot(cls, data):
        if not isinstance(data, dict) or set(data) != cls._SNAPSHOT_FIELDS:
            raise ValueError("Unexpected regulator snapshot")
        if data["schema"] != SCHEMA or type(data["version"]) is not int \
                or data["version"] != VERSION:
            raise ValueError("Unknown regulator snapshot version")
        config_raw = data["config"]
        if not isinstance(config_raw, dict) or set(config_raw) != _CONFIG_FIELDS:
            raise ValueError("Unexpected regulator config in snapshot")
        try:
            config = RegulatorConfig(**config_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid regulator config in snapshot") from exc

        def seconds(name, *, allow_none=False):
            value = data[name]
            if value is None and allow_none:
                return None
            number = _finite_float(value, name)
            if number < 0:
                raise ValueError(f"{name} must be >= 0")
            return number

        def optional_count(name):
            value = data[name]
            if value is None:
                return None
            if type(value) is not int or not 0 <= value <= MAX_PROVIDER_COUNT:
                raise ValueError(f"{name} is incoherent")
            return value

        def per_kind(name):
            value = data[name]
            if not isinstance(value, dict) \
                    or set(value) != {kind.value for kind in _KINDS}:
                raise ValueError(f"{name} must carry exactly every kind")
            result = {}
            for kind in _KINDS:
                if type(value[kind.value]) is not int or value[kind.value] < 0:
                    raise ValueError(f"{name} counts must be non-negative ints")
                result[kind] = value[kind.value]
            return result

        state = {"config": config}
        state["saved_mono"] = seconds("saved_monotonic_seconds")
        state["saved_wall"] = seconds("saved_wall_seconds")
        state["last_wall"] = seconds("last_wall_seen_seconds")
        if state["last_wall"] < state["saved_wall"]:
            raise ValueError("Wall readings in snapshot are incoherent")
        state["interval"] = seconds("interval_seconds")
        limit = data["concurrency_limit"]
        if type(limit) is not int or not 1 <= limit <= config.max_concurrency:
            raise ValueError("concurrency_limit is incoherent")
        state["concurrency_limit"] = limit
        streak = data["concurrency_success_streak"]
        if type(streak) is not int or not 0 <= streak < config.success_threshold:
            raise ValueError("concurrency_success_streak is incoherent")
        if limit == config.max_concurrency and streak:
            raise ValueError("Concurrency streak at the cap is incoherent")
        state["concurrency_streak"] = streak
        state["next_in"] = seconds("next_available_in_seconds")
        state["retry_in"] = seconds("retry_after_in_seconds", allow_none=True)
        source = data["retry_after_source"]
        if (state["retry_in"] is None) != (source is None):
            raise ValueError("Retry-After state is incoherent")
        if source is not None and (not isinstance(source, str) or source not in (
                StopReason.HTTP_429.value, StopReason.RETRY_AFTER.value)):
            raise ValueError("Unknown Retry-After source")
        state["retry_source"] = source
        state["provider_limit"] = optional_count("provider_limit")
        state["provider_remaining"] = optional_count("provider_remaining")
        state["provider_reset_wall"] = (
            None if data["provider_reset_wall_seconds"] is None
            else seconds("provider_reset_wall_seconds"))
        state["provider_reset_in"] = seconds(
            "provider_reset_in_seconds", allow_none=True)
        if (state["provider_reset_wall"] is None) != (state["provider_reset_in"] is None):
            raise ValueError("Provider reset state is incoherent")
        if type(data["issued_in_provider_window"]) is not int \
                or data["issued_in_provider_window"] < 0:
            raise ValueError("issued_in_provider_window is incoherent")
        state["issued_in_window"] = data["issued_in_provider_window"]
        candidates = []
        if state["provider_remaining"] is not None:
            candidates.append(state["provider_remaining"])
        if state["provider_limit"] is not None:
            candidates.append(max(0, state["provider_limit"]
                                  - state["issued_in_window"]))
        effective = min(candidates) if candidates else None
        stored_effective = data["provider_effective_remaining"]
        if effective is None:
            if stored_effective is not None:
                raise ValueError("Provider effective remaining is incoherent")
        elif type(stored_effective) is not int or stored_effective != effective:
            raise ValueError("Provider effective remaining is incoherent")
        state["provider_effective"] = effective

        breaker_raw = data["breaker_state"]
        if not isinstance(breaker_raw, str) \
                or breaker_raw not in {state_.value for state_ in _BREAKER_STATES}:
            raise ValueError("Unknown breaker state")
        breaker = BreakerState(breaker_raw)
        state["breaker"] = breaker
        open_reason = data["breaker_open_reason"]
        if open_reason is not None and (not isinstance(open_reason, str)
                                        or open_reason not in _BREAKER_OPEN_REASONS):
            raise ValueError("Unknown breaker open reason")
        state["open_reason"] = open_reason
        state["open_in"] = seconds("breaker_open_in_seconds", allow_none=True)
        if breaker == BreakerState.OPEN:
            if state["open_in"] is None or open_reason is None:
                raise ValueError("Open breaker state is incoherent")
        elif state["open_in"] is not None:
            raise ValueError("Non-open breaker carries an open deadline")
        if breaker == BreakerState.CLOSED and open_reason is not None:
            raise ValueError("Closed breaker carries an open reason")
        cooldown = seconds("breaker_cooldown_seconds")
        if not config.breaker_cooldown_seconds <= cooldown \
                <= config.max_breaker_cooldown_seconds:
            raise ValueError("Breaker cooldown is out of bounds")
        if breaker == BreakerState.CLOSED and cooldown != config.breaker_cooldown_seconds:
            raise ValueError("Closed breaker cooldown must be the base cooldown")
        state["cooldown"] = cooldown
        if type(data["probe_in_flight"]) is not bool:
            raise ValueError("probe_in_flight must be a boolean")
        state["probe"] = data["probe_in_flight"]
        if state["probe"] and breaker != BreakerState.HALF_OPEN:
            raise ValueError("A probe can only fly in half-open state")
        latched = data["latched_stop"]
        if latched is not None and (not isinstance(latched, str)
                                    or latched not in _ACCESS_STOPS):
            raise ValueError("Latched stop must be an access restriction")
        state["latched"] = latched
        if latched is not None and breaker != BreakerState.OPEN:
            raise ValueError("A latched access stop requires an open breaker")
        if latched is not None and open_reason != latched:
            raise ValueError("Latched stop and breaker reason disagree")
        for name in ("consecutive_failures", "success_streak",
                     "malformed_headers_ignored"):
            if type(data[name]) is not int or data[name] < 0:
                raise ValueError(f"{name} is incoherent")
            state[name] = data[name]
        if state["success_streak"] >= config.success_threshold:
            raise ValueError("Success streak exceeds its adjustment threshold")
        if breaker == BreakerState.CLOSED \
                and state["consecutive_failures"] >= config.failure_threshold:
            raise ValueError("Closed breaker cannot carry a tripping streak")

        for name in ("issued", "denied", "duplicates_avoided", "successes",
                     "completed", "transient_failures", "access_stops",
                     "timeouts"):
            state[name] = per_kind(name)
        outcomes = {kind: (state["successes"][kind] + state["completed"][kind]
                           + state["transient_failures"][kind]
                           + state["access_stops"][kind]) for kind in _KINDS}
        for kind in _KINDS:
            if outcomes[kind] > state["issued"][kind]:
                raise ValueError("Outcome counts exceed issued counts")
            if state["timeouts"][kind] > state["transient_failures"][kind]:
                raise ValueError("Timeout counts exceed transient failures")
            if state["duplicates_avoided"][kind] > state["denied"][kind]:
                raise ValueError("Duplicate counts exceed denied counts")

        raw_inflight = data["in_flight"]
        if not isinstance(raw_inflight, dict) \
                or set(raw_inflight) != {kind.value for kind in _KINDS}:
            raise ValueError("In-flight state must carry exactly every kind")
        inflight = {}
        total_inflight = 0
        for kind in _KINDS:
            rows = raw_inflight[kind.value]
            if not isinstance(rows, list) or len(rows) > config.max_concurrency * 4:
                raise ValueError("In-flight list is incoherent")
            for row in rows:
                if row is not None and not (isinstance(row, str)
                                            and _DIGEST.fullmatch(row)):
                    raise ValueError("In-flight digest is malformed")
            # Every issued request is either in flight or has one outcome.
            if len(rows) + outcomes[kind] != state["issued"][kind]:
                raise ValueError("In-flight rows do not reconcile with issued")
            inflight[kind] = list(rows)
            total_inflight += len(rows)
        if total_inflight > config.max_concurrency:
            raise ValueError("In-flight total exceeds the concurrency bound")
        state["inflight"] = inflight
        captured_raw = data["captured_digests"]
        if not isinstance(captured_raw, list) or len(captured_raw) > 100000:
            raise ValueError("Captured digests are incoherent")
        captured = set()
        for digest in captured_raw:
            if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
                raise ValueError("Captured digest is malformed")
            captured.add(digest)
        if len(captured) != len(captured_raw):
            raise ValueError("Captured digests must be unique")
        state["captured"] = captured

        # Interval must respect the conservative/provider floor and the cap
        # implied by the snapshot's own provider state.
        floor = config.conservative_min_interval_seconds
        if state["provider_limit"] is not None and config.provider_window_seconds:
            derived = (config.provider_window_seconds if state["provider_limit"] == 0
                       else config.provider_window_seconds / state["provider_limit"])
            floor = max(floor, derived)
        cap = max(config.max_interval_seconds, floor)
        if not floor - 1e-9 <= state["interval"] <= cap + 1e-9:
            raise ValueError("Interval is outside its coherent bounds")
        state["floor"] = floor
        return state

    def restore(self, data):
        """Atomically replace state from a strictly validated snapshot."""
        state = self._validated_snapshot(data)
        if state["config"] != self._config:
            raise ValueError("Snapshot config does not match this regulator")
        with self._lock:
            now_mono, now_wall = self._refresh_locked()
            self._last_wall_seen = max(state["last_wall"], now_wall)
            self._interval = state["interval"]
            self._concurrency_limit = state["concurrency_limit"]
            self._concurrency_success_streak = state["concurrency_streak"]
            # Re-arm remaining monotonic waits; never shorten them by the
            # time elapsed between snapshot and restore.
            self._next_available_mono = now_mono + state["next_in"]
            self._retry_after_until_mono = (
                None if state["retry_in"] is None else now_mono + state["retry_in"])
            self._retry_after_source = state["retry_source"]
            self._provider_limit = state["provider_limit"]
            self._provider_remaining = state["provider_remaining"]
            self._provider_reset_wall = state["provider_reset_wall"]
            self._provider_reset_mono = (
                None if state["provider_reset_in"] is None
                else now_mono + state["provider_reset_in"])
            self._issued_in_provider_window = state["issued_in_window"]
            self._breaker = state["breaker"]
            self._open_reason = state["open_reason"]
            self._open_until_mono = (
                None if state["open_in"] is None else now_mono + state["open_in"])
            self._cooldown_current = state["cooldown"]
            self._probe_in_flight = state["probe"]
            self._latched_stop = state["latched"]
            self._consecutive_failures = state["consecutive_failures"]
            self._success_streak = state["success_streak"]
            self._malformed_headers = state["malformed_headers_ignored"]
            self._issued = dict(state["issued"])
            self._denied = dict(state["denied"])
            self._duplicates_avoided = dict(state["duplicates_avoided"])
            self._successes = dict(state["successes"])
            self._completed = dict(state["completed"])
            self._transient_failures = dict(state["transient_failures"])
            self._access_stops = dict(state["access_stops"])
            self._timeouts = dict(state["timeouts"])
            self._inflight = {kind: list(rows)
                              for kind, rows in state["inflight"].items()}
            self._captured = set(state["captured"])
            self._refresh_locked()

    @classmethod
    def from_snapshot(cls, data, *, monotonic_clock=time.monotonic,
                      wall_clock=time.time, rng=random.random,
                      already_captured=None):
        """Build a regulator from a validated snapshot's own config."""
        state = cls._validated_snapshot(data)
        regulator = cls(state["config"], monotonic_clock=monotonic_clock,
                        wall_clock=wall_clock, rng=rng,
                        already_captured=already_captured)
        regulator.restore(data)
        return regulator
