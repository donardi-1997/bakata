"""BCO-12: release center core for Bakata Control.

Read-only GitHub inventory plus immutable deploy-request planning.
No AWS SDK, no shell and no free-form workflow dispatch: the only
dispatchable workflow is the reviewed adapter listed in ADAPTERS.
Every result is sanitized and bounded; unknown data is reported as
unknown, never inferred or simulated.
"""
import datetime as dt
import hashlib
import json
import re

from bci_topology import resolve_source

REPO = "donardi-1997/bakata"
MAIN = "main"
SHA = re.compile(r"[a-f0-9]{40}")
GITHUB_DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
PROD_AUTHORIZATION = "AUTORIZO DESPLEGAR EN PRODUCCION"
QA_AUTHORIZATION = "DEPLOY APPROVED SHA TO BQI QA"
TARGETS = ("production", "qa")
TARGET_LABELS = {"production": "Producción", "qa": "Pruebas"}
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 30
MAX_RUNS = 3
MAX_ARTIFACT_RUNS = 3
BULK_RUNS = 50

CI_WORKFLOW = "ci.yml"
ARTIFACT_WORKFLOW = "bpr-release-artifact.yml"
REQUIRED_CI_JOBS = frozenset({
    "offline_contracts", "backup_restore", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce", "checks",
})

# The currently reviewed six-lane topology. Serial controls are optional
# diagnostics, not substitutes for required parallel jobs. New topologies
# must be explicitly bound to the source commit before admission.
CI_TOPOLOGY = "foundation-six-v1"
OPTIONAL_CI_JOBS = frozenset(
    "serial_" + name for name in REQUIRED_CI_JOBS if name != "checks"
) | {"serial_control_gate"}

# Fixed per-target adapters. None means no reviewed deploy pipeline exists.
# A future adapter must name an existing workflow and an explicit input map;
# arbitrary workflow names or inputs are rejected by dispatch().
ADAPTERS = {
    "production": {"workflow": "ops-deploy.yml", "document": "Bakata-Prod-Deploy",
                   "activation": "blocked"},
    "qa": {"workflow": None, "activation": "not-provisioned"},
}

SCHEMA = "bakata-control-release-request-v1"
STATES = ("requested", "validating", "blocked", "queued", "running",
          "verifying", "succeeded", "failed", "rolled-back")
TRANSITIONS = {
    "requested": ("validating",),
    "validating": ("blocked", "queued"),
    "blocked": ("validating",),
    "queued": ("running", "failed"),
    "running": ("verifying", "failed"),
    "verifying": ("succeeded", "failed"),
    "succeeded": ("rolled-back",),
    "failed": ("rolled-back",),
    "rolled-back": (),
}
RUN_STATES = {
    ("queued", None): "queued", ("waiting", None): "queued",
    ("pending", None): "queued", ("requested", None): "queued",
    ("in_progress", None): "running",
    ("completed", "success"): "succeeded", ("completed", "failure"): "failed",
    ("completed", "cancelled"): "failed", ("completed", "timed_out"): "failed",
    ("completed", "startup_failure"): "failed", ("completed", "action_required"): "failed",
}


def _sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("invalid-sha")
    return value


def _stamp(value):
    """Return a canonical UTC ISO timestamp or None; never invent one."""
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if stamp.tzinfo is None:
        return None
    return stamp.astimezone(dt.timezone.utc).isoformat()


def _text(value, limit):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid-text")
    return " ".join(value.split())[:limit]


def _page(page, per_page):
    if type(page) is not int or page < 1 or type(per_page) is not int or not 1 <= per_page <= MAX_PAGE_SIZE:
        raise ValueError("invalid-pagination")
    return page, per_page


