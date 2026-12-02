#!/usr/bin/env python3
"""Summarize GitHub Actions run elapsed time, NOT billed runner minutes."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
from statistics import median
import sys


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("timestamp must include timezone")
    return dt


def summarize(runs):
    if not isinstance(runs, list):
        raise ValueError("expected an array of workflow runs")
    seen = set()
    outcomes = Counter()
    elapsed = []
    groups = defaultdict(list)
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("invalid run record")
        rid = run["id"]
        if type(rid) is not int or rid <= 0 or rid in seen:
            raise ValueError("invalid or duplicate run ID")
        seen.add(rid)
        name = run["name"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("invalid workflow name")
        status = run["status"]
        if not isinstance(status, str) or not status:
            raise ValueError("invalid run status")
        if status != "completed":
            outcomes["not_completed"] += 1
            continue
        conclusion = run["conclusion"]
        if not isinstance(conclusion, str) or not conclusion or conclusion == "not_completed":
            raise ValueError("completed run missing valid conclusion")
        duration = (timestamp(run["updated_at"]) - timestamp(run["created_at"])).total_seconds()
        if duration < 0:
            raise ValueError("negative elapsed time")
        outcomes[conclusion] += 1
        elapsed.append(duration)
        groups[name].append(duration)
    return {
        "runs": len(runs),
        "completed": len(elapsed),
        "outcomes": dict(sorted(outcomes.items())),
        "elapsed_seconds_sum": sum(elapsed),
        "elapsed_seconds_median": median(elapsed) if elapsed else None,
        "workflows": [
            {"name": name, "completed": len(values), "elapsed_seconds_sum": sum(values),
             "elapsed_seconds_median": median(values)}
            for name, values in sorted(groups.items(), key=lambda item: (-sum(item[1]), item[0]))
        ],
        "metric": "created_at to updated_at elapsed; not billed runner time",
    }


def load_runs(payload, sample):
    if isinstance(payload, list) and sample is None:
        return payload
    if not isinstance(payload, dict):
        raise ValueError("expected REST response, run array or baseline object")
    if sample is not None:
        return payload["samples"][sample]
    return payload["workflow_runs"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--sample")
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        result = summarize(load_runs(payload, args.sample))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"BCI metrics input rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
