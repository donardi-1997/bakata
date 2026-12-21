"""Host Agent client for the root host-local STS broker (offline design).

The provisioned service config (``bakata-host-agent-broker-client-v1``)
contains no signer command, key, certificate or profile: only the Unix
socket path and the managed credential file paths the broker writes.
BROKER-D7/D11/D17 (pendiente Sol MAX): schema/response fields, environment
contract and migration are interim implementation assumptions.
Before opening the socket the client rejects every ambiguous credential
source in the environment (explicit keys, profiles, shared/config files
not pinned to the empty device, container/web-identity, endpoint/CA/
FIPS/dualstack/data-path/proxy overrides, IMDS not disabled). Only then
does it send one canonical JSON request (``slot.read`` or ``operation``)
and read the broker's metadata-only response; the terna is validated in
the managed 0600 file (single-descriptor custody, generation, expiry)
before any boto3 session is built. There is no fallback to SSM, IMDS, a
default chain or the legacy signer helper.

All deviations from the interim design are marked ``BROKER-Dn``.
"""
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import socket
import struct
import time

import host_agent_credentials as creds
import host_agent_envelope as envelope

REQUEST_SCHEMA = "bakata-host-agent-sts-broker-request-v1"
RESPONSE_SCHEMA = "bakata-host-agent-sts-broker-response-v1"
CLIENT_CONFIG_SCHEMA = creds.BROKER_CLIENT_SCHEMA
MAX_FRAME_BYTES = 4096
TTL_SECONDS = 900
REFRESH_MARGIN_SECONDS = 120
CONNECT_TIMEOUT_SECONDS = 2.0
# ALTA 2: client read deadline covers the broker end-to-end budget
# (signer 30 s + S3 15 s + STS 15 s + overhead 10 s + margin).
READ_TIMEOUT_SECONDS = creds.BROKER_CLIENT_READ_TIMEOUT_SECONDS
_REQUEST_FIELDS = frozenset((
    "schema", "kind", "operation", "operation_id", "pins", "ttl_seconds"))
_RESPONSE_FIELDS = frozenset((
    "schema", "status", "error", "service", "purpose", "role", "role_arn",
    "credentials_file", "access_key_id", "expires_at", "generation",
    "session_name", "operation_id", "slot_sha256", "source_identity"))
_ERROR_RE = re.compile(r"[a-z][a-z0-9-]{0,63}")
_ETAG_RE = re.compile(r'"[0-9a-f]{32}"')
_OBSERVE_PROFILES = ("host-health", "release-state", "backup-status")
_ALLOWED_ENV_AWS = frozenset((
    "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_EC2_METADATA_DISABLED"))
