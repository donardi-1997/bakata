#!/usr/bin/env python3
"""Offline integrity checks for the committed point-in-time Docker Scout SARIF."""

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "infra/bqi/evidence"


def load(name):
    return json.loads((EVIDENCE / name).read_text(encoding="utf-8"))


def main():
    official = load("mariadb-official-11.8.10-amd64.sarif.json")
    pinned = load("mariadb-pinned-current-amd64.sarif.json")
    official_run = official["runs"][0]
    pinned_run = pinned["runs"][0]
    assert official_run["tool"]["driver"]["name"] == "docker scout"
    assert official_run["tool"]["driver"]["version"] == "1.24.0"
    assert pinned_run["tool"]["driver"]["name"] == "docker scout"
    assert pinned_run["tool"]["driver"]["version"] == "1.24.0"

    results = official_run["results"]
    assert len(results) == 34
    assert len(official_run["tool"]["driver"]["rules"]) == 34
    rules = {
        rule["id"]: float(rule["properties"]["security-severity"])
        for rule in official_run["tool"]["driver"]["rules"]
    }
    severity_counts = {
        "critical": sum(value >= 9 for value in rules.values()),
        "high": sum(7 <= value < 9 for value in rules.values()),
    }
    assert severity_counts == {"critical": 4, "high": 30}
    assert all("pkg:golang/stdlib@1.24.6" in row["message"]["text"] for row in results)
    assert all(
        location["physicalLocation"]["artifactLocation"]["uri"] == "/usr/local/bin/gosu"
        for row in results
        for location in row["locations"]
    )
    assert not pinned_run["results"]
    assert not pinned_run["tool"]["driver"]["rules"]
    print(
        "MariaDB Scout evidence integrity passed: official 11.8.10 amd64 SARIF "
        "has 30 high/4 critical in Go stdlib; current pin SARIF has no findings."
    )
    print("This validates archived scan contents only; it is not an image approval.")


if __name__ == "__main__":
    main()
