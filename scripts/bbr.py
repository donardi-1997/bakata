"""Offline BBR envelope validation. No network or mailbox writes."""
from datetime import timedelta
import hashlib
import json
import uuid

import bab
import bbr_fs

SCHEMA = "bakata-bbr-envelope-v1"
MAX_BYTES = 65536
REMOTE_AGENTS = frozenset({"A1", "A2", "A3", "A4", "A5"})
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
    for field in value.values():
        field.encode("utf-8", errors="strict")
    if len(value["subject"]) > 200:
        raise ValueError("subject exceeds persisted limit")
    if value["schema"] != SCHEMA:
        raise ValueError("unsupported envelope schema")
    if value["sender"] != "A0" or value["recipient"] not in REMOTE_AGENTS:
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


def import_envelope(raw, *, root, now, apply=False, transport=None):
    """Offline custody primitive; NOT a remote authentication boundary.

    Only call with locally trusted fixtures until transport authentication exists.
    Dry-run validates without creating files or locks.
    """
    from pathlib import Path

    message, digest = validate_envelope(raw, now=now)
    root = bab.validate_root(bbr_fs.check_tree(Path(root)))
    bab.validate_agent("A0", root)
    bab.validate_agent(message["recipient"], root)
    if transport is not None:
        if (not isinstance(transport, dict) or set(transport) != {"repository_id", "issue_number", "author_id"}
                or any(type(v) is not int or v <= 0 for v in transport.values())):
            raise ValueError("invalid transport identity")
    if not apply:
        return {"status": "validated", "id": message["id"], "digest": digest}

    # Serialize registry changes and all upgraded BAB publishers.
    with bab.file_lock(root / ".agents.lock"):
        bbr_fs.check_path(root / ".messages.lock.mutex")
        bab.validate_agent("A0", root)
        bab.validate_agent(message["recipient"], root)
        with bab.file_lock(root / ".messages.lock"):
            bbr_fs.check_tree(root)
            receipt = root / "bbr-receipts" / (message["id"] + ".json")
            target = bab.inbox_dir(root, message["recipient"]) / bab.message_filename(message)
            expected = {"schema": "bakata-bbr-receipt-v1",
                        "id": message["id"], "digest": digest,
                        "transport": transport}
            pending = receipt.with_suffix(".pending")
            for path in (receipt, pending):
                if path.exists():
                    if json.loads(path.read_text(encoding="utf-8")) != expected:
                        raise ValueError("conflicting receipt")
            matches = []
            for directory in [bab.broadcast_dir(root), *[
                    bab.inbox_dir(root, agent) for agent in bab.load_agents(root)]]:
                matches.extend(directory.glob("*-" + message["id"] + ".json"))
            if matches:
                if matches != [target] or bab.load_message(target) != message:
                    raise ValueError("conflicting BAB message")
                if not pending.exists() and not receipt.exists():
                    raise ValueError("message has no BBR custody record")
            elif receipt.exists():
                raise ValueError("receipt exists but BAB message is missing")
            if receipt.exists():
                return {"status": "already-imported", **expected}
            if not pending.exists():
                bbr_fs.check_path(pending)
                bab.publish_json(pending, expected)
            if not matches:
                bbr_fs.check_path(target)
                bab.publish_json(target, message)
            bbr_fs.check_path(receipt)
            bab.publish_json(receipt, expected)
            # Retain pending as immutable intent evidence.
            return {"status": "imported", **expected}
