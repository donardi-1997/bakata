#!/usr/bin/env python3
"""Measure and compare GitHub Actions run timings without changing CI.

Reads runs through the authenticated gh CLI and prints per-job durations, the
critical path and optional deltas against a baseline run. All data is
read-only; this tool never dispatches or cancels a workflow.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

import dev_common as common


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def duration_seconds(start, end):
    first, second = parse_time(start), parse_time(end)
    if first is None or second is None:
        return None
    return round((second - first).total_seconds(), 1)


def parse_run(payload):
    if not isinstance(payload, dict):
        raise ValueError("invalid gh run payload")
    jobs = []
    for job in payload.get("jobs") or []:
        if not isinstance(job, dict) or not isinstance(job.get("name"), str):
            continue
        steps = []
        for step in job.get("steps") or []:
            if not isinstance(step, dict):
                continue
            steps.append({
                "name": step.get("name"),
                "conclusion": step.get("conclusion"),
                "seconds": None if step.get("conclusion") == "skipped" else duration_seconds(
                    step.get("startedAt"), step.get("completedAt")),
            })
        jobs.append({
            "name": job["name"],
            "conclusion": job.get("conclusion"),
            "started": job.get("startedAt"),
            "completed": job.get("completedAt"),
            "seconds": None if job.get("conclusion") == "skipped" else duration_seconds(
                job.get("startedAt"), job.get("completedAt")),
            "steps": steps,
        })
    return {
        "id": payload.get("databaseId"),
        "workflow": payload.get("workflowName"),
        "sha": payload.get("headSha"),
        "conclusion": payload.get("conclusion"),
        "created": payload.get("createdAt"),
        "updated": payload.get("updatedAt"),
        "wall_seconds": duration_seconds(payload.get("createdAt"), payload.get("updatedAt")),
        "jobs": jobs,
    }


def critical_path(run):
    jobs = [job for job in run["jobs"] if job["seconds"] is not None]
    return max(jobs, key=lambda job: job["seconds"]) if jobs else None


def compare(baseline, current):
    before = {job["name"]: job["seconds"] for job in baseline["jobs"]}
    rows = []
    for job in current["jobs"]:
        if job["seconds"] is None or before.get(job["name"]) is None:
            continue
        rows.append({
            "name": job["name"],
            "before": before[job["name"]],
            "after": job["seconds"],
            "delta": round(job["seconds"] - before[job["name"]], 1),
        })
    return sorted(rows, key=lambda row: row["delta"])


def fetch_run(run_id):
    result = common.run_capture(
        ["gh", "run", "view", str(run_id), "--json",
         "databaseId,workflowName,headSha,conclusion,createdAt,updatedAt,jobs"],
        timeout=120,
    )
    if result["returncode"] != 0:
        raise RuntimeError(result["stderr"] or "gh run view failed")
    return parse_run(json.loads(result["stdout"]))


def render(run, rows=None, steps=False):
    lines = [
        f"{run['workflow'] or 'workflow'} #{run['id']} {run['conclusion']} "
        f"sha={run['sha']} wall={run['wall_seconds']}s"
    ]
    ordered = sorted(run["jobs"], key=lambda job: -(job["seconds"] or 0))
    for job in ordered:
        lines.append(f"  {job['seconds'] or 0:>7.1f}s  {job['name']:<42} {job['conclusion']}")
    path = critical_path(run)
    if path:
        lines.append(f"Critical path: {path['name']} ({path['seconds']}s)")
    if steps and path:
        lines.append("")
        lines.append(f"Steps for {path['name']}:")
        for step in sorted(path["steps"], key=lambda item: -(item["seconds"] or 0)):
            lines.append(f"  {step['seconds'] or 0:>7.1f}s  {step['name']}")
    if rows:
        lines += ["", f"{'job':<42} {'before':>9} {'after':>9} {'delta':>9}"]
        for row in rows:
            lines.append(f"{row['name']:<42} {row['before']:>8.1f}s "
                         f"{row['after']:>8.1f}s {row['delta']:>+8.1f}s")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=int)
    parser.add_argument("--compare", type=int, metavar="BASELINE_RUN_ID")
    parser.add_argument("--steps", action="store_true", help="show steps of the critical job")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=Path, help="also write the JSON payload here")
    args = parser.parse_args(argv)
    try:
        current = fetch_run(args.run_id)
        baseline = fetch_run(args.compare) if args.compare else None
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"CI audit failed: {exc}", file=sys.stderr)
        return 1
    rows = compare(baseline, current) if baseline else None
    payload = {"current": current, "baseline": baseline, "comparison": rows}
    if args.output:
        common.write_json(args.output, payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render(current, rows, args.steps))
    return 0


if __name__ == "__main__":
    sys.exit(main())
