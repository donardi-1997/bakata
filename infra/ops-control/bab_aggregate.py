"""Strict consumer of the bakata-bab-aggregate-v1 document.

The portal Lambda cannot read the local Agent Bus, so A4 (or its collector)
publishes a sanitized aggregate into the existing S3 evidence path. This module
validates it and keeps registered agents apart from actually active sessions.
It never accepts message bodies, secrets, PII or commands.
"""
import datetime as dt
import re

SCHEMA_ID = "bakata-bab-aggregate-v1"
AGENT_ID = re.compile(r"A[1-9][0-9]?")
MAX_AGENTS = 20
MAX_COUNT = 10 ** 6
MAX_AGE_SECONDS = 900
MAX_EXPIRY_SECONDS = 86400
FUTURE_TOLERANCE_SECONDS = 300
DIGEST = re.compile(r"[a-f0-9]{64}")
TEXT = re.compile(r"[^\x00-\x1f\x7f]{1,200}")
FIELDS = frozenset({"schema", "generated_at", "source_digest", "agents", "counts"})
AGENT_FIELDS = frozenset({"id", "registered", "active_session", "responsibility", "goal",
                         "task", "blockers", "pending_messages", "checkpoint", "session_id",
                         "last_activity"})
COUNT_FIELDS = frozenset({"registered", "active", "blockers", "pending_messages"})
UNKNOWN = {"state": "unknown", "captured": None, "agents": None, "counts": None}


def _text(value):
    return isinstance(value, str) and bool(TEXT.fullmatch(value))


def _count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


def _stamp(value):
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    return stamp if stamp.tzinfo is not None else None


def _now(value):
    if value is None:
        return int(dt.datetime.now(dt.timezone.utc).timestamp())
    if isinstance(value, dt.datetime):
        return int(value.timestamp()) if value.tzinfo is not None else None
    return value if type(value) is int and value > 0 else None


def agent(value):
    """One bounded agent row; an active session implies registration."""
    if type(value) is not dict or set(value) - AGENT_FIELDS or AGENT_FIELDS - {"session_id"} - set(value):
        return None
    if (not isinstance(value.get("id"), str) or not AGENT_ID.fullmatch(value["id"])
            or type(value.get("registered")) is not bool
            or not (value.get("active_session") is True or value.get("active_session") is False
                    or value.get("active_session") == "unknown")):
        return None
    if value["active_session"] is True and not value["registered"]:
        return None
    if not (_count(value.get("blockers")) and _count(value.get("pending_messages"))):
        return None
    for key in ("responsibility", "goal", "task", "checkpoint", "session_id"):
        if value.get(key) is not None and not _text(value.get(key)):
            return None
    last = value.get("last_activity")
    if last is not None and _stamp(last) is None:
        return None
    return {"id": value["id"], "registered": value["registered"],
            "active_session": value["active_session"],
            "responsibility": value.get("responsibility"), "goal": value.get("goal"),
            "task": value.get("task"), "blockers": value["blockers"],
            "pending_messages": value["pending_messages"], "checkpoint": value.get("checkpoint"),
            "last_activity": last}


def _from_bus(value):
    """Map the real Agent Bus document onto the bounded evidence fields."""
    meta = value.get("meta")
    rows = value.get("agents")
    if type(meta) is not dict or type(rows) is not list:
        return None
    stamp = _stamp(meta.get("generated_at"))
    digest = meta.get("source_digest")
    counts = meta.get("counts")
    if stamp is None or not isinstance(digest, str) or type(counts) is not dict:
        return None
    if counts.get("agents") != len(rows):
        return None
    return {"schema": value.get("schema"), "generated_at": int(stamp.timestamp()),
            "source_digest": digest.split(":", 1)[-1], "agents": rows,
            "counts": {"registered": counts.get("registered"),
                       "active": sum(1 for r in rows if type(r) is dict and r.get("active_session") is True),
                       "blockers": counts.get("blockers"),
                       "pending_messages": counts.get("pending_messages")}}


def aggregate(value, now=None):
    """Validate, correlate and classify one sanitized aggregate."""
    if type(value) is dict and set(value) == {"schema", "agents", "meta"}:
        value = _from_bus(value)
        if value is None:
            return dict(UNKNOWN)
    if type(value) is not dict or set(value) != FIELDS or value.get("schema") != SCHEMA_ID:
        return dict(UNKNOWN)
    generated = value.get("generated_at")
    if type(generated) is not int or not 0 < generated <= 10 ** 12:
        return dict(UNKNOWN)
    if not isinstance(value.get("source_digest"), str) or not DIGEST.fullmatch(value["source_digest"]):
        return dict(UNKNOWN)
    rows = value.get("agents")
    if type(rows) is not list or len(rows) > MAX_AGENTS:
        return dict(UNKNOWN)
    clean, seen = [], set()
    for row in rows:
        item = agent(row)
        if item is None or item["id"] in seen:
            return dict(UNKNOWN)
        seen.add(item["id"])
        clean.append(item)
    counts = value.get("counts")
    if type(counts) is not dict or set(counts) != COUNT_FIELDS:
        return dict(UNKNOWN)
    if (counts.get("registered") != sum(1 for r in clean if r["registered"])
            or counts.get("active") != sum(1 for r in clean if r["active_session"] is True)
            or counts.get("blockers") != sum(r["blockers"] for r in clean)
            or counts.get("pending_messages") != sum(r["pending_messages"] for r in clean)):
        return dict(UNKNOWN)
    stamp = _now(now)
    if stamp is None:
        return dict(UNKNOWN)
    age = stamp - generated
    if age < -FUTURE_TOLERANCE_SECONDS:
        return dict(UNKNOWN)
    if age > MAX_EXPIRY_SECONDS:
        # Past the documented 24 h claim horizon the aggregate proves
        # nothing: fail closed to the unknown shape, never stale counts.
        return {"state": "unknown", "captured": generated, "agents": [],
                "counts": {"registered": None, "active": None,
                           "blockers": None, "pending_messages": None},
                "sessions": {"active": None, "unknown": None}}
    state = "fresh" if age <= MAX_AGE_SECONDS else "stale"
    return {"state": state, "captured": generated, "agents": clean,
            "counts": {key: counts[key] for key in sorted(COUNT_FIELDS)},
            "sessions": {"active": sum(1 for r in clean if r["active_session"] is True),
                         "unknown": sum(1 for r in clean if r["active_session"] == "unknown")}}


def indicators(view):
    """Registered is not active: a row alone never proves a live session."""
    if type(view) is not dict or view.get("state") == "unknown" or view.get("agents") is None:
        return {"registered": "Sin verificar", "active": "Sin verificar", "unknown": "Sin verificar",
                "active_unknown": "Sin verificar",
                "blockers": "Sin verificar", "pending": "Sin verificar", "freshness": "No disponible"}
    counts = view["counts"]
    sessions = view.get("sessions") if type(view.get("sessions")) is dict else {}
    unknown_sessions = sessions.get("unknown")
    if type(unknown_sessions) is not int:
        unknown_sessions = sum(1 for r in view["agents"] if r["active_session"] == "unknown")
    return {"registered": counts["registered"], "active": counts["active"],
            "unknown": unknown_sessions,
            "active_unknown": sum(1 for r in view["agents"] if r["active_session"] == "unknown"),
            "blockers": counts["blockers"], "pending": counts["pending_messages"],
            "freshness": "Reciente" if view["state"] == "fresh" else "Vencido"}
