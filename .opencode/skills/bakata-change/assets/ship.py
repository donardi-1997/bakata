#!/usr/bin/env python3
"""Take one open PR to main: CI green on its exact commit, merge that commit, Full CI green on the result.

Usage: python ship.py <PR>      Merging needs the owner's authorization; this script cannot check that.
Stops at the first problem with exit 2 and names the failed jobs. It never reruns CI: see `bci.py rerun`.
The merge result is tested after merging: if Full CI fails there, main needs a fix or a revert.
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


def ci_run(sha, event, minutes=60):
    """Wait for the ci.yml run of exactly this commit and event; return its id once green."""
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        rows = [r for r in gh("run", "list", "--commit", sha, "--workflow", "ci.yml", "--json",
                              "databaseId,headSha,event,status,conclusion")
                if r["headSha"] == sha and r["event"] == event]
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
    stop("no finished %s ci.yml run for %s after %d minutes" % (event, sha[:8], minutes))


def ready(pr):
    """Commit of a PR that is open, not a draft and against main. GitHub needs a moment to know if it can merge."""
    for _ in range(12):
        row = gh("pr", "view", pr, "--json", "state,isDraft,headRefOid,baseRefName,mergeable")
        if row["state"] != "OPEN" or row["isDraft"] or row["baseRefName"] != "main":
            stop("PR %s is %s, draft=%s, against %s" % (pr, row["state"], row["isDraft"], row["baseRefName"]))
        if row["mergeable"] == "MERGEABLE":
            return row["headRefOid"]
        if row["mergeable"] == "CONFLICTING":
            stop("PR %s conflicts with main" % pr)
        time.sleep(5)
    stop("GitHub does not say whether PR %s can be merged" % pr)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pr")
    args = parser.parse_args()
    head = ready(args.pr)
    print("CI of the PR %s: green on %s" % (ci_run(head, "pull_request"), head), flush=True)
    if ready(args.pr) != head:
        stop("the PR changed while CI ran; look at it again")
    merge = subprocess.run(["gh", "pr", "merge", args.pr, "--merge", "--match-head-commit", head], capture_output=True)
    row = gh("pr", "view", args.pr, "--json", "state,mergeCommit")
    if row["state"] != "MERGED":
        stop("not merged: " + merge.stderr.decode("utf-8", "replace").strip()[-300:])
    merged = row["mergeCommit"]["oid"]
    print("merged as %s" % merged, flush=True)
    print("Full CI %s: green on %s" % (ci_run(merged, "push"), merged))


if __name__ == "__main__":
    main()
