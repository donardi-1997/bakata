#!/usr/bin/env python3
"""Read-only bootstrap ECR release preflight. Never grants publication or deployment."""
import argparse
import hashlib
import json
from pathlib import Path
import re

REPOSITORY = "donardi-1997/bakata"
REF = "release/ecr-bootstrap"
WORKFLOW = ".github/workflows/security-supply-chain.yml"
BOOTSTRAP_WORKFLOW = ".github/workflows/ecr-bootstrap-build.yml"
BOOTSTRAP_PREFIX = "Bootstrap security validation / "
GROUPS = {
    "candidate-bundle": {"mariadb", "wordpress-cli", "intelligence", "coordinator", "proxy-aws", "proxy", "live-proxy"},
    "next-candidate-bundle": {"mariadb-qa", "wordpress-fpm", "nginx"},
    "derived-candidate-bundle": {"bqi-wp-cli", "research-worker", "research-live-worker"},
}
TARGETS = set().union(*GROUPS.values())
SINGLE_JOBS = {
    "inventory", "mariadb-gosu-pilot", "consolidated-candidates",
    "mariadb-qa-official-alternative", "wordpress-fpm-alpine-alternative",
    "fpm-store-integration", "derived-wordpress-images", "consolidated-derived-candidates",
    "consolidated-next-candidates", "consolidated-release-evidence", "fpm-root-store-restore",
}
PYTHON_TARGETS = {"coordinator", "agentcore-pilot"}
ALPINE_TARGETS = {"intelligence", "coordinator", "proxy-aws", "proxy", "live-proxy"}
SHA = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    data = {}
    for key, value in pairs:
        require(key not in data, "duplicate JSON key: " + key)
        data[key] = value
    return data


