"""Offline unit tests for the pure adaptive Dropi request regulator.

A fake monotonic + wall clock and a deterministic rng drive every path, so
no test touches the network, the host clock or real Dropi.
"""
import json
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime

from intelligence.adaptive_rate_regulator import (
    SCHEMA,
    VERSION,
    AdaptiveRateRegulator,
    BreakerState,
    RegulatorConfig,
    RequestKind,
    StopReason,
)

WALL0 = 1795748400
CATALOG = RequestKind.CATALOG_PAGE
PRODUCT = RequestKind.PRODUCT_DETAIL


class FakeClock:
    def __init__(self, mono=1000.0, wall=float(WALL0)):
        self.mono = float(mono)
        self.wall = float(wall)

    def monotonic(self):
        return self.mono

    def wall_clock(self):
        return self.wall

    def advance(self, mono=0.0, wall=0.0):
        self.mono += mono
        self.wall += wall


def config(**overrides):
    base = {
        "initial_interval_seconds": 10.0,
        "conservative_min_interval_seconds": 2.0,
        "max_interval_seconds": 40.0,
        "provider_window_seconds": 60.0,
        "max_concurrency": 1,
        "failure_threshold": 3,
        "breaker_cooldown_seconds": 20.0,
        "max_breaker_cooldown_seconds": 80.0,
        "backoff_base_seconds": 2.0,
        "backoff_cap_seconds": 16.0,
        "multiplicative_decrease_factor": 2.0,
        "success_threshold": 3,
        "increase_factor": 0.5,
    }
    base.update(overrides)
    return RegulatorConfig(**base)


def make(clock=None, rng=lambda: 0.5, captured=None, **overrides):
    clock = clock or FakeClock()
    regulator = AdaptiveRateRegulator(
        config(**overrides), monotonic_clock=clock.monotonic,
        wall_clock=clock.wall_clock, rng=rng, already_captured=captured)
    return regulator, clock


def record_one(regulator, kind=CATALOG, key=None, status=200, headers=None,
               timeout=False):
    result = regulator.acquire(kind, key)
    assert result.allowed, result
    return regulator.record_response(
        kind, status=None if timeout else status, headers=headers,
        key=key, timeout=timeout)


def cycle(regulator, clock, kind=CATALOG, key=None, status=200, headers=None):
    """Record one request, then advance both clocks past the cadence."""
    record = record_one(regulator, kind, key, status, headers)
    step = regulator.current_interval_seconds + 5
    clock.advance(mono=step, wall=step)
    return record


