"""Candidate BIF observed-page validation, offline only.

Not imported by Lambda, input loader, orchestrator, or toolbox. No network,
agent context, commercial score, execution approval, or producer attestation.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

MAX_RUN_BYTES = 128 * 1024
MAX_CANDIDATES = 20
SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
OBSERVED_PAGE_SCHEMA = "bakata-bif-observed-page-v1"
OBSERVED_ROW_KEYS = {
    "candidate_id", "external_id", "title", "sku", "type", "categories",
    "warehouse", "base_price_reported", "suggested_price_reported",
    "price_currency", "stock_reported", "captured_at", "first_seen",
    "last_seen", "observation_count", "source_digest", "page_sha256",
    "receipt_ref", "quality_flags", "screening",
}
OBSERVED_SCREENING_KEYS = {
    "status", "score_bps", "coverage_pct", "missing_fields", "blockers",
    "eligible_for_test", "commercial_authorized",
}

def canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _exact_object(value, keys, reason):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(reason)


def _digest(value, reason):
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ValueError(reason)
    return value


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-input-key")
        result[key] = value
    return result


def _observed_utc(value, reason):
    if (not isinstance(value, str)
            or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z",
                value,
            )):
        raise ValueError(reason)
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(reason) from exc


def _observed_text(value, *, maximum, reason, nullable=False):
    if nullable and value is None:
        return None
    if (not isinstance(value, str) or not value or len(value) > maximum
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError(reason)
    return value


def _observed_string_list(value, *, maximum_items, maximum_length, reason):
    if (not isinstance(value, list) or len(value) > maximum_items
            or any(
                not isinstance(item, str) or not item
                or len(item) > maximum_length
                or re.search(r"[\x00-\x1f\x7f]", item)
                for item in value
            )
            or len(value) != len(set(value))):
        raise ValueError(reason)
    return value


def validate_observed_page(raw, *, now=None):
    """Validate a candidate contract offline; never create an agent context.

    Digest fields are syntax-checked references, not verified source evidence.
    This does not certify a producer, an S3 object, or a commercial decision.
    """
    if len(canonical(raw)) > MAX_RUN_BYTES:
        raise ValueError("run-input-too-large")
    _exact_object(raw, {
        "schema", "mode", "producer", "source_contract", "store_id",
        "batch_id", "batch_digest", "captured_at", "state",
        "pages_archived", "row_count", "page_size", "offset", "next_offset",
        "coverage_verified", "provider_total_verified", "global_snapshot",
        "provider_queries", "commercial_authorized", "rows",
    }, "invalid-observed-page")
    if (raw["schema"] != OBSERVED_PAGE_SCHEMA or raw["mode"] != "observed"
            or raw["producer"] != "BIF"
            or raw["source_contract"] != "bakata-dropify-bridge-v1"):
        raise ValueError("unsupported-observed-page")
    store_id = _observed_text(
        raw["store_id"], maximum=32, reason="invalid-observed-store-id"
    )
    batch_id = _observed_text(
        raw["batch_id"], maximum=128, reason="invalid-observed-batch-id"
    )
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", store_id):
        raise ValueError("invalid-observed-store-id")
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", batch_id):
        raise ValueError("invalid-observed-batch-id")
    batch_digest = _digest(raw["batch_digest"], "invalid-observed-batch-digest")
    if (not isinstance(raw["state"], str)
            or raw["state"] not in {
                "terminal-page-observed", "page-ceiling-reached",
            }):
        raise ValueError("invalid-observed-state")
    for key in (
        "coverage_verified", "provider_total_verified", "global_snapshot",
        "commercial_authorized",
    ):
        if raw[key] is not False:
            raise ValueError("observed-page-authorization-failed")
    if type(raw["provider_queries"]) is not int or raw["provider_queries"] != 0:
        raise ValueError("observed-page-provider-query-not-authorized")
    if (type(raw["pages_archived"]) is not int
            or not 1 <= raw["pages_archived"] <= 10):
        raise ValueError("invalid-observed-page-count")
    rows = raw["rows"]
    if (not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CANDIDATES
            or type(raw["row_count"]) is not int or raw["row_count"] != len(rows)
            or type(raw["page_size"]) is not int
            or not 1 <= raw["page_size"] <= MAX_CANDIDATES
            or len(rows) > raw["page_size"]):
        raise ValueError("invalid-observed-page-size")
    offset = raw["offset"]
    if (type(offset) is not int or not 0 <= offset < 100
            or offset % raw["page_size"] != 0):
        raise ValueError("invalid-observed-pagination")
    next_offset = raw["next_offset"]
    if (next_offset is not None
            and (type(next_offset) is not int
                 or next_offset != offset + len(rows)
                 or len(rows) != raw["page_size"]
                 or next_offset >= 100)):
        raise ValueError("invalid-observed-pagination")
    page_captured_at = _observed_utc(
        raw["captured_at"], "invalid-observed-captured-at"
    )
    if now is None:
        now_utc = datetime.now(timezone.utc)
    elif isinstance(now, datetime) and now.tzinfo is not None:
        now_utc = now.astimezone(timezone.utc)
    else:
        raise ValueError("invalid-observed-clock")
    if page_captured_at > now_utc or now_utc - page_captured_at > timedelta(hours=24):
        raise ValueError("stale-or-future-observed-page")

    candidate_ids = set()
    external_ids = set()
    for row in rows:
        _exact_object(row, OBSERVED_ROW_KEYS, "invalid-observed-row")
        external_id = _observed_text(
            row["external_id"], maximum=64, reason="invalid-observed-external-id"
        )
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", external_id):
            raise ValueError("invalid-observed-external-id")
        expected_id = f"observed:dropify:{store_id}:{external_id}"
        if row["candidate_id"] != expected_id:
            raise ValueError("observed-candidate-identity-mismatch")
        if expected_id in candidate_ids or external_id in external_ids:
            raise ValueError("duplicate-observed-candidate-id")
        candidate_ids.add(expected_id)
        external_ids.add(external_id)

        title = _observed_text(
            row["title"], maximum=200, reason="invalid-observed-title"
        )
        sku = _observed_text(
            row["sku"], maximum=100, reason="invalid-observed-sku", nullable=True
        )
        product_type = _observed_text(
            row["type"], maximum=32, reason="invalid-observed-type"
        )
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", product_type):
            raise ValueError("invalid-observed-type")
        categories = _observed_string_list(
            row["categories"], maximum_items=10, maximum_length=80,
            reason="invalid-observed-categories",
        )
        warehouse = _observed_text(
            row["warehouse"], maximum=100, reason="invalid-observed-warehouse",
            nullable=True,
        )
        for key in ("base_price_reported", "suggested_price_reported"):
            value = row[key]
            if (value is not None and (
                    not isinstance(value, str)
                    or not re.fullmatch(r"\d{1,12}(?:\.\d{1,4})?", value))):
                raise ValueError("invalid-observed-reported-price")
        if row["price_currency"] is not None:
            raise ValueError("observed-price-currency-not-verified")
        stock = row["stock_reported"]
        if stock is not None and (type(stock) is not int or not 0 <= stock <= 1_000_000):
            raise ValueError("invalid-observed-stock")
        row_captured_at = _observed_utc(
            row["captured_at"], "invalid-observed-row-timestamp"
        )
        first_seen = _observed_utc(
            row["first_seen"], "invalid-observed-row-timestamp"
        )
        last_seen = _observed_utc(
            row["last_seen"], "invalid-observed-row-timestamp"
        )
        if (first_seen > last_seen or last_seen > row_captured_at
                or row_captured_at > page_captured_at
                or now_utc - last_seen > timedelta(hours=24)):
            raise ValueError("invalid-or-stale-observed-row-timestamp")
        if (type(row["observation_count"]) is not int
                or not 1 <= row["observation_count"] <= 1_000_000):
            raise ValueError("invalid-observation-count")
        for key in ("source_digest", "page_sha256", "receipt_ref"):
            _digest(row[key], "invalid-observed-provenance-digest")
        flags = _observed_string_list(
            row["quality_flags"], maximum_items=16, maximum_length=64,
            reason="invalid-observed-quality-flags",
        )
        if any(not re.fullmatch(r"[a-z0-9-]{1,64}", flag) for flag in flags):
            raise ValueError("invalid-observed-quality-flags")

        screening = row["screening"]
        _exact_object(screening, OBSERVED_SCREENING_KEYS, "invalid-observed-screening")
        if (not isinstance(screening["status"], str)
                or screening["status"] not in {
                    "insufficient-evidence", "ineligible",
                }
                or screening["score_bps"] is not None
                or type(screening["coverage_pct"]) is not int
                or screening["coverage_pct"] != 0
                or screening["eligible_for_test"] is not False
                or screening["commercial_authorized"] is not False):
            raise ValueError("observed-screening-authorized")
        missing_fields = _observed_string_list(
            screening["missing_fields"], maximum_items=16, maximum_length=64,
            reason="invalid-observed-screening-fields",
        )
        blockers = _observed_string_list(
            screening["blockers"], maximum_items=16, maximum_length=64,
            reason="invalid-observed-screening-fields",
        )
        if any(not re.fullmatch(r"[a-z0-9-]{1,64}", value)
               for value in missing_fields + blockers):
            raise ValueError("invalid-observed-screening-fields")

    return {
        "schema": "bakata-bif-observed-validation-v1",
        "status": "shape-validated-only",
        "page_sha256": hashlib.sha256(canonical(raw)).hexdigest(),
        "row_count": len(rows),
        "offset": offset,
        "coverage_verified": False,
        "source_evidence_verified": False,
        "commercial_authorized": False,
        "execution_enabled": False,
    }


def validate_pinned_page(payload, *, expected_version_id, returned_version_id,
                         expected_sha256, now=None):
    """Compare supplied bytes and version metadata; never fetch from S3.

    The caller must independently authenticate the source and version metadata.
    A successful comparison is integrity evidence for supplied bytes only.
    """
    if (not isinstance(expected_version_id, str)
            or not expected_version_id or expected_version_id == "null"
            or len(expected_version_id) > 1024
            or any(ord(char) < 33 or ord(char) == 127
                   for char in expected_version_id)):
        raise ValueError("invalid-input-pin")
    if returned_version_id != expected_version_id:
        raise ValueError("input-version-mismatch")
    _digest(expected_sha256, "invalid-input-pin")
    if not isinstance(payload, bytes) or len(payload) > MAX_RUN_BYTES:
        raise ValueError("invalid-input-object")
    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise ValueError("input-sha256-mismatch")
    raw = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    result = validate_observed_page(raw, now=now)
    return {**result, "byte_sha256": expected_sha256,
            "version_id": expected_version_id, "pins_match": True}
