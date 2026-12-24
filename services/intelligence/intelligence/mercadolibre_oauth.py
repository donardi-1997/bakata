"""Offline OAuth 2.0 state contract for Mercado Libre Colombia (site MCO).

Validates and normalizes the authorization request and the stored token
state before any network use. Pure functions only: no HTTP client, clock,
randomness or persistence. The caller supplies ``today`` and the OAuth
``state``; the endpoints below are documented references and are never
called. Every authorization flag stays false and each digest is a
consistency reference, not a signature or a trusted timestamp.
"""
import hashlib
import json
import re
from datetime import datetime, timezone

from .experiment_learning import day
from .references import ref

SITE = "MCO"
AUTHORIZATION_ENDPOINT_REF = "auth.mercadolibre.com.co/authorization"
AUTHORIZE_ENDPOINT = "https://" + AUTHORIZATION_ENDPOINT_REF  # documented, never called
TOKEN_ENDPOINT_REF = "oauth/token"
API_BASE_REF = "api.mercadolibre.com"

SCHEMA = "bakata-ml-authorization-request-v1"
TOKEN_SCHEMA = "bakata-ml-token-state-v1"
REQUEST_DIGEST_FIELD = "authorization_request_sha256"
TOKEN_DIGEST_FIELD = "token_state_sha256"

SCOPES = ("read", "offline_access", "write")
MAX_SCOPES = 5
MAX_TOKEN_LIFETIME_SECONDS = 21600
MAX_DOCUMENT_BYTES = 32768

AUTHORIZATION_FLAGS = ("network_authorized", "spend_authorized",
                       "commercial_authorized", "execution_authorized")
REQUEST_FIELDS = ("schema", "app_ref", "redirect_ref", "requested_on", "state",
                  "scopes", "authorization_endpoint_ref") + AUTHORIZATION_FLAGS
TOKEN_FIELDS = ("schema", "app_ref", "user_ref", "access_token_ref",
                "refresh_token_ref", "token_type", "issued_at", "expires_at",
                "scopes", "site") + AUTHORIZATION_FLAGS
DERIVED_FIELDS = ("expires_in_seconds", "expired")
RAW_TOKEN_KEYS = frozenset(("access_token", "refresh_token"))
_HASH64 = re.compile(r"[0-9a-f]{64}")
_MANAGER_REF = re.compile(r"(?:sm|secret-manager)[.-][A-Za-z0-9._-]{1,120}")
_LONG_ALNUM = re.compile(r"[A-Za-z0-9]{20,}")


def _exact(value, names, message):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError(message)


def _canonical(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False)
    if len(encoded.encode("ascii")) > MAX_DOCUMENT_BYTES:
        raise ValueError("OAuth document exceeds the size limit")
    return encoded


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("ascii")).hexdigest()


def _scan(value, key=None):
    """Reject raw token keys/values and URLs anywhere in the document."""
    if isinstance(value, dict):
        for name, item in value.items():
            if not isinstance(name, str):
                raise ValueError("JSON object keys must be strings")
            if name.casefold() in RAW_TOKEN_KEYS:
                raise ValueError("Raw token fields are not allowed; use a secret-manager reference")
            _scan(item, name)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _scan(item)
    elif isinstance(value, str):
        if "://" in value:
            raise ValueError("URLs are not allowed; references are opaque")
        if value.upper().startswith("APP_USR-"):
            raise ValueError("Token-looking values are not allowed")
        if (key != "state" and _LONG_ALNUM.search(value)
                and _MANAGER_REF.fullmatch(value) is None):
            raise ValueError("Token-looking values are not allowed; use a secret-manager reference")


def _state(value):
    if not isinstance(value, str) or _HASH64.fullmatch(value) is None:
        raise ValueError("State must be 64 lowercase hex characters, supplied by the caller")
    return value


