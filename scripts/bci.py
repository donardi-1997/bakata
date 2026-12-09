#!/usr/bin/env python3
"""Unified local BCI entry point; full/nightly commands use read-only GitHub dispatch."""
import argparse
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,240}")
SHA = re.compile(r"[0-9a-fA-F]{40}")
WORKFLOWS = frozenset({"ci.yml", "bci-nightly.yml"})
DISPATCH_ATTEMPTS = 12
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def run(command, cwd=ROOT):
    print("+ " + " ".join(str(part) for part in command), flush=True)
    try:
        subprocess.run(command, cwd=cwd, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError(f"required executable not found: {command[0]}") from exc


def fast():
    commands = [
        [sys.executable, "-m", "unittest", "discover", "-s", "scripts", "-p", "test_bci_*.py", "-v"],
        [sys.executable, "scripts/bci_dependencies.py"],
        [sys.executable, "scripts/bci_security.py"],
        [sys.executable, "scripts/bci_parallel.py", "--check"],
        [sys.executable, "scripts/check_design_system.py"],
        ["node", "qa/header-css-test.mjs"],
        ["docker", "compose", "--env-file", ".env.example", "config", "--quiet"],
        ["docker", "compose", "-f", "services/intelligence/compose.yaml", "config", "--quiet"],
    ]
    for command in commands:
        run(command)


def working_tree_paths():
    paths = set()
    try:
        base = subprocess.check_output(
            ["git", "merge-base", "origin/main", "HEAD"], cwd=ROOT, text=True,
            stderr=subprocess.DEVNULL, timeout=30,
        ).strip()
        committed = subprocess.check_output(
            ["git", "diff", "--no-renames", "--name-only", "-z", f"{base}...HEAD", "--"],
            cwd=ROOT, timeout=30,
        )
        paths.update(item.decode("utf-8", errors="strict") for item in committed.split(b"\0") if item)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    for command in (
        ["git", "diff", "--no-renames", "--name-only", "-z", "HEAD", "--"],
        ["git", "diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD", "--"],
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
    ):
        try:
            raw = subprocess.check_output(command, cwd=ROOT, timeout=30)
            paths.update(item.decode("utf-8", errors="strict") for item in raw.split(b"\0") if item)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None
    return sorted(paths)


def require_clean_worktree():
    try:
        status = subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=ROOT, text=True, encoding="utf-8", timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("could not verify whether the checkout is clean") from exc
    if status.strip():
        raise RuntimeError("refusing GitHub dispatch from a dirty checkout; commit changes first")


def remote_ref_sha(ref):
    endpoint = f"repos/donardi-1997/bakata/commits/{quote(ref, safe='')}"
    result = subprocess.run(
        ["gh", "api", endpoint, "--jq", ".sha"],
        cwd=ROOT, check=True, stdout=subprocess.PIPE,
        text=True, encoding="utf-8", timeout=60,
    )
    sha = result.stdout.strip()
    if not SHA.fullmatch(sha):
        raise RuntimeError("GitHub returned an invalid commit SHA for the requested ref")
    return sha.lower()


def local_branch_and_head():
    try:
        branch = subprocess.check_output(
            ["git", "branch", "--show-current"],
            cwd=ROOT, text=True, encoding="utf-8", timeout=30,
        ).strip()
        head = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=ROOT, text=True, encoding="utf-8", timeout=30,
        ).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("could not identify the current checkout commit") from exc
    if not SHA.fullmatch(head):
        raise RuntimeError("local HEAD is not a valid commit SHA")
    return branch, head.lower()


def verify_full_ci_ref(workflow, ref, expected_sha):
    if workflow != "ci.yml":
        return
    require_clean_worktree()
    if remote_ref_sha(ref) != expected_sha:
        raise RuntimeError("remote ref advanced during Full CI; rerun against its current SHA")
    local_branch, local_head = local_branch_and_head()
    if local_branch == ref and local_head != expected_sha:
        raise RuntimeError("local HEAD changed during Full CI; rerun against the current SHA")


def find_dispatch_run(rows, request_id, expected_sha=None):
    if not isinstance(rows, list):
        raise ValueError("GitHub workflow runs response is invalid")
    title = "BCI dispatch " + request_id
    matches = [
        row for row in rows
        if isinstance(row, dict) and row.get("display_title") == title
        and type(row.get("id")) is int and row["id"] > 0
    ]
    if len(matches) > 1:
        raise RuntimeError("dispatch request ID matched multiple workflow runs")
    if not matches:
        return None
    if expected_sha is not None and matches[0].get("head_sha") != expected_sha:
        raise RuntimeError("dispatched workflow run SHA does not match the requested commit")
    return matches[0]


