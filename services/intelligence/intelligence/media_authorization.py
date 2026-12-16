"""Durable signed media-capture authorization (contract v3.4 §3 + C-8 design).

Closed-schema verification of the signed grant envelope carrying the
``bakata-media-scope-v1`` object (11 exact fields; C-8 dynamic-scope
design). ``scope_digest`` lives *outside* the scope object but *inside*
the signed envelope: the verifier recomputes it from the received scope
and compares it against the signed digest — never against itself and
never against checkpoint/ledger copies. The Ed25519 signature covers the
whole envelope minus ``signature``.

This module only *verifies*: it never creates a grant, never generates or
stores a private key, and never calls a provider. The owner's Ed25519
public key arrives by configuration; an unknown ``key_id`` (envelope
``signature.key_id`` must equal the signed ``scope.key_id``), a digest
mismatch, a non-canonical encoding or an invalid signature fails closed.
The legacy ``approved:true`` + unkeyed SHA-256 digest, and legacy v3.4
pilot scopes (``catalog``/``identities``/``range`` photo modes), are
rejected: they do not authenticate a durable grant.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import re
import stat
from dataclasses import dataclass

GRANT_SCHEMA = "bakata-media-capture-authorization-v2"
SCOPE_SCHEMA = "bakata-media-scope-v1"
LEGACY_POLICY_SCHEMA = "bakata-media-detail-policy-v1"
SUPPORTED_POLICY_VERSIONS = (1,)
MAX_SCOPE_VALIDITY_SECONDS = 31_622_400  # 366 days, C-8 §1.1 proposal v1

ALLOWED_OPERATIONS = ("detail.read", "media.persist_refs")
PROVIDERS = ("dropi",)
SCOPE_MODES = ("accessible_catalog",)
STATUSES = ("granted", "revoked", "superseded")

_ENVELOPE_FIELDS = {
    "schema", "authorization_id", "sequence", "status", "scope",
    "scope_digest", "priority_binding_digest", "release_digest",
    "release_ref", "contract_digest", "regulator",
    "supersedes_authorization_id", "signature",
}
_SCOPE_FIELDS = {
    "schema", "policy_version", "store", "provider", "mode", "operations",
    "executor_identity", "valid_from", "valid_until", "approval_ref",
    "key_id",
}
_REGULATOR_FIELDS = {"initial_concurrency", "max_concurrency",
                     "max_attempts_per_product", "backoff_base_seconds",
                     "backoff_cap_seconds", "breaker_base_seconds"}
_SIGNATURE_FIELDS = {"alg", "key_id", "value_b64"}
_REVOCATION_FIELDS = {"revoked_at", "reason_code"}

_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
_EXECUTOR = re.compile(r"[A-Za-z0-9._-]{1,128}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_RELEASE_REF = re.compile(r"[0-9a-f]{40,64}")
_REASON_CODE = re.compile(r"[a-z0-9_]{1,40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")

STOP_SCHEMA = "STOP-AUTH-SCHEMA"
STOP_SIGNATURE = "STOP-AUTH-SIGNATURE"
STOP_SEQUENCE = "STOP-AUTH-SEQUENCE"
STOP_REVOKED = "STOP-AUTH-REVOKED"
STOP_SUPERSEDED = "STOP-AUTH-SUPERSEDED"
STOP_EXPIRED = "STOP-AUTH-EXPIRED"
STOP_NOT_YET_VALID = "STOP-AUTH-NOT-YET-VALID"
STOP_RELEASE = "STOP-AUTH-RELEASE"
STOP_CONTRACT = "STOP-AUTH-CONTRACT"
STOP_PRIORITY = "STOP-PRIORITY-BINDING"
STOP_SCOPE = "STOP-AUTH-SCOPE"
STOP_EXECUTOR = "STOP-AUTH-EXECUTOR"
STOP_CLOCK = "STOP-REGULATOR-CLOCK"
STOP_CHANNEL = "STOP-AUTH-CHANNEL"
STOP_SCOPE_DIGEST = "STOP-SCOPE-DIGEST"
STOP_SCOPE_CHECKPOINT = "STOP-SCOPE-CHECKPOINT-MISMATCH"


def canonical_json(value) -> str:
    """Canonical JSON: sorted keys, compact separators (C-8 §1.3)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True, allow_nan=False)


