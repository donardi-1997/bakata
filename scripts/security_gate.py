#!/usr/bin/env python3
"""Fail-closed aggregate for the complete supply-chain security workflow."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

from security_scan_summary import summarize


EXPECTED_SECURITY_JOBS = frozenset({
    "inventory",
    "python",
    "images",
    "mariadb-gosu-pilot",
    "python-alpine-compatibility",
    "consolidated-candidates",
    "mariadb-qa-official-alternative",
    "wordpress-fpm-alpine-alternative",
    "fpm-store-integration",
    "derived-wordpress-images",
    "consolidated-derived-candidates",
    "consolidated-next-candidates",
    "consolidated-release-evidence",
    "fpm-root-store-restore",
})

REPORT_COUNTS = {
    "supply-python-coordinator": 1,
    "supply-python-agentcore-pilot": 1,
    "supply-python-final-coordinator": 1,
    "supply-python-final-intelligence": 1,
    "supply-python-final-proxy": 1,
    "supply-python-final-proxy-aws": 1,
    "supply-python-final-live-proxy": 1,
    "supply-mariadb-gosu": 2,
    "supply-qa-official": 1,
    "supply-wordpress-fpm": 1,
    "supply-fpm-integration": 1,
    "supply-derived-images": 3,
}

CANDIDATE_INDEXES = {
    "consolidated-candidate-index": frozenset({
        "coordinator", "intelligence", "live-proxy", "mariadb",
        "proxy", "proxy-aws", "wordpress-cli",
    }),
    "consolidated-next-index": frozenset({
        "mariadb-qa", "nginx", "wordpress-fpm",
    }),
    "consolidated-derived-candidate-index": frozenset({
        "bqi-wp-cli", "research-live-worker", "research-worker",
    }),
}

IMAGE_NAME = re.compile(r"image-[0-9]{2}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def strict_json(text):
    return json.loads(text, object_pairs_hook=_unique_object)


def needs_errors(needs):
    if not isinstance(needs, dict) or set(needs) != EXPECTED_SECURITY_JOBS:
        return ["security job result set is missing, unexpected, or malformed"]
    return [
        f"security job did not succeed: {name}"
        for name in sorted(EXPECTED_SECURITY_JOBS)
        if not isinstance(needs[name], dict) or needs[name].get("result") != "success"
    ]


def evaluate_needs(needs):
    return not needs_errors(needs)


def parse_inventory(matrix):
    if not isinstance(matrix, dict) or not isinstance(matrix.get("include"), list):
        raise ValueError("invalid operational image inventory")
    entries = matrix["include"]
    if not entries:
        raise ValueError("empty operational image inventory")
    expected_names = [f"image-{index:02d}" for index in range(1, len(entries) + 1)]
    names = []
    refs = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("malformed operational image inventory entry")
        name, image = entry.get("name"), entry.get("image")
        if not isinstance(name, str) or not IMAGE_NAME.fullmatch(name):
            raise ValueError("malformed operational image name")
        if not isinstance(image, str) or not image.strip() or image != image.strip():
            raise ValueError("malformed operational image reference")
        names.append(name)
        refs.append(image)
    if names != expected_names or len(set(refs)) != len(refs):
        raise ValueError("operational image inventory is incomplete or duplicated")
    return dict(zip(names, refs))


def _safe_files(root):
    files = []
    if not root.is_dir() or root.is_symlink():
        return files
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink in security evidence")
        if path.is_file():
            files.append(path)
    return files


def _load_json(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError("missing or empty JSON evidence")
    if path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("oversized JSON evidence")
    return strict_json(path.read_text(encoding="utf-8"))


def _validate_report(path, expected_image=None):
    report = _load_json(path)
    if (
        not isinstance(report, dict)
        or not report.get("SchemaVersion")
        or not isinstance(report.get("ArtifactName"), str)
        or not report["ArtifactName"]
        or not isinstance(report.get("Results"), list)
    ):
        raise ValueError("malformed Trivy vulnerability report")
    if expected_image is not None and report["ArtifactName"] != expected_image:
        raise ValueError("operational report does not match the inventoried image")
    for result in report["Results"]:
        if not isinstance(result, dict):
            raise ValueError("malformed Trivy result")
        vulnerabilities = result.get("Vulnerabilities") or []
        if not isinstance(vulnerabilities, list) or any(
            not isinstance(row, dict) for row in vulnerabilities
        ):
            raise ValueError("malformed Trivy vulnerability list")
    return summarize(report)


def _validate_sbom(path):
    sbom = _load_json(path)
    if (
        not isinstance(sbom, dict)
        or sbom.get("bomFormat") != "CycloneDX"
        or not sbom.get("specVersion")
        or not isinstance(sbom.get("components"), list)
    ):
        raise ValueError("malformed CycloneDX SBOM")


def _checksum_manifest(directory, expected_files):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("missing or unsafe evidence directory")
    sums_path = directory / "SHA256SUMS"
    if sums_path.is_symlink() or not sums_path.is_file():
        raise ValueError("missing checksum manifest")
    entries = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._-]+)", line)
        if not match or match.group(2) in entries:
            raise ValueError("malformed checksum manifest")
        entries[match.group(2)] = match.group(1)
    if set(entries) != set(expected_files):
        raise ValueError("incomplete or unexpected checksum manifest entries")
    for filename, expected in entries.items():
        path = directory / filename
        if path.is_symlink() or not path.is_file():
            raise ValueError("checksum target missing")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("security evidence checksum mismatch")
    return entries


def _candidate_map(index, expected_names, *, artifact_prefix=None,
                   run_id=None, attempt=None):
    if not isinstance(index, dict) or not isinstance(index.get("candidates"), dict):
        raise ValueError("malformed candidate index")
    candidates = index["candidates"]
    if set(candidates) != set(expected_names):
        raise ValueError("candidate index is incomplete or unexpected")
    for name, candidate in candidates.items():
        if not isinstance(candidate, dict):
            raise ValueError(f"malformed candidate entry: {name}")
        if not all(SHA256.fullmatch(candidate.get(field, "")) for field in (
            "archive_sha256", "manifest_sha256",
        )):
            raise ValueError(f"malformed candidate hash: {name}")
        if not IMAGE_ID.fullmatch(candidate.get("image_id", "")):
            raise ValueError(f"malformed candidate image identity: {name}")
        artifact = candidate.get("artifact")
        if not isinstance(artifact, str) or not artifact:
            raise ValueError(f"missing candidate artifact name: {name}")
        if artifact_prefix is not None and artifact != (
            f"{artifact_prefix}-{name}-{run_id}-{attempt}"
        ):
            raise ValueError(f"candidate artifact name mismatch: {name}")
    return candidates


def _validate_index_identity(index, *, run_id, attempt, source_commit,
                             repository):
    if (
        not isinstance(index, dict)
        or index.get("schema") != 1
        or index.get("run_id") != str(run_id)
        or index.get("run_attempt") != str(attempt)
        or index.get("source_commit") != source_commit
        or index.get("repository") != repository
        or index.get("platform") != "linux/amd64"
        or index.get("status")
        != "verified-ci-candidates-not-deployment-approved"
    ):
        raise ValueError("candidate index run identity or status mismatch")


def _validate_candidate_indexes(root, run_id, attempt, source_commit, repository):
    errors = []
    hashes = {}
    candidates = {}
    suffix = f"{run_id}-{attempt}"
    expected_artifacts = {
        f"{prefix}-{suffix}" for prefix in CANDIDATE_INDEXES
    } | {f"consolidated-release-evidence-{suffix}"}
    try:
        actual_artifacts = _artifact_directories(root)
        if actual_artifacts != expected_artifacts:
            errors.append("consolidated artifacts are missing or unexpected")
    except (OSError, ValueError):
        errors.append("consolidated artifacts are missing or unsafe")
    artifact_prefixes = {
        "consolidated-candidate-index": "candidate-bundle",
        "consolidated-next-index": "next-candidate-bundle",
        "consolidated-derived-candidate-index": "derived-candidate-bundle",
    }
    for prefix, expected_names in CANDIDATE_INDEXES.items():
        artifact_name = f"{prefix}-{suffix}"
        directory = root / artifact_name
        try:
            checksums = _checksum_manifest(directory, {"index.json"})
            index = _load_json(directory / "index.json")
            _validate_index_identity(
                index,
                run_id=run_id,
                attempt=attempt,
                source_commit=source_commit,
                repository=repository,
            )
            found = _candidate_map(
                index,
                expected_names,
                artifact_prefix=artifact_prefixes[prefix],
                run_id=run_id,
                attempt=attempt,
            )
            for entry in found.values():
                if not entry["artifact"].endswith(suffix):
                    raise ValueError("candidate artifact belongs to another run")
            hashes[prefix] = checksums["index.json"]
            candidates.update(found)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{artifact_name}: {exc}")

    release_name = f"consolidated-release-evidence-{suffix}"
    release_dir = root / release_name
    release_index = None
    plan = None
    try:
        checksums = _checksum_manifest(
            release_dir, {"index.json", "promotion-plan.json"}
        )
        release_index = _load_json(release_dir / "index.json")
        plan = _load_json(release_dir / "promotion-plan.json")
        _validate_index_identity(
            release_index,
            run_id=run_id,
            attempt=attempt,
            source_commit=source_commit,
            repository=repository,
        )
        release_candidates = _candidate_map(
            release_index, set().union(*CANDIDATE_INDEXES.values())
        )
        if release_candidates != candidates:
            raise ValueError("release candidate entries differ from verified indexes")
        expected_input_hashes = {
            "base": hashes.get("consolidated-candidate-index"),
            "next": hashes.get("consolidated-next-index"),
            "derived": hashes.get("consolidated-derived-candidate-index"),
        }
        if release_index.get("input_index_sha256") != expected_input_hashes:
            raise ValueError("release index does not bind the verified input indexes")
        if (
            release_index.get("run_id") != str(run_id)
            or release_index.get("run_attempt") != str(attempt)
            or release_index.get("source_commit") != source_commit
            or release_index.get("repository") != repository
            or release_index.get("platform") != "linux/amd64"
            or release_index.get("status")
            != "verified-ci-candidates-not-deployment-approved"
        ):
            raise ValueError("release index run identity or status mismatch")
        if (
            not isinstance(plan, dict)
            or plan.get("schema") != 1
            or plan.get("run_id") != str(run_id)
            or plan.get("run_attempt") != str(attempt)
            or plan.get("source_commit") != source_commit
            or plan.get("repository") != repository
            or plan.get("platform") != "linux/amd64"
            or plan.get("status") != "blocked-pending-reviewed-promotion"
            or plan.get("release_index_sha256") != checksums["index.json"]
            or not isinstance(plan.get("recipes"), list)
            or not plan["recipes"]
            or plan.get("registry_publication_authorized") is not False
            or plan.get("deployment_authorized") is not False
        ):
            raise ValueError("promotion plan is incomplete or not bound to this run")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        errors.append(f"{release_name}: {exc}")
    return errors


def _artifact_directories(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("missing artifact directory")
    children = list(root.iterdir())
    if any(child.is_symlink() or not child.is_dir() for child in children):
        raise ValueError("unsafe artifact directory contents")
    return {child.name for child in children}


def validate_evidence(evidence_root, *, run_id, attempt, source_commit,
                      repository, inventory_matrix):
    errors = []
    totals = {"high": 0, "critical": 0, "reports": 0}
    try:
        image_refs = parse_inventory(inventory_matrix)
    except (ValueError, TypeError):
        return False, ["invalid or missing inventory matrix"], totals

    expected_reports = dict(REPORT_COUNTS)
    expected_reports.update({
        f"supply-{name}": 1 for name in image_refs
    })
    suffix = f"{run_id}-{attempt}"
    expected_names = {f"{name}-{suffix}" for name in expected_reports}
    supply_root = Path(evidence_root) / "supply"
    try:
        actual_names = _artifact_directories(supply_root)
    except (OSError, ValueError):
        actual_names = set()
    if actual_names != expected_names:
        errors.append("supply scan artifacts are missing or unexpected")

    for short_name, expected_count in sorted(expected_reports.items()):
        directory = supply_root / f"{short_name}-{suffix}"
        if not directory.is_dir():
            continue
        try:
            files = _safe_files(directory)
            reports = sorted(
                path for path in files if path.name.endswith("vulnerabilities.json")
            )
            sboms = sorted(path for path in files if path.name.endswith(".cdx.json"))
            if len(reports) != expected_count or len(sboms) != expected_count:
                raise ValueError("missing or unexpected scan report/SBOM count")
            for report_path in reports:
                expected_image = None
                if short_name.startswith("supply-image-"):
                    image_name = short_name.removeprefix("supply-")
                    expected_image = image_refs.get(image_name)
                    if expected_image is None:
                        raise ValueError("scan report is not in the inventoried image set")
                summary = _validate_report(report_path, expected_image)
                totals["high"] += summary["high"]
                totals["critical"] += summary["critical"]
                totals["reports"] += 1
                if summary["high"] or summary["critical"]:
                    errors.append(
                        f"HIGH/CRITICAL findings in {short_name}: "
                        f"HIGH={summary['high']} CRITICAL={summary['critical']}"
                    )
                if not any(report_path.parent == sbom.parent for sbom in sboms):
                    raise ValueError("scan report has no co-located SBOM")
            for sbom_path in sboms:
                _validate_sbom(sbom_path)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            errors.append(f"{short_name}: {exc}")

    consolidated_root = Path(evidence_root) / "consolidated"
    try:
        errors.extend(_validate_candidate_indexes(
            consolidated_root, run_id, attempt, source_commit, repository
        ))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append(f"consolidated security evidence: {exc}")

    for evidence_name in ("browser", "restore"):
        directory = Path(evidence_root) / evidence_name
        try:
            files = _safe_files(directory)
            if not files or any(path.stat().st_size == 0 for path in files):
                raise ValueError("missing or empty evidence files")
        except (OSError, ValueError) as exc:
            errors.append(f"{evidence_name} integration evidence: {exc}")

    return not errors, errors, totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--needs-json", required=True)
    parser.add_argument("--inventory-json", required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    try:
        needs = strict_json(args.needs_json)
        inventory = strict_json(args.inventory_json)
    except (ValueError, TypeError):
        print("Security gate rejected malformed or duplicate-key JSON.", file=sys.stderr)
        return 1

    errors = needs_errors(needs)
    evidence_ok, evidence_errors, totals = validate_evidence(
        args.evidence_root,
        run_id=args.run_id,
        attempt=args.run_attempt,
        source_commit=args.source_commit,
        repository=args.repository,
        inventory_matrix=inventory,
    )
    errors.extend(evidence_errors)
    print(
        "Security evidence: "
        f"{totals['reports']} reports, HIGH={totals['high']}, "
        f"CRITICAL={totals['critical']}."
    )
    if errors or not evidence_ok:
        for error in errors[:40]:
            print(f"Security gate: {error}", file=sys.stderr)
        if len(errors) > 40:
            print("Security gate: additional failures omitted.", file=sys.stderr)
        return 1
    print("Security gate: all required security jobs and evidence passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