class HeadersTests(unittest.TestCase):
    def test_valid_headers_budget_and_reset(self):
        regulator, clock = make()
        record_one(regulator, headers={
            "RateLimit-Limit": "100", "RateLimit-Remaining": "1",
            "RateLimit-Reset": "60"})
        clock.advance(mono=15)  # cadence only; reset (60s) still ahead
        record_one(regulator, headers={
            "x-ratelimit-limit": "100", "X-RATELIMIT-REMAINING": "0",
            "X-RateLimit-Reset": "60"})
        self.assertEqual(regulator.observability()["provider_remaining"], 0)
        self.assertEqual(regulator.stop_reason(),
                         StopReason.PROVIDER_BUDGET_EXHAUSTED.value)
        # A forward wall jump alone does not clear the window: the
        # monotonic reset deadline has not elapsed yet.
        clock.advance(wall=1000)
        self.assertFalse(regulator.can_request())
        clock.advance(mono=61)  # now both clocks are past the reset
        self.assertTrue(regulator.can_request(PRODUCT))
        self.assertIsNone(regulator.observability()["provider_remaining"])

    def test_epoch_and_http_date_reset(self):
        for reset_value in (str(WALL0 + 45),
                            format_datetime(datetime.fromtimestamp(
                                WALL0 + 45, timezone.utc))):
            with self.subTest(reset=reset_value):
                regulator, clock = make()
                record_one(regulator, headers={
                    "RateLimit-Remaining": "0",
                    "RateLimit-Reset": reset_value})
                clock.advance(mono=1000)  # monotonic past, wall not yet
                self.assertFalse(regulator.can_request())
                clock.advance(wall=44)
                self.assertFalse(regulator.can_request())
                clock.advance(wall=1)
                self.assertTrue(regulator.can_request())

    def test_malformed_and_looser_headers_never_expand(self):
        regulator, clock = make()
        cycle(regulator, clock, headers={
            "RateLimit-Limit": "10", "RateLimit-Remaining": "2",
            "RateLimit-Reset": "600"})
        # Valid but looser values inside the same window do not widen it.
        cycle(regulator, clock, headers={
            "RateLimit-Limit": "999999", "RateLimit-Remaining": "999",
            "RateLimit-Reset": "600"})
        after = regulator.observability()
        self.assertEqual(after["provider_limit"], 10)
        self.assertEqual(after["provider_remaining"], 1)
        self.assertEqual(after["malformed_headers_ignored"], 0)
        # Malformed values are ignored field-by-field and counted.
        cycle(regulator, clock, headers={
            "RateLimit-Limit": "999x", "RateLimit-Remaining": "-1",
            "RateLimit-Reset": "soon"})
        snap = regulator.snapshot()
        self.assertEqual(snap["malformed_headers_ignored"], 3)
        self.assertEqual(snap["provider_limit"], 10)
        self.assertEqual(snap["provider_effective_remaining"], 0)
        self.assertFalse(regulator.can_request())

    def test_absent_headers_leave_provider_state_unknown(self):
        regulator, clock = make()
        cycle(regulator, clock)
        snap = regulator.snapshot()
        self.assertIsNone(snap["provider_limit"])
        self.assertIsNone(snap["provider_remaining"])
        self.assertEqual(snap["malformed_headers_ignored"], 0)

    def test_conflicting_aliases_take_most_restrictive(self):
        regulator, _clock = make()
        record_one(regulator, headers={
            "RateLimit-Remaining": "9", "X-RateLimit-Remaining": "1",
            "RateLimit-Reset": "600"})
        snap = regulator.snapshot()
        self.assertEqual(snap["provider_remaining"], 1)
        self.assertEqual(snap["provider_effective_remaining"], 1)


class RetryAfterTests(unittest.TestCase):
    def test_retry_after_seconds_respected_literally(self):
        regulator, clock = make()
        regulator.acquire(CATALOG)
        regulator.record_response(CATALOG, status=429,
                                  headers={"Retry-After": "30"})
        self.assertEqual(regulator.stop_reason(), StopReason.HTTP_429.value)
        clock.advance(mono=29, wall=29)
        self.assertFalse(regulator.can_request())
        denied = regulator.acquire(CATALOG)
        self.assertFalse(denied.allowed)
        self.assertGreaterEqual(denied.wait_seconds, 1.0)
        clock.advance(mono=2, wall=2)
        self.assertTrue(regulator.can_request())

    def test_retry_after_http_date(self):
        regulator, clock = make()
        regulator.acquire(CATALOG)
        when = format_datetime(datetime.fromtimestamp(WALL0 + 45, timezone.utc))
        regulator.record_response(CATALOG, status=503,
                                  headers={"Retry-After": when})
        self.assertEqual(regulator.stop_reason(), StopReason.RETRY_AFTER.value)
        clock.advance(mono=44, wall=44)
        self.assertFalse(regulator.can_request())
        clock.advance(mono=1, wall=1)
        # The cadence after the multiplicative decrease (20s) also elapsed.
        self.assertTrue(regulator.can_request())

    def test_retry_after_never_shortened_by_later_response(self):
        regulator, clock = make(max_concurrency=2)
        regulator.acquire(CATALOG, "p1")
        clock.advance(mono=15, wall=15)  # cadence, still in flight
        regulator.acquire(CATALOG, "p2")
        regulator.record_response(CATALOG, status=429,
                                  headers={"Retry-After": "60"}, key="p1")
        regulator.record_response(CATALOG, status=429,
                                  headers={"Retry-After": "5"}, key="p2")
        clock.advance(mono=10, wall=10)
        self.assertFalse(regulator.can_request())
        clock.advance(mono=49, wall=49)
        self.assertFalse(regulator.can_request())
        clock.advance(mono=2, wall=2)
        self.assertTrue(regulator.can_request())

    def test_malformed_retry_after_falls_back_to_backoff_not_zero(self):
        regulator, _clock = make()
        regulator.acquire(CATALOG)
        regulator.record_response(CATALOG, status=429,
                                  headers={"Retry-After": "eventually"})
        self.assertFalse(regulator.can_request())
        snap = regulator.snapshot()
        self.assertEqual(snap["malformed_headers_ignored"], 1)
        self.assertGreater(snap["next_available_in_seconds"], 0)


