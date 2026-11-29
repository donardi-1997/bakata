"""Offline demand and supply signals; descriptive evidence, never sales forecasts."""
import argparse
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from fractions import Fraction
import json
import sys

from .references import ref

VERSION = "demand-trends-v1"
BPS = 10000
MAX_COUNT = 10**9
MAX_INPUT = 262144
METRICS = ("search-share", "listing-view-share", "placed-order-rate", "active-offer-share")
DEMAND_METRICS = METRICS[:3]


def fields(value, names):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError("Unexpected or missing trend fields")


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid bounded integer")


def day(value):
    if not isinstance(value, str):
        raise ValueError("Expected ISO date")
    result = date.fromisoformat(value)
    if result.isoformat() != value or not 2000 <= result.year <= 2099:
        raise ValueError("Expected canonical bounded ISO date")
    return result


@dataclass(frozen=True, slots=True)
class Policy:
    min_week_denominator: int
    min_baseline_events: int
    change_threshold_bps: int
    min_sources: int
    max_lag_weeks: int

    def __post_init__(self):
        integer(self.min_week_denominator, 1, MAX_COUNT)
        integer(self.min_baseline_events, 1, 4*MAX_COUNT)
        integer(self.change_threshold_bps, 1, BPS)
        integer(self.min_sources, 2, 20)
        integer(self.max_lag_weeks, 0, 4)


def window(raw, end, length):
    if not isinstance(raw, list) or len(raw) != length:
        raise ValueError("Complete aligned weekly window required")
    out = []
    for i, row in enumerate(raw):
        fields(row, ("week_start", "numerator", "denominator", "complete", "evidence_ref"))
        start = day(row["week_start"])
        if start != end - timedelta(weeks=length-i) or start.weekday() != 0:
            raise ValueError("Missing, duplicate or misaligned week")
        ref(row["evidence_ref"])
        if type(row["complete"]) is not bool:
            raise ValueError("Explicit completeness required")
        n, d = row["numerator"], row["denominator"]
        if n is None or d is None:
            if n is not None or d is not None or row["complete"]:
                raise ValueError("Unknown counts require incomplete week")
        else:
            integer(d, 0, MAX_COUNT)
            integer(n, 0, d)
        out.append(row.copy())
    return out


def rate(rows, policy):
    if any(not r["complete"] or r["denominator"] < policy.min_week_denominator for r in rows):
        return None
    # Aggregate within a single consistent source/window, not across sources.
    return Fraction(sum(r["numerator"] for r in rows), sum(r["denominator"] for r in rows))


def rational(value):
    return None if value is None else {"numerator": value.numerator, "denominator": value.denominator}


def compare(old, new, policy):
    a, b = rate(old, policy), rate(new, policy)
    if a is None or b is None:
        return {"direction": "insufficient-evidence", "reason": "incomplete-or-small-week",
                "baseline_rate": rational(a), "recent_rate": rational(b), "relative_change": None}
    if sum(r["numerator"] for r in old) < policy.min_baseline_events or a == 0:
        return {"direction": "insufficient-evidence", "reason": "small-or-zero-baseline",
                "baseline_rate": rational(a), "recent_rate": rational(b), "relative_change": None}
    delta = (b-a)/a
    threshold = Fraction(policy.change_threshold_bps, BPS)
    direction = "rising" if delta >= threshold else "falling" if delta <= -threshold else "stable"
    return {"direction": direction, "reason": None, "baseline_rate": rational(a),
            "recent_rate": rational(b), "relative_change": rational(delta)}


def series(raw, end, policy):
    fields(raw, ("source_ref", "metric", "definition_ref", "scope_ref", "weeks", "prior_year_weeks"))
    for key in ("source_ref", "definition_ref", "scope_ref"):
        ref(raw[key])
    if raw["metric"] not in METRICS:
        raise ValueError("Unsupported signal metric")
    recent = window(raw["weeks"], end, 8)
    prior = None if raw["prior_year_weeks"] is None else window(raw["prior_year_weeks"], end-timedelta(weeks=52), 4)
    return {**{k: raw[k] for k in ("source_ref", "metric", "definition_ref", "scope_ref")},
            "weeks": recent, "prior_year_weeks": prior,
            "trend": compare(recent[:4], recent[4:], policy),
            "year_lag_comparison": None if prior is None else compare(prior, recent[4:], policy)}


def group(rows, policy):
    counts = {name: sum(r["trend"]["direction"] == name for r in rows)
              for name in ("rising", "falling", "stable", "insufficient-evidence")}
    usable = len(rows)-counts["insufficient-evidence"]
    if counts["rising"] and counts["falling"]:
        status = "mixed"
    elif usable < policy.min_sources:
        status = "insufficient-evidence"
    elif counts["rising"] >= policy.min_sources and not counts["stable"]:
        status = "corroborated-rising"
    elif counts["falling"] >= policy.min_sources and not counts["stable"]:
        status = "corroborated-falling"
    elif counts["stable"] == usable:
        status = "corroborated-stable"
    else:
        status = "mixed"
    return {"status": status, "counts": counts, "usable_sources": usable,
            "source_refs": sorted(r["source_ref"] for r in rows)}


def report(data):
    fields(data, ("product_ref", "policy_ref", "as_of", "window_end", "policy", "series"))
    ref(data["product_ref"])
    ref(data["policy_ref"])
    as_of, end = day(data["as_of"]), day(data["window_end"])
    fields(data["policy"], Policy.__dataclass_fields__)
    policy = Policy(**data["policy"])
    latest = as_of-timedelta(days=as_of.weekday())
    if end.weekday() != 0 or not latest-timedelta(weeks=policy.max_lag_weeks) <= end <= latest:
        raise ValueError("Future, stale or unaligned window")
    raw = data["series"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 80:
        raise ValueError("Expected 1–80 source/metric series")
    rows = [series(x, end, policy) for x in raw]
    if len({(r["source_ref"], r["metric"]) for r in rows}) != len(rows):
        raise ValueError("One series per source and metric")
    groups = {}
    for metric in METRICS:
        subset = [r for r in rows if r["metric"] == metric]
        if not subset:
            continue
        if len(subset) > 20 or len({(r["definition_ref"], r["scope_ref"]) for r in subset}) != 1:
            raise ValueError("Require common metric definition and scope")
        groups[metric] = group(subset, policy)
    return {"version": VERSION, "product_ref": data["product_ref"], "policy_ref": data["policy_ref"],
            "as_of": as_of.isoformat(), "window_end": end.isoformat(), "policy": asdict(policy),
            "demand_signals": {k: groups[k] for k in DEMAND_METRICS if k in groups},
            "supply_signals": {k: groups[k] for k in ("active-offer-share",) if k in groups},
            "series": sorted(rows, key=lambda r: (r["metric"], r["source_ref"])),
            "seasonality_established": False, "sales_forecast_validated": False,
            "market_saturation_established": False, "evidence_authenticated": False,
            "score_updated": False, "spend_authorized": False, "woo_mutation": False}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate input key")
        result[key] = value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT+1)
        if not 0 < len(raw) <= MAX_INPUT:
            raise ValueError("Invalid input size")
        result = report(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object))
    except (ValueError, TypeError, RecursionError, OverflowError):
        parser.exit(1, "Demand analysis blocked: review input contract privately.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
