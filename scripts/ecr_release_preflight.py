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
ALPINE_MATRIX = {
    "intelligence": ("services/intelligence/Dockerfile", "services/intelligence"),
    "coordinator": ("infra/research-aws/coordinator.Dockerfile", "."),
    "proxy-aws": ("infra/research-aws/proxy-aws.Dockerfile", "."),
    "proxy": ("infra/research-aws/proxy.Dockerfile", "."),
    "live-proxy": ("infra/research-aws/live-proxy.Dockerfile", "."),
}
ALPINE_TARGETS = set(ALPINE_MATRIX)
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


def baseline_pins():
    from security_promotion_plan import QA_DB, DB, PY, WP, RESEARCH_WP, CLI
    return {f"image-{i:02d}": pin for i, pin in enumerate(
        sorted((QA_DB, DB, PY, WP, RESEARCH_WP, CLI)), 1)}


def matrix_label(name):
    # GitHub truncates the local generated matrix name to 100 characters
    # before prepending the reusable workflow caller name. Full image
    # identity is checked separately in verify_baseline.
    return name if len(name) <= 100 else name[:97] + "..."


def baseline_names():
    return {matrix_label(f"images ({key}, {pin})"): key
            for key, pin in baseline_pins().items()}


def alpine_name(target):
    return matrix_label("python-alpine-compatibility (" +
                        ", ".join((target, *ALPINE_MATRIX[target])) + ")")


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
    return check_jobs(run, jobs, commit, run_id, attempt, prefix)


def check_jobs(run, jobs, commit, run_id, attempt, prefix):
    """Verify expanded security jobs after the caller checks run/ref identity."""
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
        require(names.pop(alpine_name(target), {}).get("conclusion") == "success", "Alpine candidate failed")
    gate = names.pop("security-gate", {})
    expected_baseline = baseline_names()
    require(set(names) == set(expected_baseline), "baseline matrix identity mismatch")
    baseline = set()
    failures = 0
    for name, job in names.items():
        key = expected_baseline[name]
        require(key not in baseline, "duplicate baseline job: " + name)
        baseline.add(key)
        require(job.get("conclusion") in {"success", "failure"}, "baseline scan missing")
        if job["conclusion"] == "failure":
            failures += 1
            failed = [s["name"] for s in job.get("steps", []) if s.get("conclusion") == "failure"]
            require(failed == ["Scan pinned image for high and critical vulnerabilities"], "unexpected baseline failure")
    require(baseline == set(baseline_pins()), "baseline matrix mismatch")
    if failures:
        require(run.get("conclusion") == "failure" and gate.get("conclusion") == "failure",
                "bootstrap must not bypass the existing security gate")
        require([s["name"] for s in gate.get("steps", []) if s.get("conclusion") == "failure"]
                == ["Require successful jobs and complete, clean security evidence"], "unexpected gate failure")
    else:
        require(run.get("conclusion") == "success" and gate.get("conclusion") == "success", "security gate failed")
    return failures


def verify_baseline(root, jobs, run_id, attempt):
    """Prove failures are actual findings, not a crashed or missing scanner."""
    from security_gate import _validate_report, _validate_sbom
    pins = baseline_pins()
    expected = {f"supply-{key}-{run_id}-{attempt}" for key in pins}
    require(root.is_dir() and not root.is_symlink()
            and {p.name for p in root.iterdir()} == expected, "baseline evidence set mismatch")
    statuses = {}
    expected_names = baseline_names()
    for job in jobs:
        name = job["name"].removeprefix(BOOTSTRAP_PREFIX)
        if name.startswith("images ("):
            require(name in expected_names, "unexpected baseline job identity")
            key = expected_names[name]
            require(key not in statuses, "duplicate baseline result")
            statuses[key] = job["conclusion"]
    require(set(statuses) == set(pins), "baseline job set mismatch")
    totals = {}
    for key, pin in sorted(pins.items()):
        directory = root / f"supply-{key}-{run_id}-{attempt}"
        require(directory.is_dir() and not directory.is_symlink(), "unsafe baseline directory")
        expected_files = {"image.txt", "vulnerabilities.json", "sbom.cdx.json"}
        require({p.name for p in directory.iterdir()} == expected_files
                and all(p.is_file() and not p.is_symlink() for p in directory.iterdir()),
                "missing or unsafe baseline files")
        require((directory / "image.txt").read_text(encoding="utf-8").strip() == pin,
                "baseline image identity mismatch")
        result = _validate_report(directory / "vulnerabilities.json", pin)
        _validate_sbom(directory / "sbom.cdx.json")
        has_findings = bool(result["high"] or result["critical"])
        require(statuses[key] == ("failure" if has_findings else "success"),
                "baseline scan conclusion does not match actual findings: " + key)
        totals[key] = {"high": result["high"], "critical": result["critical"],
                       "report_sha256": sha256(directory / "vulnerabilities.json")}
    return totals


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
    for name in ("run", "jobs", "bundles", "evidence", "baseline", "out"):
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
    baseline = verify_baseline(args.baseline, jobs, args.run_id, args.attempt)
    require(sum(bool(v["high"] or v["critical"]) for v in baseline.values()) == failures,
            "baseline failure count mismatch")
    result["baseline_scan_failures"] = failures
    result["baseline_scan_evidence"] = baseline
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