class BackoffAndConcurrencyTests(unittest.TestCase):
    def test_full_jitter_within_bounded_range(self):
        for factor in (0.0, 0.5, 1.0):
            regulator, _ = make(rng=lambda f=factor: f)
            for attempt in range(6):
                ceiling = min(16.0, 2.0 * 2 ** attempt)
                delay = regulator.backoff_delay(attempt)
                self.assertEqual(delay, ceiling * factor)

    def test_concurrency_is_bounded(self):
        regulator, clock = make(max_concurrency=2)
        self.assertTrue(regulator.acquire(CATALOG, "a").allowed)
        clock.advance(mono=15, wall=15)  # cadence passes; "a" still in flight
        self.assertTrue(regulator.acquire(CATALOG, "b").allowed)
        denied = regulator.acquire(CATALOG, "c")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, StopReason.CONCURRENCY_LIMIT.value)
        regulator.record_response(CATALOG, status=200, key="a")
        clock.advance(mono=100, wall=100)
        self.assertTrue(regulator.acquire(CATALOG, "c").allowed)

    def test_default_concurrency_is_serial(self):
        regulator, _clock = make()
        regulator.acquire(CATALOG, "a")
        self.assertFalse(regulator.acquire(CATALOG, "b").allowed)


class BreakerTests(unittest.TestCase):
    def _trip(self, regulator, clock, status=503):
        for index in range(3):
            record_one(regulator, status=status)
            if index < 2:
                clock.advance(mono=100, wall=100)  # cadence; breaker closed

    def test_persistent_5xx_opens_then_half_open_probe_closes(self):
        regulator, clock = make(max_concurrency=2)
        self._trip(regulator, clock, status=503)
        self.assertEqual(regulator.breaker_state, BreakerState.OPEN.value)
        self.assertEqual(regulator.stop_reason(), StopReason.PERSISTENT_5XX.value)
        self.assertFalse(regulator.can_request())
        clock.advance(mono=19, wall=19)
        self.assertFalse(regulator.can_request())
        # Cooldown (20s) elapses before the post-failure cadence (40s); the
        # probe is gated by both, so it becomes available at +40s.
        clock.advance(mono=21, wall=21)
        self.assertEqual(regulator.breaker_state, BreakerState.HALF_OPEN.value)
        # Exactly one probe, even though max_concurrency=2.
        self.assertTrue(regulator.acquire(CATALOG, "probe").allowed)
        self.assertFalse(regulator.acquire(CATALOG, "x").allowed)
        self.assertEqual(regulator.stop_reason(),
                         StopReason.HALF_OPEN_PROBE_IN_FLIGHT.value)
        regulator.record_response(CATALOG, status=200, key="probe")
        self.assertEqual(regulator.breaker_state, BreakerState.CLOSED.value)
        self.assertEqual(regulator.snapshot()["consecutive_failures"], 0)

    def test_failed_probe_reopens_with_doubled_cooldown(self):
        regulator, clock = make()
        self._trip(regulator, clock, status=500)
        clock.advance(mono=40, wall=40)  # cooldown (20s) and cadence (40s)
        self.assertEqual(regulator.breaker_state, BreakerState.HALF_OPEN.value)
        record_one(regulator, status=500)
        self.assertEqual(regulator.breaker_state, BreakerState.OPEN.value)
        self.assertEqual(regulator.snapshot()["breaker_cooldown_seconds"], 80.0)
        clock.advance(mono=39, wall=39)
        # The reopen used the doubled 40s cooldown, so still open.
        self.assertEqual(regulator.breaker_state, BreakerState.OPEN.value)
        clock.advance(mono=1, wall=1)
        self.assertEqual(regulator.breaker_state, BreakerState.HALF_OPEN.value)

    def test_persistent_timeout_opens(self):
        regulator, clock = make()
        for index in range(3):
            record_one(regulator, PRODUCT, timeout=True)
            if index < 2:
                clock.advance(mono=100, wall=100)
        self.assertEqual(regulator.stop_reason(),
                         StopReason.PERSISTENT_TIMEOUT.value)
        self.assertEqual(regulator.snapshot()["timeouts"]["product_detail"], 3)

    def test_single_429_stops_then_resumes_without_tripping(self):
        regulator, clock = make()
        regulator.acquire(CATALOG)
        regulator.record_response(CATALOG, status=429,
                                  headers={"Retry-After": "10"})
        self.assertEqual(regulator.breaker_state, BreakerState.CLOSED.value)
        self.assertEqual(regulator.stop_reason(), StopReason.HTTP_429.value)
        clock.advance(mono=10, wall=10)
        self.assertIsNone(regulator.stop_reason())
        self.assertFalse(regulator.can_request())  # cadence (20s) still runs
        clock.advance(mono=10, wall=10)
        self.assertTrue(regulator.can_request())


