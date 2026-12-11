#!/usr/bin/env python3
"""Local, non-authorizing preparation of an exact reviewed solo ECR build.

No AWS APIs, Docker, role assumption, environment-variable simulation or
publication. The separate publisher must reverify this evidence and require
a fresh explicit owner approval. The existing protected OIDC path is unchanged.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
from urllib.parse import urlencode
import zipfile

from ecr_release_preflight import (
    REPOSITORY, SHA, HASH, GROUPS, TARGETS, baseline_pins, check_jobs,
    read, require, sha256, verify_baseline, verify_evidence,
)
from security_candidate_bundle import verify
from security_promotion_plan import inventory_by_path, plan as promotion_plan

ACCOUNT = "765761474007"
REGION = "us-east-1"
REPO_ID = 1472601840
OWNER_ID = 306037785
REF = "release/ecr-solo-candidate"
WORKFLOW = ".github/workflows/ecr-solo-candidate-build.yml"
PREFIX = "Solo candidate security validation / "
ROLE_NAME = "BakataEcrSoloCandidatePublisher"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/{ROLE_NAME}"
ROOT = Path(__file__).resolve().parents[1]
API = "repos/" + REPOSITORY + "/"
NUMBER = re.compile(r"[1-9][0-9]*")
MAX_ZIP = 4 * 1024 ** 3
MAX_UNPACK = 8 * 1024 ** 3
BUNDLE_FILES = {"manifest.json", "image.tar.gz", "vulnerabilities.json",
                "sbom.cdx.json", "Dockerfile", "build-evidence.txt"}
BASELINE_FILES = {"image.txt", "vulnerabilities.json", "sbom.cdx.json"}
INDEX_FILES = {"index.json", "promotion-plan.json", "SHA256SUMS"}


def gh(path, *, paginate=False):
    # All paths are constructed against the fixed repository, not supplied URLs.
    require(path == API.rstrip("/") or path.startswith(API), "wrong GitHub repository")
    args = ["gh", "api", "--method", "GET"]
    if paginate:
        args += ["--paginate", "--slurp"]
    return json.loads(subprocess.check_output(args + [path], text=True, timeout=120))


def pages_list(pages, field):
    require(type(pages) is list and pages and all(type(p) is dict for p in pages),
            "missing API pages")
    count = pages[0].get("total_count")
    require(type(count) is int and 0 <= count <= 1000
            and all(p.get("total_count") == count and type(p.get(field)) is list for p in pages),
            "inconsistent API pagination")
    rows = [row for p in pages for row in p[field]]
    require(len(rows) == count and all(type(row) is dict for row in rows),
            "incomplete API pagination")
    return rows


def checkout(source):
    require(type(source) is str and SHA.fullmatch(source), "invalid reviewed source SHA")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"],
                                    cwd=ROOT, text=True)
    require(head == source and not dirty, "reviewed checkout is not exact and clean")


def identity(row, commit, run_id, attempt):
    require(type(row) is dict and row.get("path") == WORKFLOW
            and row.get("event") == "push" and row.get("head_branch") == REF
            and row.get("head_sha") == commit and type(row.get("id")) is int
            and str(row["id"]) == run_id and type(row.get("run_attempt")) is int
            and str(row["run_attempt"]) == attempt
            and row.get("status") == "completed"
            and row.get("conclusion") in {"failure", "success"}
            and type(row.get("repository")) is dict
            and row["repository"].get("id") == REPO_ID
            and row["repository"].get("full_name") == REPOSITORY
            and type(row.get("head_repository")) is dict
            and row["head_repository"].get("id") == REPO_ID
            and row["head_repository"].get("full_name") == REPOSITORY,
            "not the exact reviewed solo candidate build")


def current_run(commit, run_id, attempt, get=gh):
    require(type(commit) is str and SHA.fullmatch(commit)
            and type(run_id) is str and NUMBER.fullmatch(run_id)
            and type(attempt) is str and NUMBER.fullmatch(attempt),
            "invalid source identifiers")
    repo = get(API.rstrip("/"))
    require(repo.get("id") == REPO_ID and repo.get("full_name") == REPOSITORY
            and repo.get("owner", {}).get("id") == OWNER_ID,
            "repository identity mismatch")
    branch = get(API + "git/ref/heads/" + REF)
    require(branch.get("ref") == "refs/heads/" + REF
            and branch.get("object", {}).get("type") == "commit"
            and branch["object"].get("sha") == commit, "reviewed build ref changed")
    query = urlencode({"branch": REF, "event": "push", "head_sha": commit, "per_page": 100})
    runs = pages_list(get(API + "actions/workflows/ecr-solo-candidate-build.yml/runs?" + query,
                          paginate=True), "workflow_runs")
    require(runs and all(type(r.get("run_number")) is int and r["run_number"] > 0
                         and type(r.get("id")) is int and r["id"] > 0
                         and type(r.get("run_attempt")) is int and r["run_attempt"] > 0
                         and r.get("head_sha") == commit and r.get("head_branch") == REF
                         and r.get("event") == "push" and r.get("path") == WORKFLOW for r in runs),
            "invalid or absent candidate runs")
    require(len({r["id"] for r in runs}) == len(runs)
            and len({r["run_number"] for r in runs}) == len(runs), "duplicate candidate run")
    newest = max(runs, key=lambda r: r["run_number"])
    identity(newest, commit, run_id, attempt)
    endpoint = API + f"actions/runs/{run_id}/attempts/{attempt}"
    run = get(endpoint)
    identity(run, commit, run_id, attempt)
    jobs = pages_list(get(endpoint + "/jobs?per_page=100", paginate=True), "jobs")
    require(len(jobs) <= 100 and all(type(j.get("id")) is int and j["id"] > 0 for j in jobs)
            and len({j["id"] for j in jobs}) == len(jobs), "invalid job IDs")
    failures = check_jobs(run, jobs, commit, run_id, attempt, PREFIX)
    return jobs, failures


def expected_artifacts(run_id, attempt):
    suffix = f"-{run_id}-{attempt}"
    result = {f"{prefix}-{target}{suffix}": ("bundles", BUNDLE_FILES)
              for prefix, targets in GROUPS.items() for target in targets}
    result.update({f"supply-{key}{suffix}": ("baseline", BASELINE_FILES)
                   for key in baseline_pins()})
    result["consolidated-release-evidence" + suffix] = ("evidence", INDEX_FILES)
    require(len(result) == 20, "artifact contract mismatch")
    return result


def select_artifacts(rows, commit, run_id, attempt):
    expected = expected_artifacts(run_id, attempt)
    result = {}
    seen = set()
    for row in rows:
        name = row.get("name")
        if name not in expected:
            continue
        artifact_id, size, digest = row.get("id"), row.get("size_in_bytes"), row.get("digest")
        source = row.get("workflow_run")
        require(name not in result and type(artifact_id) is int and artifact_id > 0
                and artifact_id not in seen and type(size) is int and 0 < size <= MAX_ZIP
                and type(digest) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                and row.get("expired") is False and type(source) is dict
                and type(source.get("id")) is int and str(source["id"]) == run_id
                and source.get("repository_id") == REPO_ID
                and source.get("head_repository_id") == REPO_ID
                and source.get("head_branch") == REF and source.get("head_sha") == commit,
                "unsafe, duplicate, expired or cross-source artifact")
        result[name] = {"id": artifact_id, "size": size, "digest": digest}
        seen.add(artifact_id)
    require(set(result) == set(expected), "incomplete candidate artifact inventory")
    return result


def extract_zip(archive, destination, meta, expected):
    require(archive.is_file() and not archive.is_symlink()
            and archive.stat().st_size == meta["size"]
            and "sha256:" + sha256(archive) == meta["digest"], "artifact ZIP digest/size mismatch")
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        names = [x.filename for x in entries]
        require(set(names) == expected and len(names) == len(expected)
                and sum(x.file_size for x in entries) <= MAX_UNPACK,
                "unexpected or oversized archive entries")
        for entry in entries:
            kind = stat.S_IFMT(entry.external_attr >> 16)
            require(not entry.is_dir() and kind in (0, stat.S_IFREG)
                    and not entry.flag_bits & 1, "unsafe ZIP member")
        destination.mkdir(parents=True, exist_ok=False)
        for entry in entries:
            # Expected names are flat, fixed names; do not use extractall.
            with z.open(entry) as src, (destination / entry.filename).open("xb") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)


def download(meta, destination):
    with destination.open("xb") as out:
        subprocess.run(["gh", "api", "--method", "GET",
                        API + f"actions/artifacts/{meta['id']}/zip"],
                       stdout=out, check=True, timeout=1800)


def write_new(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")


def normalize_security_job_names(jobs):
    # The solo caller prefix was checked by check_jobs. Only normalize names
    # for the existing report verifier; never rewrite run/ref metadata.
    require(all(j["name"].startswith(PREFIX) for j in jobs), "unexpected solo job prefix")
    return [dict(j, name=j["name"].removeprefix(PREFIX)) for j in jobs]


def inspect_files(work, commit, run_id, attempt, jobs, failures, artifacts):
    expected = expected_artifacts(run_id, attempt)
    require(set(artifacts) == set(expected), "incomplete artifact metadata")
    for name, (group, files) in sorted(expected.items()):
        destination = work / group if group == "evidence" else work / group / name
        extract_zip(work / "zips" / (str(artifacts[name]["id"]) + ".zip"),
                    destination, artifacts[name], files)
    receipt = verify_evidence(work / "bundles", work / "evidence", commit, run_id, attempt, verify)
    baseline = verify_baseline(work / "baseline", normalize_security_job_names(jobs), run_id, attempt)
    require(sum(bool(v["high"] or v["critical"]) for v in baseline.values()) == failures,
            "baseline findings mismatch")
    idx = work / "evidence/index.json"
    actual_plan = read(work / "evidence/promotion-plan.json")
    prov = {"source_commit": commit, "repository": REPOSITORY, "run_id": run_id, "run_attempt": attempt}
    recomputed = promotion_plan(inventory_by_path(ROOT), read(idx), prov)
    recomputed["release_index_sha256"] = sha256(idx)
    require(actual_plan == recomputed, "promotion ledger differs from reviewed source")
    checksums = (work / "evidence/SHA256SUMS").read_text(encoding="utf-8").splitlines()
    require(set(checksums) == {sha256(idx) + "  index.json",
                             sha256(work / "evidence/promotion-plan.json") + "  promotion-plan.json"}
            and len(checksums) == 2, "release evidence checksums mismatch")
    return {"schema": 1, "status": "solo-preflight-verified-not-authorized",
            "account": ACCOUNT, "region": REGION, "publisher_role_arn": ROLE_ARN,
            "source_ref": REF, "workflow": WORKFLOW, **prov,
            "release_index_sha256": receipt["release_index_sha256"],
            "promotion_plan_sha256": sha256(work / "evidence/promotion-plan.json"),
            "images": receipt["images"], "artifacts": artifacts,
            "baseline_scan_evidence": baseline, "baseline_scan_failures": failures,
            "publication_authorized": False, "deployment_authorized": False}


def prepare(commit, run_id, attempt, work):
    checkout(commit)
    jobs, failures = current_run(commit, run_id, attempt)
    endpoint = API + f"actions/runs/{run_id}/artifacts?per_page=100"
    artifacts = select_artifacts(pages_list(gh(endpoint, paginate=True), "artifacts"),
                                 commit, run_id, attempt)
    # New directory only; interrupted work is not reusable as a verified receipt.
    work.mkdir(parents=True, exist_ok=False)
    (work / "zips").mkdir()
    for _, meta in sorted(artifacts.items()):
        download(meta, work / "zips" / (str(meta["id"]) + ".zip"))
    receipt = inspect_files(work, commit, run_id, attempt, jobs, failures, artifacts)
    # Close the ref/run/attempt and artifact listing race across downloads.
    checkout(commit)
    after_jobs, after_failures = current_run(commit, run_id, attempt)
    require(after_jobs == jobs and after_failures == failures, "build evidence changed during preflight")
    require(select_artifacts(pages_list(gh(endpoint, paginate=True), "artifacts"),
                             commit, run_id, attempt) == artifacts, "artifact inventory changed")
    write_new(work / "preflight.json", receipt)
    return sha256(work / "preflight.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    digest = prepare(args.reviewed_sha, args.run_id, args.attempt, args.out.resolve())
    print(json.dumps({"status": "solo-preflight-verified-not-authorized",
                      "preflight_sha256": digest, "publication_authorized": False,
                      "deployment_authorized": False}))


if __name__ == "__main__":
    main()
