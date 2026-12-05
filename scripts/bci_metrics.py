#!/usr/bin/env python3
"""Summarize sanitized GitHub Actions run/job timings; runner time is not billed time."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys

FLAKY_FAILURES = frozenset({"failure", "timed_out", "startup_failure"})


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("timestamp must include timezone")
    return dt


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, ceil(fraction * len(ordered)) - 1)]


def _attempt_jobs(run):
    attempts = run.get("attempts")
    if attempts is None:
        jobs = run.get("jobs", [])
        attempt_number = run.get("run_attempt", 1)
        return [{"attempt": attempt_number, "jobs": jobs}]
    if not isinstance(attempts, list):
        raise ValueError("attempts must be an array")
    return attempts


def _cache_events(job):
    events = Counter()
    steps = job.get("steps", [])
    if not isinstance(steps, list):
        raise ValueError("job steps must be an array")
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("invalid job step")
        name = step.get("name", "")
        if not isinstance(name, str):
            raise ValueError("invalid job step name")
        name = name.lower()
        if step.get("conclusion") != "success":
            continue
        if "cache hit" in name:
            category = name.split("cache hit", 1)[0].replace("record ", "").strip()
            events[(category, "hit")] += 1
        elif "cache miss" in name:
            category = name.split("cache miss", 1)[0].replace("record ", "").strip()
            events[(category, "miss")] += 1
    return events


def summarize(runs):
    if not isinstance(runs, list):
        raise ValueError("expected an array of workflow runs")
    seen = set()
    outcomes = Counter()
    elapsed = []
    queue_seconds = []
    workflows = defaultdict(list)
    jobs_by_name = defaultdict(list)
    job_outcomes = Counter()
    cache = Counter()
    attempts_by_run = {}
    runner_seconds = 0
    billable_runner_minutes = 0
    measured_jobs = 0
    retryable_job_keys = set()
    flaky_job_keys = set()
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
        workflows[name].append(duration)
        if run.get("run_started_at"):
            queue = (timestamp(run["run_started_at"]) - timestamp(run["created_at"])).total_seconds()
            if queue < 0:
                raise ValueError("negative workflow queue time")
            queue_seconds.append(queue)

        attempt_results = defaultdict(list)
        attempts = _attempt_jobs(run)
        if not isinstance(attempts, list):
            raise ValueError("invalid attempt records")
        for attempt in attempts:
            if not isinstance(attempt, dict) or type(attempt.get("attempt")) is not int or attempt["attempt"] < 1:
                raise ValueError("invalid attempt number")
            rows = attempt.get("jobs")
            if not isinstance(rows, list):
                raise ValueError("attempt jobs must be an array")
            for job in rows:
                if not isinstance(job, dict):
                    raise ValueError("invalid job record")
                job_name = job.get("name")
                job_status = job.get("status")
                job_conclusion = job.get("conclusion")
                if not isinstance(job_name, str) or not job_name.strip():
                    raise ValueError("invalid job name")
                if not isinstance(job_status, str) or not job_status:
                    raise ValueError("invalid job status")
                if job_status == "completed":
                    if not isinstance(job_conclusion, str) or not job_conclusion:
                        raise ValueError("completed job missing conclusion")
                    job_outcomes[(job_name, job_conclusion)] += 1
                    attempt_results[job_name].append((attempt["attempt"], job_conclusion))
                    started, completed = job.get("started_at"), job.get("completed_at")
                    if job_conclusion != "skipped" and started and completed:
                        seconds = (timestamp(completed) - timestamp(started)).total_seconds()
                        if seconds < 0:
                            raise ValueError("negative job duration")
                        jobs_by_name[job_name].append(seconds)
                        runner_seconds += seconds
                        billable_runner_minutes += max(1, ceil(seconds / 60))
                        measured_jobs += 1
                for (category, state), count in _cache_events(job).items():
                    cache[(category, state)] += count

        for job_name, results in attempt_results.items():
            ordered = sorted(results)
            if len(ordered) > 1:
                retryable_job_keys.add((rid, job_name))
                if any(result in FLAKY_FAILURES for _, result in ordered[:-1]) and ordered[-1][1] == "success":
                    flaky_job_keys.add((rid, job_name))
        attempts_by_run[rid] = len(attempts)

    workflow_summary = []
    for name, values in sorted(workflows.items(), key=lambda item: (-sum(item[1]), item[0])):
        workflow_summary.append({
            "name": name,
            "completed": len(values),
            "elapsed_seconds_sum": sum(values),
            "elapsed_seconds_p50": median(values),
            "elapsed_seconds_p95": percentile(values, 0.95),
        })
    job_summary = [
        {"name": name, "completed": len(values), "duration_seconds_sum": sum(values),
         "duration_seconds_p50": median(values), "duration_seconds_p95": percentile(values, 0.95)}
        for name, values in sorted(jobs_by_name.items(), key=lambda item: (-sum(item[1]), item[0]))
    ]
    cache_names = sorted({category for category, _ in cache})
    cache_summary = {
        name: {"hits": cache[(name, "hit")], "misses": cache[(name, "miss")]}
        for name in cache_names
    }
    retries = len(retryable_job_keys)
    return {
        "runs": len(runs),
        "completed": len(elapsed),
        "outcomes": dict(sorted(outcomes.items())),
        "elapsed_seconds_sum": sum(elapsed),
        "elapsed_seconds_median": median(elapsed) if elapsed else None,
        "elapsed_seconds_p50": median(elapsed) if elapsed else None,
        "elapsed_seconds_p95": percentile(elapsed, 0.95),
        "queue_seconds_p50": median(queue_seconds) if queue_seconds else None,
        "queue_seconds_p95": percentile(queue_seconds, 0.95),
        "runner_seconds_sum": runner_seconds if measured_jobs else None,
        "runner_minutes_sum": runner_seconds / 60 if measured_jobs else None,
        "billable_runner_minutes_estimate": billable_runner_minutes if measured_jobs else None,
        "jobs_measured": measured_jobs,
        "job_outcomes": {
            f"{name}:{result}": count
            for (name, result), count in sorted(job_outcomes.items())
        },
        "jobs": job_summary,
        "cache": cache_summary,
        "retries": retries,
        "flaky_jobs": len(flaky_job_keys),
        "flaky_rate": len(flaky_job_keys) / retries if retries else None,
        "attempts_by_run": attempts_by_run,
        "workflows": workflow_summary,
        "metric_notes": {
            "elapsed": "created_at to updated_at; includes queue and orchestration overhead",
            "queue": "run_started_at minus created_at; workflow-level queue only",
            "runner_time": "sum of job started_at to completed_at; raw allocation estimate, not billed-minute rounding",
            "billable_runner_minutes_estimate": "sum ceil(job_seconds/60) per measured job attempt; excludes plan allowances and is not the billing ledger",
            "cache": "derived from explicit BCI_CACHE hit/miss step names; absent means not measured",
            "flakiness": "same workflow run/job failed in an earlier attempt then succeeded; needs per-attempt job data",
        },
    }


def load_runs(payload, sample):
    if isinstance(payload, list) and sample is None:
        return payload
    if not isinstance(payload, dict):
        raise ValueError("expected REST response, run array or baseline object")
    if sample is not None:
        return payload["samples"][sample]
    if "runs" in payload:
        return payload["runs"]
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