class AccessStopTests(unittest.TestCase):
    def test_401_and_403_latch_until_operator_clear(self):
        for status, reason in ((401, StopReason.HTTP_401),
                               (403, StopReason.HTTP_403)):
            with self.subTest(status=status):
                regulator, clock = make()
                record_one(regulator, status=status)
                self.assertEqual(regulator.stop_reason(), reason.value)
                clock.advance(mono=100000, wall=100000)
                self.assertFalse(regulator.can_request())
                self.assertTrue(regulator.clear_access_stop())
                self.assertEqual(regulator.breaker_state,
                                 BreakerState.HALF_OPEN.value)
                record_one(regulator, status=200)
                self.assertEqual(regulator.breaker_state,
                                 BreakerState.CLOSED.value)
                self.assertIsNone(regulator.stop_reason())

    def test_clear_without_latched_stop_is_noop(self):
        regulator, _ = make()
        self.assertFalse(regulator.clear_access_stop())


class AdaptiveIntervalTests(unittest.TestCase):
    def test_absent_429_never_raises_above_conservative_ceiling(self):
        regulator, clock = make()
        self.assertEqual(regulator.current_interval_seconds, 10.0)
        for _ in range(30):
            cycle(regulator, clock, status=200)
            self.assertGreaterEqual(regulator.current_interval_seconds, 2.0)
        self.assertEqual(regulator.current_interval_seconds, 2.0)

    def test_sustained_success_increases_rate_slowly(self):
        regulator, clock = make()
        cycle(regulator, clock, status=200)
        cycle(regulator, clock, status=200)
        self.assertEqual(regulator.current_interval_seconds, 10.0)
        cycle(regulator, clock, status=200)  # third success: one slow step
        self.assertEqual(regulator.current_interval_seconds, 5.0)

    def test_multiplicative_decrease_on_transient(self):
        regulator, clock = make()
        record = cycle(regulator, clock, status=503)
        self.assertEqual(record.interval_seconds, 20.0)
        record = cycle(regulator, clock, status=429,
                       headers={"Retry-After": "1"})
        self.assertEqual(record.interval_seconds, 40.0)

    def test_provider_limit_tightens_floor(self):
        regulator, clock = make()
        # Limit 6 per 60s window -> minimum interval 10s, above the floor 2s.
        cycle(regulator, clock, headers={
            "RateLimit-Limit": "6", "RateLimit-Remaining": "100",
            "RateLimit-Reset": "6000"})
        for _ in range(6):
            cycle(regulator, clock, status=200)
        snap = regulator.snapshot()
        self.assertEqual(snap["interval_seconds"], 10.0)
        self.assertEqual(snap["provider_limit"], 6)

    def test_provider_higher_limit_never_loosens_conservative_ceiling(self):
        regulator, clock = make()
        cycle(regulator, clock, headers={
            "RateLimit-Limit": "100000", "RateLimit-Remaining": "100000",
            "RateLimit-Reset": "6000"})
        for _ in range(12):
            cycle(regulator, clock, status=200)
        self.assertEqual(regulator.current_interval_seconds, 2.0)


