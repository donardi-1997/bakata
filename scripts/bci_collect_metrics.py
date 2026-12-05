#!/usr/bin/env python3
"""Read-only GitHub Actions timing collector; output excludes actors, logs and tokens."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
SHA = re.compile(r"[0-9a-f]{40}")
MAX_PAGES = 100


def normalize_run(run, attempts):
    if not isinstance(run, dict) or not isinstance(attempts, list):
        raise ValueError("invalid GitHub run response")
    run_id = run.get("id")
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("invalid workflow run ID")
    name = run.get("name")
    status = run.get("status")
    head_sha = run.get("head_sha")
    if (not isinstance(name, str) or not name or not isinstance(status, str) or not status
            or not isinstance(head_sha, str) or not SHA.fullmatch(head_sha)):
        raise ValueError("invalid workflow run identity")
    sanitized_attempts = []
    for attempt in attempts:
        if not isinstance(attempt, dict):
            raise ValueError("invalid attempt response")
        number = attempt.get("attempt")
        rows = attempt.get("jobs")
        if type(number) is not int or number < 1 or not isinstance(rows, list):
            raise ValueError("invalid attempt jobs")
        if number in {row["attempt"] for row in sanitized_attempts}:
            raise ValueError("duplicate attempt number")
        sanitized_jobs = []
        for job in rows:
            if not isinstance(job, dict):
                raise ValueError("invalid job response")
            steps = job.get("steps", [])
            if not isinstance(steps, list):
                raise ValueError("invalid job steps")
            if any(not isinstance(step, dict) for step in steps):
                raise ValueError("invalid step record")
            sanitized_jobs.append({
                "name": job.get("name"),
                "status": job.get("status"),
                "conclusion": job.get("conclusion"),
                "started_at": job.get("started_at"),
                "completed_at": job.get("completed_at"),
                "steps": [{"name": step.get("name"), "conclusion": step.get("conclusion")}
                          for step in steps],
            })
        sanitized_attempts.append({"attempt": number, "jobs": sanitized_jobs})
    return {
        "id": run_id,
        "name": name,
        "head_sha": head_sha,
        "status": status,
        "conclusion": run.get("conclusion"),
        "created_at": run.get("created_at"),
        "run_started_at": run.get("run_started_at"),
        "updated_at": run.get("updated_at"),
        "run_attempt": run.get("run_attempt", 1),
        "attempts": sanitized_attempts,
    }


def gh_json(endpoint):
    result = subprocess.run(
        ["gh", "api", endpoint],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", timeout=120,
    )
    return json.loads(result.stdout)


def attempt_jobs(repo, run_id, attempt):
    jobs = []
    for page in range(1, MAX_PAGES + 1):
        response = gh_json(
            f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
            f"?per_page=100&page={page}"
        )
        rows = response.get("jobs")
        if not isinstance(rows, list):
            raise ValueError("GitHub response missing jobs")
        jobs.extend(rows)
        if len(rows) < 100:
            return {"attempt": attempt, "jobs": jobs}
    raise ValueError("GitHub job pagination exceeded safety limit")


def collect(repo, run_ids):
    if not isinstance(repo, str) or not REPO.fullmatch(repo):
        raise ValueError("invalid repository")
    if not run_ids or len(set(run_ids)) != len(run_ids):
        raise ValueError("run IDs must be nonempty and unique")
    result = []
    for raw_id in run_ids:
        if not isinstance(raw_id, str) or not RUN_ID.fullmatch(raw_id):
            raise ValueError("invalid run ID")
        run = gh_json(f"repos/{repo}/actions/runs/{raw_id}")
        total_attempts = run.get("run_attempt", 1)
        if type(total_attempts) is not int or not 1 <= total_attempts <= 100:
            raise ValueError("invalid workflow attempt count")
        attempts = [attempt_jobs(repo, int(raw_id), number)
                    for number in range(1, total_attempts + 1)]
        result.append(normalize_run(run, attempts))
    return {
        "repository": repo,
        "source": "GitHub Actions REST API; sanitized timings, outcomes and cache marker steps",
        "runs": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_ids", nargs="+")
    parser.add_argument("--repo", default="donardi-1997/bakata")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = collect(args.repo, args.run_ids)
        rendered = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, TypeError) as exc:
        print(f"BCI metrics collection failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