def read(path):
    require(path.is_file() and not path.is_symlink(), "missing or unsafe file: " + str(path))
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def sha256(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_run(run, jobs, commit, run_id, attempt):
    require(SHA.fullmatch(commit), "invalid commit")
    source = (run.get("event"), run.get("path"))
    require(source in {("workflow_dispatch", WORKFLOW), ("push", BOOTSTRAP_WORKFLOW)},
            "unexpected candidate workflow event or path")
    prefix = BOOTSTRAP_PREFIX if source == ("push", BOOTSTRAP_WORKFLOW) else ""
    require(str(run.get("id")) == run_id and str(run.get("run_attempt")) == attempt
            and run.get("head_sha") == commit and run.get("head_branch") == REF
            and run.get("head_repository", {}).get("full_name") == REPOSITORY
            and run.get("repository", {}).get("full_name") == REPOSITORY
            and run.get("status") == "completed", "source run is not exact reviewed-ref validation")
    names = {}
    for job in jobs:
        raw_name = job["name"]
        require(raw_name.startswith(prefix), "unexpected reusable workflow job prefix")
        name = raw_name[len(prefix):]
        require(name not in names and job.get("status") == "completed"
                and job.get("head_sha") == commit and str(job.get("run_id")) == run_id
                and str(job.get("run_attempt")) == attempt, "invalid or duplicate job: " + name)
        names[name] = job
    for name in SINGLE_JOBS:
        require(names.pop(name, {}).get("conclusion") == "success", "required job failed: " + name)
    for target in PYTHON_TARGETS:
        require(names.pop(f"python ({target})", {}).get("conclusion") == "success", "Python scan failed")
    for target in ALPINE_TARGETS:
        matching = [name for name in names if name.startswith(f"python-alpine-compatibility ({target}, ") and name.endswith(")")]
        require(len(matching) == 1 and names.pop(matching[0]).get("conclusion") == "success", "Alpine candidate failed")
    gate = names.pop("security-gate", {})
    baseline = set()
    failures = 0
    for name, job in names.items():
        match = re.fullmatch(r"images \((image-0[1-6]), .+\)", name)
        require(match and match[1] not in baseline, "unexpected or duplicate baseline job: " + name)
        baseline.add(match[1])
        require(job.get("conclusion") in {"success", "failure"}, "baseline scan missing")
        if job["conclusion"] == "failure":
            failures += 1
            failed = [s["name"] for s in job.get("steps", []) if s.get("conclusion") == "failure"]
            require(failed == ["Scan pinned image for high and critical vulnerabilities"], "unexpected baseline failure")
    require(baseline == {f"image-0{i}" for i in range(1, 7)}, "baseline matrix mismatch")
    if failures:
        require(run.get("conclusion") == "failure" and gate.get("conclusion") == "failure",
                "bootstrap must not bypass the existing security gate")
        require([s["name"] for s in gate.get("steps", []) if s.get("conclusion") == "failure"]
                == ["Require successful jobs and complete, clean security evidence"], "unexpected gate failure")
    else:
        require(run.get("conclusion") == "success" and gate.get("conclusion") == "success", "security gate failed")
    return failures


def verify_evidence(root, evidence, commit, run_id, attempt, verify_bundle):
    prov = {"source_commit": commit, "repository": REPOSITORY, "run_id": run_id, "run_attempt": attempt}
    index_path = evidence / "index.json"
    plan_path = evidence / "promotion-plan.json"
    index, plan = read(index_path), read(plan_path)
    for item in (index, plan):
        require(item.get("schema") == 1 and item.get("platform") == "linux/amd64"
                and all(item.get(k) == v for k, v in prov.items()), "release evidence provenance mismatch")
    require(index.get("status") == "verified-ci-candidates-not-deployment-approved", "invalid candidate status")
    require(plan.get("status") == "blocked-pending-reviewed-promotion"
            and plan.get("registry_publication_authorized") is False
            and plan.get("deployment_authorized") is False
            and plan.get("release_index_sha256") == sha256(index_path), "invalid promotion plan")
    entries = index["candidates"]
    require(set(entries) == TARGETS, "incomplete candidate index")
    expected = {target: f"{prefix}-{target}-{run_id}-{attempt}" for prefix, targets in GROUPS.items() for target in targets}
    require({p.name for p in root.iterdir()} == set(expected.values()), "unexpected bundle directory set")
    images = {}
    for target, name in sorted(expected.items()):
        directory = root / name
        require(directory.is_dir() and not directory.is_symlink(), "unsafe bundle directory")
        entry = entries[target]
        m = read(directory / "manifest.json")
        require(entry.get("artifact") == name and entry.get("manifest_sha256") == sha256(directory / "manifest.json")
                and DIGEST.fullmatch(entry.get("image_id", "")) and HASH.fullmatch(entry.get("archive_sha256", ""))
                and m.get("target") == target and m.get("image_id") == entry["image_id"]
                and m.get("sha256", {}).get("image.tar.gz") == entry["archive_sha256"], "bundle/index mismatch")
        require(verify_bundle(directory, commit, REPOSITORY, run_id, attempt) == m, "bundle verification mismatch")
        images[target] = {"repository": "bakata/runtime/" + target, "image_id": m["image_id"],
                          "archive_sha256": entry["archive_sha256"], "manifest_sha256": entry["manifest_sha256"],
                          "artifact": name, "registry_manifest_digest": None}
    return {"schema": 1, **prov, "platform": "linux/amd64", "status": "preflight-verified-not-authorized",
            "release_index_sha256": sha256(index_path), "images": images,
            "publication_authorized": False, "deployment_authorized": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "jobs", "bundles", "evidence", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("commit", "run-id", "attempt"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    require(re.fullmatch(r"[1-9][0-9]*", args.run_id) and re.fullmatch(r"[1-9][0-9]*", args.attempt), "invalid run identifiers")
    pages = read(args.jobs)
    require(isinstance(pages, list) and pages, "missing job pages")
    jobs = [job for page in pages for job in page["jobs"]]
    require(len(jobs) == pages[0]["total_count"], "incomplete job pagination")
    failures = check_run(read(args.run), jobs, args.commit, args.run_id, args.attempt)
    from security_candidate_bundle import verify
    result = verify_evidence(args.bundles, args.evidence, args.commit, args.run_id, args.attempt, verify)
    result["baseline_scan_failures"] = failures
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