class CheckpointTests(unittest.TestCase):
    def _busy_regulator(self):
        regulator, clock = make(max_concurrency=2)
        cycle(regulator, clock, kind=CATALOG, key="page-1", status=200)
        cycle(regulator, clock, kind=PRODUCT, key="prod-1", status=404)
        self.assertTrue(regulator.acquire(CATALOG, "in-flight").allowed)
        clock.advance(mono=15, wall=15)
        self.assertTrue(regulator.acquire(PRODUCT, "in-flight-2").allowed)
        return regulator, clock

    def test_snapshot_restore_round_trip_preserves_state(self):
        regulator, clock = self._busy_regulator()
        snap = regulator.snapshot()
        encoded = json.dumps(snap)
        self.assertNotIn("page-1", encoded)
        self.assertNotIn("prod-1", encoded)
        restored = AdaptiveRateRegulator.from_snapshot(
            json.loads(encoded), monotonic_clock=clock.monotonic,
            wall_clock=clock.wall_clock, rng=lambda: 0.5)
        again = restored.snapshot()
        for field in ("issued", "denied", "duplicates_avoided", "successes",
                      "completed", "transient_failures", "access_stops",
                      "timeouts", "interval_seconds", "breaker_state",
                      "provider_effective_remaining", "in_flight",
                      "captured_digests", "consecutive_failures"):
            self.assertEqual(again[field], snap[field], field)
        # The pre-checkpoint in-flight request can still be recorded.
        restored.record_response(PRODUCT, status=200, key="in-flight-2")
        self.assertEqual(restored.snapshot()["successes"]["product_detail"], 1)

    def test_restore_rearms_waits_never_shortens(self):
        regulator, clock = make()
        regulator.acquire(CATALOG)
        regulator.record_response(CATALOG, status=429,
                                  headers={"Retry-After": "60"})
        snap = regulator.snapshot()
        clock.advance(mono=30, wall=30)  # time passes before restore
        restored, _ = make(clock)
        restored.restore(snap)
        # The remaining 60s was re-armed at restore: +30 is still blocked.
        clock.advance(mono=30, wall=30)
        self.assertFalse(restored.can_request())
        clock.advance(mono=31, wall=31)
        self.assertTrue(restored.can_request())

    def test_restore_rejects_unknown_version_and_incoherence(self):
        regulator, clock = make()
        cycle(regulator, clock, status=200)
        snap = regulator.snapshot()
        variants = []
        wrong = dict(snap); wrong["version"] = 99; variants.append(wrong)
        wrong = dict(snap); wrong["schema"] = "other"; variants.append(wrong)
        wrong = dict(snap); wrong["surprise"] = 1; variants.append(wrong)
        wrong = json.loads(json.dumps(snap))
        wrong["issued"]["catalog_page"] += 1; variants.append(wrong)
        wrong = json.loads(json.dumps(snap))
        wrong["provider_effective_remaining"] = 5; variants.append(wrong)
        wrong = json.loads(json.dumps(snap))
        wrong["latched_stop"] = "http-401"
        wrong["breaker_state"] = "half-open"
        wrong["probe_in_flight"] = True
        variants.append(wrong)
        wrong = json.loads(json.dumps(snap))
        wrong["config"]["max_concurrency"] = 9; variants.append(wrong)
        wrong = json.loads(json.dumps(snap))
        wrong["breaker_state"] = ["open"]; variants.append(wrong)
        for variant in variants:
            with self.subTest(), self.assertRaises(ValueError):
                regulator.restore(variant)
        # Failed restores are atomic: the original state still works.
        self.assertTrue(regulator.can_request())
        self.assertEqual(regulator.snapshot()["issued"], snap["issued"])

    def test_restore_rejects_previous_snapshot_version(self):
        # R-N-02 (#799 residual 2): the snapshot schema gained the
        # adaptive-concurrency fields after v1 checkpoints existed under
        # VERSION=1. VERSION is now 2, so a v1 snapshot -- with or
        # without the new fields -- is rejected explicitly by version.
        self.assertEqual(VERSION, 2)
        regulator, clock = make()
        cycle(regulator, clock, status=200)
        snap = regulator.snapshot()
        self.assertEqual(snap["version"], 2)
        previous = json.loads(json.dumps(snap))
        previous["version"] = 1
        with self.assertRaises(ValueError):
            regulator.restore(previous)
        with self.assertRaises(ValueError):
            AdaptiveRateRegulator.from_snapshot(
                previous, monotonic_clock=clock.monotonic,
                wall_clock=clock.wall_clock, rng=lambda: 0.5)
        # The pre-concurrency v1 shape (no concurrency fields) too.
        legacy_shape = json.loads(json.dumps(snap))
        legacy_shape["version"] = 1
        del legacy_shape["concurrency_limit"]
        del legacy_shape["concurrency_success_streak"]
        with self.assertRaises(ValueError):
            regulator.restore(legacy_shape)
        # Failed restores are atomic.
        self.assertEqual(regulator.snapshot()["issued"], snap["issued"])

    def test_restore_rejects_config_mismatch(self):
        regulator, clock = make()
        snap = regulator.snapshot()
        other, _ = make(clock, max_concurrency=2)
        with self.assertRaises(ValueError):
            other.restore(snap)

    def test_latched_stop_survives_checkpoint(self):
        regulator, clock = make()
        record_one(regulator, status=403)
        restored = AdaptiveRateRegulator.from_snapshot(
            regulator.snapshot(), monotonic_clock=clock.monotonic,
            wall_clock=clock.wall_clock, rng=lambda: 0.5)
        self.assertEqual(restored.stop_reason(), StopReason.HTTP_403.value)
        clock.advance(mono=100000, wall=100000)
        self.assertFalse(restored.can_request())


