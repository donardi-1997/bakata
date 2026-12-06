#!/usr/bin/env python3
"""Compare parallel and serial Full CI phases from one sanitized control run."""
import argparse
from datetime import datetime
import json
from math import ceil
from pathlib import Path
import re
import sys

PARALLEL_LANES = (
    "offline_contracts", "backup_restore", "intelligence_runtime", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce", "browser_product_account",
)
SERIAL_LANES = tuple("serial_" + name for name in PARALLEL_LANES)
PARALLEL_JOBS = set(PARALLEL_LANES) | {"checks"}
SERIAL_JOBS = set(SERIAL_LANES) | {"serial_control_gate"}
SHA = re.compile(r"[0-9a-f]{40}")


def _time(value):
    if not isinstance(value, str):
        raise ValueError("control job timestamp is missing")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("control timestamp must include timezone")
    return parsed


def _duration(job):
    started = _time(job.get("started_at"))
    completed = _time(job.get("completed_at"))
    seconds = (completed - started).total_seconds()
    if seconds < 0:
        raise ValueError("control job has a negative duration")
    return seconds


def _cache_markers(jobs):
    counts = {}
    for job in jobs:
        for step in job.get("steps", []):
            if not isinstance(step, dict) or step.get("conclusion") != "success":
                continue
            name = step.get("name", "")
            if not isinstance(name, str):
                continue
            lowered = name.lower()
            for marker, outcome in (("cache hit", "hits"), ("cache miss", "misses")):
                if marker in lowered:
                    category = lowered.split(marker, 1)[0].replace("record ", "").strip()
                    counts.setdefault(category, {"hits": 0, "misses": 0})[outcome] += 1
    return {name: counts[name] for name in sorted(counts)}


def _phase(lane_names, gate_name, jobs):
    lane_jobs = [jobs[name] for name in lane_names]
    gate = jobs[gate_name]
    start = min(_time(job["started_at"]) for job in lane_jobs)
    end = _time(gate["completed_at"])
    seconds = (end - start).total_seconds()
    if seconds < 0:
        raise ValueError(f"{gate_name} completed before its phase began")
    durations = {name: _duration(jobs[name]) for name in lane_names}
    runner_seconds = sum(durations.values())
    return {
        "elapsed_seconds": seconds,
        "runner_seconds": runner_seconds,
        "runner_minutes": runner_seconds / 60,
        "rounded_runner_minutes_estimate": sum(max(1, ceil(value / 60)) for value in durations.values()),
        "lane_seconds": durations,
        "cache": _cache_markers(lane_jobs),
    }


def compare(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
        raise ValueError("expected sanitized workflow run data")
    if len(payload["runs"]) != 1:
        raise ValueError("controlled comparison requires exactly one workflow run")
    run = payload["runs"][0]
    if (
        not isinstance(run, dict)
        or run.get("status") != "completed"
        or run.get("conclusion") != "success"
        or not isinstance(run.get("head_sha"), str)
        or not SHA.fullmatch(run["head_sha"])
    ):
        raise ValueError("controlled comparison requires one successful run with a valid SHA")
    attempts = run.get("attempts")
    if not isinstance(attempts, list) or len(attempts) != 1:
        raise ValueError("controlled comparison cannot estimate reliability after retries")
    rows = attempts[0].get("jobs") if isinstance(attempts[0], dict) else None
    if not isinstance(rows, list):
        raise ValueError("controlled run is missing job records")
    jobs = {}
    for job in rows:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            raise ValueError("invalid control job record")
        if job["name"] in jobs:
            raise ValueError("duplicate control job record")
        if job.get("status") != "completed" or job.get("conclusion") != "success":
            raise ValueError("all parallel and serial control jobs must succeed")
        jobs[job["name"]] = job
    expected = PARALLEL_JOBS | SERIAL_JOBS
    if set(jobs) != expected:
        raise ValueError("control run must contain exactly both eight-lane phases and their gates")

    for index, serial_name in enumerate(SERIAL_LANES):
        predecessor = "checks" if index == 0 else SERIAL_LANES[index - 1]
        if _time(jobs[serial_name]["started_at"]) < _time(jobs[predecessor]["completed_at"]):
            raise ValueError(f"serial control dependency overlapped: {serial_name}")
    if _time(jobs["checks"]["started_at"]) < max(
        _time(jobs[name]["completed_at"]) for name in PARALLEL_LANES
    ):
        raise ValueError("parallel checks gate started before all eight lanes completed")
    if _time(jobs["serial_control_gate"]["started_at"]) < max(
        _time(jobs[name]["completed_at"]) for name in SERIAL_LANES
    ):
        raise ValueError("serial gate started before all eight serial lanes completed")

    parallel = _phase(PARALLEL_LANES, "checks", jobs)
    serial = _phase(SERIAL_LANES, "serial_control_gate", jobs)
    created = _time(run.get("created_at"))
    updated = _time(run.get("updated_at"))
    run_started = _time(run.get("run_started_at"))
    return {
        "run_id": run["id"],
        "head_sha": run["head_sha"],
        "attempt": attempts[0]["attempt"],
        "sample_size": 1,
        "workflow_elapsed_seconds_including_both_phases": (updated - created).total_seconds(),
        "workflow_queue_seconds": (run_started - created).total_seconds(),
        "parallel": parallel,
        "serial": serial,
        "serial_minus_parallel_elapsed_seconds": serial["elapsed_seconds"] - parallel["elapsed_seconds"],
        "serial_to_parallel_elapsed_ratio": (
            serial["elapsed_seconds"] / parallel["elapsed_seconds"]
            if parallel["elapsed_seconds"] else None
        ),
        "serial_minus_parallel_runner_seconds": serial["runner_seconds"] - parallel["runner_seconds"],
        "flaky_rate": None,
        "notes": [
            "Both phases ran from this exact SHA and the contract checks identical lane steps/configuration.",
            "Serial phase starts after the parallel phase; shared external caches may be warmer during serial replay.",
            "Runner-minute figures are measured job durations and per-job rounding estimates, not billing records.",
            "One paired run is descriptive only; flakiness and population p50/p95 are not estimated.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        report = compare(payload)
        rendered = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
    except (OSError, json.JSONDecodeError, TypeError, ValueError, KeyError) as exc:
        print(f"BCI controlled comparison rejected: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
