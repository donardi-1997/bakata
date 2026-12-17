"""Closed report format for opt-in automatic BBR publication."""
import json
import re

STATUSES = {"completed", "blocked", "in-progress"}
BLOCKERS = {"none", "tests", "dependency", "authorization", "environment", "quota"}


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate report field")
        result[key] = value
    return result


def parse_report(content):
    if not isinstance(content, str):
        raise ValueError("invalid report size")
    if len(content) > 1024:
        # Extended descriptive report (v1 narrative); the compact v1 report
        # keeps its exact limits and semantics below.
        return _parse_narrative(content)
    report = json.loads(content, object_pairs_hook=unique)
    if isinstance(report, dict) and report.get("schema") == "bakata-bbr-narrative-v1":
        return _verify_narrative(report)
    if not isinstance(report, dict) or set(report) != {
        "schema", "status", "commit", "pass", "skip", "fail", "blocker"
    }:
        raise ValueError("invalid report fields")
    if report["schema"] != "bakata-bbr-report-v1":
        raise ValueError("invalid report schema")
    if not isinstance(report["status"], str) or report["status"] not in STATUSES:
        raise ValueError("invalid report status")
    if not isinstance(report["blocker"], str) or report["blocker"] not in BLOCKERS:
        raise ValueError("invalid blocker")
    if not isinstance(report["commit"], str) or not re.fullmatch(r"(?:[0-9a-f]{40}|none)", report["commit"]):
        raise ValueError("invalid commit")
    for key in ("pass", "skip", "fail"):
        if type(report[key]) is not int or not 0 <= report[key] <= 100000:
            raise ValueError("invalid test count")
    if report["status"] == "completed" and (report["fail"] or report["blocker"] != "none"):
        raise ValueError("inconsistent completion")
    if report["status"] == "blocked" and report["blocker"] == "none":
        raise ValueError("missing blocker")
    return report


NARRATIVE_SCHEMA = "bakata-bbr-narrative-v1"
MAX_NARRATIVE_BYTES = 65536


def _verify_narrative(report):
    """Validate an extended descriptive report (v1 narrative) fail-closed."""
    import bbr_report_v1

    if not isinstance(report, dict):
        raise ValueError("invalid narrative report")
    try:
        return bbr_report_v1.verify(report)
    except ValueError as exc:
        raise ValueError("invalid narrative report: " + str(exc)) from None


def _parse_narrative(content):
    if len(content.encode("utf-8")) > MAX_NARRATIVE_BYTES:
        raise ValueError("invalid report size")
    return _verify_narrative(json.loads(content, object_pairs_hook=unique))
