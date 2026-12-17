#!/usr/bin/env python3
"""Unified local BCI entry point; dispatch validation only, resume is read-only."""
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
POLL_INTERVAL = 30
MAX_POLLS = 120
REPOSITORY = "donardi-1997/bakata"
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def run(command, cwd=ROOT):
    print("+ " + " ".join(str(part) for part in command), flush=True)
    try:
        subprocess.run(command, cwd=cwd, check=True)
    except FileNotFoundError as exc:
        raise RuntimeError(f"required executable not found: {command[0]}") from exc


def toolkit(module, arguments):
    """Run a Developer Toolkit module and propagate its exit code."""
    arguments = list(arguments)
    if arguments and arguments[0] == "--":
        arguments = arguments[1:]
    return subprocess.run(
        [sys.executable, f"scripts/{module}.py", *arguments], cwd=ROOT,
    ).returncode


def fast():
    commands = [
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_bbr*.py", "-v"],
        [sys.executable, "scripts/bci_local_tests.py", "--pattern", "test_bci_*.py", "--batch"],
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


def quick(domain=None, slot_timeout=900):
    """Run fast checks plus toolkit tests inside a shared heavy-suite slot."""
    from dev_slot import SlotManager, SlotTimeout

    manager = SlotManager()
    try:
        manager.acquire(timeout=slot_timeout, command="bci quick")
    except SlotTimeout as exc:
        print(f"BCI quick could not start: {exc}", file=sys.stderr)
        return 75
    try:
        fast()
        run([sys.executable, "scripts/bci_local_tests.py", "--pattern", "test_dev_*.py"])
        if domain:
            from dev_domains import changed_paths, domains_for_paths, run_domain
            selected = domains_for_paths(changed_paths()) if domain == "auto" else [domain]
            for name in selected:
                print(f"\n+ domain {name}", flush=True)
                if run_domain(name):
                    raise RuntimeError(f"local domain suite failed: {name}")
    finally:
        manager.release()
    return 0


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


class TrackingInterrupted(RuntimeError):
    """Run outcome unknown to this client; never dispatch again automatically."""


def recovery_command(workflow, ref, sha, run_id, request_id, attempt=1):
    return (f"py -3 scripts/bci.py resume {run_id} --workflow {workflow} "
            f"--ref {ref} --sha {sha} --request-id {request_id} --attempt {attempt}")


def read_run(run_id):
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{REPOSITORY}/actions/runs/{run_id}"],
            cwd=ROOT, check=True, capture_output=True, text=True,
            encoding="utf-8", timeout=60,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        # Do not retry a quota/permission failure or reveal arbitrary CLI output.
        raise TrackingInterrupted("GitHub run read interrupted; outcome unknown") from exc


def validate_run(row, workflow, ref, sha, run_id, request_id, attempt):
    if (type(row) is not dict or type(row.get("id")) is not int
            or row["id"] != run_id or row.get("head_sha") != sha
            or row.get("head_branch") != ref or row.get("event") != "workflow_dispatch"
            or type(row.get("path")) is not str
            or row["path"].split("@", 1)[0] != f".github/workflows/{workflow}"
            or row.get("display_title") != "BCI dispatch " + request_id
            or type(row.get("run_attempt")) is not int or row["run_attempt"] != attempt
            or type(row.get("repository")) is not dict
            or row["repository"].get("full_name") != REPOSITORY
            or type(row.get("head_repository")) is not dict
            or row["head_repository"].get("full_name") != REPOSITORY):
        raise RuntimeError("run identity does not match exact BCI dispatch, SHA and attempt")


def watch_run(workflow, ref, sha, run_id, request_id, attempt=1):
    if (workflow not in WORKFLOWS or not isinstance(ref, str)
            or not BRANCH.fullmatch(ref) or ref.startswith("-")
            or not isinstance(sha, str) or not SHA.fullmatch(sha)
            or type(run_id) is not int or run_id < 1
            or not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id)
            or type(attempt) is not int or attempt < 1):
        raise ValueError("invalid BCI resume identity")
    sha = sha.lower()
    print("Resume without dispatch: " + recovery_command(
        workflow, ref, sha, run_id, request_id, attempt), flush=True)
    last_status = None
    for index in range(MAX_POLLS):
        row = read_run(run_id)
        validate_run(row, workflow, ref, sha, run_id, request_id, attempt)
        status = row.get("status")
        if status == "completed":
            conclusion = row.get("conclusion")
            if conclusion != "success":
                raise RuntimeError("BCI run completed without success")
            # Keep the existing clean-checkout and exact-current-ref checks.
            try:
                verify_full_ci_ref(workflow, ref, sha)
            except (OSError, subprocess.SubprocessError) as exc:
                raise TrackingInterrupted(
                    "run succeeded but current-ref verification was interrupted"
                ) from exc
            print(f"BCI run {run_id} completed with success (SHA {sha}, attempt {attempt})")
            return
        if status not in {"queued", "in_progress", "waiting", "requested", "pending"}:
            raise TrackingInterrupted("unknown GitHub run status; outcome unverified")
        if status != last_status:
            print(f"BCI run {run_id}: {status}", flush=True)
            last_status = status
        if index + 1 < MAX_POLLS:
            time.sleep(POLL_INTERVAL)
    raise TrackingInterrupted("BCI polling budget exhausted; outcome unverified")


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
    # Emit correlation before the write; even an ambiguous dispatch response
    # must not cause an automatic second workflow_dispatch.
    print(f"BCI dispatch identity: {workflow} {ref} {expected_sha} {request_id}", flush=True)
    run(["gh", "workflow", "run", workflow, "--ref", ref,
         "--field", "bci_request_id=" + request_id])
    encoded_ref = quote(ref, safe="")
    endpoint = (
        f"repos/donardi-1997/bakata/actions/workflows/{workflow}/runs"
        f"?event=workflow_dispatch&branch={encoded_ref}&per_page=20"
    )
    selected = None
    for attempt in range(DISPATCH_ATTEMPTS):
        try:
            result = subprocess.run(
                ["gh", "api", endpoint],
                cwd=ROOT, check=True, stdout=subprocess.PIPE,
                text=True, encoding="utf-8", timeout=60,
            )
            payload = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise TrackingInterrupted(
                "dispatch submitted; locate its unique request ID in Actions, then resume by run ID"
            ) from exc
        selected = find_dispatch_run(payload.get("workflow_runs"), request_id, expected_sha)
        if selected:
            break
        if attempt + 1 < DISPATCH_ATTEMPTS:
            time.sleep(POLL_INTERVAL)
    if selected is None:
        raise TrackingInterrupted("dispatch submitted; unique run ID not located; do not redispatch")
    print(
        f"Watching {selected.get('html_url', 'GitHub Actions run')} "
        f"(SHA {expected_sha})",
        flush=True,
    )
    watch_run(workflow, ref, expected_sha, selected["id"], request_id)