def commits(github, page=1, per_page=DEFAULT_PAGE_SIZE):
    """Bounded page of main commits. next_page_estimate is a heuristic, not proof."""
    page, per_page = _page(page, per_page)
    payload = github(f"commits?sha={MAIN}&per_page={per_page}&page={page}")
    if type(payload) is not list:
        raise ValueError("invalid-commit-list")
    rows = []
    for item in payload:
        if type(item) is not dict:
            raise ValueError("invalid-commit")
        commit = item.get("commit")
        if type(commit) is not dict:
            raise ValueError("invalid-commit")
        author = commit.get("author")
        if type(author) is not dict:
            raise ValueError("invalid-commit")
        login = (item.get("author") or {}).get("login") if type(item.get("author")) is dict else None
        message = commit.get("message")
        rows.append({
            "sha": _sha(item.get("sha")),
            "short": _sha(item.get("sha"))[:12],
            "message": _text(message.splitlines()[0] if isinstance(message, str) else message, 200),
            "author": login if isinstance(login, str) and login else _text(author.get("name"), 100),
            "date": _stamp(author.get("date")),
        })
    return {"page": page, "per_page": per_page, "commits": rows,
            "next_page_estimate": page + 1 if len(rows) == per_page else None}


def _ci_runs(github, sha):
    sha = _sha(sha)
    payload = github(f"actions/workflows/{CI_WORKFLOW}/runs?head_sha={sha}&per_page=20")
    if type(payload) is not dict or type(payload.get("workflow_runs")) is not list:
        raise ValueError("invalid-ci-runs")
    rows, seen = [], set()
    for run in payload["workflow_runs"]:
        if type(run) is not dict:
            raise ValueError("invalid-ci-run")
        if (run.get("head_sha") != sha or run.get("head_branch") != MAIN
                or run.get("path", "").split("@", 1)[0].rsplit("/", 1)[-1] != CI_WORKFLOW
                or run.get("event") not in ("push", "workflow_dispatch")
                or (run.get("repository") or {}).get("full_name") != REPO):
            continue
        rid, attempt = run.get("id"), run.get("run_attempt")
        if type(rid) is not int or rid <= 0 or type(attempt) is not int or attempt <= 0:
            raise ValueError("invalid-ci-run")
        if rid in seen:
            # The runs API lists one entry per run; keep the first (newest) if repeated.
            continue
        seen.add(rid)
        rows.append({"run_id": rid, "attempt": attempt, "event": run["event"],
                     "status": str(run.get("status") or "unknown")[:20],
                     "conclusion": run.get("conclusion") if isinstance(run.get("conclusion"), str) else None,
                     "created_at": _stamp(run.get("created_at"))})
    rows.sort(key=lambda row: (row["created_at"] or "", row["run_id"]), reverse=True)
    return rows[:MAX_RUNS]


def main_ci(github):
    """One bounded listing of main CI runs, grouped by SHA.

    Avoids one GitHub call per commit. Only push/manual main runs of ci.yml.
    Fifty runs keep the response inside the 1 MiB backend limit; older runs
    are simply absent and reported as unknown.
    """
    payload = github(f"actions/workflows/{CI_WORKFLOW}/runs?branch={MAIN}&per_page={BULK_RUNS}")
    if type(payload) is not dict or type(payload.get("workflow_runs")) is not list:
        raise ValueError("invalid-ci-runs")
    grouped = {}
    for run in payload["workflow_runs"]:
        if type(run) is not dict:
            raise ValueError("invalid-ci-run")
        sha = run.get("head_sha")
        if (not isinstance(sha, str) or not SHA.fullmatch(sha) or run.get("head_branch") != MAIN
                or run.get("path", "").split("@", 1)[0].rsplit("/", 1)[-1] != CI_WORKFLOW
                or run.get("event") not in ("push", "workflow_dispatch")
                or (run.get("repository") or {}).get("full_name") != REPO):
            continue
        rid, attempt = run.get("id"), run.get("run_attempt")
        if type(rid) is not int or rid <= 0 or type(attempt) is not int or attempt <= 0:
            raise ValueError("invalid-ci-run")
        row = {"run_id": rid, "attempt": attempt, "event": run["event"],
               "status": str(run.get("status") or "unknown")[:20],
               "conclusion": run.get("conclusion") if isinstance(run.get("conclusion"), str) else None,
               "created_at": _stamp(run.get("created_at"))}
        if sha not in grouped or (row["created_at"] or "") > (grouped[sha]["created_at"] or ""):
            grouped[sha] = row
    return grouped


