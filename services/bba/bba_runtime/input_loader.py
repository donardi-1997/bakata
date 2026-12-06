"""Resolve bounded BIF input from an inline event or a fixed S3 prefix."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import hashlib
import re

MAX_INPUT_BYTES = 128 * 1024
S3_INPUT_PREFIX = "inputs/qa/"
SAFE_KEY = re.compile(r"\Ainputs/qa/[A-Za-z0-9._/-]{1,180}\.json\Z")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-input-key")
        result[key] = value
    return result


def scheduled_time_utc(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid-scheduled-time")
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid-scheduled-time") from exc
    if when.tzinfo is None or when.microsecond:
        raise ValueError("invalid-scheduled-time")
    return when.astimezone(timezone.utc)


def _scheduled_run_id(value):
    when = scheduled_time_utc(value)
    return "schedule-" + when.strftime("%Y%m%dT%H%M%SZ")


def resolve_input_with_provenance(
    event: dict, *, s3_client=None, bucket: str | None = None, now=None
) -> tuple[dict, dict]:
    if not isinstance(event, dict):
        raise ValueError("invalid-run-event")
    if "scheduled" in event and type(event["scheduled"]) is not bool:
        raise ValueError("invalid-scheduled-flag")
    has_version_pin = "input_version_id" in event
    has_sha_pin = "input_sha256" in event
    if has_version_pin != has_sha_pin:
        raise ValueError("incomplete-input-pin")
    expected_version_id = event.get("input_version_id")
    expected_sha256 = event.get("input_sha256")
    if has_version_pin and (
        not isinstance(expected_version_id, str)
        or not expected_version_id
        or expected_version_id == "null"
        or len(expected_version_id) > 1024
        or any(ord(char) < 33 or ord(char) == 127 for char in expected_version_id)
        or not isinstance(expected_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
    ):
        raise ValueError("invalid-input-pin")
    raw = event.get("input")
    provenance = {"kind": "inline"}
    if raw is None and isinstance(event.get("input_ref"), str):
        key = event["input_ref"]
        if not SAFE_KEY.fullmatch(key) or ".." in key.split("/"):
            raise ValueError("invalid-input-reference")
        if s3_client is None or not isinstance(bucket, str) or not bucket:
            raise ValueError("input-store-not-configured")
        request = {"Bucket": bucket, "Key": key}
        if has_version_pin:
            request["VersionId"] = expected_version_id
        response = s3_client.get_object(**request)
        body = response.get("Body")
        version_id = response.get("VersionId")
        if (body is None or not isinstance(version_id, str)
                or not version_id or version_id == "null"):
            raise ValueError("input-object-missing")
        if has_version_pin and version_id != expected_version_id:
            raise ValueError("input-version-mismatch")
        payload = body.read(MAX_INPUT_BYTES + 1)
        if not isinstance(payload, bytes):
            raise ValueError("invalid-input-object")
        if len(payload) > MAX_INPUT_BYTES:
            raise ValueError("run-input-too-large")
        payload_sha256 = hashlib.sha256(payload).hexdigest()
        if has_sha_pin and payload_sha256 != expected_sha256:
            raise ValueError("input-sha256-mismatch")
        provenance = {
            "kind": "s3-versioned",
            "key": key,
            "version_id": version_id,
            "sha256": payload_sha256,
        }
        if has_version_pin:
            provenance["pinned"] = True
        raw = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    elif has_version_pin:
        raise ValueError("pinned-input-must-be-s3")
    if not isinstance(raw, dict):
        raise ValueError("run-input-required")
    if raw.get("schema") == "bakata-bif-observed-page-v1":
        if (
            provenance["kind"] != "s3-versioned"
            or provenance.get("pinned") is not True
            or event.get("scheduled") is not False
        ):
            raise ValueError("observed-input-requires-pinned-manual-s3")
    if len(json.dumps(raw, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")) > MAX_INPUT_BYTES:
        raise ValueError("run-input-too-large")
    if event.get("scheduled") is True:
        run_id = _scheduled_run_id(event.get("scheduled_time"))
        raw = {**raw, "run_id": run_id}
    if provenance["kind"] == "inline":
        encoded = json.dumps(
            raw, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        provenance["sha256"] = hashlib.sha256(encoded).hexdigest()
    return raw, provenance


def resolve_input(event: dict, *, s3_client=None, bucket: str | None = None, now=None) -> dict:
    """Compatibility helper for callers that need only the validated payload."""
    return resolve_input_with_provenance(
        event, s3_client=s3_client, bucket=bucket, now=now
    )[0]