def _scopes(value):
    if (not isinstance(value, list) or not 1 <= len(value) <= MAX_SCOPES
            or any(not isinstance(scope, str) or scope not in SCOPES for scope in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid OAuth scopes")
    return [scope for scope in SCOPES if scope in value]


def _epoch(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Epoch seconds must be a positive integer")
    return value


def _utc_midnight(value):
    parsed = day(value)
    return int(datetime(parsed.year, parsed.month, parsed.day,
                       tzinfo=timezone.utc).timestamp())


def _token_ref(value):
    value = ref(value)
    if (value.upper().startswith("APP_USR-") or (_LONG_ALNUM.search(value)
            and _MANAGER_REF.fullmatch(value) is None)):
        raise ValueError("Expected an opaque secret-manager reference, not a token")
    return value


def _flags(data):
    if any(data[flag] is not False for flag in AUTHORIZATION_FLAGS):
        raise ValueError("Authorization flags must be exactly false")
    return {flag: False for flag in AUTHORIZATION_FLAGS}


def authorization_request(data, *, today):
    """Validate and normalize one offline authorization request.

    ``today`` is the caller-supplied canonical UTC date and ``requested_on``
    cannot be after it. ``state`` is supplied by the caller and is never
    generated here. Nothing is sent, persisted or authorized.
    """
    if not isinstance(data, dict):
        raise ValueError("Unexpected authorization request document")
    try:
        _scan(data)
    except RecursionError:
        raise ValueError("Authorization request input is too deeply nested") from None
    _exact(data, REQUEST_FIELDS, "Unexpected authorization request document")
    if data["schema"] != SCHEMA:
        raise ValueError("Unsupported authorization request schema")
    app_ref = ref(data["app_ref"])
    redirect_ref = ref(data["redirect_ref"])
    requested_on = day(data["requested_on"])
    if requested_on > day(today):
        raise ValueError("Authorization request cannot be dated in the future")
    state = _state(data["state"])
    scopes = _scopes(data["scopes"])
    if data["authorization_endpoint_ref"] != AUTHORIZATION_ENDPOINT_REF:
        raise ValueError("Unexpected authorization endpoint reference")
    document = {
        "schema": SCHEMA,
        "app_ref": app_ref,
        "redirect_ref": redirect_ref,
        "requested_on": requested_on.isoformat(),
        "state": state,
        "scopes": scopes,
        "authorization_endpoint_ref": AUTHORIZATION_ENDPOINT_REF,
        **_flags(data),
    }
    return {**document, REQUEST_DIGEST_FIELD: _digest(document)}


def token_state(data, *, today):
    """Validate and normalize an already obtained token state.

    ``today`` is the caller-supplied canonical UTC date; an expiry at or
    before its midnight marks the state ``expired`` but keeps it valid as
    history. Token values are never accepted: only opaque secret-manager
    references. ``expires_in_seconds`` is the stored lifetime
    (``expires_at - issued_at``) and the digest covers the normalized state
    contract without the time-dependent annotations. Nothing is refreshed,
    persisted or authorized.
    """
    if not isinstance(data, dict):
        raise ValueError("Unexpected token state document")
    try:
        _scan(data)
    except RecursionError:
        raise ValueError("Token state input is too deeply nested") from None
    _exact(data, TOKEN_FIELDS, "Unexpected token state document")
    if data["schema"] != TOKEN_SCHEMA:
        raise ValueError("Unsupported token state schema")
    app_ref = ref(data["app_ref"])
    user_ref = ref(data["user_ref"])
    access_token_ref = _token_ref(data["access_token_ref"])
    refresh_token_ref = _token_ref(data["refresh_token_ref"])
    if data["token_type"] != "bearer":
        raise ValueError("Only bearer tokens are supported")
    if data["site"] != SITE:
        raise ValueError("Only the MCO site is supported")
    issued_at = _epoch(data["issued_at"])
    expires_at = _epoch(data["expires_at"])
    lifetime = expires_at - issued_at
    if not 0 < lifetime <= MAX_TOKEN_LIFETIME_SECONDS:
        raise ValueError("Token lifetime must be positive and at most six hours")
    scopes = _scopes(data["scopes"])
    state = {
        "schema": TOKEN_SCHEMA,
        "app_ref": app_ref,
        "user_ref": user_ref,
        "access_token_ref": access_token_ref,
        "refresh_token_ref": refresh_token_ref,
        "token_type": "bearer",
        "issued_at": issued_at,
        "expires_at": expires_at,
        "scopes": scopes,
        "site": SITE,
        **_flags(data),
    }
    result = {**state, "expires_in_seconds": lifetime,
              "expired": expires_at <= _utc_midnight(today)}
    _canonical(result)
    return {**result, TOKEN_DIGEST_FIELD: _digest(state)}


def refresh_plan(state, *, today):
    """Return the refresh decision for a token state; never performs it.

    Accepts the stored token-state contract or the normalized result of
    :func:`token_state`; a reported digest is rechecked against the
    validated state. User consent is kept and no network action is
    authorized.
    """
    reported_digest = None
    candidate = state
    if isinstance(state, dict) and TOKEN_DIGEST_FIELD in state:
        reported_digest = state[TOKEN_DIGEST_FIELD]
        candidate = {key: value for key, value in state.items()
                     if key not in (TOKEN_DIGEST_FIELD,) + DERIVED_FIELDS}
    normalized = token_state(candidate, today=today)
    if reported_digest is not None and reported_digest != normalized[TOKEN_DIGEST_FIELD]:
        raise ValueError("Token state digest mismatch")
    expired = normalized["expired"]
    return {
        "refresh_required": expired,
        "reason": "expired" if expired else "not_expired",
        "keep_user_consent": True,
        "network_authorized": False,
    }
