"""Control-side consumer of the BCS Control projection.

Reuses the BCS reference reader (scripts/bcs_control_ingest.py) for schema
validation and PII rejection. Control never redefines BCS rules and never
writes: the projection is read-only evidence.
"""
import datetime as dt
import json
from pathlib import Path

import bcs_control_ingest as bcs

MAX_BYTES = 65536
MAX_AGE_SECONDS = 1800
FUTURE_TOLERANCE_SECONDS = 300


def load_schema(path):
    raw = Path(path).read_bytes()
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("schema-size")
    try:
        schema = json.loads(raw)
    except ValueError:
        raise ValueError("schema-invalid")
    if type(schema) is not dict or not isinstance(schema.get("$id"), str) or not schema["$id"]:
        raise ValueError("schema-invalid")
    return schema


def _timestamp(now):
    if isinstance(now, dt.datetime):
        if now.tzinfo is None:
            raise ValueError("invalid-time")
        return int(now.timestamp())
    if now is None:
        return int(dt.datetime.now(dt.timezone.utc).timestamp())
    if type(now) is not int or now <= 0:
        raise ValueError("invalid-time")
    return now


def projection(raw, schema, now=None, max_age=MAX_AGE_SECONDS):
    """Validate, reject PII and label freshness; never fabricates a document."""
    if isinstance(raw, bytes):
        if not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("projection-size")
        try:
            raw = raw.decode("utf-8")
        except UnicodeError:
            raise ValueError("projection-encoding")
    if not isinstance(raw, str) or not raw:
        raise ValueError("projection-invalid")
    try:
        document = json.loads(raw)
    except ValueError:
        raise ValueError("projection-invalid")
    stamp = _timestamp(now)
    errors = bcs.check(document, schema)
    if errors:
        raise ValueError("projection-invalid")
    generated = document.get("generated_at")
    if type(generated) is not int or generated <= 0:
        raise ValueError("projection-invalid")
    if generated > stamp + FUTURE_TOLERANCE_SECONDS:
        raise ValueError("projection-invalid")
    age = stamp - generated
    return {"state": "fresh" if age <= max_age else "stale",
            "age_seconds": max(age, 0), "max_age_seconds": max_age,
            "generated_at": generated, "summary": bcs.summarize(document),
            "document": document, "read_only": True,
            "source": "bakata_bcs_control_projection"}
