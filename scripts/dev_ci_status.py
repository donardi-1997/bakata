#!/usr/bin/env python3
"""Cached snapshot of recent GitHub Actions runs.

Agents often poll `gh run list` several times per task. This command reuses a
short-lived local snapshot (default 60 s) unless --refresh is requested, which
reduces API calls and repeated context without hiding new runs for long.
Read-only: it never dispatches or cancels workflows.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

import dev_common as common

CACHE = common.cache_root() / "ci-status.json"
TTL = 60
FIELDS = ("databaseId,workflowName,headBranch,headSha,status,conclusion,"
          "createdAt,updatedAt,url")


def fetch(limit=15, runner=None):
    runner = runner or common.run_capture
    result = runner(["gh", "run", "list", "--limit", str(limit), "--json", FIELDS],
                    timeout=60)
    if result["returncode"] != 0:
        raise RuntimeError(result["stderr"] or "gh run list failed")
    payload = json.loads(result["stdout"])
    if not isinstance(payload, list):
        raise ValueError("gh run list returned an invalid payload")
    return payload


def load(cache_path=CACHE, ttl=TTL, now=None, fetcher=None, limit=15):
    now = time.time() if now is None else now
    path = Path(cache_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(payload, dict)
                and isinstance(payload.get("runs"), list)
                and now - float(payload.get("fetched_at", 0)) < ttl):
            return {**payload, "cached": True}
    except (OSError, ValueError, TypeError):
        pass
    runs = (fetcher or fetch)(limit=limit)
    payload = {"fetched_at": now, "runs": runs}
    common.write_json(path, payload)
    return {**payload, "cached": False}


def summarize(runs):
    rows = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        rows.append({
            "id": run.get("databaseId"),
            "workflow": run.get("workflowName"),
            "branch": run.get("headBranch"),
            "sha": (run.get("headSha") or "")[:8],
            "status": run.get("status"),
            "conclusion": run.get("conclusion"),
            "updated": run.get("updatedAt"),
            "url": run.get("url"),
        })
    return rows


def render(payload, branch=None):
    rows = summarize(payload.get("runs", []))
    if branch:
        rows = [row for row in rows if row["branch"] == branch]
    fetched = time.strftime("%H:%M:%S", time.localtime(payload.get("fetched_at", 0)))
    lines = [f"CI status ({'cache' if payload.get('cached') else 'fresh'}, fetched {fetched})"]
    for row in rows:
        lines.append(f"  #{row['id']} {row['workflow'] or '?':<22} {row['branch'] or '?':<34} "
                     f"{row['sha']} {row['status']:<10} {row['conclusion'] or ''}")
    if not rows:
        lines.append("  no runs")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--ttl", type=float, default=TTL)
    parser.add_argument("--refresh", action="store_true", help="ignore the cached snapshot")
    parser.add_argument("--branch", help="only show runs for this branch")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--cache", type=Path, default=CACHE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if args.refresh and args.cache.exists():
            args.cache.unlink()
        payload = load(args.cache, ttl=args.ttl, limit=max(1, args.limit))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"CI status failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({**payload, "summary": summarize(payload["runs"])},
                         indent=2, sort_keys=True))
    else:
        print(render(payload, args.branch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
