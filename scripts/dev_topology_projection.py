#!/usr/bin/env python3
"""Project Full CI topology options from measured ci-audit data.

Reads a run through gh (or a saved ci-audit JSON), partitions the measured
"Browser QA" steps of the lanes that an option would split, and repeats each
new job's fixed overhead conservatively. It never edits workflows or the
required job inventory.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import dev_ci_audit
import dev_common as common

OPTIONS = ("A", "B", "C")
BROWSER_MARKER = "Browser QA"


def job_seconds(job):
    if isinstance(job.get("seconds"), (int, float)):
        return float(job["seconds"])
    steps = [step.get("seconds") for step in job.get("steps", [])
             if isinstance(step, dict) and isinstance(step.get("seconds"), (int, float))]
    return float(sum(steps))


def browser_steps(job):
    return [
        step for step in job.get("steps", [])
        if isinstance(step, dict) and (step.get("name") or "").startswith(BROWSER_MARKER)
        and isinstance(step.get("seconds"), (int, float))
    ]


def split_job(job, groups):
    """Partition a job's measured browser steps into named projected jobs.

    Fixed overhead (everything that is not a browser test step) is repeated for
    every new job, which is deliberately conservative.
    """
    tests = browser_steps(job)
    if not tests:
        raise ValueError(f"job {job.get('name')} has no measured {BROWSER_MARKER} steps")
    overhead = job_seconds(job) - sum(float(step["seconds"]) for step in tests)
    projected = []
    for name, predicate in groups.items():
        selected = [step for step in tests if predicate(step)]
        projected.append({
            "name": name,
            "seconds": round(overhead + sum(float(step["seconds"]) for step in selected), 1),
            "overhead": round(overhead, 1),
            "tests": [step["name"] for step in selected],
        })
    return projected


def _find(run, name):
    for job in run.get("jobs", []):
        if job.get("name") == name:
            return job
    raise ValueError(f"run has no {name} job")


def project(run, option):
    if option not in OPTIONS:
        raise ValueError("option must be one of " + ", ".join(OPTIONS))
    if not isinstance(run, dict) or not isinstance(run.get("jobs"), list):
        raise ValueError("invalid run payload")
    current = [
        {"name": job["name"], "seconds": round(job_seconds(job), 1)}
        for job in run["jobs"] if job.get("conclusion") != "skipped"
    ]
    if not current:
        raise ValueError("run has no completed jobs")
    jobs = list(current)
    changes = []
    if option in {"B", "C"}:
        commerce = _find(run, "browser_commerce")
        replacements = split_job(commerce, {
            "browser_commerce": lambda step: not any(
                marker in step["name"].lower() for marker in ("funnel", "order")),
            "browser_funnel": lambda step: any(
                marker in step["name"].lower() for marker in ("funnel", "order")),
        })
        jobs = [job for job in jobs if job["name"] != "browser_commerce"] + replacements
        changes.append({"split": "browser_commerce", "into": replacements})
    if option == "C":
        account = _find(run, "browser_product_account")
        replacements = split_job(account, {
            "browser_shop_product": lambda step: "account" not in step["name"].lower(),
            "browser_account": lambda step: "account" in step["name"].lower(),
        })
        jobs = [job for job in jobs if job["name"] != "browser_product_account"] + replacements
        changes.append({"split": "browser_product_account", "into": replacements})
    current_max = max(job["seconds"] for job in current)
    current_total = round(sum(job["seconds"] for job in current), 1)
    projected_max = max(job["seconds"] for job in jobs)
    projected_total = round(sum(job["seconds"] for job in jobs), 1)
    return {
        "option": option,
        "lane_count": len(jobs),
        "critical_seconds": projected_max,
        "total_seconds": projected_total,
        "delta_critical": round(projected_max - current_max, 1),
        "delta_total": round(projected_total - current_total, 1),
        "baseline_critical": current_max,
        "baseline_total": current_total,
        "jobs": sorted(jobs, key=lambda job: -job["seconds"]),
        "changes": changes,
    }


def render(run, projections):
    lines = [
        f"Full CI topology projection for run {run.get('id')} "
        f"(sha {(run.get('sha') or '')[:8]}, success={run.get('conclusion')})",
        "",
        f"{'option':<7} {'lanes':>5} {'critical':>10} {'delta':>9} {'total':>10} {'delta':>9}",
    ]
    for row in projections:
        lines.append(
            f"{row['option']:<7} {row['lane_count']:>5} {row['critical_seconds']:>9.1f}s "
            f"{row['delta_critical']:>+8.1f}s {row['total_seconds']:>9.1f}s "
            f"{row['delta_total']:>+8.1f}s"
        )
    lines += ["", "A = V2 unchanged; B = split browser_commerce; "
                  "C = B + split browser_product_account."]
    lines.append("Fixed per-job overhead is repeated for every new job (conservative).")
    return "\n".join(lines)


def load_run(run_id=None, input_path=None):
    if run_id is not None:
        return dev_ci_audit.fetch_run(run_id)
    if input_path is not None:
        payload = json.loads(Path(input_path).read_text(encoding="utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("current"), dict):
            return payload["current"]
        return payload
    raise ValueError("provide --run <id> or --input <ci-audit.json>")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=int, help="GitHub Actions run ID")
    parser.add_argument("--input", type=Path, help="saved ci-audit JSON")
    parser.add_argument("--option", action="append", choices=OPTIONS)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        run = load_run(args.run, args.input)
        options = args.option or list(OPTIONS)
        projections = [project(run, option) for option in options]
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"topology projection failed: {exc}", file=sys.stderr)
        return 1
    payload = {"run": run, "projections": projections}
    if args.output:
        common.write_json(args.output, payload)
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(render(run, projections))
    return 0


if __name__ == "__main__":
    sys.exit(main())
