#!/usr/bin/env python3
"""Summarize existing CI mirror scan evidence; never grants publication."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re

import ecr_ci_mirror_publish as publisher

RUN = 48875420831
ATTEMPT = 1
SOURCE = "9a6b49fe47ebcb691e6466587ece654efed4ada1"
ARTIFACTS = {
    "mariadb": 16570182221,
    "wordpress-apache": 16569728889,
    "python": 16569602139,
    "wordpress-cli": 16569317426,
    "buildkit": 16569242494,
    "php": 16568857474,
}


def summarize(report, row):
    publisher.require(report.get("ArtifactType") == "container_image"
                      and report.get("Metadata", {}).get("ImageID") == row["config"]["digest"],
                      "scan identity mismatch")
    results = report.get("Results")
    publisher.require(isinstance(results, list) and bool(results), "missing scan results")
    findings = set()
    targets = {}
    for result in results:
        for v in result.get("Vulnerabilities") or []:
            severity = v.get("Severity")
            if severity in {"HIGH", "CRITICAL"}:
                fields = (severity, result.get("Class", ""), result.get("Type", ""),
                          v.get("VulnerabilityID", ""), v.get("PkgName", ""),
                          v.get("InstalledVersion", ""), v.get("FixedVersion", ""))
                publisher.require(all(isinstance(x, str) and len(x) <= 512 for x in fields)
                                  and bool(fields[3]) and bool(fields[4]), "invalid finding")
                findings.add(fields)
                target = result.get("Target", "")
                publisher.require(isinstance(target, str) and 0 < len(target) <= 1024, "invalid scan target")
                targets.setdefault((target, fields[2]), set()).add(fields)
    counts = Counter(x[0] for x in findings)
    return {"name": row["name"], "manifest": row["platform_manifest"],
            "critical": counts["CRITICAL"], "high": counts["HIGH"],
            "fix_available": sum(bool(x[6].strip()) for x in findings),
            "no_fix_reported": sum(not x[6].strip() for x in findings),
            "blocking_targets": [{"target": key[0], "type": key[1],
                                  "high": sum(x[0] == "HIGH" for x in values),
                                  "critical": sum(x[0] == "CRITICAL" for x in values),
                                  "packages": sorted({x[4] for x in values})}
                                 for key, values in sorted(targets.items())],
            "findings": [dict(zip(("severity", "class", "type", "id", "package",
                                   "installed", "fixed"), x)) for x in sorted(findings)]}


def collect(root):
    _, rows = publisher.sources()
    output = []
    for row in rows:
        name = row["name"]
        directory = root / ("ci-mirror-stage-" + name + "-" + str(RUN) + "-" + str(ATTEMPT))
        candidates = list(directory.rglob("vulnerabilities.json"))
        publisher.require(len(candidates) == 1, "missing or ambiguous scan report")
        report = publisher.read(candidates[0])
        entry = summarize(report, row)
        entry["artifact_id"] = ARTIFACTS[name]
        entry["report_sha256"] = publisher.hash_file(candidates[0])
        output.append(entry)
    return {"schema": "ci-mirror-remediation-summary-v1", "source_run": RUN,
            "source_attempt": ATTEMPT, "source_commit": SOURCE,
            "publication_authorized": False, "deployment_authorized": False, "images": output}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    result = collect(args.root)
    publisher.write(args.out, result)
    for row in result["images"]:
        print("CI_MIRROR_REMEDIATION " + json.dumps(row, sort_keys=True, ensure_ascii=True))


if __name__ == "__main__":
    main()
