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
        try:
            answer = subprocess.run(["gh", *argv], capture_output=True, timeout=90)
        except subprocess.TimeoutExpired:
            continue
        if answer.returncode == 0:
            return json.loads(answer.stdout or b"null")
        time.sleep(5 * (attempt + 1))
    stop("gh does not answer: gh " + " ".join(argv[:3]))


def ci_run(sha, *events, minutes=60):
    """Wait for Full CI (ci.yml) of exactly this commit; return its run ids once all are green.

    The same eight lanes run for a pull request and for `bci.py full`. One is enough; if both ran, the latest of each must be green.
    """
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        newest = {}
        for row in gh("run", "list", "--commit", sha, "--workflow", "ci.yml", "--json",
                      "databaseId,headSha,event,status,conclusion"):
            if row["headSha"] == sha and row["event"] in events:
                newest.setdefault(row["event"], row)
        for row in newest.values():
            if row["status"] == "completed" and row["conclusion"] != "success":
                run = str(row["databaseId"])
                for job in gh("run", "view", run, "--json", "jobs")["jobs"]:
                    if job["conclusion"] in ("failure", "timed_out", "cancelled"):
                        print("  %s %s" % (job["name"], job["url"]))
                stop("CI %s is %s on %s; read why before anything else" % (run, row["conclusion"], sha[:8]))
        if newest and all(row["status"] == "completed" for row in newest.values()):
            return ", ".join(str(row["databaseId"]) for row in newest.values())
        time.sleep(20)
    stop("no finished Full CI for %s after %d minutes" % (sha[:8], minutes))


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
    print("Full CI before merging %s: green on %s" % (ci_run(head, "pull_request", "workflow_dispatch"), head), flush=True)
    if ready(args.pr) != head:
        stop("the PR changed while CI ran; look at it again")
    merge = subprocess.run(["gh", "pr", "merge", args.pr, "--merge", "--match-head-commit", head], capture_output=True)
    row = gh("pr", "view", args.pr, "--json", "state,mergeCommit,headRefOid")
    if row["state"] != "MERGED" or row["headRefOid"] != head:
        stop("not merged: " + merge.stderr.decode("utf-8", "replace").strip()[-300:])
    merged = row["mergeCommit"]["oid"]
    print("merged as %s" % merged, flush=True)
    print("Full CI after merging %s: green on %s" % (ci_run(merged, "push"), merged))


if __name__ == "__main__":
    main()