def ci_state(github, sha):
    """Newest CI run state for the SHA; an older success never hides a newer failure."""
    runs = _ci_runs(github, sha)
    if not runs:
        return {"state": "none", "runs": []}
    newest = runs[0]
    state = RUN_STATES.get((newest["status"], newest["conclusion"]), "unknown")
    return {"state": state, "runs": runs}


def full_ci(github, sha):
    """Strict Full CI: newest main run of the SHA succeeded with all required jobs."""
    runs = _ci_runs(github, sha)
    if not runs:
        return {"state": "none", "verified": False, "run_id": None, "attempt": None}
    newest = runs[0]
    if newest["status"] != "completed" or newest["conclusion"] != "success":
        return {"state": RUN_STATES.get((newest["status"], newest["conclusion"]), "unknown"),
                "verified": False, "run_id": newest["run_id"], "attempt": newest["attempt"]}
    # Read the exact immutable source before looking at the selected attempt.
    # Listing CI status is not equivalent to verifying an eligible release.
    try:
        if not ancestry(github, sha)["on_main"]:
            return {"state": "incomplete", "verified": False, "run_id": newest["run_id"],
                    "attempt": newest["attempt"], "reason": "source-not-on-main"}
        topology = resolve_source(github, sha)
    except (ValueError, OSError, RuntimeError):
        return {"state": "unknown", "verified": False, "run_id": newest["run_id"],
                "attempt": newest["attempt"], "reason": "ci-source-topology-unverified"}
    payload = github(f"actions/runs/{newest['run_id']}/attempts/{newest['attempt']}/jobs?per_page=100")
    jobs = payload.get("jobs") if type(payload) is dict else None
    if type(jobs) is not list or payload.get("total_count") != len(jobs):
        return {"state": "unknown", "verified": False, "run_id": newest["run_id"], "attempt": newest["attempt"]}
    observed, seen = {}, set()
    for job in jobs:
        if type(job) is not dict or job.get("run_id") != newest["run_id"] or job.get("run_attempt") != newest["attempt"]:
            raise ValueError("invalid-ci-job")
        name = job.get("name")
        if not isinstance(name, str):
            raise ValueError("invalid-ci-job")
        if name not in topology.required_jobs and name not in topology.optional_jobs:
            return {"state": "incomplete", "verified": False, "run_id": newest["run_id"],
                    "attempt": newest["attempt"], "reason": "ci-job-topology-unsupported"}
        if name in seen:
            return {"state": "incomplete", "verified": False, "run_id": newest["run_id"],
                    "attempt": newest["attempt"], "reason": "duplicate-ci-job"}
        seen.add(name)
        if name in topology.required_jobs:
            observed[name] = job.get("conclusion") if job.get("status") == "completed" else None
    verified = set(observed) == topology.required_jobs and all(v == "success" for v in observed.values())
    return {"state": "success" if verified else "incomplete", "verified": verified,
            "run_id": newest["run_id"], "attempt": newest["attempt"],
            "ci_topology": topology.version, "workflow_sha256": topology.workflow_sha256,
            "missing_jobs": sorted(topology.required_jobs - set(observed))}


