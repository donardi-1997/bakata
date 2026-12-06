"""Read-only release workflow history, not deployment or artifact verification."""
import re

REPO = "donardi-1997/bakata"
PLAN = ".github/workflows/ops-release-plan.yml"
PUBLISH = ".github/workflows/bpr-release-artifact.yml"
PLAN_TITLE = re.compile(r"BCO plan (production|qa) ([0-9a-f]{40})")
PUBLISH_TITLE = re.compile(r"BPR release artifact ([0-9a-f]{40})")

def positive_int(value):
    return type(value) is int and value > 0

def summarize(run, workflow, artifacts=None):
    if (not isinstance(run, dict) or workflow not in (PLAN, PUBLISH)
            or run.get("path", "").split("@",1)[0] != workflow
            or run.get("repository", {}).get("full_name") != REPO
            or run.get("head_branch") != "main" or run.get("event") != "workflow_dispatch"
            or not positive_int(run.get("id")) or not positive_int(run.get("run_attempt"))):
        return None
    title = run.get("display_title")
    match = (PLAN_TITLE if workflow == PLAN else PUBLISH_TITLE).fullmatch(title if isinstance(title,str) else "")
    if not match:
        return None
    target, sha = match.groups() if workflow == PLAN else (None, match.group(1))
    rid, attempt = run["id"], run["run_attempt"]
    expected = f"ops-release-plan-{rid}-{attempt}" if workflow == PLAN else f"bpr-release-{sha}-{rid}-{attempt}"
    artifact_state = "unknown"
    artifact_id = None
    if isinstance(artifacts, list):
        matches = [x for x in artifacts if x.get("name") == expected]
        if not matches:
            artifact_state = "missing"
        elif len(matches) == 1 and positive_int(matches[0].get("id")):
            if matches[0].get("expired") is True:
                artifact_state = "expired"
            elif matches[0].get("expired") is False:
                artifact_state = "listed"
                artifact_id = matches[0]["id"]
    return {"kind":"plan" if workflow == PLAN else "artifact", "target":target,
            "candidate_sha":sha, "run_id":rid, "attempt":attempt,
            "state":run.get("conclusion") or run.get("status") or "unknown",
            "time":str(run.get("created_at",""))[:30], "artifact_state":artifact_state,
            "artifact_id":artifact_id}

def collect_history(github):
    results = []
    sources = {}
    for workflow in (PLAN, PUBLISH):
        try:
            payload = github(f"actions/workflows/{workflow.rsplit('/',1)[1]}/runs?branch=main&event=workflow_dispatch&per_page=4")
            runs = payload["workflow_runs"]
            if not isinstance(runs,list):
                raise ValueError("invalid run list")
            sources[workflow] = True
        except (RuntimeError, KeyError, AttributeError, TypeError, ValueError):
            sources[workflow] = False
            continue
        for run in runs[:4]:
            row = summarize(run,workflow)
            if not row:
                continue
            if run.get("status") == "completed":
                try:
                    listing = github(f"actions/runs/{row['run_id']}/artifacts?per_page=100")
                    # Do not infer absence from a truncated page.
                    if isinstance(listing.get("artifacts"),list) and listing.get("total_count") == len(listing["artifacts"]):
                        row = summarize(run,workflow,listing["artifacts"])
                except (RuntimeError, KeyError, AttributeError, TypeError, ValueError):
                    pass
            results.append(row)
    results.sort(key=lambda row:row["time"],reverse=True)
    return results,sources


def collect_job_summaries(github, history):
    """Only bounded, attempt-scoped job metadata; never logs or artifacts."""
    result = []
    for row in history[:2]:
        rid, attempt = row.get("run_id"), row.get("attempt")
        if not positive_int(rid) or not positive_int(attempt):
            continue
        try:
            payload = github(f"actions/runs/{rid}/attempts/{attempt}/jobs?per_page=30")
            jobs = payload["jobs"]
            if not isinstance(jobs,list) or payload.get("total_count") != len(jobs) or len(jobs)>30:
                continue
            for job in jobs:
                if (not isinstance(job,dict) or job.get("run_id") != rid or not positive_int(job.get("id"))
                        or job.get("run_attempt") != attempt):
                    continue
                steps = job.get("steps", [])
                failed = [str(s.get("name","Paso"))[:100] for s in steps[:100]
                          if isinstance(s,dict) and s.get("conclusion")=="failure"] if isinstance(steps,list) else []
                result.append({"run_id":rid,"attempt":attempt,"job_id":job["id"],
                               "name":str(job.get("name","Job"))[:120],
                               "state":job.get("conclusion") or job.get("status") or "unknown",
                               "failed_steps":", ".join(failed[:5])})
        except (RuntimeError, KeyError, TypeError, AttributeError, ValueError):
            continue
    return result
