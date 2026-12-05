#!/usr/bin/env python3
"""Strict required CI aggregate; rejects missing, skipped and failed jobs."""
import json
import os
import sys

EXPECTED = frozenset({
    "offline_contracts", "backup_restore", "store_runtime",
    "browser_admin", "browser_catalog", "browser_commerce",
})


def evaluate(needs, expected=EXPECTED):
    if not isinstance(needs, dict) or set(needs) != set(expected) or not expected:
        return False
    return all(isinstance(needs[job], dict) and needs[job].get("result") == "success"
               for job in expected)


def main():
    try:
        needs = json.loads(os.environ["BCI_NEEDS_JSON"])
    except (KeyError, ValueError, TypeError):
        print("BCI gate: missing or invalid needs JSON", file=sys.stderr)
        return 1
    if not evaluate(needs):
        # Do not print untrusted job outputs or payloads.
        print("BCI gate: missing, unexpected, skipped, failed or cancelled job", file=sys.stderr)
        return 1
    print("BCI gate: all six required full-CI jobs succeeded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
