#!/usr/bin/env python3
"""Offline validation and synthetic invariants for BAO v1 records."""
from __future__ import annotations

import hashlib
import json
import re
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "docs" / "governance" / "contracts"
HEX64 = re.compile(r"^[a-f0-9]{64}$")


def validate(schema: dict, record: dict) -> list[str]:
    """Validate the schema subset used here without network or third-party packages."""
    errors: list[str] = []
    props = schema["properties"]
    for key in schema["required"]:
        if key not in record:
            errors.append(f"missing:{key}")
    for key in record.keys() - props.keys():
        if schema.get("additionalProperties") is False:
            errors.append(f"unknown:{key}")
    for key, value in record.items():
        spec = props.get(key, {})
        if "const" in spec and value != spec["const"]:
            errors.append(f"const:{key}")
        if "enum" in spec and value not in spec["enum"]:
            errors.append(f"enum:{key}")
        expected = spec.get("type")
        if expected == "string":
            if not isinstance(value, str):
                errors.append(f"type:{key}")
                continue
            if len(value) < spec.get("minLength", 0) or len(value) > spec.get("maxLength", 10**9):
                errors.append(f"length:{key}")
            if "pattern" in spec and re.fullmatch(spec["pattern"], value) is None:
                errors.append(f"pattern:{key}")
            if spec.get("format") == "date-time":
                try:
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    errors.append(f"date-time:{key}")
        elif expected == "integer":
            if not isinstance(value, int) or isinstance(value, bool) or value < spec.get("minimum", 0):
                errors.append(f"integer:{key}")
        elif expected == "array":
            if not isinstance(value, list):
                errors.append(f"type:{key}")
            elif spec.get("uniqueItems") and len(value) != len(set(value)):
                errors.append(f"unique:{key}")
            elif any(not isinstance(item, str) or re.fullmatch(spec["items"]["pattern"], item) is None for item in value):
                errors.append(f"items:{key}")
    return errors


def load_schema(record_type: str) -> dict:
    return json.loads((SCHEMAS / f"{record_type}.schema.json").read_text(encoding="utf-8"))


def deduplicate(records: list[dict]) -> tuple[list[dict], list[str]]:
    """Keep exact duplicates once; flag same identity with different bytes for review."""
    by_id: dict[str, tuple[str, dict]] = {}
    conflicted_ids: set[str] = set()
    conflicts: list[str] = []
    for record in records:
        key = f'{record["schema_version"]}:{record["id"]}'
        digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        previous = by_id.get(key)
        if previous is None:
            by_id[key] = (digest, record)
        elif previous[0] != digest:
            conflicts.append(key)
            conflicted_ids.add(key)
    return [
        item[1] for key, item in by_id.items()
        if key not in conflicted_ids
    ], conflicts


def review_conflicts(reviews: list[dict]) -> list[str]:
    """Different decisions for one task revision/scope are conflicts, never a vote."""
    decisions: dict[tuple, set[str]] = {}
    for review in reviews:
        key = (review["task_id"], review["task_revision"], review["scope_hash"])
        decisions.setdefault(key, set()).add(review["decision"])
    return [repr(key) for key, values in decisions.items() if len(values) > 1]


class ContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.task = {
            "schema_version": "1.0.0", "id": "BAO-02-001", "revision": 1,
            "title": "Synthetic contract fixture", "owner": "fixture-owner",
            "status": "proposed", "dependencies": [], "scope_hash": "a" * 64,
            "created_at": "2026-12-02T00:00:00Z", "updated_at": "2026-12-02T00:00:00Z",
        }

    def test_all_contracts_parse_and_require_closed_fields(self) -> None:
        now = "2026-12-02T00:00:00Z"
        fixtures = {
            "task": self.task,
            "deliverable": {
                "schema_version": "1.0.0", "id": "BAO-D-001", "task_id": "BAO-02-001",
                "revision": 1, "kind": "report", "status": "draft",
                "artifact_ref": "fixture://report-1", "content_hash": "c" * 64, "created_at": now,
            },
            "handoff": {
                "schema_version": "1.0.0", "id": "BAO-H-001", "task_id": "BAO-02-001",
                "from": "fixture-a", "to": "fixture-b", "status": "offered",
                "summary": "Synthetic handoff only", "deliverable_ids": ["BAO-D-001"], "created_at": now,
            },
            "evidence": {
                "schema_version": "1.0.0", "id": "BAO-E-001", "task_id": "BAO-02-001",
                "kind": "test", "source_ref": "fixture://test-1", "content_hash": "d" * 64,
                "observed_at": now, "result": "passed",
            },
            "approval": {
                "schema_version": "1.0.0", "id": "BAO-A-001", "task_id": "BAO-02-001",
                "task_revision": 1, "scope_hash": "a" * 64, "decision": "approved",
                "approver": "fixture-reviewer", "created_at": now, "expires_at": "2026-12-03T00:00:00Z",
            },
        }
        for record_type in ("task", "deliverable", "handoff", "evidence", "approval"):
            schema = load_schema(record_type)
            self.assertEqual(schema["properties"]["schema_version"]["const"], "1.0.0")
            self.assertTrue(schema["required"])
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(validate(schema, fixtures[record_type]), [], record_type)

    def test_valid_task_and_malformed_task(self) -> None:
        schema = load_schema("task")
        self.assertEqual(validate(schema, self.task), [])
        malformed = {**self.task, "unexpected": "value", "revision": True, "scope_hash": "bad"}
        errors = validate(schema, malformed)
        self.assertIn("unknown:unexpected", errors)
        self.assertIn("integer:revision", errors)
        self.assertIn("pattern:scope_hash", errors)

    def test_exact_duplicate_is_deduplicated(self) -> None:
        unique, conflicts = deduplicate([self.task, dict(self.task)])
        self.assertEqual(len(unique), 1)
        self.assertEqual(conflicts, [])

    def test_divergent_revision_collision_is_quarantined(self) -> None:
        changed = {**self.task, "title": "Conflicting fixture"}
        unique, conflicts = deduplicate([self.task, changed])
        self.assertEqual(unique, [])
        self.assertEqual(conflicts, ["1.0.0:BAO-02-001"])

    def test_competing_review_decisions_require_manual_resolution(self) -> None:
        scope = "b" * 64
        common = {"task_id": "BAO-02-001", "task_revision": 2, "scope_hash": scope}
        self.assertEqual(review_conflicts([{**common, "decision": "approved"}]), [])
        self.assertEqual(
            len(review_conflicts([
                {**common, "decision": "approved"},
                {**common, "decision": "rejected"},
            ])),
            1,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
