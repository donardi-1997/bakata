#!/usr/bin/env python3
"""Strict required CI aggregate; rejects missing, skipped and failed jobs."""
import json
import os
import sys

VALIDATION_EXPECTED = frozenset({
    "offline_contracts", "backup_restore", "intelligence_runtime", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce", "browser_product_account",
})
EXPECTED = VALIDATION_EXPECTED | {"security_validation"}
SERIAL_EXPECTED = frozenset("serial_" + job for job in VALIDATION_EXPECTED)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def evaluate(needs, expected=EXPECTED):
    if not isinstance(needs, dict) or set(needs) != set(expected) or not expected:
        return False
    return all(isinstance(needs[job], dict) and needs[job].get("result") == "success"
               for job in expected)


def main():
    serial_control = sys.argv[1:] == ["--serial-control"]
    if sys.argv[1:] not in ([], ["--serial-control"]):
        print("BCI gate: unsupported option", file=sys.stderr)
        return 2
    try:
        needs = json.loads(
            os.environ["BCI_NEEDS_JSON"], object_pairs_hook=_unique_object
        )
    except (KeyError, ValueError, TypeError):
        print("BCI gate: missing or invalid needs JSON", file=sys.stderr)
        return 1
    expected = SERIAL_EXPECTED if serial_control else EXPECTED
    if not evaluate(needs, expected=expected):
        # Do not print untrusted job outputs or payloads.
        print("BCI gate: missing, unexpected, skipped, failed or cancelled job", file=sys.stderr)
        return 1
    label = "serial-control" if serial_control else "required full-CI"
    count = len(expected)
    print(f"BCI gate: all {count} {label} jobs succeeded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
