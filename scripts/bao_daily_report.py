#!/usr/bin/env python3
"""Deterministic BAO-05 report projection from already-acquired snapshots only."""
from __future__ import annotations

import hashlib
import json
from typing import Any

KINDS = ("commit", "pr_ci", "task", "deliverable", "decision")


def canonical_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_report(
    current: dict[str, dict[str, Any]],
    previous: dict[str, dict[str, Any]] | None = None,
    *,
    as_of: str,
) -> dict[str, Any]:
    previous = previous or {}
    normalized: dict[str, list[dict[str, Any]]] = {}
    source_status: dict[str, str] = {}
    missing_sources: list[str] = []
    failed_sources: list[str] = []
    conflicts: list[dict[str, str]] = []

    for kind in KINDS:
        source = current.get(kind, {"status": "missing", "items": []})
        status = source.get("status")
        if status not in {"ok", "missing", "failed"}:
            status = "failed"
        source_status[kind] = status
        if status != "ok":
            (failed_sources if status == "failed" else missing_sources).append(kind)
            normalized[kind] = []
            continue
        unique: dict[str, tuple[str, dict[str, Any]]] = {}
        conflicted_ids: set[str] = set()
        for item in source.get("items", []):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                conflicts.append({"source": kind, "id": "<invalid>", "reason": "invalid_record"})
                continue
            item_id = item["id"]
            digest = canonical_hash(item)
            if item_id in unique and unique[item_id][0] != digest:
                conflicts.append({"source": kind, "id": item_id, "reason": "divergent_duplicate"})
                conflicted_ids.add(item_id)
            else:
                unique[item_id] = (digest, item)
        normalized[kind] = [
            value[1] for item_id, value in sorted(unique.items())
            if item_id not in conflicted_ids
        ]

    changes: dict[str, dict[str, list[str]]] = {}
    for kind in KINDS:
        if source_status[kind] != "ok":
            changes[kind] = {"added": [], "changed": [], "removed": []}
            continue
        now = {item["id"]: canonical_hash(item) for item in normalized[kind]}
        old_items = previous.get(kind, {}).get("items", [])
        old = {
            item["id"]: canonical_hash(item)
            for item in old_items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        changes[kind] = {
            "added": sorted(now.keys() - old.keys()),
            "changed": sorted(key for key in now.keys() & old.keys() if now[key] != old[key]),
            "removed": sorted(old.keys() - now.keys()),
        }

    return {
        "as_of": as_of,
        "source_status": source_status,
        "missing_sources": missing_sources,
        "failed_sources": failed_sources,
        "conflicts": sorted(conflicts, key=lambda row: (row["source"], row["id"], row["reason"])),
        "changes": changes,
        "items": normalized,
        "evidence_hash": canonical_hash(normalized),
        "claim_boundary": "snapshot projection only; no source execution or ChatGPT task is implied",
    }


def synthetic_fixtures() -> tuple[dict, dict]:
    """Synthetic-only sample; never replace with customer or private board data."""
    old = {
        "pr_ci": {"status": "ok", "items": [{"id": "PR-fixture-1", "revision": 1, "ci": "pending"}]},
        "task": {"status": "ok", "items": [{"id": "BAO-fixture-1", "revision": 1, "status": "blocked"}]},
    }
    current = {
        "commit": {"status": "ok", "items": [{"id": "commit-fixture-1", "revision": "abc123"}]},
        "pr_ci": {"status": "ok", "items": [
            {"id": "PR-fixture-1", "revision": 2, "ci": "passed"},
            {"id": "PR-fixture-1", "revision": 2, "ci": "passed"},
        ]},
        "task": {"status": "failed", "items": [{"id": "BAO-fixture-1", "revision": 2, "status": "blocked"}]},
        "deliverable": {"status": "missing", "items": []},
        "decision": {"status": "ok", "items": [{"id": "decision-fixture-1", "revision": 1, "state": "pending"}]},
    }
    return current, old


if __name__ == "__main__":
    now, before = synthetic_fixtures()
    print(json.dumps(build_report(now, before, as_of="2026-12-02T00:00:00Z"), indent=2, sort_keys=True))