def store_artifact(github, sha):
    """Newest non-expired BPR store artifact published for the exact SHA."""
    sha = _sha(sha)
    payload = github(f"actions/workflows/{ARTIFACT_WORKFLOW}/runs?branch={MAIN}&event=workflow_dispatch&per_page=30")
    runs = payload.get("workflow_runs") if type(payload) is dict else None
    if type(runs) is not list:
        raise ValueError("invalid-artifact-runs")
    matches = []
    for run in runs:
        if (type(run) is not dict or run.get("head_branch") != MAIN
                or run.get("path", "").split("@", 1)[0].rsplit("/", 1)[-1] != ARTIFACT_WORKFLOW
                or (run.get("repository") or {}).get("full_name") != REPO
                or run.get("display_title") != f"BPR release artifact {sha}"
                or type(run.get("id")) is not int or type(run.get("run_attempt")) is not int):
            continue
        matches.append(run)
    matches.sort(key=lambda run: (str(run.get("created_at") or ""), run["id"]), reverse=True)
    for run in matches[:MAX_ARTIFACT_RUNS]:
        expected = f"bpr-release-{sha}-{run['id']}-{run['run_attempt']}"
        listing = github(f"actions/runs/{run['id']}/artifacts?per_page=100")
        artifacts = listing.get("artifacts") if type(listing) is dict else None
        if type(artifacts) is not list or listing.get("total_count") != len(artifacts):
            continue
        found = [a for a in artifacts if a.get("name") == expected]
        if len(found) != 1 or type(found[0].get("id")) is not int:
            continue
        if found[0].get("expired") is False:
            digest = found[0].get("digest")
            return {"state": "listed", "artifact_id": found[0]["id"], "run_id": run["id"],
                    "attempt": run["run_attempt"], "name": expected,
                    "github_digest": digest if isinstance(digest, str) and GITHUB_DIGEST.fullmatch(digest) else None}
        return {"state": "expired", "artifact_id": None, "run_id": run["id"],
                "attempt": run["run_attempt"], "name": expected}
    return {"state": "missing", "artifact_id": None, "run_id": None, "attempt": None, "name": None}


def ancestry(github, sha):
    """Whether the exact SHA is contained in main, via GitHub compare."""
    sha = _sha(sha)
    payload = github(f"compare/{sha}...{MAIN}")
    if type(payload) is not dict:
        raise ValueError("invalid-compare")
    status = payload.get("status")
    on_main = status in ("ahead", "identical")
    if on_main and status == "ahead" and (payload.get("merge_base_commit") or {}).get("sha") != sha:
        on_main = False
    return {"on_main": on_main, "status": status if status in
            ("ahead", "behind", "diverged", "identical") else "unknown"}


def deployed(github, target):
    """Newest deployment record for the environment; a success needs its SHA."""
    if target not in TARGETS:
        raise ValueError("unsupported-release-target")
    payload = github(f"deployments?environment={target}&per_page=5")
    if type(payload) is not list:
        raise ValueError("invalid-deployments")
    rows = [row for row in payload if type(row) is dict and row.get("environment") == target
            and type(row.get("id")) is int]
    for row in sorted(rows, key=lambda item: item["id"], reverse=True)[:1]:
        statuses = github(f"deployments/{row['id']}/statuses?per_page=1")
        latest = statuses[0] if type(statuses) is list and statuses else {}
        ref = row.get("sha")
        return {"target": target, "deployment_id": row["id"],
                "sha": ref if isinstance(ref, str) and SHA.fullmatch(ref) else None,
                "state": str(latest.get("state") or "unknown")[:20],
                "created_at": _stamp(row.get("created_at"))}
    return {"target": target, "deployment_id": None, "sha": None, "state": "none", "created_at": None}


def eligibility(sha, target, *, on_main, ci, artifact, deployed_sha):
    """Pure gate. Every reason is explicit; no silent substitution of the SHA."""
    reasons = []
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        return {"eligible": False, "reasons": ["invalid-sha"]}
    if target not in TARGETS:
        return {"eligible": False, "reasons": ["unsupported-target"]}
    if on_main is not True:
        reasons.append("not-on-main")
    if not (type(ci) is dict and ci.get("verified") is True):
        reasons.append("full-ci-" + str((ci or {}).get("state", "none") if type(ci) is dict else "none"))
    if not (type(artifact) is dict and artifact.get("state") == "listed"):
        reasons.append("artifact-" + str((artifact or {}).get("state", "unknown") if type(artifact) is dict else "unknown"))
    adapter = ADAPTERS[target]
    if adapter["activation"] == "not-provisioned":
        reasons.append("target-not-provisioned")
    elif adapter["activation"] == "paused":
        reasons.append("environment-paused")
    elif adapter["activation"] == "blocked":
        reasons.append("operator-approval-required")
    elif adapter["activation"] != "active" or not adapter.get("workflow"):
        reasons.append("deploy-adapter-not-configured")
    if deployed_sha == sha:
        reasons.append("already-deployed")
    return {"eligible": not reasons, "reasons": reasons}


