"""Offline BBR envelope validation. No network or mailbox writes."""
from datetime import timedelta
import hashlib
import json
import uuid

import bab

SCHEMA = "bakata-bbr-envelope-v1"
MAX_BYTES = 65536
FIELDS = frozenset({"schema", "id", "correlation_id", "sender", "recipient",
                    "created_at", "expires_at", "type", "subject", "content"})


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _uuid(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError("noncanonical UUID")
    return value


def validate_envelope(raw, *, now):
    """Validate untrusted bytes; caller must separately authenticate transport."""
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ValueError("invalid envelope size or type")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid envelope encoding or nesting") from exc
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise ValueError("invalid envelope fields")
    if any(not isinstance(v, str) for v in value.values()):
        raise ValueError("all envelope fields must be strings")
    if value["schema"] != SCHEMA:
        raise ValueError("unsupported envelope schema")
    if value["sender"] != "A0" or value["recipient"] != "A2":
        raise ValueError("route not allowed")
    if value["type"] not in ("request", "response", "ack", "blocker", "handoff"):
        raise ValueError("unsupported message type")
    _uuid(value["id"])
    _uuid(value["correlation_id"])
    created = bab.parse_timestamp(value["created_at"])
    expires = bab.parse_timestamp(value["expires_at"])
    if not created <= now < expires or not timedelta(0) < expires - created <= timedelta(hours=24):
        raise ValueError("invalid envelope validity window")
    message = {
        "schema": bab.MESSAGE_SCHEMA, "id": value["id"],
        "correlation_id": value["correlation_id"], "sender": value["sender"],
        "recipient": value["recipient"], "timestamp": value["created_at"],
        "type": value["type"], "subject": value["subject"],
        "content": value["content"], "priority": "normal", "references": [],
    }
    bab.validate_message(message)
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return message, hashlib.sha256(canonical.encode("ascii")).hexdigest()