_PROXY_ENV = frozenset(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"))


class BrokerClientError(creds.CredentialsError):
    """Fail closed; code is a stable, secret-free reason string."""


def _unique_object(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row


def validate_environment(environ=None):
    """Reject ambiguous/contaminating AWS environments before any socket.

    BROKER-I4/D-11 (pendiente Sol MAX): strict environment contract
    ``AWS_EC2_METADATA_DISABLED=true`` required and only the neutral
    config/shared files pinned to ``os.devnull`` (or absent) are allowed;
    any other ``AWS_*`` or proxy variable is a hard local rejection.
    """
    env = os.environ if environ is None else environ
    if str(env.get("AWS_EC2_METADATA_DISABLED", "")).strip().lower() != "true":
        raise BrokerClientError("ambiguous-environment")
    for name, value in env.items():
        upper = str(name).upper()
        if upper in _PROXY_ENV:
            raise BrokerClientError("ambiguous-environment")
        if upper.startswith("AWS_"):
            if upper not in _ALLOWED_ENV_AWS:
                raise BrokerClientError("ambiguous-environment")
            if upper in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
                if value not in ("", os.devnull):
                    raise BrokerClientError("ambiguous-environment")


def load_config(path, *, service=None, config_custody=None,
                expected_owner_uid=None):
    config = creds.load_config(
        path, service=service, config_custody=config_custody,
        expected_owner_uid=expected_owner_uid)
    if config.get("schema") != CLIENT_CONFIG_SCHEMA:
        raise BrokerClientError("invalid-provisioned-config")
    return config


def _validate_pins(pins):
    if type(pins) is not dict or set(pins) != {"slot", "approval"}:
        raise BrokerClientError("invalid-request")
    slot_pin = pins.get("slot")
    approval = pins.get("approval")
    if type(slot_pin) is not dict or set(slot_pin) != {
            "version_id", "sha256", "etag"}:
        raise BrokerClientError("invalid-request")
    if type(approval) is not dict or set(approval) != {
            "version_id", "sha256"}:
        raise BrokerClientError("invalid-request")
    try:
        envelope.opaque_version(slot_pin.get("version_id"))
        envelope.opaque_version(approval.get("version_id"))
    except envelope.Invalid:
        raise BrokerClientError("invalid-request") from None
    for digest in (slot_pin.get("sha256"), approval.get("sha256")):
        if not isinstance(digest, str) or creds._HEX64_RE.fullmatch(digest) is None:
            raise BrokerClientError("invalid-request")
    etag = slot_pin.get("etag")
    if not isinstance(etag, str) or _ETAG_RE.fullmatch(etag) is None:
        raise BrokerClientError("invalid-request")
    return {"slot": {"version_id": slot_pin["version_id"],
                     "sha256": slot_pin["sha256"], "etag": etag},
            "approval": {"version_id": approval["version_id"],
                         "sha256": approval["sha256"]}}


def operation_label(operation):
    """Derive the closed broker operation label from an operation dict."""
    if type(operation) is not dict:
        raise BrokerClientError("invalid-request")
    kind = operation.get("type")
    params = operation.get("parameters")
    if kind == "observe":
        if type(params) is not dict or set(params) != {"profile"}:
            raise BrokerClientError("invalid-request")
        profile = params.get("profile")
        if profile not in _OBSERVE_PROFILES:
            raise BrokerClientError("unsupported-operation")
        return "observe/" + profile
    if kind == "release.stage":
        return "release.stage"
    if kind == "release.install":
        return "release.install"
    raise BrokerClientError("unsupported-operation")


def build_request(*, kind, operation=None, operation_id=None, pins=None):
    if kind == "slot.read":
        doc = {"schema": REQUEST_SCHEMA, "kind": "slot.read",
               "operation": None, "operation_id": None, "pins": None,
               "ttl_seconds": TTL_SECONDS}
    elif kind == "operation":
        if operation_id is not None and (
                not isinstance(operation_id, str)
                or creds._HEX64_RE.fullmatch(operation_id) is None):
            raise BrokerClientError("invalid-request")
        label = operation_label(operation)
        if operation_id is None:
            operation_id = operation.get("operation_id")
        if not isinstance(operation_id, str) \
                or creds._HEX64_RE.fullmatch(operation_id) is None:
            raise BrokerClientError("invalid-request")
        if type(operation) is not dict or operation.get("operation_id") != operation_id:
            raise BrokerClientError("invalid-request")
        doc = {"schema": REQUEST_SCHEMA, "kind": "operation",
               "operation": label, "operation_id": operation_id,
               "pins": _validate_pins(pins),
               "ttl_seconds": TTL_SECONDS}
    else:
        raise BrokerClientError("invalid-request")
    return doc


def encode_request(request):
    raw = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_FRAME_BYTES:
        raise BrokerClientError("invalid-request")
    return raw + b"\n"


def _parse_response(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_FRAME_BYTES + 1:
        raise BrokerClientError("broker-protocol-invalid")
    if not raw.endswith(b"\n"):
        raise BrokerClientError("broker-protocol-invalid")
    payload = raw[:-1]
    if b"\n" in payload or not 0 < len(payload) <= MAX_FRAME_BYTES:
        raise BrokerClientError("broker-protocol-invalid")
    try:
        row = json.loads(payload.decode("utf-8"),
                         object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError):
        raise BrokerClientError("broker-protocol-invalid") from None
    if type(row) is not dict or set(row) != _RESPONSE_FIELDS:
        raise BrokerClientError("broker-protocol-invalid")
    if row.get("schema") != RESPONSE_SCHEMA:
        raise BrokerClientError("broker-protocol-invalid")
    status = row.get("status")
    if status not in ("ok", "denied", "unavailable", "uncertain"):
        raise BrokerClientError("broker-protocol-invalid")
    if status == "ok":
        if row.get("error") is not None:
            raise BrokerClientError("broker-protocol-invalid")
    else:
        error = row.get("error")
        if not isinstance(error, str) or _ERROR_RE.fullmatch(error) is None:
            raise BrokerClientError("broker-protocol-invalid")
        for field in ("access_key_id", "expires_at", "generation",
                      "session_name", "operation_id", "slot_sha256",
                      "source_identity"):
            if row.get(field) is not None:
                raise BrokerClientError("broker-protocol-invalid")
    return row


def send_frame(socket_path, raw_frame, *, connect_timeout=CONNECT_TIMEOUT_SECONDS,
               read_timeout=None):
    """One request/response over AF_UNIX with one absolute deadline.

    ``read_timeout`` is the TOTAL monotonic budget for the whole request
    (connect, send and every recv), never a fresh per-phase/per-read
    timeout. Remaining budget is passed to each phase so a slow connect,
    partial frame or socket that answers after the budget can never return
    a late response.
    """
    if not hasattr(socket, "AF_UNIX"):
        raise BrokerClientError("broker-unavailable")
    if read_timeout is None:
        read_timeout = READ_TIMEOUT_SECONDS
    try:
        budget = float(read_timeout)
        connect_budget = float(connect_timeout)
    except (TypeError, ValueError):
        raise BrokerClientError("invalid-request") from None
    if not math.isfinite(budget) or budget <= 0 \
            or not math.isfinite(connect_budget) or connect_budget <= 0:
        raise BrokerClientError("invalid-request")
    deadline = time.monotonic() + budget

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise BrokerClientError("broker-unavailable")
        return left

    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(min(connect_budget, remaining()))
        sock.connect(str(socket_path))
        sock.settimeout(remaining())
        sock.sendall(raw_frame)
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        chunks = bytearray()
        while len(chunks) <= MAX_FRAME_BYTES:
            sock.settimeout(remaining())
            try:
                chunk = sock.recv(MAX_FRAME_BYTES + 1 - len(chunks))
            except socket.timeout:
                raise BrokerClientError("broker-unavailable") from None
            except (OSError, TimeoutError):
                raise BrokerClientError("broker-unavailable") from None
            if time.monotonic() > deadline:
                raise BrokerClientError("broker-unavailable")
            if not chunk:
                break
            chunks.extend(chunk)
            if b"\n" in chunk:
                break
        if time.monotonic() > deadline:
            raise BrokerClientError("broker-unavailable")
        return bytes(chunks)
    except BrokerClientError:
        raise
    except (OSError, TimeoutError):
        raise BrokerClientError("broker-unavailable") from None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


# BROKER-D7/D8/D9 (pendiente Sol MAX): the broker owns managed-pair mutation
# and cleanup under its shared exclusion; the client only rejects locally.
def _reject(config, purpose, code):
    """Local fail-closed rejection WITHOUT unlinking by path.

    ALTA 5/3 (ronda 3): the client still refuses to use the managed pair,
    but cleanup belongs to the publication owner (broker) under the shared
    exclusion; a timeout/error/invalid response must never delete another
    (possibly newer) generation by path.
    """
    del config, purpose
    if isinstance(code, BrokerClientError):
        return code
    return BrokerClientError(str(code))


def _meta_path(path):
    return Path(str(path) + ".metadata.json")


def _validate_ok_response(row, config, *, request_kind, operation_id=None,
                          slot_sha256=None, clock=None, wall=None):
    if clock is None:
        if wall is None:
            raise BrokerClientError("invalid-provisioned-config")
        if callable(wall):
            clock = wall
        else:
            fixed = wall

            def clock():
                return fixed
    expected_purpose = "slot-read" if request_kind == "slot.read" \
        else "operation"
    expected_file = config["credentials_files"][
        "slot" if request_kind == "slot.read" else "operation"]
    if row["service"] not in ("poller", "executor", "stage"):
        raise BrokerClientError("broker-protocol-invalid")
    if row["purpose"] != expected_purpose:
        raise BrokerClientError("broker-protocol-invalid")
    if row["role"] != config["role"]:
        raise BrokerClientError("broker-protocol-invalid")
    if row["role_arn"] != creds._role_arn_for(config["role"]):
        raise BrokerClientError("broker-protocol-invalid")
    if row["credentials_file"] != str(expected_file):
        raise BrokerClientError("broker-protocol-invalid")
    access = row["access_key_id"]
    if not isinstance(access, str) or not access.strip() \
            or len(access) > 512:
        raise BrokerClientError("broker-protocol-invalid")
    generation = row["generation"]
    if not isinstance(generation, str) \
            or creds._HEX64_RE.fullmatch(generation) is None:
        raise BrokerClientError("broker-protocol-invalid")
    name = row["session_name"]
    if not isinstance(name, str) \
            or creds._SESSION_NAME_RE.fullmatch(name) is None:
        raise BrokerClientError("broker-protocol-invalid")
    try:
        expiry = creds._parse_expiry(row["expires_at"])
    except creds.CredentialsError:
        raise BrokerClientError("broker-protocol-invalid") from None
    if row["expires_at"] != expiry.astimezone(dt.timezone.utc).isoformat():
        raise BrokerClientError("broker-protocol-invalid")
    wall = clock()
    try:
        creds.effective_expiry(
            expiry, now=wall, ttl_seconds=TTL_SECONDS, skew_seconds=0)
    except ValueError as exc:
        raise BrokerClientError(
            "credentials-expired" if str(exc) == "expired"
            else "credentials-invalid") from None
    # BROKER-D12 (cerrado por indicación Sol High; MAX confirma):
    # SourceIdentity is inherited from Roles Anywhere; the broker never
    # sets it and the response carries null.
    if row["source_identity"] is not None:
        raise BrokerClientError("broker-protocol-invalid")
    if request_kind == "slot.read":
        if row["operation_id"] is not None or row["slot_sha256"] is not None:
            raise BrokerClientError("broker-protocol-invalid")
    else:
        if row["operation_id"] != operation_id:
            raise BrokerClientError("broker-protocol-invalid")
        if row["slot_sha256"] != slot_sha256:
            raise BrokerClientError("broker-protocol-invalid")
    snapshot = creds.read_managed_credentials_v2(
        config, purpose=("slot" if request_kind == "slot.read"
                         else "operation"),
        role=config["role"], now=wall,
        operation_id=operation_id, slot_sha256=slot_sha256)
    if (snapshot["access_key_id"] != access
            or snapshot["generation"] != generation
            or snapshot["session_name"] != name
            or snapshot["role_arn"] != row["role_arn"]
            or snapshot["purpose"] != expected_purpose
            or snapshot["expires_at"].astimezone(
                dt.timezone.utc).isoformat() != row["expires_at"]):
        raise BrokerClientError("credentials-invalid")
    # ALTA 1 (ronda 3): after verifying and comparing response+pair,
    # resample the clock and apply the effective contract with skew=0
    # JUST BEFORE returning; a read finishing at/after expiry returns no
    # terna. The 5 s skew lives only at provider ingestion (broker side).
    final_wall = clock()
    try:
        creds.effective_expiry(
            snapshot["expires_at"], now=final_wall,
            ttl_seconds=TTL_SECONDS, skew_seconds=0)
        creds.effective_expiry(
            expiry, now=final_wall, ttl_seconds=TTL_SECONDS, skew_seconds=0)
    except ValueError as exc:
        raise BrokerClientError(
            "credentials-expired" if str(exc) == "expired"
            else "credentials-invalid") from None
    return snapshot


def _existing_pair_state(config, purpose):
    path = config["credentials_files"][purpose]
    return (os.path.lexists(path), os.path.lexists(_meta_path(path)))


def slot_pair_state(config, wall):
    """Classify the managed slot pair against an injected wall clock.

    Returns ``(state, snapshot)``:

    * ``("fresh", snapshot)``: more than ``REFRESH_MARGIN_SECONDS`` left.
    * ``("renew", snapshot)``: inside the refresh margin but still valid.
    * ``("expired", snapshot)``: coherent pair whose expiry has passed.
      The snapshot is only used to prove a later reply is a NEW session;
      it is never returned to a caller and never used for SDK clients.

    A corrupt, mismatched or ambiguous pair raises (fail closed, no
    unlink); only the single ``credentials-expired`` code is relaxed, and
    only after the same custody/schema/generation checks succeed with the
    expiry window disabled and the expiry is confirmed to be in the past.
    """
    try:
        snapshot = creds.read_managed_credentials_v2(
            config, purpose="slot", role=config["role"], now=wall)
    except creds.CredentialsError as exc:
        if exc.code != "credentials-expired":
            raise _reject(config, "slot", exc.code) from None
        try:
            snapshot = creds.read_managed_credentials_v2(
                config, purpose="slot", role=config["role"], now=wall,
                check_expiry=False)
        except creds.CredentialsError as inner:
            raise _reject(config, "slot", inner.code) from None
        if snapshot["expires_at"] > wall:
            raise BrokerClientError("credentials-invalid") from None
        return "expired", snapshot
    margin = dt.timedelta(seconds=REFRESH_MARGIN_SECONDS)
    if snapshot["expires_at"] - wall <= margin:
        return "renew", snapshot
    return "fresh", snapshot


def _clock_for(now):
    if callable(now):
        def read():
            value = now()
            if not isinstance(value, dt.datetime) or value.tzinfo is None:
                raise BrokerClientError("invalid-provisioned-config")
            return value.astimezone(dt.timezone.utc)
        return read
    if now is None:
        return lambda: dt.datetime.now(dt.timezone.utc)
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise BrokerClientError("invalid-provisioned-config")
    fixed = now.astimezone(dt.timezone.utc)
    return lambda: fixed


def _ensure(config, *, purpose_file, request, now=None, expected_role=None,
            transport=None, operation_id=None, slot_sha256=None):
    if config.get("schema") != CLIENT_CONFIG_SCHEMA:
        raise BrokerClientError("invalid-provisioned-config")
    if expected_role is not None:
        if not isinstance(expected_role, str) \
                or expected_role != config["role"]:
            raise BrokerClientError("invalid-provisioned-config")
    if purpose_file not in config["credentials_files"]:
        raise BrokerClientError("invalid-provisioned-config")
    # I-4: reject ambiguous environment BEFORE any socket or SDK use.
    validate_environment()
    clock = _clock_for(now)
    wall_pre = clock()
    request_kind = request["kind"]
    stale_slot = None
    if purpose_file == "slot":
        cred_exists, meta_exists = _existing_pair_state(config, "slot")
        if cred_exists != meta_exists:
            raise BrokerClientError("credentials-invalid")
        if cred_exists:
            # Local validation before any socket: a corrupt, mismatched or
            # ambiguous pair is rejected locally (never used and never
            # unlinked by the client). H-1: an INTACT but expired pair is
            # no longer a dead end; it is never used, and a fresh session
            # is requested from the broker (see ``slot_pair_state``). A
            # still-valid pair proceeds to the broker so broker-down fails
            # closed and margin renewal is requested there.
            state, pair = slot_pair_state(config, wall_pre)
            if state == "expired":
                stale_slot = pair
    if purpose_file == "operation":
        cred_exists, meta_exists = _existing_pair_state(config, "operation")
        if cred_exists != meta_exists:
            raise BrokerClientError("credentials-invalid")
        if cred_exists:
            # ALTA 4: distinguish an intact pair of a PREVIOUS operation
            # (never used for this request, but does not block asking the
            # broker for the new operation in the same cycle) from an
            # ambiguous/tampered pair (rejected locally; no unlink by path).
            try:
                creds.read_managed_credentials_v2(
                    config, purpose="operation", role=config["role"],
                    now=wall_pre, operation_id=operation_id,
                    slot_sha256=slot_sha256)
            except creds.CredentialsError as exc:
                original_code = exc.code
                try:
                    previous = creds.read_managed_credentials_v2(
                        config, purpose="operation", role=config["role"],
                        now=wall_pre, operation_id=None, slot_sha256=None,
                        check_expiry=False)
                except creds.CredentialsError:
                    raise BrokerClientError(original_code) from None
                same_operation = (
                    previous.get("operation_id") == operation_id
                    and previous.get("slot_sha256") == slot_sha256)
                if same_operation:
                    raise BrokerClientError(original_code) from None
                # Coherent pair of another operation: never used for this
                # request; leave it in place while we ask the broker.
    frame = encode_request(request)
    try:
        raw = transport(str(config["broker_socket"]), frame) \
            if transport is not None else send_frame(
                config["broker_socket"], frame)
    except creds.CredentialsError as exc:
        if isinstance(exc, BrokerClientError):
            raise
        raise BrokerClientError(exc.code) from None
    except Exception:
        raise BrokerClientError("broker-unavailable") from None
    row = _parse_response(raw)
    if row["status"] != "ok":
        raise BrokerClientError(row["error"])
    try:
        clock = _clock_for(now)
        snapshot = _validate_ok_response(
            row, config, request_kind=request_kind,
            operation_id=operation_id, slot_sha256=slot_sha256,
            clock=clock)
    except creds.CredentialsError as exc:
        if isinstance(exc, BrokerClientError):
            raise
        raise BrokerClientError(exc.code) from None
    if stale_slot is not None:
        # H-1: the previous (expired) pair must never be what we hand
        # out; only a genuinely new session with a strictly later expiry
        # counts (defense in depth: ``_validate_ok_response`` already
        # rejects any pair whose expiry is not in the future).
        if snapshot["expires_at"] <= stale_slot["expires_at"]:
            raise BrokerClientError("credentials-expired")
    return snapshot


def ensure_slot_credentials(config_or_path, *, expected_role=None, now=None,
                            service=None, config_custody=None,
                            transport=None):
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = creds.validate_broker_client_config(
            config_or_path, service=service)
    request = build_request(kind="slot.read")
    return _ensure(config, purpose_file="slot", request=request, now=now,
                   expected_role=expected_role, transport=transport)


def ensure_operation_credentials(config_or_path, operation, pins, *,
                                 expected_role=None, now=None, service=None,
                                 config_custody=None, transport=None):
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = creds.validate_broker_client_config(
            config_or_path, service=service)
    if "operation" not in config["credentials_files"]:
        raise BrokerClientError("invalid-provisioned-config")
    operation_id = operation.get("operation_id") \
        if type(operation) is dict else None
    validated_pins = _validate_pins(pins)
    request = build_request(kind="operation", operation=operation,
                            operation_id=operation_id, pins=validated_pins)
    return _ensure(
        config, purpose_file="operation", request=request, now=now,
        expected_role=expected_role, transport=transport,
        operation_id=operation_id,
        slot_sha256=validated_pins["slot"]["sha256"])