# --- Bounded failed-jobs rerun (`bci.py rerun`) ---
# Exit codes: 0 = eligible dry-run, rerun dispatched, or watched attempt succeeded;
# 3 = refused by fail-closed classification/policy; 4 = rerun dispatch/watch unconfirmed.
RERUN_REFUSED_EXIT = 3
RERUN_NOT_CONFIRMED_EXIT = 4
RERUN_GH_TIMEOUT = 60
RERUN_LOG_TIMEOUT = 120
RERUN_WORKFLOWS = frozenset({
    "Foundation checks", "BCI nightly extended validation", "ci.yml", "bci-nightly.yml",
})
GATE_JOB_NAMES = frozenset({"checks", "serial_control_gate"})
FAILED_CONCLUSIONS = frozenset({
    "failure", "timed_out", "cancelled", "startup_failure", "action_required", "stale",
})
EXTERNAL_STEP_PATTERNS = (
    r"\binstall(?:s|ing|ation)?\b",
    r"\bsetup\b",
    r"\bprovision(?:s|ed|ing)?\b",
    r"\bdownload(?:s|ed|ing)?\b",
    r"\bcheckout\b",
    r"\bapt-get\b",
)
CODE_STEP_PATTERNS = (
    r"\btests?\b",
    r"\btesting\b",
    r"\bbuild(?:s|ing)?\b",
    r"\blint(?:er|ing|s)?\b",
    r"\bcompil(?:e|es|ed|ing|ation)\b",
    r"\bpytest\b",
    r"\bphpunit\b",
    r"\beslint\b",
    r"\bpylint\b",
    r"\bplaywright\b",
    r"\bbrowser\s+qa\b",
    r"\bqa\b",
    r"\bverify\b",
    r"\bverification\b",
    r"\bvalidat(?:e|es|ed|ion)\b",
    r"\bchecks?\b",
    r"\bassert(?:s|ed|ion|ions)?\b",
    r"\btype-?checks?\b",
)
EXTERNAL_LOG_PATTERNS = (
    r"HTTP/\d+(?:\.\d+)?\s+5\d\d\b",
    r"\bHTTP\s+5\d\d\b",
    r"\b5\d\d\s+(?:Internal Server Error|Bad Gateway|Service Unavailable|Gateway Timeout)\b",
    r"\b(?:502|503|504)\b",
    r"\b5\d\d\s+error\b",
    r"no plugins installed",
    r"failed to (?:download|fetch)",
    r"could not fetch",
    r"no matching distribution",
    r"temporary failure in name resolution",
    r"name resolution[^\n]{0,40}\bfailed\b",
    r"network is unreachable",
    r"connection (?:reset|refused|timed out)",
    r"timed out[^\n]{0,40}\bconnect",
    r"\bETIMEDOUT\b|\bECONNRESET\b|\bECONNREFUSED\b|\bENOTFOUND\b|\bEAI_AGAIN\b",
    r"upstream connect error",
    r"curl:\s*\(\d+\)",
    r"\bnpm ERR!\s+(?:network|code\s+E[A-Z]+)",
)
CODE_LOG_PATTERNS = (
    r"AssertionError",
    r"assert(?:ion)?\b[^\n]{0,60}\bfail(?:ed|ure)?\b",
    r"\bfail(?:ed|ure)?\b[^\n]{0,40}\bassert",
    r"\btests?\s+failed\b",
    r"\bFAILED\b(?=[^\n]*\btest)",
    r"FAILURES!!!",
    r"\b\d+\s+(?:tests?|assertions?)\s+failed\b",
    r"\blint(?:er|ing)?\b[^\n]{0,40}\berrors?\b",
    r"\bSyntaxError\b",
    r"\bParseError\b",
    r"\bFatal error\b",
    r"\bParse error\b",
    r"\bUncaught (?:Error|Exception)\b",
    r"\bImportError\b|\bModuleNotFoundError\b",
    r"\bFAILED \(failures=",
)
_EXTERNAL_STEP_RE = re.compile("|".join(f"(?:{p})" for p in EXTERNAL_STEP_PATTERNS), re.IGNORECASE)
_CODE_STEP_RE = re.compile("|".join(f"(?:{p})" for p in CODE_STEP_PATTERNS), re.IGNORECASE)
_EXTERNAL_LOG_RE = re.compile("|".join(f"(?:{p})" for p in EXTERNAL_LOG_PATTERNS), re.IGNORECASE)
_CODE_LOG_RE = re.compile("|".join(f"(?:{p})" for p in CODE_LOG_PATTERNS), re.IGNORECASE)
_NONTERMINAL_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})


