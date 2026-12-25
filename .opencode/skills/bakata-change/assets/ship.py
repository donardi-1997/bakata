#!/usr/bin/env python3
"""Take one open PR to main: CI green on its exact commit, merge that commit, Full CI green on the result.

Usage: python ship.py <PR> [--rerun-failed]      Merging needs the owner's authorization.
Stops at the first problem with exit 2 and names the failed jobs. It never retries by itself.
"""
import argparse
import json
import subprocess
import sys
import time


def stop(text):
    print("STOP: " + text)
    sys.exit(2)


def gh(*argv, tries=4):
    """JSON answer of gh. A failed query says nothing about the PR, so ask again a few times."""
    for attempt in range(tries):
        answer = subprocess.run(["gh", *argv], capture_output=True)
        if answer.returncode == 0:
            return json.loads(answer.stdout or b"null")
        time.sleep(5 * (attempt + 1))
    stop("gh does not answer: " + answer.stderr.decode("utf-8", "replace")[-300:])


def ci_run(sha, minutes=60):
    """Wait for the ci.yml run of exactly this commit; return its id once green."""
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        rows = [r for r in gh("run", "list", "--commit", sha, "--workflow", "ci.yml", "--json",
                              "databaseId,headSha,status,conclusion") if r["headSha"] == sha]
        if rows and rows[0]["status"] == "completed":
            run = str(rows[0]["databaseId"])
            if rows[0]["conclusion"] == "success":
                return run
            jobs = gh("run", "view", run, "--json", "jobs")["jobs"]
            for job in jobs:
                if job["conclusion"] in ("failure", "timed_out", "cancelled"):
                    print("  %s %s" % (job["name"], job["url"]))
            stop("CI %s is %s on %s; read why before anything else" % (run, rows[0]["conclusion"], sha[:8]))
        time.sleep(20)
    stop("no finished ci.yml run for %s after %d minutes" % (sha[:8], minutes))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pr")
    parser.add_argument("--rerun-failed", action="store_true",
                        help="first rerun the failed jobs, only after you know the cause was outside the change")
    args = parser.parse_args()
    row = gh("pr", "view", args.pr, "--json", "state,isDraft,headRefOid,baseRefName")
    if row["state"] != "OPEN" or row["isDraft"] or row["baseRefName"] != "main":
        stop("PR %s is %s, draft=%s, against %s" % (args.pr, row["state"], row["isDraft"], row["baseRefName"]))
    head = row["headRefOid"]
    if args.rerun_failed:
        failed = gh("run", "list", "--commit", head, "--workflow", "ci.yml", "--json", "databaseId,conclusion")
        if not failed or failed[0]["conclusion"] not in ("failure", "timed_out", "cancelled"):
            stop("nothing failed on " + head[:8])
        if subprocess.run(["gh", "run", "rerun", str(failed[0]["databaseId"]), "--failed"]).returncode:
            stop("GitHub did not accept the rerun")
        time.sleep(30)
    print("CI of the PR %s: green on %s" % (ci_run(head), head), flush=True)
    for _ in range(5):
        subprocess.run(["gh", "pr", "merge", args.pr, "--merge", "--match-head-commit", head], capture_output=True)
        row = gh("pr", "view", args.pr, "--json", "state,mergeCommit")
        if row["state"] == "MERGED":
            break
        time.sleep(10)
    else:
        stop("not merged; look at the PR")
    merged = row["mergeCommit"]["oid"]
    print("merged as %s" % merged, flush=True)
    print("Full CI %s: green on %s" % (ci_run(merged), merged))


if __name__ == "__main__":
    main()