def release_delta(github, installed_sha, main_sha):
    """Bounded difference between the installed release and main HEAD.

    ``compare/installed...main``: ahead_by counts commits main has that the
    installed release lacks; behind_by counts local commits not on main.
    """
    installed_sha = _sha(installed_sha)
    main_sha = _sha(main_sha)
    result = {"installed_sha": installed_sha, "main_sha": main_sha}
    if installed_sha == main_sha:
        return dict(result, relation="same", ahead_by=0, behind_by=0)
    payload = github(f"compare/{installed_sha}...{MAIN}")
    if type(payload) is not dict:
        raise ValueError("invalid-compare")
    ahead, behind = payload.get("ahead_by"), payload.get("behind_by")
    if not all(type(value) is int and 0 <= value <= 10**6 for value in (ahead, behind)):
        raise ValueError("invalid-compare")
    return dict(result, relation="different", ahead_by=ahead, behind_by=behind,
                status=payload.get("status") if payload.get("status") in
                ("ahead", "behind", "diverged", "identical") else "unknown")


def release_overview(github, *, page=1, per_page=DEFAULT_PAGE_SIZE, deployed=None,
                     artifacts=None, now=None, installed=None, head_sha=None):
    """Display payload: bounded commits, CI per SHA, observed deployments.

    full_ci_verified is always False here: the list only knows the run
    conclusion, not the source-specific required jobs. A deploy request must verify
    Full CI and ancestry again for the exact SHA.

    main_sha is always the actual main head (first item of page 1), never
    the first item of the requested page. A valid ``head_sha`` (e.g. the
    cached page-1 head from portal.release_center_evidence) is reused
    without an extra GitHub call; otherwise page > 1 makes at most one
    bounded ``commits(page=1, per_page=1)`` lookup, and failure there
    yields ``None`` rather than mislabeling this page's first commit.
    """
    listing = commits(github, page, per_page)
    runs = main_ci(github)
    artifact_rows = artifacts if type(artifacts) is list else []
    deployed = deployed if type(deployed) is dict else {}
    installed_rows = {}
    for target in TARGETS:
        row = installed.get(target) if type(installed) is dict else None
        if (type(row) is dict and row.get("target") == target
                and row.get("state") in ("observed", "stale", "unknown", "not-provisioned")
                and (row.get("sha") is None or (isinstance(row.get("sha"), str)
                                               and SHA.fullmatch(row["sha"])))):
            installed_rows[target] = {key: row.get(key) for key in
                                      ("target", "sha", "state", "source", "observed_at")}
    rows = []
    for item in listing["commits"]:
        run = runs.get(item["sha"])
        state = RUN_STATES.get((run["status"], run["conclusion"]), "unknown") if run else "none"
        artifact = "unknown"
        for row in artifact_rows[:25]:
            if type(row) is dict and row.get("sha") == item["sha"] and row.get("artifact_state") in ("listed", "missing", "expired"):
                artifact = row["artifact_state"]
                break
        rows.append(dict(item,
                         ci={"state": state, "run_id": run["run_id"] if run else None,
                             "attempt": run["attempt"] if run else None},
                         artifact=artifact,
                         deployed_to=[target for target in TARGETS
                                      if (deployed.get(target) or {}).get("sha") == item["sha"]],
                         installed_to=[target for target in TARGETS
                                       if (installed_rows.get(target) or {}).get("sha") == item["sha"]],
                         full_ci_verified=False))
    main_sha = head_sha if isinstance(head_sha, str) and SHA.fullmatch(head_sha) else None
    if main_sha is None and page == 1:
        main_sha = listing["commits"][0]["sha"] if listing["commits"] else None
    elif main_sha is None:
        try:
            head = commits(github, page=1, per_page=1)
            main_sha = head["commits"][0]["sha"] if head["commits"] else None
        except (ValueError, OSError, RuntimeError):
            main_sha = None
    delta = {}
    for target, row in installed_rows.items():
        if not row.get("sha"):
            delta[target] = {"relation": "unknown", "reason": "installed-sha-unverified"}
            continue
        if main_sha is None:
            delta[target] = {"relation": "unknown", "reason": "main-head-unavailable"}
            continue
        try:
            delta[target] = release_delta(github, row["sha"], main_sha)
        except (ValueError, OSError, RuntimeError):
            # The SHAs differ (checked above); only the commit counts are unknown.
            delta[target] = {"relation": "different", "installed_sha": row["sha"],
                             "main_sha": main_sha, "ahead_by": None, "behind_by": None,
                             "reason": "compare-unavailable"}
    stamp = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    return {"captured": stamp.isoformat(), "page": listing["page"], "per_page": listing["per_page"],
            "main_sha": main_sha,
            "next_page_estimate": listing["next_page_estimate"], "commits": rows,
            "deployed": {target: deployed[target] for target in TARGETS
                         if type(deployed.get(target)) is dict},
            "installed": installed_rows, "release_delta": delta,
            "targets": {target: {"label": TARGET_LABELS[target],
                                 "activation": ADAPTERS[target]["activation"],
                                 "workflow": ADAPTERS[target]["workflow"]} for target in TARGETS},
            "scope": "read-only-inventory",
            "deploy_enabled": any(ADAPTERS[target]["activation"] == "active" for target in TARGETS)}


