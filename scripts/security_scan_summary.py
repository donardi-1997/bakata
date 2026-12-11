#!/usr/bin/env python3
"""Produce bounded, machine-readable triage details from a Trivy JSON report."""
from collections import Counter
import json
import os
from pathlib import Path
import sys


def summarize(data):
    if not isinstance(data, dict) or not isinstance(data.get("Results", []), list):
        raise ValueError("invalid Trivy report")
    if not data.get("SchemaVersion") or not data.get("ArtifactName"):
        raise ValueError("missing Trivy metadata")
    counts = Counter()
    by_package = Counter()
    critical = []
    fixable = 0
    for result in data.get("Results") or []:
        for row in result.get("Vulnerabilities") or []:
            severity = row.get("Severity")
            if severity not in {"HIGH", "CRITICAL"}:
                continue
            counts[severity] += 1
            by_package[row.get("PkgName", "?")] += 1
            fixable += bool(row.get("FixedVersion"))
            if severity == "CRITICAL":
                critical.append({key: row.get(key, "") for key in (
                    "VulnerabilityID", "PkgName", "InstalledVersion", "FixedVersion")})
    return {"high": counts["HIGH"], "critical": counts["CRITICAL"], "with_fix": fixable,
            "without_fix": sum(counts.values()) - fixable,
            "top_packages": by_package.most_common(15), "critical_details": critical[:30]}


def main():
    path = Path(sys.argv[1])
    if not path.is_file():
        print("No vulnerability report produced; scanner/build did not finish.")
        return 1
    result = summarize(json.loads(path.read_text(encoding="utf-8")))
    rendered = json.dumps(result, ensure_ascii=True)
    print(rendered)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        # Keep untrusted advisory values in JSON, never interpolate them into shell commands.
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write("### Trivy triage\n\n")
            for key in ("high", "critical", "with_fix", "without_fix"):
                out.write(f"- {key}: {result[key]}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