class ClockEdgeTests(unittest.TestCase):
    def test_midnight_crossing_grants_no_new_allowance(self):
        regulator, clock = make()
        record_one(regulator, headers={
            "RateLimit-Limit": "5", "RateLimit-Remaining": "0",
            "RateLimit-Reset": "5000"})
        # Crossing the wall reset instant while monotonic time is frozen
        # grants nothing: both clocks must pass the reset.
        clock.wall += 5000
        self.assertFalse(regulator.can_request())
        self.assertEqual(regulator.stop_reason(),
                         StopReason.PROVIDER_BUDGET_EXHAUSTED.value)
        clock.advance(mono=5000)
        self.assertTrue(regulator.can_request())

    def test_wall_regression_grants_no_new_allowance(self):
        regulator, clock = make()
        record_one(regulator, headers={
            "RateLimit-Remaining": "0", "RateLimit-Reset": "100"})
        last_seen = regulator.snapshot()["last_wall_seen_seconds"]
        clock.wall -= 5000  # wall clock jumps backwards
        self.assertFalse(regulator.can_request())
        self.assertEqual(regulator.snapshot()["last_wall_seen_seconds"],
                         last_seen)
        clock.advance(mono=1000, wall=6000)  # both clocks pass legitimately
        self.assertTrue(regulator.can_request())