def correlation_id(sha, target, ci_run, ci_attempt, artifact_id):
    canonical = json.dumps({"sha": sha, "target": target, "ci_run": ci_run,
                            "ci_attempt": ci_attempt, "artifact_id": artifact_id},
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def plan(sha, target, ci, artifact, now=None):
    """Immutable request for an eligible SHA; raises instead of downgrading gates."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if type(ci) is not dict or ci.get("verified") is not True or type(ci.get("run_id")) is not int:
        raise ValueError("full-ci-not-verified")
    if type(artifact) is not dict or artifact.get("state") != "listed" or type(artifact.get("artifact_id")) is not int:
        raise ValueError("artifact-not-listed")
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or target not in TARGETS:
        raise ValueError("invalid-release-request")
    if not all(type(value) is int and value > 0 for value in
               (ci["run_id"], ci.get("attempt"), artifact["artifact_id"])):
        raise ValueError("invalid-release-reference")
    if target == "production":
        _production_artifact(artifact.get("run_id"), artifact.get("attempt"),
                             artifact["artifact_id"], artifact.get("github_digest"))
    return {"schema": SCHEMA, "state": "requested", "sha": sha, "target": target,
            "ci_run": ci["run_id"], "ci_attempt": ci.get("attempt"),
            "artifact_id": artifact["artifact_id"],
            "publisher_run": artifact.get("run_id"), "publisher_attempt": artifact.get("attempt"),
            "github_digest": artifact.get("github_digest"),
            "correlation_id": correlation_id(sha, target, ci["run_id"], ci.get("attempt"), artifact["artifact_id"]),
            "created": now.astimezone(dt.timezone.utc).isoformat(), "immutable": True,
            "deployment_authorized": False}


def same_request(left, right):
    """Idempotency key: same SHA, target, CI run and artifact means one request."""
    keys = ("sha", "target", "ci_run", "ci_attempt", "artifact_id",
            "publisher_run", "publisher_attempt", "github_digest")
    return type(left) is dict and type(right) is dict and all(left.get(k) == right.get(k) for k in keys)


def transition(request, state):
    """Closed state machine; never skips verification on the way to success."""
    if type(request) is not dict or request.get("schema") != SCHEMA:
        raise ValueError("invalid-request")
    current = request.get("state")
    if current not in STATES or state not in TRANSITIONS.get(current, ()):
        raise ValueError("invalid-transition")
    return dict(request, state=state)


def _production_artifact(run, attempt, artifact_id, digest):
    if (not all(type(value) is int and 0 < value < 10**16
                for value in (run, attempt, artifact_id))
            or not isinstance(digest, str) or not GITHUB_DIGEST.fullmatch(digest)):
        raise ValueError("production-artifact-pin-required")


def workflow_inputs(request, authorization):
    """Pure payload construction; not an authorization or a dispatch."""
    if type(request) is not dict or request.get("schema") != SCHEMA:
        raise ValueError("invalid-request")
    sha = _sha(request.get("sha"))
    target = request.get("target")
    if target == "production":
        if authorization != PROD_AUTHORIZATION:
            raise ValueError("authorization-required")
        _production_artifact(request.get("publisher_run"), request.get("publisher_attempt"),
                             request.get("artifact_id"), request.get("github_digest"))
        return {"source": sha, "target": target,
                "publisher_run": str(request["publisher_run"]),
                "publisher_attempt": str(request["publisher_attempt"]),
                "expected_artifact_id": str(request["artifact_id"]),
                "expected_github_digest": request["github_digest"],
                "authorization": authorization}
    if target == "qa":
        if authorization != QA_AUTHORIZATION:
            raise ValueError("authorization-required")
        return {"sha": sha, "authorization": authorization}
    raise ValueError("unsupported-target")


def dispatch(github, request, *, authorization=None):
    """Dispatch only the reviewed adapter with exact, pre-validated inputs."""
    if type(request) is not dict or request.get("schema") != SCHEMA or request.get("state") not in ("queued", "requested"):
        return {"dispatched": False, "reason": "invalid-request"}
    target = request.get("target")
    if target not in TARGETS:
        return {"dispatched": False, "reason": "unsupported-target"}
    adapter = ADAPTERS[target]
    if adapter["activation"] == "not-provisioned":
        return {"dispatched": False, "reason": "target-not-provisioned"}
    if not adapter.get("workflow"):
        return {"dispatched": False, "reason": "deploy-adapter-not-configured"}
    if adapter["activation"] == "blocked":
        return {"dispatched": False, "reason": "operator-approval-required"}
    if adapter["activation"] != "active":
        return {"dispatched": False, "reason": "environment-" + adapter["activation"]}
    sha = request.get("sha")
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        return {"dispatched": False, "reason": "invalid-sha"}
    if request["state"] != "queued":
        return {"dispatched": False, "reason": "request-not-queued"}
    if (not all(type(request.get(key)) is int and request[key] > 0
                for key in ("ci_run", "ci_attempt", "artifact_id"))
            or request.get("correlation_id") != correlation_id(
                sha, target, request["ci_run"], request["ci_attempt"], request["artifact_id"])):
        return {"dispatched": False, "reason": "invalid-correlation"}
    try:
        inputs = workflow_inputs(request, authorization)
    except ValueError as exc:
        return {"dispatched": False, "reason": str(exc)}
    github(f"actions/workflows/{adapter['workflow']}/dispatches",
           method="POST", body={"ref": MAIN, "inputs": inputs})
    return {"dispatched": True, "workflow": adapter["workflow"], "correlation_id": request.get("correlation_id")}


def track(github, run_id):
    """Map an exact workflow run to a release state; never optimistic."""
    if type(run_id) is not int or run_id <= 0:
        raise ValueError("invalid-run")
    run = github(f"actions/runs/{run_id}")
    if type(run) is not dict or run.get("id") != run_id:
        raise ValueError("invalid-run")
    state = RUN_STATES.get((run.get("status"), run.get("conclusion")), "unknown")
    # A green workflow is not evidence of an installed release. The workflow
    # head SHA is not the candidate input; a separate host receipt must verify it.
    if state == "succeeded":
        state = "verifying"
    return {"run_id": run_id, "state": state, "sha": run.get("head_sha") if
            isinstance(run.get("head_sha"), str) and SHA.fullmatch(run["head_sha"]) else None,
            "attempt": run.get("run_attempt") if type(run.get("run_attempt")) is int else None}


def rollback_target(history, target, current_sha):
    """Most recent previously succeeded release for the same target, if any.

    Newest-first, matching release_ledger.rollback_target semantics: the
    ledger is append-only chronological, so the last matching row wins.
    """
    if target not in TARGETS:
        raise ValueError("unsupported-release-target")
    for row in reversed(list(history or [])):
        if (type(row) is dict and row.get("target") == target and row.get("state") == "succeeded"
                and row.get("verified") is True and isinstance(row.get("sha"), str)
                and SHA.fullmatch(row["sha"]) and row["sha"] != current_sha):
            return row["sha"]
    return None