def canonical_bytes(value) -> bytes:
    return canonical_json(value).encode("utf-8")


def compute_scope_digest(scope) -> str:
    return hashlib.sha256(canonical_bytes(scope)).hexdigest()


def _is_int(value) -> bool:
    return type(value) is int


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass(frozen=True)
class AuthResult:
    ok: bool
    code: str
    authorization_id: str | None = None
    sequence: int | None = None
    digest: str | None = None
    grant: dict | None = None


@dataclass
class SequenceWatermark:
    """Host-persisted monotonic high-water mark for one grant lineage."""

    authorization_id: str | None = None
    sequence: int = 0
    digest: str | None = None

    def check(self, authorization_id, sequence, digest):
        if self.authorization_id is None:
            return None
        if authorization_id != self.authorization_id:
            return None
        if sequence < self.sequence:
            return STOP_SEQUENCE
        if sequence == self.sequence and self.digest is not None \
                and not hmac.compare_digest(str(digest), self.digest):
            return STOP_SEQUENCE
        return None

    def advance(self, authorization_id, sequence, digest) -> None:
        lineage_ok = self.authorization_id is None \
            or authorization_id == self.authorization_id
        advances = sequence > self.sequence or (
            sequence == self.sequence and self.digest is None)
        if lineage_ok and advances:
            self.authorization_id = authorization_id
            self.sequence = sequence
            self.digest = digest

    def to_dict(self) -> dict:
        return {"authorization_id": self.authorization_id,
                "sequence": self.sequence, "digest": self.digest}

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict) \
                or set(value) != {"authorization_id", "sequence", "digest"}:
            raise ValueError("watermark fields")
        if value["authorization_id"] is not None \
                and not (isinstance(value["authorization_id"], str)
                         and _TOKEN.fullmatch(value["authorization_id"])):
            raise ValueError("watermark lineage")
        if not _is_int(value["sequence"]) or value["sequence"] < 0:
            raise ValueError("watermark sequence")
        if value["digest"] is not None \
                and not (isinstance(value["digest"], str)
                         and _SHA256.fullmatch(value["digest"])):
            raise ValueError("watermark digest")
        return cls(value["authorization_id"], value["sequence"], value["digest"])


def signed_payload(grant) -> dict:
    return {key: value for key, value in grant.items() if key != "signature"}


def grant_digest(grant) -> str:
    """SHA-256 of the signed payload (everything except ``signature``)."""
    return hashlib.sha256(canonical_bytes(signed_payload(grant))).hexdigest()