def dispatch_and_watch(workflow, ref, request_id=None):
    if workflow not in WORKFLOWS:
        raise ValueError("unsupported BCI workflow")
    if not isinstance(ref, str) or not BRANCH.fullmatch(ref) or ref.startswith("-"):
        raise ValueError("invalid branch/ref")
    require_clean_worktree()
    expected_sha = remote_ref_sha(ref)
    local_branch, local_head = local_branch_and_head()
    if workflow == "ci.yml" and local_branch == ref and local_head != expected_sha:
        raise RuntimeError(
            "local HEAD does not match the remote ref; push the exact commit before Full CI"
        )
    request_id = request_id or secrets.token_hex(12)
    if not REQUEST_ID.fullmatch(request_id):
        raise ValueError("invalid workflow request ID")
    run(["gh", "workflow", "run", workflow, "--ref", ref,
         "--field", "bci_request_id=" + request_id])
    encoded_ref = quote(ref, safe="")
    endpoint = (
        f"repos/donardi-1997/bakata/actions/workflows/{workflow}/runs"
        f"?event=workflow_dispatch&branch={encoded_ref}&per_page=20"
    )
    selected = None
    for attempt in range(DISPATCH_ATTEMPTS):
        result = subprocess.run(
            ["gh", "api", endpoint],
            cwd=ROOT, check=True, stdout=subprocess.PIPE,
            text=True, encoding="utf-8", timeout=60,
        )
        payload = json.loads(result.stdout)
        selected = find_dispatch_run(payload.get("workflow_runs"), request_id, expected_sha)
        if selected:
            break
        if attempt + 1 < DISPATCH_ATTEMPTS:
            time.sleep(5)
    if selected is None:
        raise RuntimeError("workflow dispatch was accepted but its unique run ID was not found")
    print(
        f"Watching {selected.get('html_url', 'GitHub Actions run')} "
        f"(SHA {expected_sha})",
        flush=True,
    )
    run(["gh", "run", "watch", str(selected["id"]), "--exit-status"])
    verify_full_ci_ref(workflow, ref, expected_sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("fast", help="run quick local BCI, security, design and Compose checks")
    affected_parser = subparsers.add_parser("affected", help="classify changed modules; full fallback dispatches Full CI")
    affected_parser.add_argument("--plan-only", action="store_true", help="print advisory plan without dispatch")
    affected_parser.add_argument("--ref", help="GitHub branch for Full CI fallback")
    full_parser = subparsers.add_parser("full", help="dispatch and wait for the authoritative Full CI workflow")
    full_parser.add_argument("--ref", help="GitHub ref (defaults to current branch)")
    control_parser = subparsers.add_parser(
        "control",
        help="run Full CI, then replay its eight lanes serially for same-SHA measurement",
    )
    control_parser.add_argument("--ref", help="GitHub ref (defaults to current branch)")
    nightly_parser = subparsers.add_parser("nightly", help="dispatch and wait for extended/nightly diagnostics")
    nightly_parser.add_argument("--ref", default="main")
    args = parser.parse_args()
    try:
        if args.command == "fast":
            fast()
        elif args.command == "affected":
            from bci_impact import all_plan, select
            paths = working_tree_paths()
            plan = select(paths) if paths is not None else all_plan("local_diff_unavailable")
            print(json.dumps({**plan, "advisory_only": True}, ensure_ascii=True, indent=2, sort_keys=True))
            if plan["mode"] == "full":
                if args.plan_only:
                    print("Full CI is required; plan-only mode did not dispatch it.")
                    return 0
                ref = args.ref or subprocess.check_output(
                    ["git", "branch", "--show-current"], cwd=ROOT, text=True
                ).strip()
                dispatch_and_watch("ci.yml", ref)
            else:
                fast()
                print("Affected-suite plan is advisory; Full CI remains mandatory before merge/deploy.")
        elif args.command == "full":
            ref = args.ref or subprocess.check_output(
                ["git", "branch", "--show-current"], cwd=ROOT, text=True
            ).strip()
            dispatch_and_watch("ci.yml", ref)
        elif args.command == "control":
            ref = args.ref or subprocess.check_output(
                ["git", "branch", "--show-current"], cwd=ROOT, text=True
            ).strip()
            request_id = "serial-control-" + secrets.token_hex(12)
            dispatch_and_watch("ci.yml", ref, request_id=request_id)
        elif args.command == "nightly":
            dispatch_and_watch("bci-nightly.yml", args.ref)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        print(f"BCI command failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
