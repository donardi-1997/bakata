"""Versioned descriptive BBR reports (v1): bounded, filtered, deduplicated.

A report is DATA for A0, never instructions. It is validated fail-closed:
unknown fields, oversize text, control characters, credentials, URLs,
local paths or personal data reject the whole report. Long Markdown is
split into numbered fragments with their own digests so a partial
publication is detectable and the original can be reassembled exactly.

No I/O, clock, network or randomness: the caller supplies ``now``.
"""
import hashlib
import json
import re
import uuid

import bab
import bbr

SCHEMA = "bakata-bbr-narrative-v1"
VERSION = "v1"
MAX_REPORT_BYTES = 32768
MAX_FRAGMENT_BYTES = 8192
MAX_ITEMS = 20
STATUSES = ("partial", "final")
SECTIONS = ("progress", "decisions", "blockers", "next_steps", "questions_to_a0", "evidence")
FIELDS = ("schema", "version", "request_id", "agent", "generated_at", "status",
          "summary", "sections", "markdown", "commercial_authorized")

# Fail-closed content filter: a hit rejects the report, it is never redacted
# silently (an unreviewed rewrite could change meaning).
_SECRET_PATTERNS = (
    ("aws-access-key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private-key", re.compile(r"BEGIN [A-Z ]*PRIVATE KEY")),
    ("token", re.compile(r"(?:sk|ghp|gho|ghs|xox[abp])[_-][A-Za-z0-9]{16,}")),
    ("url", re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://")),
    ("windows-path", re.compile(r"\b[A-Za-z]:[\\/]")),
    ("posix-path", re.compile(r"(?:^|\s)/(?:home|Users|root|var|etc|tmp)/")),
    ("unc-path", re.compile(r"\\\\[A-Za-z0-9._-]+\\")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone-like", re.compile(r"(?:\d[\s.-]?){9,}")),
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_OPAQUE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_HASH64 = re.compile(r"[0-9a-f]{64}")


def _exact(value, names, message):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError(message)


def _clean(value, maximum):
    """Bounded, single-line, filtered text."""
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise ValueError("Invalid report text")
    if _CONTROL.search(value):
        raise ValueError("Control characters are not allowed")
    for name, pattern in _SECRET_PATTERNS:
        if pattern.search(value):
            raise ValueError("Report text rejected by the " + name + " filter")
    return value


def _items(value, maximum=MAX_ITEMS):
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError("Invalid report list")
    return [_clean(item, 500) for item in value]


def _evidence(value):
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise ValueError("Invalid evidence list")
    out = []
    for entry in value:
        _exact(entry, ("ref", "sha256"), "Invalid evidence entry")
        if not isinstance(entry["ref"], str) or _OPAQUE.fullmatch(entry["ref"]) is None:
            raise ValueError("Invalid evidence reference")
        if entry["sha256"] is not None:
            if not isinstance(entry["sha256"], str) or _HASH64.fullmatch(entry["sha256"]) is None:
                raise ValueError("Invalid evidence digest")
        out.append({"ref": entry["ref"], "sha256": entry["sha256"]})
    return out


def _fragments(markdown):
    """Split on line boundaries into numbered, digestible fragments."""
    encoded = markdown.encode("utf-8")
    if len(encoded) > MAX_REPORT_BYTES:
        raise ValueError("Report exceeds the size limit")
    parts, current, size = [], [], 0
    for line in markdown.splitlines(keepends=True):
        line_size = len(line.encode("utf-8"))
        if current and size + line_size > MAX_FRAGMENT_BYTES:
            parts.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += line_size
    if current:
        parts.append("".join(current))
    return [{"index": index, "sha256": hashlib.sha256(part.encode("utf-8")).hexdigest(),
             "bytes": len(part.encode("utf-8"))}
            for index, part in enumerate(parts)], parts


VERIFIED_FIELDS = FIELDS + ("fragments", "report_sha256")


def verify(document):
    """Validate an already-generated narrative report (no clock).

    It proves integrity (shape, fragment reconstruction and digest), not
    freshness: the generation date was checked by :func:`report` against its
    caller's clock. Content filtering is likewise inherited from that
    validation, which the digest binds.
    """
    _exact(document, VERIFIED_FIELDS, "Unexpected report document")
    if document["schema"] != SCHEMA or document["version"] != VERSION:
        raise ValueError("Unsupported report schema or version")
    if not isinstance(document["request_id"], str) or str(uuid.UUID(document["request_id"])) != document["request_id"]:
        raise ValueError("Invalid request id")
    if not isinstance(document["agent"], str) or document["agent"] not in bbr.REMOTE_AGENTS:
        raise ValueError("Unknown reporting agent")
    if not isinstance(document["generated_at"], str):
        raise ValueError("Invalid generation timestamp")
    bab.parse_timestamp(document["generated_at"])
    if document["status"] not in STATUSES:
        raise ValueError("Unknown report status")
    if not isinstance(document["summary"], str):
        raise ValueError("Invalid report text")
    _exact(document["sections"], SECTIONS, "Unexpected report sections")
    if not isinstance(document["markdown"], str):
        raise ValueError("Invalid report markdown")
    if document["commercial_authorized"] is not False:
        raise ValueError("A report never authorizes commerce")
    fragments, parts = _fragments(document["markdown"])
    if fragments != document["fragments"] or "".join(parts) != document["markdown"]:
        raise ValueError("Report fragments do not match its markdown")
    body = {key: value for key, value in document.items() if key != "report_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if hashlib.sha256(canonical.encode("ascii")).hexdigest() != document["report_sha256"]:
        raise ValueError("Report digest mismatch")
    return document


def report(data, *, now):
    """Validate one v1 report and return it normalized with its digest."""
    _exact(data, FIELDS, "Unexpected report document")
    if data["schema"] != SCHEMA or data["version"] != VERSION:
        raise ValueError("Unsupported report schema or version")
    request_id = data["request_id"]
    if not isinstance(request_id, str):
        raise ValueError("Invalid request id")
    if str(uuid.UUID(request_id)) != request_id:
        raise ValueError("Invalid request id")
    if not isinstance(data["agent"], str) or data["agent"] not in bbr.REMOTE_AGENTS:
        raise ValueError("Unknown reporting agent")
    timestamp = data["generated_at"]
    if not isinstance(timestamp, str):
        raise ValueError("Invalid generation timestamp")
    generated = bab.parse_timestamp(timestamp)
    if generated > now:
        raise ValueError("Report cannot be generated in the future")
    if data["status"] not in STATUSES:
        raise ValueError("Unknown report status")
    summary = _clean(data["summary"], 500)
    sections = data["sections"]
    _exact(sections, SECTIONS, "Unexpected report sections")
    normalized = {
        "progress": _items(sections["progress"]),
        "decisions": _items(sections["decisions"]),
        "blockers": _items(sections["blockers"]),
        "next_steps": _items(sections["next_steps"]),
        "questions_to_a0": _items(sections["questions_to_a0"]),
        "evidence": _evidence(sections["evidence"]),
    }
    markdown = data["markdown"]
    if not isinstance(markdown, str) or len(markdown.encode("utf-8")) > MAX_REPORT_BYTES:
        raise ValueError("Invalid report markdown")
    for char in markdown:
        if (ord(char) < 32 and char != "\n") or ord(char) == 127:
            raise ValueError("Control characters are not allowed in markdown")
    for line in markdown.splitlines():
        for name, pattern in _SECRET_PATTERNS:
            if pattern.search(line):
                raise ValueError("Report markdown rejected by the " + name + " filter")
    if data["commercial_authorized"] is not False:
        raise ValueError("A report never authorizes commerce")
    fragments, _ = _fragments(markdown)
    document = {
        "schema": SCHEMA, "version": VERSION, "request_id": request_id,
        "agent": data["agent"], "generated_at": timestamp, "status": data["status"],
        "summary": summary, "sections": normalized, "markdown": markdown,
        "fragments": fragments, "commercial_authorized": False,
    }
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return {**document, "report_sha256": hashlib.sha256(canonical.encode("ascii")).hexdigest()}
