"""Pure declaration contract for stage-3 evidence connectors.

A connector declaration says HOW a source may be reached and WHAT an
evidence record of that source must carry. It cannot fetch anything: there
is no network, credential or execution surface here. Capture runs outside
WordPress (Host Agent, pull-based); evaluation is offline over private
snapshots.

Source access facts are documented in
docs/intelligence-stage3-market-validation-design.md (section 3bis) with
their consultation date; this module only validates declarations.
"""
import hashlib
import json
import re
from datetime import datetime

SCHEMA = "bakata-evidence-connector-v1"

# Same vocabulary as the stage-3 manifest source catalog.
SOURCE_KINDS = (
    "google_trends_ui",
    "google_trends_rss",
    "meta_ads_library",
    "tiktok_creative_center",
    "tiktok_discovery_api",
    "mercado_libre_web",
    "mercado_libre_api",
    "stored_catalog",
    "operator_review",
)

ACCESS_MODES = ("official_api", "official_public_feed", "manual_ui", "internal")

AUTHORIZATION_STATES = ("authorized", "requires_approval", "human_only", "restricted")

DEDUPE_FIELDS = (
    "source_id", "country", "query", "window", "granularity",
    "hashtag_id", "item_id", "seller_id", "creative_hash", "captured_on",
)

PROVENANCE_FIELDS = (
    "source_url", "query", "captured_by", "captured_at", "api_version",
    "payload_sha256", "doc_ref",
)

REQUIRED_PROVENANCE = ("captured_at", "payload_sha256")

DECLARATION_FIELDS = (
    "schema", "source_kind", "access_mode", "authorization_state",
    "authorization_ref", "ttl_seconds", "dedupe_fields", "provenance_fields",
    "rate_limit_note", "last_verified_on", "doc_ref",
)

MAX_TTL_SECONDS = 2592000  # 30 days
_REF = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _exact(value, names, message):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError(message)


def _ref(value):
    if not isinstance(value, str) or _REF.fullmatch(value) is None:
        raise ValueError("Invalid opaque reference")
    return value


def _date(value):
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise ValueError("Invalid date")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("Invalid date") from None
    if parsed.strftime("%Y-%m-%d") != value:
        raise ValueError("Invalid date")
    return value


def _closed_list(value, allowed, minimum, maximum):
    if (not isinstance(value, list) or not minimum <= len(value) <= maximum
            or any(not isinstance(item, str) or item not in allowed for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid field list")
    return [item for item in allowed if item in value]


def declare(entry, *, today):
    """Validate and normalize one connector declaration.

    ``today`` is the caller-supplied UTC date; ``last_verified_on`` may not
    be in its future. Nothing is persisted and no access is granted.
    """
    if not isinstance(entry, dict):
        raise ValueError("Unexpected connector declaration")
    _exact(entry, DECLARATION_FIELDS, "Unexpected connector declaration")
    if entry["schema"] != SCHEMA:
        raise ValueError("Unsupported connector schema")
    if entry["source_kind"] not in SOURCE_KINDS:
        raise ValueError("Unknown source kind")
    if entry["access_mode"] not in ACCESS_MODES:
        raise ValueError("Unknown access mode")
    if entry["authorization_state"] not in AUTHORIZATION_STATES:
        raise ValueError("Unknown authorization state")
    authorization_ref = entry["authorization_ref"]
    if authorization_ref is not None:
        _ref(authorization_ref)
    if entry["authorization_state"] == "authorized" and authorization_ref is None:
        # An authorized connector must name the authorization it relies on.
        raise ValueError("Authorized connectors require an authorization reference")
    ttl = entry["ttl_seconds"]
    if type(ttl) is not int or not 0 <= ttl <= MAX_TTL_SECONDS:
        raise ValueError("Invalid TTL")
    dedupe = _closed_list(entry["dedupe_fields"], DEDUPE_FIELDS, 1, 8)
    provenance = _closed_list(entry["provenance_fields"], PROVENANCE_FIELDS, 2, 7)
    if not set(REQUIRED_PROVENANCE) <= set(provenance):
        raise ValueError("Provenance must include capture time and payload hash")
    note = entry["rate_limit_note"]
    if note is not None and (not isinstance(note, str) or len(note) > 280):
        raise ValueError("Invalid rate-limit note")
    verified = _date(entry["last_verified_on"])
    if verified > _date(today):
        raise ValueError("Verification date cannot be in the future")
    doc_ref = _ref(entry["doc_ref"])
    return {
        "schema": SCHEMA,
        "source_kind": entry["source_kind"],
        "access_mode": entry["access_mode"],
        "authorization_state": entry["authorization_state"],
        "authorization_ref": authorization_ref,
        "ttl_seconds": ttl,
        "dedupe_fields": dedupe,
        "provenance_fields": provenance,
        "rate_limit_note": note,
        "last_verified_on": verified,
        "doc_ref": doc_ref,
    }


def dedupe_key(declaration, values):
    """Stable natural key for one observation of a declared connector.

    ``values`` must carry exactly the declared dedupe fields. The key is a
    reference for de-duplication, not an authentication of the source.
    """
    if not isinstance(declaration, dict) or declaration.get("schema") != SCHEMA:
        raise ValueError("Invalid connector declaration")
    fields = declaration.get("dedupe_fields")
    if not isinstance(fields, list) or not fields:
        raise ValueError("Invalid connector declaration")
    if not isinstance(values, dict) or set(values) != set(fields):
        raise ValueError("Dedupe values must match the declared fields")
    for field in fields:
        if not isinstance(values[field], str) or not values[field]:
            raise ValueError("Dedupe values must be non-empty strings")
    canonical = json.dumps(
        {"source_kind": declaration["source_kind"],
         "values": {field: values[field] for field in fields}},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def capture_allowed(declaration):
    """Whether a capture may run at all: only an authorized declaration.

    Even then this module never captures; the local connector decides. A
    declaration in any other state must report 'unavailable', never zero.
    """
    if not isinstance(declaration, dict) or declaration.get("schema") != SCHEMA:
        raise ValueError("Invalid connector declaration")
    return declaration["authorization_state"] == "authorized"