class RerunUnavailable(RuntimeError):
    """Sanitized gh failure; stderr and raw logs are never surfaced."""


class GhRunClient:
    """Production gh client for rerun reads/dispatch; every call is time-bounded."""

    def view_run(self, run_id):
        command = [
            "gh", "run", "view", str(run_id), "-R", REPOSITORY, "--json",
            "attempt,conclusion,databaseId,headSha,jobs,status,workflowName",
        ]
        try:
            result = subprocess.run(
                command, cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", timeout=RERUN_GH_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            raise RerunUnavailable("GitHub run unavailable") from None
        if getattr(result, "returncode", 0) != 0:
            raise RerunUnavailable("GitHub run unavailable")
        try:
            payload = json.loads(result.stdout or "")
        except ValueError:
            raise RerunUnavailable("GitHub run unavailable") from None
        if not isinstance(payload, dict):
            raise RerunUnavailable("GitHub run unavailable")
        return payload

    def view_failed_logs(self, run_id, job_id):
        """Return failed-step logs for one job, or None when unavailable."""
        if type(job_id) is not int or job_id < 1:
            return None
        command = [
            "gh", "run", "view", str(run_id), "--job", str(job_id),
            "-R", REPOSITORY, "--log-failed",
        ]
        try:
            result = subprocess.run(
                command, cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", timeout=RERUN_LOG_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if getattr(result, "returncode", 0) != 0:
            return None
        return result.stdout if isinstance(result.stdout, str) else None

    def rerun_failed(self, run_id):
        command = _rerun_command(run_id)
        try:
            result = subprocess.run(
                command, cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", timeout=RERUN_GH_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            raise RerunUnavailable("rerun dispatch failed") from None
        if getattr(result, "returncode", 0) != 0:
            raise RerunUnavailable("rerun dispatch failed")


def _valid_int(value, minimum=1):
    return type(value) is int and value >= minimum


def _sanitize_text(value, limit=200):
    if not isinstance(value, str):
        return None
    cleaned = "".join(" " if ord(char) < 32 or ord(char) == 127 else char for char in value)
    cleaned = re.sub(r"ghp_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+|Bearer\s+\S+",
                     "[redacted]", cleaned, flags=re.IGNORECASE)
    cleaned = " ".join(cleaned.split())[:limit].strip()
    return cleaned or None


def _sanitize_token(value):
    text = _sanitize_text(value, 64)
    return text if text and re.fullmatch(r"[A-Za-z0-9_-]+", text) else None


def _rerun_command(run_id):
    return ["gh", "run", "rerun", str(run_id), "--failed", "-R", REPOSITORY]


def _step_category(step_name):
    """Classify a step name by its earliest verb; conjunction of both stays mixed."""
    external = _EXTERNAL_STEP_RE.search(step_name)
    code = _CODE_STEP_RE.search(step_name)
    if external and code:
        if external.start() == code.start():
            return "mixed-or-unknown"
        first, second = (external, code) if external.start() < code.start() else (code, external)
        if re.search(r"\b(?:and|then)\b|&&|;", step_name[first.end():second.start()], re.IGNORECASE):
            return "mixed-or-unknown"
        return "external-infra" if external.start() < code.start() else "code-failure"
    if external:
        return "external-infra"
    if code:
        return "code-failure"
    return None


def _log_signals(log_text):
    if not isinstance(log_text, str):
        return False, False
    return bool(_EXTERNAL_LOG_RE.search(log_text)), bool(_CODE_LOG_RE.search(log_text))


def _classify_failed_job(step_name, log_text):
    if step_name is None:
        return "mixed-or-unknown"
    category = _step_category(step_name)
    external_log, code_log = _log_signals(log_text)
    if category == "mixed-or-unknown":
        return category
    if category == "external-infra":
        # Positive external evidence required: step name alone (or mixed
        # signals, or no log at all) never suffices to call it external.
        return "external-infra" if external_log and not code_log else "mixed-or-unknown"
    if category == "code-failure":
        return "code-failure"
    if external_log and not code_log:
        return "external-infra"
    if code_log and not external_log:
        return "code-failure"
    return "mixed-or-unknown"


def _failed_step_name(job):
    # First failed step is the assumed root cause: GitHub skips later steps
    # unless they declare if: always(), whose failures stay invisible here.
    steps = job.get("steps")
    if not isinstance(steps, list):
        return None
    for step in steps:
        if not isinstance(step, dict):
            continue
        if _sanitize_token(step.get("conclusion")) in FAILED_CONCLUSIONS:
            name = _sanitize_text(step.get("name"))
            return None if name is not None and name.lower() == "unknown step" else name
    return None


def _job_log(job, run_id, job_id, client):
    for key in ("log", "logs", "log_text", "logText"):
        if key in job:
            return job[key] if isinstance(job[key], str) else None
    fetch = getattr(client, "view_failed_logs", None)
    if not callable(fetch):
        return None
    try:
        text = fetch(run_id, job_id)
    except Exception:
        return None
    return text if isinstance(text, str) else None


def _watch_rerun(run_id, expected_attempt, client):
    result = {"attempt": None, "conclusion": None, "status": "unknown"}
    last_marker = None
    for index in range(MAX_POLLS):
        try:
            payload = client.view_run(run_id)
        except Exception:
            break
        if not isinstance(payload, dict):
            break
        database_id = payload.get("databaseId", payload.get("id"))
        if type(database_id) is not int or database_id != run_id:
            break
        attempt = payload.get("attempt", payload.get("run_attempt"))
        if not _valid_int(attempt):
            attempt = None
        status = _sanitize_token(payload.get("status"))
        conclusion = _sanitize_token(payload.get("conclusion"))
        result["attempt"], result["conclusion"] = attempt, conclusion
        if attempt is not None and attempt > expected_attempt:
            result["status"] = "unexpected-attempt"
            return result
        if attempt == expected_attempt:
            if status == "completed":
                result["status"] = "success" if conclusion == "success" else "failure"
                return result
            if status is not None and status not in _NONTERMINAL_STATUSES:
                break
        marker = (attempt, status)
        if marker != last_marker and attempt == expected_attempt:
            print(f"BCI rerun {run_id} attempt {attempt}: {status or 'unknown'}",
                  file=sys.stderr, flush=True)
            last_marker = marker
        if index + 1 < MAX_POLLS:
            time.sleep(POLL_INTERVAL)
    return result


def rerun_run(run_id, *, apply_rerun=False, watch=False, client=None):
    """Classify a run and, only for a single external-infra failure, rerun failed jobs.

    Returns ``(decision, exit_code)``; the decision is safe to print as JSON
    (no raw logs, stderr, or secrets). Never chains a second rerun.
    """
    decision = {
        "action_taken": "refused",
        "attempt": None,
        "classification": "mixed-or-unknown",
        "command": _rerun_command(run_id) if _valid_int(run_id) else None,
        "conclusion": None,
        "eligible": False,
        "error": None,
        "executed": False,
        "exit_code": RERUN_REFUSED_EXIT,
        "failed_jobs": [],
        "head_sha": None,
        "reason": "invalid_run_id",
        "run_id": run_id if _valid_int(run_id) else None,
        "status": None,
        "watch": None,
        "workflow": None,
    }
    if not _valid_int(run_id):
        return decision, RERUN_REFUSED_EXIT
    client = client if client is not None else GhRunClient()
    try:
        payload = client.view_run(run_id)
    except Exception:
        decision["reason"] = "run_unavailable"
        return decision, RERUN_REFUSED_EXIT
    if not isinstance(payload, dict):
        decision["reason"] = "invalid_run_payload"
        return decision, RERUN_REFUSED_EXIT
    database_id = payload.get("databaseId", payload.get("id"))
    if database_id is None:
        decision["reason"] = "run_identity_incomplete"
        return decision, RERUN_REFUSED_EXIT
    if type(database_id) is not int or database_id != run_id:
        decision["reason"] = "run_identity_mismatch"
        return decision, RERUN_REFUSED_EXIT
    # Repository attestation is the `-R REPOSITORY` scoping on every gh call
    # (view/log/rerun): a foreign run id 404s there. `gh run view --json`
    # exposes no repository field, so no payload check is made here; the
    # databaseId equality above is the identity gate.
    workflow = payload.get("workflowName", payload.get("workflow"))
    if workflow is None and isinstance(payload.get("path"), str):
        workflow = payload["path"].split("@", 1)[0].rsplit("/", 1)[-1]
    if workflow is None:
        workflow = payload.get("name")
    decision["workflow"] = _sanitize_text(workflow)
    if decision["workflow"] is None:
        decision["reason"] = "workflow_unavailable"
        return decision, RERUN_REFUSED_EXIT
    if decision["workflow"] not in RERUN_WORKFLOWS:
        decision["reason"] = "workflow_not_allowed"
        return decision, RERUN_REFUSED_EXIT
    head_sha = payload.get("headSha", payload.get("head_sha"))
    if not isinstance(head_sha, str) or not SHA.fullmatch(head_sha):
        decision["reason"] = "head_sha_unavailable"
        return decision, RERUN_REFUSED_EXIT
    decision["head_sha"] = head_sha.lower()
    attempt = payload.get("attempt", payload.get("run_attempt"))
    if not _valid_int(attempt):
        decision["reason"] = "attempt_unavailable"
        return decision, RERUN_REFUSED_EXIT
    decision["attempt"] = attempt
    decision["status"] = _sanitize_token(payload.get("status"))
    decision["conclusion"] = _sanitize_token(payload.get("conclusion"))
    if decision["status"] != "completed":
        decision["reason"] = "run_not_completed"
        return decision, RERUN_REFUSED_EXIT
    if decision["conclusion"] == "success":
        decision["reason"] = "run_not_failed"
        return decision, RERUN_REFUSED_EXIT
    if decision["conclusion"] != "failure":
        decision["reason"] = "run_conclusion_not_failure"
        return decision, RERUN_REFUSED_EXIT
    jobs = payload.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        decision["reason"] = "failed_jobs_unavailable"
        return decision, RERUN_REFUSED_EXIT
    failed_jobs = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        conclusion = _sanitize_token(job.get("conclusion"))
        if conclusion not in FAILED_CONCLUSIONS:
            continue
        name = _sanitize_text(job.get("name"))
        job_id = job.get("databaseId", job.get("id"))
        failed_jobs.append({
            "name": name,
            "conclusion": conclusion,
            "failed_step": _failed_step_name(job),
            "database_id": job_id if _valid_int(job_id) else None,
            "job": job,
        })
    if not failed_jobs:
        decision["reason"] = "no_failed_jobs_identified"
        return decision, RERUN_REFUSED_EXIT
    base_jobs = [
        item for item in failed_jobs
        if not (item["name"] is not None and item["name"].lower() in GATE_JOB_NAMES)
    ]
    public_jobs = []
    for item in failed_jobs:
        is_gate = item["name"] is not None and item["name"].lower() in GATE_JOB_NAMES
        log_text = None if is_gate else _job_log(
            item["job"], run_id, item["database_id"], client)
        category = "gate" if is_gate else _classify_failed_job(
            item["failed_step"], log_text)
        item["category"] = category
        public_jobs.append({
            "category": category,
            "conclusion": item["conclusion"],
            "failed_step": item["failed_step"],
            "log_available": log_text is not None,
            "name": item["name"],
        })
    decision["failed_jobs"] = public_jobs
    if not base_jobs:
        decision["reason"] = "gate_only_failure"
        return decision, RERUN_REFUSED_EXIT
    categories = {item["category"] for item in base_jobs}
    if "mixed-or-unknown" in categories:
        decision["reason"] = "failed_job_unclassifiable"
        return decision, RERUN_REFUSED_EXIT
    if categories == {"code-failure"}:
        decision["classification"] = "code-failure"
        decision["reason"] = "code_failure_in_failed_jobs"
        return decision, RERUN_REFUSED_EXIT
    if categories != {"external-infra"}:
        decision["reason"] = "mixed_failed_jobs"
        return decision, RERUN_REFUSED_EXIT
    decision["classification"] = "external-infra"
    if attempt >= 2:
        decision["reason"] = "attempt_limit_reached"
        return decision, RERUN_REFUSED_EXIT
    decision["eligible"] = True
    decision["reason"] = "external_infra_failed_jobs_only"
    if not apply_rerun:
        decision["action_taken"] = "dry-run"
        decision["exit_code"] = 0
        return decision, 0
    # Revalidate identity immediately before the single dispatch: the
    # classification above was computed on an earlier view (logs can take
    # minutes), and gh offers no --attempt pin for the rerun itself.
    try:
        current = client.view_run(run_id)
    except Exception:
        current = None
    current_sha = (current.get("headSha", current.get("head_sha"))
                   if isinstance(current, dict) else None)
    if (not isinstance(current, dict)
            or current.get("databaseId", current.get("id")) != run_id
            or current.get("attempt", current.get("run_attempt")) != attempt
            or _sanitize_token(current.get("status")) != "completed"
            or _sanitize_token(current.get("conclusion")) != "failure"
            or _sanitize_text(current.get("workflowName", current.get("workflow")))
            != decision["workflow"]
            or not isinstance(current_sha, str)
            or current_sha.lower() != decision["head_sha"]):
        decision["eligible"] = False
        decision["reason"] = "run_changed_before_dispatch"
        return decision, RERUN_REFUSED_EXIT
    try:
        client.rerun_failed(run_id)
    except Exception:
        decision["action_taken"] = "rerun-failed"
        decision["error"] = "rerun_dispatch_failed"
        decision["exit_code"] = RERUN_NOT_CONFIRMED_EXIT
        return decision, RERUN_NOT_CONFIRMED_EXIT
    decision["action_taken"] = "rerun-failed-jobs"
    decision["executed"] = True
    decision["exit_code"] = 0
    if watch:
        outcome = _watch_rerun(run_id, attempt + 1, client)
        decision["watch"] = outcome
        if outcome["status"] != "success":
            decision["exit_code"] = RERUN_NOT_CONFIRMED_EXIT
            return decision, RERUN_NOT_CONFIRMED_EXIT
    return decision, 0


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
    resume_parser = subparsers.add_parser("resume", help="read-only follow-up of an exact BCI dispatch; never dispatch")
    resume_parser.add_argument("run_id", type=int)
    resume_parser.add_argument("--workflow", required=True, choices=sorted(WORKFLOWS))
    resume_parser.add_argument("--ref", required=True)
    resume_parser.add_argument("--sha", required=True)
    resume_parser.add_argument("--request-id", required=True)
    resume_parser.add_argument("--attempt", type=int, default=1)
    rerun_parser = subparsers.add_parser(
        "rerun",
        help="classify a failed BCI run; rerun only failed jobs for one external-infra failure",
        epilog="Exit codes: 0 eligible dry-run / rerun dispatched (watched success when "
               "--watch); 3 refused by fail-closed classification or policy; 4 rerun "
               "dispatch or watched attempt not confirmed successful. Dry-run is the "
               "default; --watch only applies with --apply and never chains a rerun.",
    )
    rerun_parser.add_argument("run_id")
    rerun_parser.add_argument(
        "--apply", action="store_true",
        help="dispatch gh run rerun --failed (without it, classify only and print the command)",
    )
    rerun_parser.add_argument(
        "--watch", action="store_true",
        help="with --apply, poll the new attempt to a terminal conclusion",
    )
    doctor_parser = subparsers.add_parser("doctor", help="diagnose the local environment (Developer Toolkit)")
    doctor_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    preflight_parser = subparsers.add_parser("preflight", help="intelligent local preflight before heavy suites")
    preflight_parser.add_argument("--json", action="store_true")
    quick_parser = subparsers.add_parser("quick", help="fast checks plus toolkit tests inside a shared slot")
    quick_parser.add_argument(
        "--domain", choices=("auto", "scripts", "php", "compose", "security", "docs", "qa", "all"),
    )
    quick_parser.add_argument("--slot-timeout", type=float, default=900)
    domain_parser = subparsers.add_parser("domain", help="run a local domain suite")
    domain_parser.add_argument(
        "name", choices=("scripts", "php", "compose", "security", "docs", "qa", "all"),
    )
    domain_parser.add_argument("--all-files", action="store_true")
    domain_parser.add_argument("--strict", action="store_true")
    evidence_parser = subparsers.add_parser("evidence", help="write a local evidence bundle")
    evidence_parser.add_argument("--label", default="local")
    evidence_parser.add_argument("--note")
    bench_parser = subparsers.add_parser("bench", help="measure local toolkit operations")
    bench_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    sandbox_parser = subparsers.add_parser("sandbox", help="manage isolated local sandboxes")
    sandbox_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    slots_parser = subparsers.add_parser("slots", help="inspect heavy-suite slots")
    slots_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    inventory_parser = subparsers.add_parser(
        "inventory", help="read-only worktrees, branches, sandboxes and space inventory")
    inventory_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    ci_audit_parser = subparsers.add_parser(
        "ci-audit", help="measure and compare GitHub Actions run timings")
    ci_audit_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    ci_status_parser = subparsers.add_parser(
        "ci-status", help="cached snapshot of recent GitHub Actions runs")
    ci_status_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    e2e_parser = subparsers.add_parser(
        "e2e", help="run isolated local E2E scenarios against a sandbox")
    e2e_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    adoption_parser = subparsers.add_parser(
        "adoption", help="read-only Developer Toolkit adoption audit across worktrees")
    adoption_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    topology_parser = subparsers.add_parser(
        "topology-project", help="project V3 topology options from measured ci-audit data")
    topology_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    bab_parser = subparsers.add_parser(
        "bab", help="Bakatá Agent Bus: mailboxes, state, ACK and broadcasts")
    bab_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    supervisor_parser = subparsers.add_parser(
        "supervisor", help="dry-run-first OpenCode session supervisor for BAB")
    supervisor_parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args, extras = parser.parse_known_args()
    if extras:
        if args.command in {"doctor", "bench", "sandbox", "slots", "inventory", "ci-audit",
                            "ci-status", "topology-project", "e2e", "adoption", "bab",
                            "supervisor"}:
            args.arguments = extras + list(args.arguments or [])
        else:
            parser.error("unrecognized arguments: " + " ".join(extras))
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
        elif args.command == "resume":
            watch_run(args.workflow, args.ref, args.sha, args.run_id, args.request_id, args.attempt)
        elif args.command == "rerun":
            run_id = (int(args.run_id)
                      if re.fullmatch(r"[0-9]+", args.run_id or "") else args.run_id)
            decision, rerun_exit = rerun_run(
                run_id, apply_rerun=args.apply, watch=args.watch,
            )
            print(json.dumps(decision, ensure_ascii=True, indent=2, sort_keys=True))
            return rerun_exit
        elif args.command == "doctor":
            return toolkit("dev_doctor", args.arguments)
        elif args.command == "preflight":
            from dev_domains import preflight
            return preflight(args.json)
        elif args.command == "quick":
            return quick(args.domain, args.slot_timeout)
        elif args.command == "domain":
            from dev_domains import run_domain
            return run_domain(args.name, args.all_files, strict=args.strict)
        elif args.command == "evidence":
            from dev_domains import collect_evidence
            collect_evidence(args.label, args.note)
            return 0
        elif args.command == "bench":
            return toolkit("dev_bench", args.arguments)
        elif args.command == "sandbox":
            return toolkit("dev_sandbox", args.arguments)
        elif args.command == "slots":
            return toolkit("dev_slot", args.arguments)
        elif args.command == "inventory":
            return toolkit("dev_inventory", args.arguments)
        elif args.command == "ci-audit":
            return toolkit("dev_ci_audit", args.arguments)
        elif args.command == "ci-status":
            return toolkit("dev_ci_status", args.arguments)
        elif args.command == "topology-project":
            return toolkit("dev_topology_projection", args.arguments)
        elif args.command == "bab":
            return toolkit("bab", args.arguments)
        elif args.command == "supervisor":
            return toolkit("dev_supervisor", args.arguments)
        elif args.command == "e2e":
            return toolkit("dev_e2e", args.arguments)
        elif args.command == "adoption":
            return toolkit("dev_adoption", args.arguments)
    except TrackingInterrupted as exc:
        print(f"BCI tracking interrupted: {exc}. No new dispatch was attempted; resume the existing run.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("BCI interrupted locally; an existing GitHub run may still be active. Do not redispatch.", file=sys.stderr)
        return 2
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        print(f"BCI command failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