class AccountingAndDedupeTests(unittest.TestCase):
    def test_exact_accounting_per_kind_and_total(self):
        regulator, clock = make(max_concurrency=2)
        cycle(regulator, clock, kind=CATALOG, key="c1", status=200)
        cycle(regulator, clock, kind=PRODUCT, key="p1", status=404)
        cycle(regulator, clock, kind=CATALOG, key="c2", status=503)
        dup = regulator.acquire(CATALOG, "c1")
        self.assertFalse(dup.allowed)
        self.assertEqual(dup.reason, StopReason.DUPLICATE_CAPTURED.value)
        snap = regulator.snapshot()
        self.assertEqual(snap["issued"], {"catalog_page": 2, "product_detail": 1})
        self.assertEqual(snap["successes"],
                         {"catalog_page": 1, "product_detail": 0})
        self.assertEqual(snap["completed"],
                         {"catalog_page": 0, "product_detail": 1})
        self.assertEqual(snap["transient_failures"],
                         {"catalog_page": 1, "product_detail": 0})
        self.assertEqual(snap["duplicates_avoided"],
                         {"catalog_page": 1, "product_detail": 0})
        self.assertEqual(snap["denied"], {"catalog_page": 1, "product_detail": 0})
        obs = regulator.observability()
        self.assertEqual(obs["total_issued"], 3)
        self.assertEqual(obs["total_duplicates_avoided"], 1)

    def test_external_capture_hook_avoids_work_without_consuming_slot(self):
        captured = {"already-done"}
        regulator, _clock = make(captured=lambda key: key in captured)
        denied = regulator.acquire(CATALOG, "already-done")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, StopReason.DUPLICATE_CAPTURED.value)
        snap = regulator.snapshot()
        self.assertEqual(snap["issued"]["catalog_page"], 0)
        self.assertEqual(snap["duplicates_avoided"]["catalog_page"], 1)
        # No cadence slot was consumed: a fresh key grants immediately.
        self.assertTrue(regulator.acquire(CATALOG, "fresh").allowed)

    def test_failed_key_can_be_retried_success_marks_captured(self):
        regulator, clock = make()
        cycle(regulator, clock, key="retry-me", status=503)
        clock.advance(mono=100, wall=100)
        self.assertTrue(regulator.can_request(CATALOG, "retry-me"))
        cycle(regulator, clock, key="retry-me", status=200)
        clock.advance(mono=100, wall=100)
        denied = regulator.acquire(CATALOG, "retry-me")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, StopReason.DUPLICATE_CAPTURED.value)

    def test_in_flight_duplicate_is_avoided(self):
        regulator, clock = make(max_concurrency=2)
        self.assertTrue(regulator.acquire(CATALOG, "same").allowed)
        denied = regulator.acquire(CATALOG, "same")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, StopReason.DUPLICATE_CAPTURED.value)
        clock.advance(mono=15, wall=15)
        self.assertTrue(regulator.acquire(CATALOG, "other").allowed)
        regulator.record_response(CATALOG, status=200, key="other")
        denied = regulator.acquire(CATALOG, "same")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason, StopReason.DUPLICATE_CAPTURED.value)


class ValidationTests(unittest.TestCase):
    def test_invalid_inputs_fail_loudly(self):
        regulator, _ = make()
        with self.assertRaises(ValueError):
            regulator.acquire("unknown-kind")
        with self.assertRaises(ValueError):
            regulator.acquire(CATALOG, "")
        with self.assertRaises(ValueError):
            regulator.record_response(CATALOG, status=200)
        regulator.acquire(CATALOG)
        with self.assertRaises(ValueError):
            regulator.record_response(CATALOG, status=99)
        with self.assertRaises(ValueError):
            regulator.record_response(CATALOG, timeout=True, status=200)
        with self.assertRaises(TypeError):
            regulator.record_response(CATALOG, status=200,
                                      headers=[("Retry-After", "1")])
        with self.assertRaises(ValueError):
            config(max_concurrency=0)
        with self.assertRaises(ValueError):
            config(initial_interval_seconds=0.5)  # below conservative floor
        with self.assertRaises(ValueError):
            regulator.backoff_delay(-1)
        with self.assertRaises(ValueError):
            regulator.backoff_delay(1.5)

    def test_snapshot_is_sanitized_and_versioned(self):
        regulator, clock = make()
        secret_key = "https://provider.invalid/item/123?token=SUPERSECRET"
        cycle(regulator, clock, key=secret_key, status=200)
        encoded = json.dumps(regulator.snapshot())
        self.assertNotIn("SUPERSECRET", encoded)
        self.assertNotIn("provider.invalid", encoded)
        self.assertIn(SCHEMA, encoded)
        self.assertEqual(regulator.snapshot()["version"], VERSION)
        self.assertNotIn(secret_key, json.dumps(regulator.observability()))


if __name__ == "__main__":
    unittest.main()