def verify_ed25519(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify one Ed25519 signature; any failure (incl. missing lib) is False."""
    if not isinstance(public_key, (bytes, bytearray)) or len(public_key) != 32:
        return False
    if not isinstance(signature, (bytes, bytearray)) or len(signature) != 64:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except Exception:  # noqa: BLE001 - missing crypto library fails closed
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes(public_key)).verify(
            bytes(signature), bytes(message))
        return True
    except InvalidSignature:
        return False
    except Exception:  # noqa: BLE001 - any malformed key/signature fails closed
        return False


def _decode_public_key(value):
    if not isinstance(value, str) or value == "":
        return None
    try:
        if _HEX64.fullmatch(value):
            raw = bytes.fromhex(value)
        else:
            raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    return raw if len(raw) == 32 else None


def _decode_signature(value):
    if not isinstance(value, str) or value == "":
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    return raw if len(raw) == 64 else None


def _ordered_subset(values, allowed) -> bool:
    if not isinstance(values, list) or not values:
        return False
    if any(not isinstance(v, str) or v not in allowed for v in values):
        return False
    if len(set(values)) != len(values):
        return False
    positions = [allowed.index(v) for v in values]
    return positions == sorted(positions)


def _valid_regulator_params(value) -> bool:
    if not isinstance(value, dict) or set(value) != _REGULATOR_FIELDS:
        return False
    initial = value["initial_concurrency"]
    maximum = value["max_concurrency"]
    if not _is_int(initial) or not _is_int(maximum) \
            or not 1 <= initial <= maximum <= 4:
        return False
    attempts = value["max_attempts_per_product"]
    if not _is_int(attempts) or not 1 <= attempts <= 5:
        return False
    base = value["backoff_base_seconds"]
    cap = value["backoff_cap_seconds"]
    breaker = value["breaker_base_seconds"]
    if not all(_is_number(v) and float(v) > 0 for v in (base, cap, breaker)):
        return False
    return float(base) <= float(cap)


def _scope_valid(scope, supported_policy_versions) -> bool:
    if not isinstance(scope, dict) or set(scope) != _SCOPE_FIELDS:
        return False
    if scope["schema"] != SCOPE_SCHEMA:
        return False
    if not _is_int(scope["policy_version"]) \
            or scope["policy_version"] not in supported_policy_versions:
        return False
    if not isinstance(scope["store"], str) or not _TOKEN.fullmatch(scope["store"]):
        return False
    if scope["provider"] not in PROVIDERS:
        return False
    if scope["mode"] not in SCOPE_MODES:
        return False
    if not _ordered_subset(scope["operations"], ALLOWED_OPERATIONS):
        return False
    if not isinstance(scope["executor_identity"], str) \
            or not _EXECUTOR.fullmatch(scope["executor_identity"]):
        return False
    if not _is_int(scope["valid_from"]) or not _is_int(scope["valid_until"]):
        return False
    if not 0 <= scope["valid_from"] < scope["valid_until"]:
        return False
    if scope["valid_until"] - scope["valid_from"] > MAX_SCOPE_VALIDITY_SECONDS:
        return False
    if not isinstance(scope["approval_ref"], str) \
            or not _TOKEN.fullmatch(scope["approval_ref"]):
        return False
    return isinstance(scope["key_id"], str) \
        and _TOKEN.fullmatch(scope["key_id"]) is not None


def _schema_valid(grant, supported_policy_versions) -> bool:
    if not isinstance(grant, dict):
        return False
    status = grant.get("status")
    expected = set(_ENVELOPE_FIELDS)
    if status == "revoked":
        expected = expected | {"revocation"}
    if set(grant) != expected:
        return False
    if grant.get("schema") != GRANT_SCHEMA:
        return False
    if not isinstance(grant["authorization_id"], str) \
            or not _TOKEN.fullmatch(grant["authorization_id"]):
        return False
    if not _is_int(grant["sequence"]) or grant["sequence"] < 1:
        return False
    if status not in STATUSES:
        return False
    if not _scope_valid(grant["scope"], supported_policy_versions):
        return False
    if not isinstance(grant["scope_digest"], str) \
            or not _SHA256.fullmatch(grant["scope_digest"]):
        return False
    if not isinstance(grant["priority_binding_digest"], str) \
            or not _SHA256.fullmatch(grant["priority_binding_digest"]):
        return False
    if not isinstance(grant["release_digest"], str) \
            or not _SHA256.fullmatch(grant["release_digest"]):
        return False
    if not isinstance(grant["release_ref"], str) \
            or not _RELEASE_REF.fullmatch(grant["release_ref"]):
        return False
    if not isinstance(grant["contract_digest"], str) \
            or not _SHA256.fullmatch(grant["contract_digest"]):
        return False
    if not _valid_regulator_params(grant["regulator"]):
        return False
    supersedes = grant["supersedes_authorization_id"]
    if supersedes is not None and not (
            isinstance(supersedes, str) and _TOKEN.fullmatch(supersedes)
            and supersedes != grant["authorization_id"]):
        return False
    signature = grant["signature"]
    if not isinstance(signature, dict) or set(signature) != _SIGNATURE_FIELDS:
        return False
    if signature["alg"] != "ed25519":
        return False
    if not isinstance(signature["key_id"], str) \
            or not _TOKEN.fullmatch(signature["key_id"]):
        return False
    if signature["key_id"] != grant["scope"]["key_id"]:
        return False
    if _decode_signature(signature["value_b64"]) is None:
        return False
    if status == "revoked":
        revocation = grant["revocation"]
        if not isinstance(revocation, dict) or set(revocation) != _REVOCATION_FIELDS:
            return False
        if not _is_int(revocation["revoked_at"]):
            return False
        if not isinstance(revocation["reason_code"], str) \
                or not _REASON_CODE.fullmatch(revocation["reason_code"]):
            return False
    return True


def verify_grant(grant, *, public_keys, now: int,
                 expected_release_digest=None, expected_contract_digest=None,
                 expected_priority_binding_digest=None,
                 expected_scope_digest=None, expected_executor_id=None,
                 supported_policy_versions=SUPPORTED_POLICY_VERSIONS,
                 watermark: SequenceWatermark | None = None,
                 clock_watermark: int | None = None) -> AuthResult:
    """Verify a durable grant fail-closed, in normative order (C-8 §1.5)."""
    try:
        if not _schema_valid(grant, supported_policy_versions):
            return AuthResult(False, STOP_SCHEMA)
        scope = grant["scope"]
        recomputed_scope_digest = compute_scope_digest(scope)
        if not hmac.compare_digest(recomputed_scope_digest,
                                   grant["scope_digest"]):
            return AuthResult(False, STOP_SCOPE_DIGEST)
        digest = grant_digest(grant)
        signature = grant["signature"]
        if not isinstance(public_keys, dict):
            return AuthResult(False, STOP_SIGNATURE)
        public = _decode_public_key(public_keys.get(scope["key_id"]))
        if public is None:
            return AuthResult(False, STOP_SIGNATURE)
        raw_signature = _decode_signature(signature["value_b64"])
        if raw_signature is None or not verify_ed25519(
                public, canonical_bytes(signed_payload(grant)), raw_signature):
            return AuthResult(False, STOP_SIGNATURE)
        if type(now) is not int:
            return AuthResult(False, STOP_CLOCK)
        if clock_watermark is not None:
            if type(clock_watermark) is not int:
                return AuthResult(False, STOP_CLOCK)
            if now < clock_watermark:
                return AuthResult(False, STOP_CLOCK)
        if watermark is not None:
            code = watermark.check(grant["authorization_id"],
                                    grant["sequence"], digest)
            if code is not None:
                return AuthResult(False, code, grant["authorization_id"],
                                  grant["sequence"], digest)
        if grant["status"] == "revoked":
            return AuthResult(False, STOP_REVOKED, grant["authorization_id"],
                              grant["sequence"], digest)
        if grant["status"] == "superseded":
            return AuthResult(False, STOP_SUPERSEDED, grant["authorization_id"],
                              grant["sequence"], digest)
        if now < scope["valid_from"]:
            return AuthResult(False, STOP_NOT_YET_VALID,
                              grant["authorization_id"], grant["sequence"], digest)
        if now >= scope["valid_until"]:
            return AuthResult(False, STOP_EXPIRED, grant["authorization_id"],
                              grant["sequence"], digest)
        if expected_release_digest is not None and not hmac.compare_digest(
                grant["release_digest"], str(expected_release_digest)):
            return AuthResult(False, STOP_RELEASE, grant["authorization_id"],
                              grant["sequence"], digest)
        if expected_contract_digest is not None and not hmac.compare_digest(
                grant["contract_digest"], str(expected_contract_digest)):
            return AuthResult(False, STOP_CONTRACT, grant["authorization_id"],
                              grant["sequence"], digest)
        if expected_priority_binding_digest is not None \
                and not hmac.compare_digest(
                    grant["priority_binding_digest"],
                    str(expected_priority_binding_digest)):
            return AuthResult(False, STOP_PRIORITY, grant["authorization_id"],
                              grant["sequence"], digest)
        if expected_scope_digest is not None and not hmac.compare_digest(
                grant["scope_digest"], str(expected_scope_digest)):
            return AuthResult(False, STOP_SCOPE_DIGEST,
                              grant["authorization_id"], grant["sequence"], digest)
        if expected_executor_id is not None and not hmac.compare_digest(
                scope["executor_identity"], str(expected_executor_id)):
            return AuthResult(False, STOP_EXECUTOR, grant["authorization_id"],
                              grant["sequence"], digest)
        return AuthResult(True, "OK", grant["authorization_id"],
                          grant["sequence"], digest, copy.deepcopy(grant))
    except Exception:  # noqa: BLE001 - any doubt fails closed to zero sends
        return AuthResult(False, STOP_SCHEMA)


def _strict_pairs(pairs):
    keys = [key for key, _value in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def verify_grant_bytes(raw: bytes, **kwargs) -> AuthResult:
    """Strict-bytes entry point: non-canonical form is rejected, never fixed.

    The received bytes must be exactly the canonical encoding (UTF-8, no
    BOM, sorted keys, no duplicate keys, no leading-zero integers) of the
    parsed document; any deviation is ``STOP-AUTH-SCHEMA`` before all
    other checks.
    """
    if not isinstance(raw, (bytes, bytearray)) or not bytes(raw):
        return AuthResult(False, STOP_SCHEMA)
    data = bytes(raw)
    if data.startswith(b"\xef\xbb\xbf"):
        return AuthResult(False, STOP_SCHEMA)
    try:
        text = data.decode("utf-8")
        document = json.loads(text, object_pairs_hook=_strict_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return AuthResult(False, STOP_SCHEMA)
    if not isinstance(document, dict):
        return AuthResult(False, STOP_SCHEMA)
    try:
        if canonical_bytes(document) != data:
            return AuthResult(False, STOP_SCHEMA)
    except (TypeError, ValueError):
        return AuthResult(False, STOP_SCHEMA)
    return verify_grant(document, **kwargs)


def identity_in_scope(grant, product, *, population_external_ids=None):
    """(allowed, code): candidate in the sealed population under this scope.

    The signed scope authorizes the *class* (accessible catalog for
    ``store``/``provider``); membership evidence is the sealed population
    artifact of this run. Without it the answer fails closed.
    """
    if not isinstance(product, dict):
        return False, STOP_SCOPE_CHECKPOINT
    scope = grant["scope"]
    if str(product.get("supplier_store_id")) != scope["store"]:
        return False, STOP_SCOPE_CHECKPOINT
    if "detail.read" not in scope["operations"]:
        return False, STOP_SCOPE
    if population_external_ids is None:
        return False, STOP_SCOPE_CHECKPOINT
    if product.get("external_id") not in list(population_external_ids):
        return False, STOP_SCOPE_CHECKPOINT
    return True, "OK"


def regulator_params(grant) -> dict:
    return dict(grant["regulator"])


MAX_GRANT_FILE_BYTES = 256 * 1024


class GrantChannelError(ValueError):
    """The grant file does not satisfy the root-only single-link channel."""


def load_grant_document(path, *, require_root: bool = False,
                        max_bytes: int = MAX_GRANT_FILE_BYTES) -> dict:
    """Load a grant JSON document through the hardened channel seam.

    Rejects symlinks, non-regular files, hard-linked (multi-link) files,
    group/other-readable modes (POSIX ``0600``), oversized files and, when
    ``require_root`` is set on POSIX, non-root owners. Verification of the
    parsed document is a separate step (``verify_grant``).
    """
    try:
        info = os.lstat(path)
    except OSError as error:
        raise GrantChannelError("grant channel missing") from error
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise GrantChannelError("grant channel not a regular file")
    if info.st_nlink != 1:
        raise GrantChannelError("grant channel multi-link")
    if info.st_size > max_bytes:
        raise GrantChannelError("grant channel oversized")
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
        raise GrantChannelError("grant channel mode")
    if require_root and os.name == "posix":
        getuid = getattr(os, "getuid", None)
        if getuid is None or getuid() != 0:
            raise GrantChannelError("grant channel owner")
    flags = os.O_RDONLY
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags | nofollow)
    try:
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise GrantChannelError("grant channel oversized")
            chunks.append(chunk)
    finally:
        os.close(fd)
    try:
        document = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise GrantChannelError("grant channel json") from error
    if not isinstance(document, dict):
        raise GrantChannelError("grant channel shape")
    return document
