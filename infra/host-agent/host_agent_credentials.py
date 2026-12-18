"""Own host credentials helper: provisioned signer -> 0600 cred file.

BROKER-D7/D17 (pendiente Sol MAX): this module also carries the broker
client config schema ``bakata-host-agent-broker-client-v1`` (no signer
material, only socket + managed file paths), the v2 sidecar/custody
writer/loader used by the root STS broker and its client, and the
in-memory-only base signer terna used by the broker.

Replaces the host's dependence on the SSM agent's ``/root/.aws`` credentials
for the Host Agent split. The contract, all fixed by *provisioning* (a
root-owned config file installed by the operator, never by a slot payload):

- ``signer_command`` / ``signer_args``: the absolute signer argv. No shell.
  ``{certificate}``, ``{key}``, ``{trust_anchor}``, ``{profile_arn}``,
  ``{role}`` and ``{ttl_seconds}`` placeholders may be used in args. This
  module invents no binary: A3 provisions the real Roles Anywhere signing
  helper (or a reviewed wrapper around it) and records its exact argv here.
- ``certificate`` / ``key`` / ``trust_anchor`` / ``profile_arn``: per-role
  Roles Anywhere material (CN per role, 900 s sessions).
- ``credentials_file``: the absolute path the helper maintains for boto3.

The signer must print one JSON object to stdout (AWS ``credential-process``
shape): ``AccessKeyId``, ``SecretAccessKey``, ``SessionToken`` and
``Expiration`` (ISO-8601 or epoch seconds); snake_case spellings are also
accepted. Output is validated (present, unexpired beyond the refresh
margin, not longer-lived than the provisioned TTL) and written as a
standard shared-credentials INI file with mode 0600, atomically (temp
file, file fsync, rename, directory fsync). A non-secret sidecar
(``<credentials_file>.metadata.json``) records role, access-key id,
expiry and the generation digest of the managed file bytes, so
freshness can be decided without re-running the signer. At opening,
*both* files must be regular, non-symlink, exactly ``0600`` (POSIX)
and owned by the expected provisioning uid (config ``owner_uid``, or
the service process's effective uid) with matching generation and an
expiry inside the provisioned TTL; anything else is rejected and the
pair is never served mixed or long-lived.

Fail closed: a missing/failing/invalid/expired signer, an invalid config
or an unwritable target is an error with no fallback to SSM, IMDS, a
default profile or ``/root/.aws`` anything, and the managed credential
files are removed. Only metadata (role, expiry, access-key id) is ever
printed. This module imports no AWS SDK.
"""
import argparse
import configparser
import datetime as dt
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

import host_agent_target as host_target

SCHEMA = "bakata-host-agent-credentials-v1"
META_SCHEMA = "bakata-host-agent-credentials-meta-v1"
# BROKER-D7/D17 (pendiente Sol MAX): broker-client config schema v1 has no
# signer command/key/certificate/profile and carries broker_socket +
# credentials_files (slot/operation) + exact TTL/margin/region.
BROKER_CLIENT_SCHEMA = "bakata-host-agent-broker-client-v1"
META_SCHEMA_V2 = "bakata-host-agent-credentials-meta-v2"
# BROKER-D12 (cerrado por indicación Sol High; MAX confirma): the broker
# never sets SourceIdentity in a chained AssumeRole; the base Roles Anywhere
# session identity is inherited by design and attribution uses the
# deterministic session name + fixed broker tags.
# BROKER-D17 (pendiente Sol MAX): exclusive broker base signer descriptor;
# v1 service labels poller|executor and unbound profile/role text are NOT
# accepted by the broker base path.
BROKER_BASE_SIGNER_SCHEMA = "bakata-host-agent-broker-base-signer-v1"
BROKER_EMITTER_ROLE = "broker"
BROKER_EMITTER_ROLE_ARN = host_target.TARGET.role_arn("BakataHostAgentBroker")
BROKER_TRUST_ANCHOR_ARN = "${HostAgentBrokerTrustAnchorArn}"
BROKER_PROFILE_ARN = "${HostAgentBrokerProfileArn}"
BROKER_PROFILE_NAME = (
    "bakata-host-agent-broker-" + host_target.TARGET.host_id)
BROKER_SIGNER_COMMAND = "/usr/local/lib/bakata-host-agent/aws_signing_helper"
BROKER_PKI_DIR = "/etc/bakata/host-agent-broker/pki"
BROKER_CERTIFICATE = BROKER_PKI_DIR + "/broker-client.pem"
BROKER_KEY = BROKER_PKI_DIR + "/broker-client.key"
BROKER_CA_BUNDLE = BROKER_PKI_DIR + "/broker-ca.pem"
EXPIRY_SKEW_SECONDS = 5
BROKER_BASE_SIGNER_FIELDS = frozenset((
    "schema", "role", "signer_command", "signer_args", "certificate", "key",
    "trust_anchor", "trust_anchor_arn", "profile_arn", "emitter_role_arn",
    "ttl_seconds", "refresh_margin_seconds", "region"))
BROKER_BASE_SIGNER_ARGS = (
    "credential-process",
    "--certificate", "{certificate}",
    "--private-key", "{key}",
    "--region", "us-east-1",
    "--trust-anchor-arn", BROKER_TRUST_ANCHOR_ARN,
    "--profile-arn", BROKER_PROFILE_ARN,
    "--role-arn", BROKER_EMITTER_ROLE_ARN,
    "--session-duration", "{ttl_seconds}",
)
# BROKER-D4/D13/D17 (pendiente Sol MAX): the proposal keeps the approved
# placeholders; the executable broker descriptor may pin resolved synthetic
# or operator-provisioned Roles Anywhere ARNs for this account/region,
# fixed at provisioning under root custody. Placeholders are rejected
# before invoking the real helper.
_BROKER_ACCOUNT = host_target.TARGET.account
_BROKER_TRUST_ANCHOR_ARN_RE = re.compile(
    r"arn:aws:rolesanywhere:us-east-1:" + _BROKER_ACCOUNT +
    r":trust-anchor/[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_BROKER_PROFILE_ARN_RE = re.compile(
    r"arn:aws:rolesanywhere:us-east-1:" + _BROKER_ACCOUNT +
    r":profile/[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def _broker_base_args_for(trust_anchor_arn, profile_arn):
    return tuple(
        trust_anchor_arn if item == BROKER_TRUST_ANCHOR_ARN
        else profile_arn if item == BROKER_PROFILE_ARN
        else item
        for item in BROKER_BASE_SIGNER_ARGS)
TTL_SECONDS = 900
REFRESH_MARGIN_SECONDS = 120
MAX_CONFIG_BYTES = 16384
MAX_SIGNER_BYTES = 65536
SIGNER_TIMEOUT_SECONDS = 30
# End-to-end deadline budget (ALTA 2): signer (30 s) + one S3 call
# (connect 5 + read 10 = 15 s) + one STS call (connect 5 + read 10 = 15 s)
# plus bounded I/O overhead. The broker client read deadline must cover
# this complete broker processing budget.
SDK_CONNECT_TIMEOUT_SECONDS = 5
SDK_READ_TIMEOUT_SECONDS = 10
S3_REQUEST_BUDGET_SECONDS = SDK_CONNECT_TIMEOUT_SECONDS + SDK_READ_TIMEOUT_SECONDS
STS_REQUEST_BUDGET_SECONDS = SDK_CONNECT_TIMEOUT_SECONDS + SDK_READ_TIMEOUT_SECONDS
IO_OVERHEAD_SECONDS = 10
BROKER_END_TO_END_BUDGET_SECONDS = (
    SIGNER_TIMEOUT_SECONDS + S3_REQUEST_BUDGET_SECONDS
    + STS_REQUEST_BUDGET_SECONDS + IO_OVERHEAD_SECONDS)
BROKER_CLIENT_READ_TIMEOUT_SECONDS = (
    BROKER_END_TO_END_BUDGET_SECONDS + 5)
# Conservative uncertain horizon extra after a pending attempt: the last
# possible STS emission can occur up to one full STS call budget after the
# attempt timestamp, and any issued session lasts 900 s (+5 s skew).
STS_RETRY_EXTRA_SECONDS = STS_REQUEST_BUDGET_SECONDS + EXPIRY_SKEW_SECONDS
ROLES = frozenset(("poller", "executor"))
_REGION = re.compile(r"[a-z0-9-]{2,32}")
_FIELDS = frozenset((
    "schema", "role", "signer_command", "signer_args", "certificate", "key",
    "trust_anchor", "profile_arn", "credentials_file", "ttl_seconds",
    "refresh_margin_seconds", "region", "owner_uid"))
BROKER_CLIENT_FIELDS = frozenset((
    "schema", "role", "broker_socket", "credentials_files", "ttl_seconds",
    "refresh_margin_seconds", "region", "owner_uid", "owner_gid"))
SIDECAR_V2_FIELDS = frozenset((
    "schema", "role", "access_key_id", "expires_at", "role_arn",
    "session_name", "purpose", "operation_id", "slot_sha256", "generation"))
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
# BROKER-D9 (pendiente Sol MAX): issuance is a durable monotonically
# increasing counter; allow enough digits to cross 999 without exhausting
# while the complete session name stays <=64 chars (STS pattern limit).
_SESSION_NAME_RE = re.compile(
    r"bakata-ha-[pes]-[so]-[0-9a-f]{32}-[1-9][0-9]{0,15}")
MAX_ISSUANCE = 10 ** 16 - 1
# Managed-service file names fixed by the broker design table (§1.2).
_BROKER_SLOT_NAMES = {
    "poller": "aws-credentials",
    "executor": "aws-credentials-slot",
    "stage": "aws-credentials-slot",
}
_BROKER_OPERATION_NAME = "aws-credentials-operation"
SERVICE_USERS = ("bakata-poller", "bakata-executor")
_REQUIRED = frozenset((
    "schema", "role", "signer_command", "certificate", "key", "trust_anchor",
    "profile_arn", "credentials_file"))
_PLACEHOLDERS = ("certificate", "key", "trust_anchor", "profile_arn",
                 "role", "ttl_seconds")


class CredentialsError(RuntimeError):
    """Fail closed; ``code`` is a stable, secret-free reason string."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def effective_expiry(expiry, *, now, ttl_seconds=TTL_SECONDS,
                     skew_seconds=0):
    """Single effective-expiration contract shared by broker and readers.

    An authoritative provider (STS or signer) may report an expiration
    whose clock is ahead of the broker by up to ``skew_seconds``. The
    effective expiration is always clamped to ``now + ttl_seconds`` so the
    usable TTL is never extended; sidecars, responses and readers carry
    and validate that effective value with ``skew_seconds=0``. Raises
    ``ValueError`` (``invalid``, ``expired`` or ``beyond-ttl``).
    """
    if not isinstance(expiry, dt.datetime) or expiry.tzinfo is None:
        raise ValueError("invalid")
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise ValueError("invalid")
    if type(ttl_seconds) is not int or isinstance(ttl_seconds, bool) \
            or ttl_seconds <= 0:
        raise ValueError("invalid")
    if type(skew_seconds) is not int or isinstance(skew_seconds, bool) \
            or skew_seconds < 0:
        raise ValueError("invalid")
    exp = expiry.astimezone(dt.timezone.utc)
    wall = now.astimezone(dt.timezone.utc)
    limit = wall + dt.timedelta(seconds=ttl_seconds)
    if exp <= wall:
        raise ValueError("expired")
    if exp > limit + dt.timedelta(seconds=skew_seconds):
        raise ValueError("beyond-ttl")
    return min(exp, limit)


def _default_fsync_dir(path):
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path, data, fsync_dir, *, expected_uid=None):
    parent = Path(path).parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = parent / ("." + Path(path).name + ".new")
    try:
        temp.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    fd = None
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        # Validate the WRITE descriptor itself (owner/mode exactly
        # as the next custody read will demand) before and after
        # the write: a renewed file whose descriptor already fails
        # the reader's custody contract is never replaced into
        # place, and no snapshot is ever built over it.
        _validate_custody_info(
            os.fstat(fd), expected_uid=expected_uid,
            require_mode=(os.name == "posix"))
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            _validate_custody_info(
                os.fstat(stream.fileno()), expected_uid=expected_uid,
                require_mode=(os.name == "posix"))
        os.replace(temp, path)
        fsync_dir(str(parent))
    except CredentialsError:
        raise
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    finally:
        if fd is not None:
            os.close(fd)
        try:
            if os.path.lexists(temp):
                temp.unlink()
        except OSError:
            pass


def _absolute(value):
    return isinstance(value, str) and bool(value) and Path(value).is_absolute()


def validate_config(doc):
    """Validate one provisioned config document; return a normalized copy."""
    if type(doc) is not dict or not _REQUIRED <= set(doc) or not set(doc) <= _FIELDS:
        raise CredentialsError("invalid-provisioned-config")
    # Type-check ``role`` before the set-membership test: an
    # unhashable value (``role: []``) would raise TypeError from
    # ``in ROLES`` instead of the closed CredentialsError, and a
    # caller catching TypeError could fall back to another config.
    if doc.get("schema") != SCHEMA or type(doc.get("role")) is not str \
            or doc.get("role") not in ROLES:
        raise CredentialsError("invalid-provisioned-config")
    command = doc.get("signer_command")
    if (type(command) is not list or not command
            or not all(isinstance(item, str) and item for item in command)
            or not _absolute(command[0])):
        raise CredentialsError("invalid-provisioned-config")
    args = doc.get("signer_args", [])
    if type(args) is not list or not all(
            isinstance(item, str) for item in args):
        raise CredentialsError("invalid-provisioned-config")
    for item in command + args:
        for token in re.findall(r"\{([a-z_]+)\}", item):
            if token not in _PLACEHOLDERS:
                raise CredentialsError("invalid-provisioned-config")
    for name in ("certificate", "key", "trust_anchor", "credentials_file"):
        if not _absolute(doc.get(name)):
            raise CredentialsError("invalid-provisioned-config")
    profile = doc.get("profile_arn")
    if (not isinstance(profile, str) or not profile or len(profile) > 512
            or any(ch.isspace() for ch in profile)
            or any(ch in profile for ch in "{}<>")):
        raise CredentialsError("invalid-provisioned-config")
    ttl = doc.get("ttl_seconds", TTL_SECONDS)
    margin = doc.get("refresh_margin_seconds", REFRESH_MARGIN_SECONDS)
    if (type(ttl) is not int or ttl != TTL_SECONDS
            or type(margin) is not int or not 0 <= margin < ttl):
        raise CredentialsError("invalid-provisioned-config")
    region = doc.get("region", "us-east-1")
    if not isinstance(region, str) or _REGION.fullmatch(region) is None:
        raise CredentialsError("invalid-provisioned-config")
    # Optional provisioning pin: the exact uid that must own both the
    # managed credentials file and its sidecar (the service uid fixed
    # at provisioning: bakata-poller, bakata-executor, or 0 for the
    # root stage cache). Absent, POSIX custody falls back to the
    # service process's own effective uid -- which is that same
    # provisioned service uid inside its unit.
    owner_uid = doc.get("owner_uid")
    if owner_uid is not None and (type(owner_uid) is not int or isinstance(
            owner_uid, bool) or owner_uid < 0):
        raise CredentialsError("invalid-provisioned-config")
    clean = {"schema": SCHEMA, "role": doc["role"],
             "signer_command": list(command), "signer_args": list(args),
             "certificate": doc["certificate"], "key": doc["key"],
             "trust_anchor": doc["trust_anchor"], "profile_arn": profile,
             "credentials_file": doc["credentials_file"],
             "ttl_seconds": ttl, "refresh_margin_seconds": margin,
             "region": region, "owner_uid": owner_uid}
    return clean


def validate_broker_base_signer_config(doc):
    """Validate the exclusive broker emission-signer descriptor.

    BROKER-D12/D17 (D-12 cerrado por indicación Sol High; D-17 pendiente
    Sol MAX): the broker base signer is NOT a service v1 config (no
    poller/executor label, no free-text profile/ARN). It pins the official
    signing helper, exact emitter role ARN, exact trust anchor/profile
    placeholders approved by the proposal, region, TTL/margin and broker
    PKI paths under root custody. Any deviation fails closed.
    """
    if type(doc) is not dict or set(doc) != BROKER_BASE_SIGNER_FIELDS:
        raise CredentialsError("invalid-provisioned-config")
    if doc.get("schema") != BROKER_BASE_SIGNER_SCHEMA:
        raise CredentialsError("invalid-provisioned-config")
    if doc.get("role") != BROKER_EMITTER_ROLE:
        raise CredentialsError("invalid-provisioned-config")
    command = doc.get("signer_command")
    if command != [BROKER_SIGNER_COMMAND]:
        raise CredentialsError("invalid-provisioned-config")
    trust_anchor_arn = doc.get("trust_anchor_arn")
    profile_arn = doc.get("profile_arn")
    if not isinstance(trust_anchor_arn, str) or not (
            trust_anchor_arn == BROKER_TRUST_ANCHOR_ARN
            or _BROKER_TRUST_ANCHOR_ARN_RE.fullmatch(trust_anchor_arn)):
        raise CredentialsError("invalid-provisioned-config")
    if not isinstance(profile_arn, str) or not (
            profile_arn == BROKER_PROFILE_ARN
            or _BROKER_PROFILE_ARN_RE.fullmatch(profile_arn)):
        raise CredentialsError("invalid-provisioned-config")
    args = doc.get("signer_args")
    resolved_args = _broker_base_args_for(trust_anchor_arn, profile_arn)
    if not isinstance(args, list) or list(args) not in (
            list(BROKER_BASE_SIGNER_ARGS), list(resolved_args)):
        raise CredentialsError("invalid-provisioned-config")
    if doc.get("emitter_role_arn") != BROKER_EMITTER_ROLE_ARN:
        raise CredentialsError("invalid-provisioned-config")
    if (doc.get("certificate") != BROKER_CERTIFICATE
            or doc.get("key") != BROKER_KEY
            or doc.get("trust_anchor") != BROKER_CA_BUNDLE):
        raise CredentialsError("invalid-provisioned-config")
    if (type(doc.get("ttl_seconds")) is not int
            or doc.get("ttl_seconds") != TTL_SECONDS
            or type(doc.get("refresh_margin_seconds")) is not int
            or doc.get("refresh_margin_seconds") != REFRESH_MARGIN_SECONDS):
        raise CredentialsError("invalid-provisioned-config")
    if doc.get("region") != "us-east-1":
        raise CredentialsError("invalid-provisioned-config")
    for item in command + args:
        if not isinstance(item, str) or not item:
            raise CredentialsError("invalid-provisioned-config")
        for token in re.findall(r"\{([a-z_]+)\}", item):
            if token not in ("certificate", "key", "ttl_seconds"):
                raise CredentialsError("invalid-provisioned-config")
    return {
        "schema": BROKER_BASE_SIGNER_SCHEMA,
        "role": BROKER_EMITTER_ROLE,
        "signer_command": [BROKER_SIGNER_COMMAND],
        "signer_args": list(args),
        "certificate": BROKER_CERTIFICATE,
        "key": BROKER_KEY,
        "trust_anchor": BROKER_CA_BUNDLE,
        "trust_anchor_arn": trust_anchor_arn,
        "profile_arn": profile_arn,
        "emitter_role_arn": BROKER_EMITTER_ROLE_ARN,
        "ttl_seconds": TTL_SECONDS,
        "refresh_margin_seconds": REFRESH_MARGIN_SECONDS,
        "region": "us-east-1",
    }


def load_broker_base_signer_config(path, *, expected_uid=0):
    """Open the exclusive broker base-signer config once under custody."""
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) \
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_BINARY", 0)
    if os.name == "posix":
        try:
            pre = os.lstat(path)
        except OSError:
            raise CredentialsError("invalid-provisioned-config") from None
        if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
            raise CredentialsError("invalid-provisioned-config")
    try:
        fd = os.open(path, flags)
    except OSError:
        raise CredentialsError("invalid-provisioned-config") from None
    try:
        info = os.fstat(fd)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise CredentialsError("invalid-provisioned-config")
        if os.name == "posix":
            if (expected_uid is not None and info.st_uid != expected_uid) \
                    or stat.S_IMODE(info.st_mode) != 0o600:
                raise CredentialsError("invalid-provisioned-config")
        if not 0 < info.st_size <= MAX_CONFIG_BYTES:
            raise CredentialsError("invalid-provisioned-config")
        chunks = []
        total = 0
        while total <= MAX_CONFIG_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not raw or len(raw) > MAX_CONFIG_BYTES:
        raise CredentialsError("invalid-provisioned-config")
    try:
        doc = json.loads(raw.decode("utf-8"),
                         object_pairs_hook=_config_object_no_duplicates)
    except (UnicodeError, ValueError):
        raise CredentialsError("invalid-provisioned-config") from None
    return validate_broker_base_signer_config(doc)


def validate_broker_pki_custody(config, *, expected_uid=0):
    """Verify broker PKI files and helper are regular root-owned/tight."""
    modes = {
        config["certificate"]: (0o400, 0o600),
        config["key"]: (0o600,),
        config["trust_anchor"]: (0o400, 0o600),
    }
    for raw_path, allowed_modes in modes.items():
        if not isinstance(raw_path, str) or not raw_path.startswith(
                BROKER_PKI_DIR + "/"):
            raise CredentialsError("invalid-provisioned-config")
        path = Path(raw_path)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) \
            | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) \
            | getattr(os, "O_BINARY", 0)
        if os.name == "posix":
            try:
                pre = os.lstat(path)
            except OSError:
                raise CredentialsError("invalid-provisioned-config") from None
            if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
                raise CredentialsError("invalid-provisioned-config")
        try:
            fd = os.open(path, flags)
        except OSError:
            raise CredentialsError("invalid-provisioned-config") from None
        try:
            info = os.fstat(fd)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise CredentialsError("invalid-provisioned-config")
            if os.name == "posix":
                if expected_uid is not None and info.st_uid != expected_uid:
                    raise CredentialsError("invalid-provisioned-config")
                if stat.S_IMODE(info.st_mode) not in allowed_modes:
                    raise CredentialsError("invalid-provisioned-config")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    # Fixed official signing helper: regular root-owned 0755, never a
    # symlink or service-writable; missing helper fails signer-unavailable.
    helper = Path(BROKER_SIGNER_COMMAND)
    if os.name == "posix":
        try:
            pre = os.lstat(helper)
        except FileNotFoundError:
            raise CredentialsError("signer-unavailable") from None
        except OSError:
            raise CredentialsError("invalid-provisioned-config") from None
        if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
            raise CredentialsError("invalid-provisioned-config")
        try:
            fd = os.open(helper, os.O_RDONLY | os.O_NOFOLLOW
                         | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            raise CredentialsError("invalid-provisioned-config") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise CredentialsError("invalid-provisioned-config")
            if expected_uid is not None and info.st_uid != expected_uid:
                raise CredentialsError("invalid-provisioned-config")
            if stat.S_IMODE(info.st_mode) != 0o755:
                raise CredentialsError("invalid-provisioned-config")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    elif not helper.is_file():
        raise CredentialsError("signer-unavailable")
    return True


def _service_of_broker_config(service, role):
    """Resolve the documented broker-client service for a config."""
    if service is not None:
        if service not in SERVICE_CONFIGS:
            raise CredentialsError("invalid-provisioned-config")
        if SERVICE_CONFIGS[service][3] != role:
            raise CredentialsError("invalid-provisioned-config")
    return service


def validate_broker_client_config(doc, *, service=None):
    """Validate one ``bakata-host-agent-broker-client-v1`` document.

    The provisioned service config carries no signer command, key,
    certificate or profile: only the broker socket and the managed
    credential paths the broker writes. ``role`` is the identity role
    (``executor`` for the root stage service too).
    """
    if (type(doc) is not dict or not {"schema", "role", "broker_socket",
                                      "credentials_files", "ttl_seconds",
                                      "region"} <= set(doc)
            or not set(doc) <= BROKER_CLIENT_FIELDS):
        raise CredentialsError("invalid-provisioned-config")
    if doc.get("schema") != BROKER_CLIENT_SCHEMA:
        raise CredentialsError("invalid-provisioned-config")
    role = doc.get("role")
    if type(role) is not str or role not in ROLES:
        raise CredentialsError("invalid-provisioned-config")
    _service_of_broker_config(service, role)
    socket_path = doc.get("broker_socket")
    if (not isinstance(socket_path, str) or not socket_path
            or len(socket_path) > 4096 or "\x00" in socket_path
            or not Path(socket_path).is_absolute()):
        raise CredentialsError("invalid-provisioned-config")
    files = doc.get("credentials_files")
    if type(files) is not dict or not files:
        raise CredentialsError("invalid-provisioned-config")
    if role == "poller":
        if set(files) != {"slot"}:
            raise CredentialsError("invalid-provisioned-config")
    elif set(files) not in ({"slot"}, {"slot", "operation"}):
        raise CredentialsError("invalid-provisioned-config")
    paths = {}
    for purpose, path in files.items():
        if (purpose not in ("slot", "operation")
                or not isinstance(path, str) or not path
                or len(path) > 4096 or "\x00" in path
                or not Path(path).is_absolute()):
            raise CredentialsError("invalid-provisioned-config")
        paths[purpose] = path
    if len(set(paths.values())) != len(paths):
        raise CredentialsError("invalid-provisioned-config")
    if service is not None:
        expected_slot_name = _BROKER_SLOT_NAMES[service]
        if Path(paths["slot"]).name != expected_slot_name:
            raise CredentialsError("invalid-provisioned-config")
        if "operation" in paths and Path(paths["operation"]).name != \
                _BROKER_OPERATION_NAME:
            raise CredentialsError("invalid-provisioned-config")
    elif role == "poller":
        if Path(paths["slot"]).name != "aws-credentials":
            raise CredentialsError("invalid-provisioned-config")
    if "operation" in paths and Path(paths["operation"]).name != \
            _BROKER_OPERATION_NAME:
        raise CredentialsError("invalid-provisioned-config")
    if "slot" in paths and Path(paths["slot"]).name not in (
            "aws-credentials", "aws-credentials-slot"):
        raise CredentialsError("invalid-provisioned-config")
    # Same documented directories must not be shared by files of one
    # service (slot/operation coexist in one private directory), while a
    # path cannot equal another purpose's path.
    ttl = doc.get("ttl_seconds")
    margin = doc.get("refresh_margin_seconds", REFRESH_MARGIN_SECONDS)
    if (type(ttl) is not int or isinstance(ttl, bool) or ttl != TTL_SECONDS
            or type(margin) is not int or isinstance(margin, bool)
            or margin != REFRESH_MARGIN_SECONDS):
        raise CredentialsError("invalid-provisioned-config")
    region = doc.get("region")
    if (not isinstance(region, str) or _REGION.fullmatch(region) is None
            or region != "us-east-1"):
        raise CredentialsError("invalid-provisioned-config")
    owner_uid = doc.get("owner_uid")
    if owner_uid is not None and (
            type(owner_uid) is not int or isinstance(owner_uid, bool)
            or owner_uid < 0):
        raise CredentialsError("invalid-provisioned-config")
    owner_gid = doc.get("owner_gid")
    if owner_gid is not None and (
            type(owner_gid) is not int or isinstance(owner_gid, bool)
            or owner_gid < 0):
        raise CredentialsError("invalid-provisioned-config")
    return {"schema": BROKER_CLIENT_SCHEMA, "role": role,
            "broker_socket": socket_path, "credentials_files": paths,
            "ttl_seconds": ttl, "refresh_margin_seconds": margin,
            "region": region, "owner_uid": owner_uid,
            "owner_gid": owner_gid}


def group_list_is_primary_only(primary_gid, groups):
    """True only when ``id -G <user>`` output is exactly the primary GID.

    Provisioning gate (runbook §2.3): for ``bakata-poller`` /
    ``bakata-executor`` the group list must contain *only* the user's
    primary group. ``getent passwd`` shows the primary GID but says
    nothing about supplementary membership, so it can never pass this
    gate alone. Accepts the raw ``id -G`` output (str/bytes) or an
    iterable of ints; duplicates, extras, a wrong single GID and
    empty/unparseable output all fail.
    """
    if type(primary_gid) is not int or isinstance(primary_gid, bool) \
            or primary_gid < 0:
        return False
    if isinstance(groups, bytes):
        try:
            groups = groups.decode("utf-8")
        except UnicodeError:
            return False
    if isinstance(groups, str):
        parts = groups.split()
        parsed = []
        for part in parts:
            if not part.isdigit():
                return False
            parsed.append(int(part))
        groups = parsed
    try:
        values = list(groups)
    except TypeError:
        return False
    return values == [primary_gid]


def _config_object_no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row


def _validate_config_info(info, *, expected_owner_uid=None,
                          expected_gid=None, expected_mode=None):
    """Descriptor custody for the signer config (opened once).

    Documented service custody (signer doc §1.6 / runbook §2.5): a
    regular, non-symlink file with the exact owner/group/mode of its
    service (``root:bakata-poller 0640``, ``root:bakata-executor
    0640`` or ``root:root 0600`` for stage). The service route pins
    that exact triple (see ``service_config_custody``): the
    effective-uid exception and the either-mode allowance exist only
    on the manual/test path (no pin), never on a service route. On
    POSIX a pinned mode must match exactly; unpinned, the mode must
    be one of the documented ``0600``/``0640``.
    """
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CredentialsError("invalid-provisioned-config")
    if os.name == "posix":
        if expected_mode is not None:
            if stat.S_IMODE(info.st_mode) != expected_mode:
                raise CredentialsError("invalid-provisioned-config")
        elif stat.S_IMODE(info.st_mode) not in (0o600, 0o640):
            raise CredentialsError("invalid-provisioned-config")
        if expected_gid is not None and info.st_gid != expected_gid:
            raise CredentialsError("invalid-provisioned-config")
        if expected_owner_uid is not None:
            if info.st_uid != expected_owner_uid:
                raise CredentialsError("invalid-provisioned-config")
        elif expected_gid is None and expected_mode is None:
            # Manual/test exception only: a process-owned
            # (effective-uid) config is accepted offline. A service
            # route always pins uid+gid+mode, so it never lands here.
            allowed = {0}
            geteuid = getattr(os, "geteuid", None)
            if geteuid is not None:
                allowed.add(geteuid())
            if info.st_uid not in allowed:
                raise CredentialsError("invalid-provisioned-config")
    return info


# Documented signer-config custody per service (signer doc §1.6):
# service -> (owner uid, group name, mode, config ``role``).
# ``stage`` is the privileged root staging service: its config role
# is ``executor`` but its custody is ``root:root 0600``.
SERVICE_CONFIGS = {
    "poller": (0, "bakata-poller", 0o640, "poller"),
    "executor": (0, "bakata-executor", 0o640, "executor"),
    "stage": (0, "root", 0o600, "executor"),
}


def _service_group_gid(name):
    if os.name != "posix":
        # No uid/gid custody semantics off POSIX (the fstat checks
        # are skipped there, as before); the gid value is inert.
        return 0
    try:
        import grp
        return grp.getgrnam(name).gr_gid
    except Exception:
        raise CredentialsError("invalid-provisioned-config") from None


def service_config_custody(service):
    """Exact ``(uid, gid, mode)`` documented for one service config.

    Fails closed when the service group does not exist on this host:
    a service route can never fall back to the process owner's
    custody just because provisioning is missing.
    """
    entry = SERVICE_CONFIGS.get(service) if isinstance(
        service, str) else None
    if entry is None:
        raise CredentialsError("invalid-provisioned-config")
    owner_uid, group, mode, _role = entry
    return owner_uid, _service_group_gid(group), mode


def _config_custody_pin(*, service=None, config_custody=None,
                        expected_owner_uid=None):
    """Resolve one load's custody pin: ``(uid, gid, mode)`` or Nones.

    An explicit ``config_custody`` triple (the manual/test pin a
    caller passes for its own fixture custody) wins and is itself
    validated; otherwise a named ``service`` resolves its documented
    triple. Neither means the legacy manual path, which may still
    pin only the owner via ``expected_owner_uid``.
    """
    if config_custody is not None:
        if (type(config_custody) not in (tuple, list)
                or len(config_custody) != 3
                or any(type(v) is not int or isinstance(v, bool) or v < 0
                       for v in config_custody[:2])
                or type(config_custody[2]) is not int
                or (os.name == "posix"
                    and config_custody[2] not in (0o600, 0o640))):
            raise CredentialsError("invalid-provisioned-config")
        return tuple(config_custody)
    if service is not None:
        return service_config_custody(service)
    return expected_owner_uid, None, None


def load_config(path, *, expected_owner_uid=None, service=None,
                config_custody=None):
    """Open the signer config once and validate that descriptor.

    Single-descriptor read: ``O_NOFOLLOW`` where available, ``fstat``
    custody (type/mode/owner/group, bounded size) on the opened
    descriptor, bytes from that same descriptor -- no path-based
    re-open window. ``service`` (``poller``/``executor``/``stage``)
    pins the exact documented custody triple for that service and
    the config ``role`` that service must carry; the effective-uid
    exception is only for the unpinned manual/test path (or an
    explicit ``config_custody`` test pin).
    """
    pin_uid, pin_gid, pin_mode = _config_custody_pin(
        service=service, config_custody=config_custody,
        expected_owner_uid=expected_owner_uid)
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    have_nofollow = hasattr(os, "O_NOFOLLOW")
    pre = None
    if have_nofollow:
        flags |= os.O_NOFOLLOW
    # Privileged/credential opens never block on special files: reject by
    # lstat before open and also pass O_NONBLOCK, then re-check by fstat.
    flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    if not have_nofollow or os.name == "posix":
        try:
            pre = os.lstat(path)
        except OSError:
            raise CredentialsError("invalid-provisioned-config") from None
        if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
            raise CredentialsError("invalid-provisioned-config")
        if not 0 < pre.st_size <= MAX_CONFIG_BYTES:
            raise CredentialsError("invalid-provisioned-config")
    if not have_nofollow:
        _validate_config_info(pre, expected_owner_uid=pin_uid,
                              expected_gid=pin_gid, expected_mode=pin_mode)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise CredentialsError("invalid-provisioned-config") from None
    try:
        info = os.fstat(fd)
        _validate_config_info(info, expected_owner_uid=pin_uid,
                              expected_gid=pin_gid, expected_mode=pin_mode)
        if not 0 < info.st_size <= MAX_CONFIG_BYTES:
            raise CredentialsError("invalid-provisioned-config")
        if pre is not None and (info.st_ino != pre.st_ino
                                or info.st_dev != pre.st_dev):
            raise CredentialsError("invalid-provisioned-config")
        chunks = []
        total = 0
        while total <= MAX_CONFIG_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if not raw or len(raw) > MAX_CONFIG_BYTES:
        raise CredentialsError("invalid-provisioned-config")
    try:
        doc = json.loads(raw.decode("utf-8"),
                         object_pairs_hook=_config_object_no_duplicates)
    except (UnicodeError, ValueError):
        raise CredentialsError("invalid-provisioned-config") from None
    if type(doc) is dict and doc.get("schema") == BROKER_CLIENT_SCHEMA:
        clean = validate_broker_client_config(doc, service=service)
        return clean
    # BROKER-D17 (pendiente Sol MAX): the legacy v1 signer-helper config is
    # kept only for the manual/offline seam that pins config_custody
    # explicitly; a real service route (service pinned, no test custody
    # pin) must use the broker-client config and fails closed here.
    if service is not None and config_custody is None:
        raise CredentialsError("invalid-provisioned-config")
    clean = validate_config(doc)
    if service is not None and clean["role"] != SERVICE_CONFIGS[service][3]:
        # The documented custody triple and the config role are one
        # service identity: a poller config under executor custody
        # (or vice versa) is not this service's config.
        raise CredentialsError("invalid-provisioned-config")
    return clean


def _argv(config):
    mapping = {"certificate": config["certificate"], "key": config["key"],
               "trust_anchor": config["trust_anchor"],
               "profile_arn": config["profile_arn"], "role": config["role"],
               "ttl_seconds": str(config["ttl_seconds"])}
    broker_base = config.get("schema") == BROKER_BASE_SIGNER_SCHEMA
    # BROKER-D4/D17 (pendiente Sol MAX): the exact proposal placeholders are
    # only admitted by the broker base descriptor. For its executable path the
    # descriptor's resolved ARNs replace the template literals; any still
    # unresolved placeholder/ARN is rejected before invoking the helper.
    # Service v1 configs never admit placeholders.
    argv = []
    for original in config["signer_command"] + config["signer_args"]:
        item = original
        for name, value in mapping.items():
            item = item.replace("{" + name + "}", value)
        if broker_base:
            item = item.replace(BROKER_TRUST_ANCHOR_ARN,
                                config["trust_anchor_arn"])
            item = item.replace(BROKER_PROFILE_ARN, config["profile_arn"])
            item = item.replace(BROKER_EMITTER_ROLE_ARN,
                                config["emitter_role_arn"])
        if ("{" in item or "}" in item or "<" in item or ">" in item
                or item in (BROKER_TRUST_ANCHOR_ARN, BROKER_PROFILE_ARN)):
            raise CredentialsError("invalid-provisioned-config")
        argv.append(item)
    return argv


def _parse_expiry(value):
    if type(value) in (int, float) and not isinstance(value, bool):
        try:
            return dt.datetime.fromtimestamp(value, dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            raise CredentialsError("signer-output-invalid") from None
    if isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise CredentialsError("signer-output-invalid") from None
        if parsed.tzinfo is None:
            raise CredentialsError("signer-output-invalid")
        return parsed.astimezone(dt.timezone.utc)
    raise CredentialsError("signer-output-invalid")


def _field(row, *names):
    for name in names:
        if name in row:
            return row[name]
    return None


def parse_signer_output(raw, *, now, ttl_seconds, margin_seconds,
                        skew_seconds=0):
    """Validate signer JSON; return (access_key, secret, token, expiry)."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_SIGNER_BYTES:
        raise CredentialsError("signer-output-invalid")
    try:
        row = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise CredentialsError("signer-output-invalid") from None
    if type(row) is not dict:
        raise CredentialsError("signer-output-invalid")
    access = _field(row, "AccessKeyId", "access_key_id")
    secret = _field(row, "SecretAccessKey", "secret_access_key")
    token = _field(row, "SessionToken", "session_token")
    expiry = _parse_expiry(_field(row, "Expiration", "expiration",
                                   "expires_at"))
    for value in (access, secret, token):
        if (not isinstance(value, str) or not value.strip()
                or "\r" in value or "\n" in value):
            raise CredentialsError("signer-output-invalid")
    if expiry <= now + dt.timedelta(seconds=margin_seconds):
        raise CredentialsError("signer-output-expired")
    try:
        expiry = effective_expiry(
            expiry, now=now, ttl_seconds=ttl_seconds,
            skew_seconds=skew_seconds)
    except ValueError as exc:
        if str(exc) == "expired":
            raise CredentialsError("signer-output-expired") from None
        raise CredentialsError("signer-output-invalid") from None
    return access, secret, token, expiry


def _default_runner(argv, timeout):
    # Sanitized child environment: no AWS_* variable (let alone a shared
    # credentials file or profile) ever reaches the signer. Only PATH and
    # the host-OS essentials a signer interpreter needs (SystemRoot on
    # Windows, locale on POSIX) are passed through.
    env = {"PATH": os.environ.get("PATH", "")}
    for name in ("SystemRoot", "windir", "WINDIR", "TEMP", "TMP", "LANG",
                 "LC_ALL"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    result = subprocess.run(
        argv, shell=False, stdin=subprocess.DEVNULL, capture_output=True,
        timeout=timeout, env=env, check=False)
    return result.returncode, result.stdout, result.stderr


def _meta_path(credentials_file):
    return Path(str(credentials_file) + ".metadata.json")


def _effective_owner_uid(config, expected_uid):
    if expected_uid is not None:
        return expected_uid
    return config.get("owner_uid")


_UID_SKIP = object()


def _validate_custody_info(info, *, expected_uid=None, expected_gid=None,
                           require_mode=False):
    """Validate one stat result (lstat or fstat) for managed custody."""
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CredentialsError("credentials-custody-invalid")
    if require_mode and stat.S_IMODE(info.st_mode) != 0o600:
        raise CredentialsError("credentials-custody-invalid")
    uid_expected = expected_uid
    if uid_expected is None and os.name == "posix":
        geteuid = getattr(os, "geteuid", None)
        uid_expected = geteuid() if geteuid is not None else None
    if uid_expected is not None and uid_expected is not _UID_SKIP \
            and info.st_uid != uid_expected:
        raise CredentialsError("credentials-custody-invalid")
    if os.name == "posix" and expected_gid is not None \
            and info.st_gid != expected_gid:
        raise CredentialsError("credentials-custody-invalid")
    return info


def _read_custody_bytes(path, *, expected_uid=None, expected_gid=None,
                        require_mode=None):
    """Open a managed file once and read it from that same descriptor.

    POSIX opens use ``O_NOFOLLOW`` so a symlink is never followed;
    ``fstat`` on the open descriptor (type, mode, owner) is checked
    and the bytes are read from the very descriptor that was checked
    -- there is no check-then-reopen window a substitution
    (symlink to a 0644 file) could win. Where ``O_NOFOLLOW`` is
    unavailable the path is lstat-validated first and the opened
    descriptor must still describe that same inode. A missing file
    is ``credentials-unavailable``; a present file with bad custody
    is ``credentials-custody-invalid``.
    """
    if require_mode is None:
        require_mode = os.name == "posix"
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    have_nofollow = hasattr(os, "O_NOFOLLOW")
    pre = None
    if have_nofollow:
        flags |= os.O_NOFOLLOW
    if not have_nofollow or os.name == "posix":
        try:
            pre = os.lstat(path)
        except OSError:
            raise CredentialsError("credentials-unavailable") from None
        if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
            raise CredentialsError("credentials-custody-invalid")
        if not have_nofollow:
            _validate_custody_info(pre, expected_uid=expected_uid,
                                   expected_gid=expected_gid,
                                   require_mode=require_mode)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise CredentialsError("credentials-unavailable") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise CredentialsError("credentials-custody-invalid") from None
        # Any other open failure of a present path (permission, a
        # swapped-in non-regular file, ...) fails closed the same
        # way a missing managed file does.
        try:
            os.lstat(path)
        except OSError:
            raise CredentialsError("credentials-unavailable") from None
        raise CredentialsError("credentials-custody-invalid") from None
    try:
        info = os.fstat(fd)
        _validate_custody_info(info, expected_uid=expected_uid,
                               expected_gid=expected_gid,
                               require_mode=require_mode)
        if pre is not None and (getattr(info, "st_ino", None) != getattr(
                pre, "st_ino", None) or getattr(info, "st_dev", None)
                != getattr(pre, "st_dev", None)):
            raise CredentialsError("credentials-custody-invalid")
        chunks = []
        total = 0
        while total <= MAX_SIGNER_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _read_meta(path, *, expected_uid=None, now=None, ttl_seconds=None,
               _lstat=None):
    """Read the sidecar only after custody validation of the sidecar.

    The sidecar is opened once (``O_NOFOLLOW`` on POSIX), validated
    with ``fstat`` on that descriptor and read from it, so a swap
    after any path check (symlink to a 0644 file) is rejected. A
    missing sidecar is ``None`` (the caller refreshes or fails
    unavailable). A present sidecar with bad custody (symlink, mode
    other than exactly 0600 on POSIX, unexpected owner) raises
    ``credentials-custody-invalid``; an expiry outside ``(now,
    now + ttl]`` raises ``credentials-invalid`` -- a sidecar claiming
    a seven-day session is never trusted. Unparseable shape is
    ``None`` so ``ensure`` can refresh it from the signer, while
    ``read_managed_credentials`` treats ``None`` as unavailable.
    """
    if _lstat is not None:
        try:
            injected = _lstat(path)
        except OSError:
            return None
        _validate_custody_info(injected, expected_uid=expected_uid,
                               require_mode=True)
        # Injected-stat seam (tests): custody was judged on the
        # injected result; the actual read still goes through one
        # descriptor and never follows a symlink on POSIX.
        read_uid = _UID_SKIP
        read_require_mode = False
    else:
        read_uid = expected_uid
        read_require_mode = None
    if _lstat is None:
        # Path custody pre-check (defence in depth; the descriptor
        # read below re-validates by fstat, so a substitution after
        # this check is still rejected).
        try:
            _check_credentials_custody(path, expected_uid=expected_uid)
        except CredentialsError as exc:
            if exc.code == "credentials-unavailable":
                return None
            raise
    try:
        raw = _read_custody_bytes(path, expected_uid=read_uid,
                                  require_mode=read_require_mode)
    except CredentialsError as exc:
        if exc.code == "credentials-unavailable":
            return None
        raise
    try:
        row = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    if type(row) is not dict or set(row) != {
            "schema", "role", "access_key_id", "expires_at", "profile_arn",
            "generation"}:
        return None
    if row.get("schema") != META_SCHEMA or type(row.get("role")) is not str \
            or row.get("role") not in ROLES:
        return None
    try:
        expiry = _parse_expiry(row.get("expires_at"))
    except CredentialsError:
        return None
    if not isinstance(row.get("access_key_id"), str) or not row["access_key_id"]:
        return None
    generation = row.get("generation")
    if not isinstance(generation, str) or re.fullmatch(r"[0-9a-f]{64}",
                                                       generation) is None:
        return None
    if now is not None and ttl_seconds is not None:
        wall = now.astimezone(dt.timezone.utc)
        # An already-expired sidecar is returned as-is: ensure()
        # falls through to a signer refresh and
        # read_managed_credentials() answers credentials-expired.
        # An expiry beyond now+TTL is forged/long-lived and is
        # rejected outright in both callers.
        if expiry > wall + dt.timedelta(seconds=ttl_seconds):
            raise CredentialsError("credentials-invalid")
    return {"role": row["role"], "access_key_id": row["access_key_id"],
            "expires_at": expiry, "profile_arn": row.get("profile_arn"),
            "generation": generation}


def _check_credentials_custody(path, *, expected_uid=None, _lstat=None):
    """Require a regular, non-symlink ``0600`` file of the expected owner.

    On POSIX the mode must be *exactly* ``0600`` (``0700``, ``0640``,
    ``0644`` all fail) and the owner must be the expected provisioning
    uid for the service (explicit ``expected_uid`` / config
    ``owner_uid``, else the service process's effective uid, which is
    that provisioned uid inside its unit). With an injected
    ``_lstat`` the exact-mode and owner checks run on any platform so
    offline tests can exercise them honestly. Windows without
    injection has no mode/owner contract here, so only the
    regular-file shape is enforced (honest skip).
    """
    path = Path(path)
    try:
        info = (_lstat or os.lstat)(path)
    except OSError:
        raise CredentialsError("credentials-unavailable") from None
    return _validate_custody_info(
        info, expected_uid=expected_uid,
        require_mode=(os.name == "posix" or _lstat is not None))


def _read_ini_terna(path, *, expected_uid=None):
    """Parse the managed INI from one custody-validated descriptor."""
    raw = _read_custody_bytes(path, expected_uid=expected_uid)
    return _read_ini_terna_from_raw(raw)


def _read_ini_terna_from_raw(raw):
    if not raw or len(raw) > MAX_SIGNER_BYTES:
        raise CredentialsError("credentials-invalid")
    parser = configparser.RawConfigParser(strict=True)
    try:
        parser.read_string(raw.decode("utf-8"))
    except (UnicodeError, configparser.Error):
        raise CredentialsError("credentials-invalid") from None
    if parser.sections() != ["default"]:
        raise CredentialsError("credentials-invalid")
    section = parser["default"]
    values = {}
    for ini_name, field in (("aws_access_key_id", "access_key_id"),
                            ("aws_secret_access_key", "secret_access_key"),
                            ("aws_session_token", "session_token")):
        value = section.get(ini_name)
        if (value is None or not value.strip()
                or "\r" in value or "\n" in value):
            raise CredentialsError("credentials-invalid")
        values[field] = value
    region = section.get("region")
    if region is not None and (not region.strip() or "\r" in region
                                or "\n" in region):
        raise CredentialsError("credentials-invalid")
    values["region"] = region
    return values


def read_managed_credentials(config_or_path, *, role=None, now=None,
                             expected_uid=None, service=None,
                             config_custody=None):
    """Read back the managed file's terna after full custody validation.

    This is the *only* credential source the CLI may build sessions
    from when a provisioned config exists. Both files are validated
    at opening: the sidecar and the credentials file must each be
    regular, non-symlink, mode exactly 0600 (POSIX) and owned by the
    expected provisioning uid; the sidecar's ``generation`` (digest
    of the managed file bytes) must equal the file's digest and its
    access key must equal the file's, so a mixed-generation pair is
    never served; and the expiry must lie within ``(now, now + TTL]``
    -- a seven-day expiry is rejected, not trusted. Any failure
    raises :class:`CredentialsError` -- callers must not fall back to
    any default chain.
    """
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = validate_config(config_or_path)
    if role is not None and role != config["role"]:
        raise CredentialsError("invalid-provisioned-config")
    wall = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
        raise CredentialsError("invalid-provisioned-config")
    wall = wall.astimezone(dt.timezone.utc)
    owner_uid = _effective_owner_uid(config, expected_uid)
    cred_file = Path(config["credentials_file"])
    meta = _read_meta(_meta_path(cred_file), expected_uid=owner_uid,
                      now=wall, ttl_seconds=config["ttl_seconds"])
    if (meta is None or meta["role"] != config["role"]
            or meta["profile_arn"] != config["profile_arn"]):
        raise CredentialsError("credentials-unavailable")
    # Single-descriptor custody read: validated by fstat on the
    # opened file and read from that same descriptor (no reopen
    # window for a symlink/mode substitution to win). The path
    # pre-check is defence in depth only.
    _check_credentials_custody(cred_file, expected_uid=owner_uid)
    raw = _read_custody_bytes(cred_file, expected_uid=owner_uid)
    values = _read_ini_terna_from_raw(raw)
    if values["access_key_id"] != meta["access_key_id"]:
        raise CredentialsError("credentials-invalid")
    if hashlib.sha256(raw).hexdigest() != meta["generation"]:
        raise CredentialsError("credentials-invalid")
    if meta["expires_at"] <= wall:
        raise CredentialsError("credentials-expired")
    return {"role": config["role"], "profile_arn": config["profile_arn"],
            "credentials_file": config["credentials_file"],
            "access_key_id": values["access_key_id"],
            "secret_access_key": values["secret_access_key"],
            "session_token": values["session_token"],
            "region": values["region"],
            "generation": meta["generation"],
            "expires_at": meta["expires_at"]}


def ensure_credentials(config_or_path, *, role=None, now=None, runner=None,
                       timeout=SIGNER_TIMEOUT_SECONDS, fsync_dir=None,
                       expected_uid=None, service=None,
                       config_custody=None):
    """Ensure fresh credentials and return the validated in-process terna.

    The returned dict carries the secret values for the caller's
    explicit boto3 ``Session`` arguments only; it must never be
    printed. ``role`` is the caller's expected role (``poller`` for the
    signaler, ``executor`` for the executor/stage paths) and is
    enforced against the provisioned config before anything runs.

    Single snapshot: ``_ensure_with_snapshot`` returns the terna it
    already validated -- from the one custody-validated read of the
    managed pair on the still-fresh path, or built in-process from
    the signer output just written atomically on the renewal path --
    so the pair is never re-read here (a rotation landing between
    two reads can never pair a new terna with an old generation, nor
    keep a stale client for a same-(access-key, expiry) rotation:
    the generation digest differs whenever the secret bytes differ).
    The signer config is opened exactly once (single descriptor).
    """
    if isinstance(config_or_path, (str, Path)):
        loaded = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        loaded = validate_config(config_or_path)
        if service is not None and (
                service not in SERVICE_CONFIGS
                or loaded["role"] != SERVICE_CONFIGS[service][3]):
            raise CredentialsError("invalid-provisioned-config")
    _meta, snapshot = _ensure_with_snapshot(
        loaded, role=role, now=now, runner=runner,
        timeout=timeout, fsync_dir=fsync_dir, expected_uid=expected_uid)
    return snapshot


def _revoke(config, fsync_dir):
    for path in (Path(config["credentials_file"]), _meta_path(config["credentials_file"])):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
    try:
        fsync_dir(str(Path(config["credentials_file"]).parent))
    except Exception:
        pass


def _metadata(config, access_key_id, expiry):
    return {"role": config["role"], "access_key_id": access_key_id,
            "expires_at": expiry.astimezone(dt.timezone.utc).isoformat(),
            "credentials_file": config["credentials_file"],
            "profile_arn": config["profile_arn"]}


def _ensure_with_snapshot(config_or_path, *, role=None, now=None,
                          runner=None,
                          timeout=SIGNER_TIMEOUT_SECONDS, fsync_dir=None,
                          expected_uid=None, service=None,
                          config_custody=None):
    """Ensure fresh credentials; return ``(metadata, terna snapshot)``.

    The snapshot is the one coherent validated terna for this call:
    on the still-fresh path it is built from the custody-validated
    pair bytes this function already read (no second read of either
    file); after a signer renewal it is built in-process from the
    signer output whose exact bytes were just written atomically
    (generation digest included), again with no re-read of the pair.
    """
    fsync_dir = fsync_dir or _default_fsync_dir
    runner = runner or _default_runner
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = validate_config(config_or_path)
    if role is not None and role != config["role"]:
        raise CredentialsError("invalid-provisioned-config")
    now_injected = now is not None
    wall = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
        raise CredentialsError("invalid-provisioned-config")
    wall = wall.astimezone(dt.timezone.utc)
    margin = dt.timedelta(seconds=config["refresh_margin_seconds"])
    cred_file = Path(config["credentials_file"])
    owner_uid = _effective_owner_uid(config, expected_uid)
    try:
        meta = _read_meta(_meta_path(cred_file), expected_uid=owner_uid,
                          now=wall, ttl_seconds=config["ttl_seconds"])
    except CredentialsError:
        # Bad sidecar custody or an out-of-TTL expiry: fail closed and
        # revoke the pair instead of serving or silently refreshing
        # over a custody violation.
        _revoke(config, fsync_dir)
        raise
    if (meta is not None and meta["role"] == config["role"]
            and meta["profile_arn"] == config["profile_arn"]
            and meta["expires_at"] - wall > margin):
        # Fail closed on bad custody or a mismatched/mixed-generation
        # terna instead of trusting the sidecar alone: a fresh-looking
        # sidecar next to a 0700/group-readable/foreign-owned
        # credentials file, one naming a different access key, or one
        # whose bytes do not digest to the sidecar generation, is
        # never served. The terna is read through one custody-
        # validated descriptor, so a symlink/mode substitution after
        # any path check is rejected the same way. A merely *missing*
        # credentials file falls through to the signer refresh below
        # (the pair is regenerated atomically); bad custody revokes.
        try:
            _check_credentials_custody(cred_file,
                                       expected_uid=owner_uid)
            raw = _read_custody_bytes(cred_file, expected_uid=owner_uid)
        except CredentialsError as exc:
            if exc.code == "credentials-unavailable":
                raw = None
            else:
                _revoke(config, fsync_dir)
                raise
        if raw is not None:
            try:
                values = _read_ini_terna_from_raw(raw)
                if values["access_key_id"] != meta["access_key_id"]:
                    raise CredentialsError("credentials-invalid")
                if hashlib.sha256(raw).hexdigest() != meta["generation"]:
                    raise CredentialsError("credentials-invalid")
            except CredentialsError:
                _revoke(config, fsync_dir)
                raise
            snapshot = {
                "role": config["role"],
                "profile_arn": config["profile_arn"],
                "credentials_file": config["credentials_file"],
                "access_key_id": values["access_key_id"],
                "secret_access_key": values["secret_access_key"],
                "session_token": values["session_token"],
                "region": values["region"],
                "generation": meta["generation"],
                "expires_at": meta["expires_at"]}
            return (_metadata(config, meta["access_key_id"],
                              meta["expires_at"]), snapshot)

    argv = _argv(config)
    if not Path(argv[0]).is_file():
        _revoke(config, fsync_dir)
        raise CredentialsError("signer-unavailable")
    try:
        returncode, stdout, _stderr = runner(argv, timeout)
    except Exception:
        _revoke(config, fsync_dir)
        raise CredentialsError("signer-unavailable") from None
    if returncode != 0:
        _revoke(config, fsync_dir)
        raise CredentialsError("signer-failed")
    if not now_injected:
        # B-2 (a): expiry is bounded by the provisioned TTL measured at
        # validation time. The signer issues its own 900 s session when
        # it runs, after the pre-invoke timestamp above, so with no
        # injected clock the validation instant is taken now (on signer
        # return); an injected ``now`` stays authoritative for tests.
        wall = dt.datetime.now(dt.timezone.utc)
    try:
        access, secret, token, expiry = parse_signer_output(
            stdout, now=wall, ttl_seconds=config["ttl_seconds"],
            margin_seconds=config["refresh_margin_seconds"])
    except CredentialsError:
        _revoke(config, fsync_dir)
        raise
    ini = ("[default]\n"
           "aws_access_key_id = %s\n"
           "aws_secret_access_key = %s\n"
           "aws_session_token = %s\n"
           "region = %s\n") % (access, secret, token, config["region"])
    # Generation: digest of the exact managed-file bytes. The sidecar
    # and the file are only ever served as the same generation; any
    # later edit to either half breaks the equality and fails closed.
    ini_bytes = ini.encode("utf-8")
    generation = hashlib.sha256(ini_bytes).hexdigest()
    meta_row = {"schema": META_SCHEMA, "role": config["role"],
                "access_key_id": access,
                "expires_at": expiry.astimezone(dt.timezone.utc).isoformat(),
                "profile_arn": config["profile_arn"],
                "generation": generation}
    try:
        # Both halves are written only through descriptors whose
        # owner/mode were validated in _atomic_write against the
        # same expected owner the next custody read will demand.
        _atomic_write(cred_file, ini_bytes, fsync_dir,
                      expected_uid=owner_uid)
        _atomic_write(_meta_path(cred_file),
                      json.dumps(meta_row, sort_keys=True,
                                 separators=(",", ":")).encode(),
                      fsync_dir, expected_uid=owner_uid)
        # The renewed snapshot is built from the SAME INI bytes
        # just written and descriptor-validated -- parsed back in
        # process, never by re-reading the pair -- and must carry
        # exactly the signer terna and the provisioned region.
        values = _read_ini_terna_from_raw(ini_bytes)
        if (values["access_key_id"] != access
                or values["secret_access_key"] != secret
                or values["session_token"] != token
                or values["region"] != config["region"]):
            raise CredentialsError("credentials-invalid")
    except CredentialsError:
        _revoke(config, fsync_dir)
        raise
    snapshot = {"role": config["role"],
                "profile_arn": config["profile_arn"],
                "credentials_file": config["credentials_file"],
                "access_key_id": values["access_key_id"],
                "secret_access_key": values["secret_access_key"],
                "session_token": values["session_token"],
                "region": values["region"],
                "generation": generation,
                "expires_at": expiry}
    return _metadata(config, access, expiry), snapshot


def ensure(config_or_path, *, role=None, now=None, runner=None,
           timeout=SIGNER_TIMEOUT_SECONDS, fsync_dir=None,
           expected_uid=None, service=None, config_custody=None):
    """Return fresh-credential metadata, invoking the signer when needed.

    ``config_or_path`` is a provisioned config path or an already-parsed
    document (validated identically). ``runner(argv, timeout)`` must
    return ``(returncode, stdout, stderr)``; the default runs the
    provisioned signer without a shell and with a sanitized environment.
    Raises :class:`CredentialsError` fail-closed; never falls back.
    The validated terna snapshot is discarded here (metadata only is
    this function's contract); ``ensure_credentials`` is the caller
    that consumes the single snapshot.
    """
    metadata, _snapshot = _ensure_with_snapshot(
        config_or_path, role=role, now=now, runner=runner,
        timeout=timeout, fsync_dir=fsync_dir, expected_uid=expected_uid,
        service=service, config_custody=config_custody)
    return metadata


def revoke(config_or_path, *, fsync_dir=None):
    """Remove the managed credential files for one provisioned config."""
    fsync_dir = fsync_dir or _default_fsync_dir
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path)
    else:
        config = validate_config(config_or_path)
    _revoke(config, fsync_dir)
    return {"role": config["role"], "revoked": True,
            "credentials_file": config["credentials_file"]}


def _role_arn_for(role):
    if role == "poller":
        return host_target.TARGET.role_arn("BakataHostAgentPoller")
    if role == "executor":
        return host_target.TARGET.role_arn("BakataHostAgentExecutor")
    raise CredentialsError("credentials-invalid")


def _validate_sidecar_v2_row(row, *, now=None, ttl_seconds=TTL_SECONDS):
    if type(row) is not dict or set(row) != SIDECAR_V2_FIELDS:
        raise CredentialsError("credentials-invalid")
    if row.get("schema") != META_SCHEMA_V2:
        raise CredentialsError("credentials-invalid")
    role = row.get("role")
    if type(role) is not str or role not in ROLES:
        raise CredentialsError("credentials-invalid")
    access = row.get("access_key_id")
    if (not isinstance(access, str) or not access.strip()
            or "\r" in access or "\n" in access or len(access) > 512):
        raise CredentialsError("credentials-invalid")
    try:
        expiry = _parse_expiry(row.get("expires_at"))
    except CredentialsError:
        raise CredentialsError("credentials-invalid") from None
    if row.get("expires_at") != expiry.astimezone(
            dt.timezone.utc).isoformat():
        raise CredentialsError("credentials-invalid")
    if row.get("role_arn") != _role_arn_for(role):
        raise CredentialsError("credentials-invalid")
    name = row.get("session_name")
    if (not isinstance(name, str)
            or _SESSION_NAME_RE.fullmatch(name) is None):
        raise CredentialsError("credentials-invalid")
    purpose = row.get("purpose")
    if purpose not in ("slot-read", "operation"):
        raise CredentialsError("credentials-invalid")
    operation_id = row.get("operation_id")
    slot_sha256 = row.get("slot_sha256")
    if purpose == "slot-read":
        if operation_id is not None or slot_sha256 is not None:
            raise CredentialsError("credentials-invalid")
    else:
        if not isinstance(operation_id, str) \
                or _HEX64_RE.fullmatch(operation_id) is None:
            raise CredentialsError("credentials-invalid")
        if not isinstance(slot_sha256, str) \
                or _HEX64_RE.fullmatch(slot_sha256) is None:
            raise CredentialsError("credentials-invalid")
    generation = row.get("generation")
    if not isinstance(generation, str) \
            or _HEX64_RE.fullmatch(generation) is None:
        raise CredentialsError("credentials-invalid")
    if now is not None:
        wall = now.astimezone(dt.timezone.utc)
        try:
            effective_expiry(
                expiry, now=wall, ttl_seconds=ttl_seconds,
                skew_seconds=0)
        except ValueError as exc:
            if str(exc) == "expired":
                raise CredentialsError("credentials-expired") from None
            raise CredentialsError("credentials-invalid") from None
    return {"role": role, "access_key_id": access, "expires_at": expiry,
            "role_arn": row["role_arn"], "session_name": name,
            "purpose": purpose, "operation_id": operation_id,
            "slot_sha256": slot_sha256, "generation": generation}


def _expected_gid_for(config, expected_uid):
    owner_gid = config.get("owner_gid")
    if owner_gid is not None:
        return owner_gid
    if os.name != "posix":
        return None
    geteuid = getattr(os, "geteuid", None)
    uid = expected_uid if expected_uid is not None else (
        geteuid() if geteuid is not None else None)
    if uid is None:
        return None
    if geteuid is not None and uid == geteuid():
        getegid = getattr(os, "getegid", None)
        if getegid is not None:
            return getegid()
    try:
        import pwd
        return pwd.getpwuid(uid).pw_gid
    except (KeyError, OverflowError, ImportError):
        return None


def _open_anchored_directory(path, *, expected_uid=None, expected_gid=None,
                             expected_mode=0o700,
                             code="credentials-custody-invalid",
                             missing_code=None):
    """Open and validate a directory descriptor (O_DIRECTORY|O_NOFOLLOW).

    Publication and reads are anchored to this fd so a path swap after the
    custody check can never redirect broker writes or reads.
    """
    missing_code = missing_code or code
    path = Path(path)
    if os.name != "posix":
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            raise CredentialsError(missing_code) from None
        except OSError:
            raise CredentialsError(code) from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise CredentialsError(code)
        return None
    flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0))
    pre = None
    try:
        pre = os.lstat(path)
    except FileNotFoundError:
        raise CredentialsError(missing_code) from None
    except OSError:
        raise CredentialsError(code) from None
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISDIR(pre.st_mode):
        raise CredentialsError(code)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise CredentialsError(missing_code) from None
    except OSError:
        raise CredentialsError(code) from None
    try:
        info = os.fstat(fd)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise CredentialsError(code)
        if stat.S_IMODE(info.st_mode) != expected_mode:
            raise CredentialsError(code)
        if expected_uid is not None and info.st_uid != expected_uid:
            raise CredentialsError(code)
        if expected_gid is not None and info.st_gid != expected_gid:
            raise CredentialsError(code)
        if pre is not None and (
                info.st_ino != pre.st_ino or info.st_dev != pre.st_dev):
            raise CredentialsError(code)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _relative_name(name):
    if (not isinstance(name, str) or not name or "/" in name
            or "\\" in name or name in (".", "..") or "\x00" in name):
        raise CredentialsError("credentials-write-failed")
    return name


def _stat_relative(dir_fd, parent, name):
    if dir_fd is not None:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    return os.lstat(Path(parent) / name)


def _open_relative(dir_fd, parent, name, flags, mode=0o600):
    if dir_fd is not None:
        return os.open(name, flags, mode, dir_fd=dir_fd)
    return os.open(str(Path(parent) / name), flags, mode)


def _read_regular_relative(dir_fd, parent, name, *, expected_uid,
                           expected_gid):
    """Read one regular file relative to an anchored directory fd.

    Rejects special files by lstat before open and passes O_NONBLOCK plus
    O_NOFOLLOW so FIFOs/devices/symlinks fail closed without blocking.
    Custody (regular, 0600, uid, gid) is re-checked by fstat on that same
    descriptor and bytes come from it.
    """
    name = _relative_name(name)
    try:
        pre = _stat_relative(dir_fd, parent, name)
    except FileNotFoundError:
        raise CredentialsError("credentials-unavailable") from None
    except OSError:
        raise CredentialsError("credentials-custody-invalid") from None
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
        raise CredentialsError("credentials-custody-invalid")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        fd = _open_relative(dir_fd, parent, name, flags)
    except FileNotFoundError:
        raise CredentialsError("credentials-unavailable") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise CredentialsError("credentials-custody-invalid") from None
        try:
            _stat_relative(dir_fd, parent, name)
        except OSError:
            raise CredentialsError("credentials-unavailable") from None
        raise CredentialsError("credentials-custody-invalid") from None
    try:
        info = os.fstat(fd)
        _validate_custody_info(info, expected_uid=expected_uid,
                               expected_gid=expected_gid,
                               require_mode=(os.name == "posix"))
        if (getattr(info, "st_ino", None) != getattr(pre, "st_ino", None)
                or getattr(info, "st_dev", None)
                != getattr(pre, "st_dev", None)):
            raise CredentialsError("credentials-custody-invalid")
        chunks = []
        total = 0
        while total <= MAX_SIGNER_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        raw = b"".join(chunks)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    if len(raw) > MAX_SIGNER_BYTES:
        raise CredentialsError("credentials-invalid")
    return raw


def _read_sidecar_v2(meta_path, *, expected_uid=None, now=None,
                     ttl_seconds=TTL_SECONDS, expected_gid=None):
    raw = _read_custody_bytes(meta_path, expected_uid=expected_uid,
                              expected_gid=expected_gid)
    try:
        row = json.loads(raw.decode("utf-8"),
                         object_pairs_hook=_config_object_no_duplicates)
    except (UnicodeError, ValueError):
        raise CredentialsError("credentials-invalid") from None
    return _validate_sidecar_v2_row(row, now=now, ttl_seconds=ttl_seconds)


def read_managed_credentials_v2(config_or_path, *, purpose="slot", role=None,
                                now=None, expected_uid=None, service=None,
                                config_custody=None, operation_id=None,
                                slot_sha256=None, check_expiry=True):
    """Read one broker-managed v2 pair after full custody validation.

    ``purpose`` is the config ``credentials_files`` key (``slot`` or
    ``operation``). The parent directory is anchored with an O_DIRECTORY
    descriptor, and the sidecar and INI are each opened relative to that
    fd with O_NOFOLLOW|O_NONBLOCK, fstat-validated (regular, 0600, uid,
    gid) and read from that same descriptor. The pair must agree on
    generation, access key, role/ARN, purpose, operation/slot pins and
    expiry inside ``(now, now + ttl]``. During the sidecar-first commit
    window a transient generation mismatch is retried a bounded number of
    times; a persistent mismatch (crash between commits or tampering) is
    rejected. No secret is returned on any failure.
    """
    if isinstance(config_or_path, (str, Path)):
        config = load_config(config_or_path, service=service,
                             config_custody=config_custody)
    else:
        config = validate_broker_client_config(config_or_path, service=service)
    if config.get("schema") != BROKER_CLIENT_SCHEMA:
        raise CredentialsError("invalid-provisioned-config")
    if purpose not in ("slot", "operation"):
        raise CredentialsError("invalid-provisioned-config")
    paths = config["credentials_files"]
    if purpose not in paths:
        raise CredentialsError("invalid-provisioned-config")
    if role is not None and role != config["role"]:
        raise CredentialsError("invalid-provisioned-config")
    wall = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
        raise CredentialsError("invalid-provisioned-config")
    wall = wall.astimezone(dt.timezone.utc)
    owner_uid = _effective_owner_uid(config, expected_uid)
    owner_gid = _expected_gid_for(config, owner_uid)
    cred_file = Path(paths[purpose])
    parent = cred_file.parent
    dir_fd = _open_anchored_directory(
        parent, expected_uid=owner_uid, expected_gid=owner_gid,
        code="credentials-custody-invalid",
        missing_code="credentials-unavailable")
    try:
        meta_name = cred_file.name + ".metadata.json"
        ini_name = cred_file.name
        expected_purpose = "slot-read" if purpose == "slot" else "operation"
        last_invalid = None
        for _attempt in range(3):
            meta_raw = _read_regular_relative(
                dir_fd, parent, meta_name, expected_uid=owner_uid,
                expected_gid=owner_gid)
            try:
                row = json.loads(
                    meta_raw.decode("utf-8"),
                    object_pairs_hook=_config_object_no_duplicates)
            except (UnicodeError, ValueError):
                raise CredentialsError("credentials-invalid") from None
            meta = _validate_sidecar_v2_row(
                row, now=(wall if check_expiry else None),
                ttl_seconds=config["ttl_seconds"])
            if (meta["role"] != config["role"]
                    or meta["role_arn"] != _role_arn_for(config["role"])
                    or meta["purpose"] != expected_purpose):
                raise CredentialsError("credentials-invalid")
            if purpose == "slot":
                if operation_id is not None or slot_sha256 is not None:
                    raise CredentialsError("credentials-invalid")
            else:
                if operation_id is not None \
                        and meta["operation_id"] != operation_id:
                    raise CredentialsError("credentials-invalid")
                if slot_sha256 is not None \
                        and meta["slot_sha256"] != slot_sha256:
                    raise CredentialsError("credentials-invalid")
            ini_raw = _read_regular_relative(
                dir_fd, parent, ini_name, expected_uid=owner_uid,
                expected_gid=owner_gid)
            values = _read_ini_terna_from_raw(ini_raw)
            if values["access_key_id"] != meta["access_key_id"] \
                    or hashlib.sha256(ini_raw).hexdigest() != meta["generation"]:
                last_invalid = CredentialsError("credentials-invalid")
                continue
            if values["region"] != config["region"]:
                raise CredentialsError("credentials-invalid")
            return {"role": config["role"],
                    "role_arn": meta["role_arn"],
                    "credentials_file": str(cred_file),
                    "access_key_id": values["access_key_id"],
                    "secret_access_key": values["secret_access_key"],
                    "session_token": values["session_token"],
                    "region": values["region"],
                    "generation": meta["generation"],
                    "expires_at": meta["expires_at"],
                    "purpose": meta["purpose"],
                    "operation_id": meta["operation_id"],
                    "slot_sha256": meta["slot_sha256"],
                    "session_name": meta["session_name"],
                    "source": "sts-broker"}
        raise last_invalid or CredentialsError("credentials-invalid")
    finally:
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _report_cleanup_failure(error_sink, operation, path, exc):
    event = {
        "event": "credentials-cleanup-failed",
        "operation": operation,
        "path": str(path),
        "error": getattr(exc, "code", None) or type(exc).__name__,
    }
    if error_sink is not None:
        try:
            error_sink(event)
            return
        except Exception:
            pass
    try:
        sys.stderr.write(
            json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n")
    except Exception:
        pass


def _validate_target_directory(parent, owner_uid, owner_gid):
    try:
        info = os.lstat(parent)
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise CredentialsError("credentials-custody-invalid")
    if os.name == "posix":
        if (stat.S_IMODE(info.st_mode) != 0o700
                or info.st_uid != owner_uid
                or (owner_gid is not None and info.st_gid != owner_gid)):
            raise CredentialsError("credentials-custody-invalid")


def _unlink_relative(dir_fd, parent, name, *, operation, error_sink=None,
                     path_for_log=None):
    missing_ok = True
    try:
        if dir_fd is not None:
            os.unlink(name, dir_fd=dir_fd)
        else:
            os.unlink(str(Path(parent) / name))
        return True
    except FileNotFoundError:
        return missing_ok
    except OSError as exc:
        _report_cleanup_failure(
            error_sink, operation,
            path_for_log or str(Path(parent) / name), exc)
        return False


def _fsync_directory_fd(dir_fd, parent, *, required=False, error_sink=None,
                        operation="fsync-directory", path_for_log=None):
    if dir_fd is None:
        return True
    try:
        os.fsync(dir_fd)
        return True
    except OSError as exc:
        if required:
            # Mandatory durability barrier: never downgrade a failed
            # anchored-directory fsync to success/fallback. Callers must
            # abort before STS (ledger pending) or revoke the pair.
            raise CredentialsError("credentials-write-failed") from None
        _report_cleanup_failure(
            error_sink, operation, path_for_log or str(parent), exc)
        return False


def _check_legacy_temp(dir_fd, parent, name, *, owner_uid, owner_gid,
                       fail_on_foreign_temp=False, error_sink=None):
    legacy = "." + name + ".new"
    legacy = _relative_name(legacy)
    try:
        info = _stat_relative(dir_fd, parent, legacy)
    except FileNotFoundError:
        return
    except OSError:
        raise CredentialsError("credentials-temp-unsafe") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise CredentialsError("credentials-temp-unsafe")
    if os.name == "posix" and (
            stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != owner_uid
            or (owner_gid is not None and info.st_gid != owner_gid)):
        raise CredentialsError("credentials-temp-unsafe")
    if fail_on_foreign_temp:
        raise CredentialsError("credentials-temp-exists")
    if not _unlink_relative(
            dir_fd, parent, legacy, operation="remove-stale-temp",
            error_sink=error_sink):
        raise CredentialsError("credentials-temp-unsafe")


def _create_owned_staged_file(dir_fd, parent, data, *, owner_uid, owner_gid,
                              error_sink=None, operation="stage-managed-file"):
    name = ".bakata-stage-" + secrets.token_hex(16)
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = _open_relative(dir_fd, parent, name, flags, 0o600)
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    created = True
    try:
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            if os.name == "posix":
                gid = owner_gid
                if gid is None:
                    gid = os.fstat(stream.fileno()).st_gid
                os.fchown(stream.fileno(), owner_uid, gid)
                os.fchmod(stream.fileno(), 0o600)
            info = os.fstat(stream.fileno())
            _validate_custody_info(
                info, expected_uid=(owner_uid if os.name == "posix" else None),
                expected_gid=(owner_gid if os.name == "posix" else None),
                require_mode=(os.name == "posix"))
            if os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o600:
                raise CredentialsError("credentials-custody-invalid")
            os.fsync(stream.fileno())
            inode = (getattr(info, "st_ino", None),
                     getattr(info, "st_dev", None))
            return {"name": name, "inode": inode,
                    "digest": hashlib.sha256(data).hexdigest()}
    except CredentialsError:
        if created:
            _unlink_relative(dir_fd, parent, name, operation=operation,
                             error_sink=error_sink)
        raise
    except OSError:
        if created:
            _unlink_relative(dir_fd, parent, name, operation=operation,
                             error_sink=error_sink)
        raise CredentialsError("credentials-write-failed") from None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _replace_relative(src_fd, src_parent, src_name, dst_fd, dst_parent,
                      dst_name):
    try:
        if src_fd is not None and dst_fd is not None:
            os.replace(src_name, dst_name, src_dir_fd=src_fd,
                       dst_dir_fd=dst_fd)
        else:
            os.replace(str(Path(src_parent) / src_name),
                       str(Path(dst_parent) / dst_name))
    except OSError:
        raise CredentialsError("credentials-write-failed") from None


def _verify_published_relative(dir_fd, parent, name, *, staged,
                               owner_uid, owner_gid):
    try:
        pre = _stat_relative(dir_fd, parent, name)
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
        raise CredentialsError("credentials-write-failed")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        fd = _open_relative(dir_fd, parent, name, flags)
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    try:
        info = os.fstat(fd)
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or (getattr(info, "st_ino", None),
                    getattr(info, "st_dev", None)) != staged["inode"]):
            raise CredentialsError("credentials-write-failed")
        _validate_custody_info(
            info, expected_uid=(owner_uid if os.name == "posix" else None),
            expected_gid=(owner_gid if os.name == "posix" else None),
            require_mode=(os.name == "posix"))
        raw = b""
        while len(raw) <= MAX_SIGNER_BYTES:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            raw += chunk
        if hashlib.sha256(raw).hexdigest() != staged["digest"]:
            raise CredentialsError("credentials-write-failed")
    except OSError:
        raise CredentialsError("credentials-write-failed") from None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _atomic_write_owned(path, data, fsync_dir, *, owner_uid, owner_gid=None,
                        fail_on_foreign_temp=False, expected_uid=None,
                        error_sink=None):
    path = Path(path)
    parent = path.parent
    name = _relative_name(path.name)
    owner_gid = owner_gid if owner_gid is not None else (
        _expected_gid_for({"owner_gid": None}, owner_uid))
    dir_fd = _open_anchored_directory(
        parent, expected_uid=(expected_uid if expected_uid is not None
                              else owner_uid),
        expected_gid=owner_gid,
        code="credentials-custody-invalid",
        missing_code="credentials-write-failed")
    staged = None
    try:
        _check_legacy_temp(
            dir_fd, parent, name, owner_uid=owner_uid, owner_gid=owner_gid,
            fail_on_foreign_temp=fail_on_foreign_temp, error_sink=error_sink)
        staged = _create_owned_staged_file(
            dir_fd, parent, data, owner_uid=owner_uid, owner_gid=owner_gid,
            error_sink=error_sink)
        _replace_relative(
            dir_fd, parent, staged["name"], dir_fd, parent, name)
        staged["name"] = None
        _verify_published_relative(
            dir_fd, parent, name, staged=staged, owner_uid=owner_uid,
            owner_gid=owner_gid)
        _fsync_directory_fd(dir_fd, parent, required=True)
    except BaseException as exc:
        if staged is not None and staged.get("name"):
            _unlink_relative(dir_fd, parent, staged["name"],
                             operation="cleanup-staged-file",
                             error_sink=error_sink)
        if isinstance(exc, CredentialsError):
            raise
        if isinstance(exc, OSError):
            raise CredentialsError("credentials-write-failed") from None
        raise
    finally:
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _fd_mount_id(fd):
    """Linux mount ID for an anchored directory descriptor (binds differ)."""
    if fd is None or os.name != "posix":
        return None
    try:
        with open("/proc/self/fdinfo/%d" % fd, "r",
                  encoding="ascii", errors="replace") as stream:
            for line in stream:
                if line.startswith("mnt_id:"):
                    return int(line.split(":", 1)[1].strip())
    except (OSError, ValueError):
        return None
    return None


def _same_mount_fds(fd_a, fd_b):
    """True only when both descriptors are on the same verifiable mount.

    ALTA 5 (ronda 3): on POSIX/Linux the mount ID must be verifiable on
    BOTH descriptors; never fall back to st_dev (two bind mounts share it).
    A missing mount ID on either/both fails closed. Only the Windows path
    mode (no directory descriptors) accepts both descriptors absent.
    """
    if fd_a is None or fd_b is None:
        return fd_a is None and fd_b is None
    mount_a = _fd_mount_id(fd_a)
    mount_b = _fd_mount_id(fd_b)
    return (mount_a is not None and mount_b is not None
            and mount_a == mount_b)


BROKER_STAGING_DIRNAME = ".bakata-broker-staging"


class StagingMount:
    """Descriptor-anchored target+staging pair held across preflight/commit.

    ALTA 5 (ronda 3): the broker opens the validated destination directory
    and its staging entry RELATIVE to that descriptor once and keeps both
    descriptors until commit/cleanup. Writers never reopen either directory
    by path; if path/staging correspondence is lost the mount fails closed.
    """

    def __init__(self, target_parent, staging_dir, target_fd, stage_fd,
                 *, target_identity=None, stage_identity=None):
        self.target_parent = Path(target_parent)
        self.staging_dir = Path(staging_dir)
        self.target_fd = target_fd
        self.stage_fd = stage_fd
        self.staging_name = self.staging_dir.name
        self.target_identity = target_identity
        self.stage_identity = stage_identity
        self.closed = False

    def verify_correspondence(self):
        if self.closed:
            raise CredentialsError("staging-mount-mismatch")
        if os.name == "posix":
            if not _same_mount_fds(self.target_fd, self.stage_fd):
                raise CredentialsError("staging-mount-mismatch")
            try:
                tinfo = os.fstat(self.target_fd)
                sinfo = os.fstat(self.stage_fd)
                pinfo = os.lstat(self.target_parent)
                sentry = _stat_relative(
                    self.target_fd, self.target_parent, self.staging_name)
            except OSError:
                raise CredentialsError("staging-mount-mismatch") from None
            if (stat.S_ISLNK(pinfo.st_mode)
                    or not stat.S_ISDIR(pinfo.st_mode)
                    or (pinfo.st_ino, pinfo.st_dev)
                    != (self.target_identity[0], self.target_identity[1])
                    or (tinfo.st_ino, tinfo.st_dev)
                    != (self.target_identity[0], self.target_identity[1])
                    or (sinfo.st_ino, sinfo.st_dev)
                    != (self.stage_identity[0], self.stage_identity[1])
                    or stat.S_ISLNK(sentry.st_mode)
                    or not stat.S_ISDIR(sentry.st_mode)
                    or (sentry.st_ino, sentry.st_dev)
                    != (self.stage_identity[0], self.stage_identity[1])):
                raise CredentialsError("staging-mount-mismatch")
        else:
            for path, identity in (
                    (self.target_parent, self.target_identity),
                    (self.staging_dir, self.stage_identity)):
                try:
                    info = os.lstat(path)
                except OSError:
                    raise CredentialsError("staging-mount-mismatch") from None
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                    raise CredentialsError("staging-mount-mismatch")
                if identity is not None and (
                        getattr(info, "st_ino", None),
                        getattr(info, "st_dev", None)) != identity:
                    raise CredentialsError("staging-mount-mismatch")
        return True

    def close(self):
        if self.closed:
            return
        self.closed = True
        for fd in (self.stage_fd, self.target_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def open_staging_mount(target_parent, staging_dir, *, expected_uid=0,
                       expected_gid=None, target_uid=None, target_gid=None,
                       create_missing=True):
    """Open and validate target + staging relative to the target descriptor."""
    target_parent = Path(target_parent)
    staging_dir = Path(staging_dir)
    if staging_dir.parent != target_parent \
            or staging_dir.name != BROKER_STAGING_DIRNAME:
        raise CredentialsError("staging-mount-mismatch")
    if os.name != "posix":
        try:
            info = os.lstat(target_parent)
        except OSError:
            raise CredentialsError("credentials-custody-invalid") from None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise CredentialsError("credentials-custody-invalid")
        try:
            staging_dir.mkdir(mode=0o700, exist_ok=True)
            sinfo = os.lstat(staging_dir)
        except OSError:
            raise CredentialsError("credentials-custody-invalid") from None
        if stat.S_ISLNK(sinfo.st_mode) or not stat.S_ISDIR(sinfo.st_mode):
            raise CredentialsError("credentials-custody-invalid")
        return StagingMount(
            target_parent, staging_dir, None, None,
            target_identity=(getattr(info, "st_ino", None),
                             getattr(info, "st_dev", None)),
            stage_identity=(getattr(sinfo, "st_ino", None),
                            getattr(sinfo, "st_dev", None)))

    target_fd = None
    stage_fd = None
    try:
        target_fd = _open_anchored_directory(
            target_parent,
            expected_uid=(target_uid if os.name == "posix" else None),
            expected_gid=(target_gid if os.name == "posix" else None),
            expected_mode=0o700, code="credentials-custody-invalid",
            missing_code="credentials-custody-invalid")
        if create_missing:
            try:
                os.mkdir(staging_dir.name, 0o700, dir_fd=target_fd)
            except FileExistsError:
                pass
            except OSError:
                raise CredentialsError("credentials-custody-invalid") from None
        flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                 | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_CLOEXEC", 0))
        try:
            stage_fd = os.open(staging_dir.name, flags, dir_fd=target_fd)
        except OSError:
            raise CredentialsError("credentials-custody-invalid") from None
        sinfo = os.fstat(stage_fd)
        tinfo = os.fstat(target_fd)
        if stat.S_ISLNK(sinfo.st_mode) or not stat.S_ISDIR(sinfo.st_mode):
            raise CredentialsError("credentials-custody-invalid")
        if stat.S_IMODE(sinfo.st_mode) != 0o700:
            raise CredentialsError("credentials-custody-invalid")
        if expected_uid is not None and sinfo.st_uid != expected_uid:
            raise CredentialsError("credentials-custody-invalid")
        if expected_gid is not None and sinfo.st_gid != expected_gid:
            raise CredentialsError("credentials-custody-invalid")
        if not _same_mount_fds(target_fd, stage_fd):
            raise CredentialsError("staging-mount-mismatch")
        mount = StagingMount(
            target_parent, staging_dir, target_fd, stage_fd,
            target_identity=(tinfo.st_ino, tinfo.st_dev),
            stage_identity=(sinfo.st_ino, sinfo.st_dev))
        mount.verify_correspondence()
        target_fd = stage_fd = None
        return mount
    except BaseException:
        for fd in (stage_fd, target_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        raise


def ensure_broker_staging_root(target_parent, *, expected_uid=0,
                               expected_gid=None):
    """Create/validate a root-owned 0700 staging root INSIDE the target mount.

    The directory lives under the destination directory itself so a
    ``rename`` from staging to the managed target never crosses a systemd
    ReadWritePaths bind-mount boundary (which can share ``st_dev`` yet fail
    with EXDEV). Custody is validated by an anchored descriptor.
    """
    target_parent = Path(target_parent)
    staging = target_parent / BROKER_STAGING_DIRNAME
    try:
        os.mkdir(staging, 0o700)
    except FileExistsError:
        pass
    except OSError:
        raise CredentialsError("credentials-custody-invalid") from None
    try:
        fd = _open_anchored_directory(
            staging, expected_uid=(expected_uid if os.name == "posix" else None),
            expected_gid=(expected_gid if os.name == "posix" else None),
            expected_mode=0o700, code="credentials-custody-invalid",
            missing_code="credentials-custody-invalid")
    except CredentialsError:
        raise
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    return staging


def validate_staging_mount(target_parent, staging_dir, *,
                           expected_uid=0, expected_gid=None,
                           target_uid=None, target_gid=None):
    """Pre-emission check: staging root custody + same mount as target.

    Raises ``staging-mount-mismatch`` when the anchored descriptors are on
    different mounts or a mount ID is unavailable, before any STS emission.
    """
    mount = open_staging_mount(
        target_parent, staging_dir, expected_uid=expected_uid,
        expected_gid=expected_gid, target_uid=target_uid,
        target_gid=target_gid, create_missing=False)
    try:
        mount.verify_correspondence()
    finally:
        mount.close()
    return True


def _read_fd_bytes(fd, limit=MAX_SIGNER_BYTES):
    chunks = []
    total = 0
    while total <= limit:
        chunk = os.read(fd, 8192)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def _verify_identity_relative(dir_fd, parent, name, staged, *, owner_uid,
                              owner_gid, code="credentials-write-failed",
                              check_inode=True):
    """Verify a target/backup name by descriptor against staged identity."""
    name = _relative_name(name)
    try:
        pre = _stat_relative(dir_fd, parent, name)
    except OSError:
        raise CredentialsError(code) from None
    if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
        raise CredentialsError(code)
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        fd = _open_relative(dir_fd, parent, name, flags)
    except OSError:
        raise CredentialsError(code) from None
    try:
        info = os.fstat(fd)
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or (check_inode and (
                    (getattr(info, "st_ino", None),
                     getattr(info, "st_dev", None)) != staged["inode"]))):
            raise CredentialsError(code)
        _validate_custody_info(
            info,
            expected_uid=(owner_uid if os.name == "posix" else None),
            expected_gid=(owner_gid if os.name == "posix" else None),
            require_mode=(os.name == "posix"))
        raw = _read_fd_bytes(fd)
        if hashlib.sha256(raw).hexdigest() != staged["digest"]:
            raise CredentialsError(code)
        return info
    except OSError:
        raise CredentialsError(code) from None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _snapshot_previous_pair(target_fd, parent, stage_fd, stage_parent, names,
                            *, owner_uid, owner_gid, error_sink):
    """Preserve existing A (if any) in staging before the first B rename.

    The backup is descriptor-anchored (hardlink in the same mount, verified
    by inode/digest; copy fallback only if hardlink is unavailable). It lets
    partial B publication restore A only when A itself verifies.
    """
    backups = {}
    for name in names:
        try:
            pre = _stat_relative(target_fd, parent, name)
        except FileNotFoundError:
            continue
        except OSError:
            raise CredentialsError("credentials-write-failed") from None
        if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
            continue
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_BINARY", 0))
        try:
            fd = _open_relative(target_fd, parent, name, flags)
        except OSError:
            raise CredentialsError("credentials-write-failed") from None
        try:
            info = os.fstat(fd)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                continue
            try:
                _validate_custody_info(
                    info,
                    expected_uid=(owner_uid if os.name == "posix" else None),
                    expected_gid=(owner_gid if os.name == "posix" else None),
                    require_mode=(os.name == "posix"))
            except CredentialsError:
                continue
            raw = _read_fd_bytes(fd)
            digest = hashlib.sha256(raw).hexdigest()
        except OSError:
            raise CredentialsError("credentials-write-failed") from None
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        backup_name = ".bakata-backup-" + secrets.token_hex(16)
        created = None
        if target_fd is not None and stage_fd is not None:
            try:
                os.link(name, backup_name, src_dir_fd=target_fd,
                        dst_dir_fd=stage_fd, follow_symlinks=False)
            except OSError:
                created = _create_owned_staged_file(
                    stage_fd, stage_parent, raw, owner_uid=owner_uid,
                    owner_gid=owner_gid, error_sink=error_sink,
                    operation="backup-previous")
                backup_name = created["name"]
        else:
            created = _create_owned_staged_file(
                stage_fd, stage_parent, raw, owner_uid=owner_uid,
                owner_gid=owner_gid, error_sink=error_sink,
                operation="backup-previous")
            backup_name = created["name"]
        if created is not None:
            desc = {"name": backup_name, "inode": created["inode"],
                    "digest": digest}
        else:
            desc = {"name": backup_name, "inode": None, "digest": digest}
        # Verify backup by descriptor and obtain its exact inode identity.
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_BINARY", 0))
        try:
            if stage_fd is None:
                bfd = os.open(str(Path(stage_parent) / backup_name), flags)
            else:
                bfd = os.open(backup_name, flags, dir_fd=stage_fd)
        except OSError:
            raise CredentialsError("credentials-write-failed") from None
        try:
            binfo = os.fstat(bfd)
            if not stat.S_ISREG(binfo.st_mode):
                raise CredentialsError("credentials-write-failed")
            braw = _read_fd_bytes(bfd)
            if hashlib.sha256(braw).hexdigest() != digest:
                _unlink_relative(
                    stage_fd, stage_parent, backup_name,
                    operation="cleanup-backup", error_sink=error_sink)
                raise CredentialsError("credentials-write-failed")
            desc["inode"] = (getattr(binfo, "st_ino", None),
                             getattr(binfo, "st_dev", None))
        except OSError:
            raise CredentialsError("credentials-write-failed") from None
        finally:
            try:
                os.close(bfd)
            except OSError:
                pass
        backups[name] = desc
    return backups


# BROKER-D7/D8/D9 (pendiente Sol MAX): split slot/operation managed files,
# broker-owned publication (no secrets over socket) and generation-bound
# cleanup attributable to the publication owner under one exclusion.
class PreparedManagedPair:
    """Two-phase broker publication with verified previous-generation backup.

    Phase 1 (``prepare_managed_pair_v2``): preserve A by descriptor, create
    and fsync B's sidecar+INI temporaries in the held staging descriptor and
    return this object. The broker then runs its pre-first-rename barrier.
    Phase 2 (``publish``): sidecar rename, verify by descriptor, INI rename
    (commit), verify by descriptor, fsync target directory. On failure the
    installed names are identified by descriptor: A is restored only when its
    verified backup and the target correspondence allow it; otherwise only
    the generation this object installed is retired. A mixed pair is left
    unusable (readers fail closed), never silently deleted.
    """

    def __init__(self, *, credentials_file, parent, ini_name, meta_name,
                 ini_bytes, sidecar_bytes, owner_uid, owner_gid,
                 target_fd, stage_fd, stage_parent, owns_fds, mount,
                 staged_ini, staged_meta, backups, error_sink):
        self.credentials_file = Path(credentials_file)
        self.parent = Path(parent)
        self.ini_name = ini_name
        self.meta_name = meta_name
        self.ini_bytes = ini_bytes
        self.sidecar_bytes = sidecar_bytes
        self.owner_uid = owner_uid
        self.owner_gid = owner_gid
        self.target_fd = target_fd
        self.stage_fd = stage_fd
        self.stage_parent = Path(stage_parent)
        self._owns_fds = list(owns_fds)
        self.mount = mount
        self.staged_ini = staged_ini
        self.staged_meta = staged_meta
        self.backups = backups
        self.error_sink = error_sink
        self.published_meta = False
        self.published_ini = False
        self.finished = False

    def _verify_target(self, name, staged):
        return _verify_identity_relative(
            self.target_fd, self.parent, name, staged,
            owner_uid=self.owner_uid, owner_gid=self.owner_gid)

    def _verify_backup(self, backup):
        if backup is None or not backup.get("name"):
            return False
        try:
            _verify_identity_relative(
                self.stage_fd, self.stage_parent, backup["name"], backup,
                owner_uid=self.owner_uid, owner_gid=self.owner_gid)
            return True
        except CredentialsError:
            return False

    def _target_is_staged(self, name, staged):
        try:
            self._verify_target(name, staged)
            return True
        except CredentialsError:
            return False

    def _restore_backup(self, target_name, backup):
        if not self._verify_backup(backup):
            return False
        try:
            _replace_relative(
                self.stage_fd, self.stage_parent, backup["name"],
                self.target_fd, self.parent, target_name)
            backup["name"] = None
            _verify_identity_relative(
                self.target_fd, self.parent, target_name, backup,
                owner_uid=self.owner_uid, owner_gid=self.owner_gid)
            return True
        except CredentialsError:
            _report_cleanup_failure(
                self.error_sink, "restore-previous-" + target_name,
                self.parent / target_name,
                CredentialsError("credentials-write-failed"))
            return False

    def _retire_own(self, target_name, staged):
        if not self._target_is_staged(target_name, staged):
            return False
        ok = _unlink_relative(
            self.target_fd, self.parent, target_name,
            operation="revoke-managed-file", error_sink=self.error_sink,
            path_for_log=str(self.parent / target_name))
        return bool(ok)

    def _restore_or_retire_after_failure(self):
        """Decide rollback from descriptor identity of what B installed."""
        # Sidecar first, then INI: the pair is only A-coherent when both
        # restored; transient mismatches fail closed in readers.
        if self.published_ini:
            own_both = (self._target_is_staged(self.ini_name, self.staged_ini)
                        and self._target_is_staged(
                            self.meta_name, self.staged_meta))
            if not own_both:
                # A newer generation C (or foreign change) is present: never
                # remove it; leave any mixed state unusable.
                return False
            restored_meta = False
            restored_ini = False
            if self.backups.get(self.meta_name):
                restored_meta = self._restore_backup(
                    self.meta_name, self.backups[self.meta_name])
            else:
                restored_meta = self._retire_own(
                    self.meta_name, self.staged_meta)
            if self.backups.get(self.ini_name):
                restored_ini = self._restore_backup(
                    self.ini_name, self.backups[self.ini_name])
            else:
                restored_ini = self._retire_own(
                    self.ini_name, self.staged_ini)
            return bool(restored_meta and restored_ini)
        # Partial/not committed: INI was not renamed by us. Restore sidecar
        # A only when backup verifies and final INI still matches A backup.
        if self.published_meta:
            backup_meta = self.backups.get(self.meta_name)
            backup_ini = self.backups.get(self.ini_name)
            ini_ok = True
            if backup_ini is not None:
                try:
                    _verify_identity_relative(
                        self.target_fd, self.parent, self.ini_name, backup_ini,
                        owner_uid=self.owner_uid, owner_gid=self.owner_gid,
                        check_inode=False)
                except CredentialsError:
                    ini_ok = False
            if backup_meta is not None and ini_ok \
                    and self._verify_backup(backup_meta):
                self._restore_backup(self.meta_name, backup_meta)
                return True
            if not self.backups.get(self.meta_name):
                # No previous A sidecar: retire only B's own sidecar.
                self._retire_own(self.meta_name, self.staged_meta)
            # Otherwise A sidecar was lost/not restorable; leave the mixed
            # pair unusable rather than deleting an unverified generation.
            return False
        return True

    def _cleanup_staged_and_backups(self, *, operation_prefix="cleanup"):
        for staged, label in ((self.staged_meta, "cleanup-staged-sidecar"),
                              (self.staged_ini, "cleanup-staged-ini")):
            if staged is not None and staged.get("name"):
                _unlink_relative(
                    self.stage_fd, self.stage_parent, staged["name"],
                    operation=label, error_sink=self.error_sink)
                staged["name"] = None
        for backup in self.backups.values():
            if backup.get("name"):
                _unlink_relative(
                    self.stage_fd, self.stage_parent, backup["name"],
                    operation="cleanup-previous-backup",
                    error_sink=self.error_sink)
                backup["name"] = None

    def _fsync_after_failure(self):
        _fsync_directory_fd(
            self.target_fd, self.parent, required=False,
            error_sink=self.error_sink, operation="cleanup-fsync-directory",
            path_for_log=str(self.parent))

    def _close_owned(self):
        for fd in self._owns_fds:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._owns_fds = []
        self.finished = True

    def publish(self):
        if self.finished:
            raise CredentialsError("credentials-write-failed")
        try:
            if self.mount is not None:
                self.mount.verify_correspondence()
            _replace_relative(
                self.stage_fd, self.stage_parent, self.staged_meta["name"],
                self.target_fd, self.parent, self.meta_name)
            self.staged_meta["name"] = None
            self.published_meta = True
            _verify_published_relative(
                self.target_fd, self.parent, self.meta_name,
                staged=self.staged_meta, owner_uid=self.owner_uid,
                owner_gid=self.owner_gid)
            _replace_relative(
                self.stage_fd, self.stage_parent, self.staged_ini["name"],
                self.target_fd, self.parent, self.ini_name)
            self.staged_ini["name"] = None
            self.published_ini = True
            _verify_published_relative(
                self.target_fd, self.parent, self.ini_name,
                staged=self.staged_ini, owner_uid=self.owner_uid,
                owner_gid=self.owner_gid)
            _verify_published_relative(
                self.target_fd, self.parent, self.meta_name,
                staged=self.staged_meta, owner_uid=self.owner_uid,
                owner_gid=self.owner_gid)
            if self.mount is not None:
                self.mount.verify_correspondence()
            _fsync_directory_fd(self.target_fd, self.parent, required=True)
        except BaseException as exc:
            self._restore_or_retire_after_failure()
            self._fsync_after_failure()
            self._cleanup_staged_and_backups()
            self._close_owned()
            if isinstance(exc, CredentialsError):
                raise
            if isinstance(exc, OSError):
                raise CredentialsError("credentials-write-failed") from None
            raise

    def finalize(self):
        if self.finished:
            return
        self._cleanup_staged_and_backups()
        self._close_owned()

    def retire_own_after_finalize(self):
        """Retire only this publication's own generation (backups gone).

        Used after a post-commit delivery/final-barrier failure; checks both
        target descriptors still match B before unlinking anything, so a
        newer generation C is never removed.
        """
        if not (self._target_is_staged(self.ini_name, self.staged_ini)
                and self._target_is_staged(
                    self.meta_name, self.staged_meta)):
            return False
        ok_ini = self._retire_own(self.ini_name, self.staged_ini)
        ok_meta = self._retire_own(self.meta_name, self.staged_meta)
        self._fsync_after_failure()
        return bool(ok_ini and ok_meta)

    def abort(self):
        if self.finished:
            return
        self._cleanup_staged_and_backups()
        self._close_owned()

    def rollback_after_commit(self):
        """Undo B after a later ledger/final-barrier failure, retaining A."""
        if self.finished:
            return self.retire_own_after_finalize()
        try:
            result = self._restore_or_retire_after_failure()
        except Exception:
            result = False
        self._fsync_after_failure()
        self._cleanup_staged_and_backups()
        self._close_owned()
        return bool(result)


def prepare_managed_pair_v2(credentials_file, ini_bytes, sidecar_row, *,
                            owner_uid, owner_gid=None, fsync_dir=None,
                            staging_dir=None, expected_uid=None,
                            error_sink=None, staging_mount=None):
    """Prepare staged B while preserving A; publish only after the barrier."""
    del fsync_dir  # durability is anchored to descriptors, not path calls
    if type(ini_bytes) is not bytes or not 0 < len(ini_bytes) <= MAX_SIGNER_BYTES:
        raise CredentialsError("credentials-write-failed")
    _validate_sidecar_v2_row(sidecar_row)
    if sidecar_row["generation"] != hashlib.sha256(ini_bytes).hexdigest():
        raise CredentialsError("credentials-write-failed")
    sidecar_bytes = json.dumps(
        sidecar_row, sort_keys=True, separators=(",", ":")).encode("utf-8")
    credentials_file = Path(credentials_file)
    parent = credentials_file.parent
    ini_name = _relative_name(credentials_file.name)
    meta_name = credentials_file.name + ".metadata.json"
    owner_gid = owner_gid if owner_gid is not None else (
        _expected_gid_for({"owner_gid": None}, owner_uid))
    owns_fds = []
    mount = staging_mount
    backups = {}
    staged_meta = staged_ini = None
    target_fd = stage_fd = None
    stage_parent = parent
    try:
        if mount is not None:
            if mount.target_parent != parent:
                raise CredentialsError("staging-mount-mismatch")
            mount.verify_correspondence()
            target_fd = mount.target_fd
            stage_fd = mount.stage_fd
            stage_parent = mount.staging_dir
        else:
            target_fd = _open_anchored_directory(
                parent, expected_uid=owner_uid, expected_gid=owner_gid,
                code="credentials-custody-invalid",
                missing_code="credentials-write-failed")
            if target_fd is not None:
                owns_fds.append(target_fd)
            if staging_dir is None:
                stage_parent = parent
                stage_fd = target_fd
            else:
                stage_parent = Path(staging_dir)
                if stage_parent == parent:
                    stage_fd = target_fd
                else:
                    stage_fd = _open_anchored_directory(
                        stage_parent,
                        expected_uid=(expected_uid if os.name == "posix"
                                      else None),
                        expected_gid=None,
                        code="credentials-write-failed",
                        missing_code="credentials-write-failed")
                    if stage_fd is not None:
                        owns_fds.append(stage_fd)
                if not _same_mount_fds(target_fd, stage_fd):
                    raise CredentialsError("staging-mount-mismatch")
        _check_legacy_temp(
            target_fd, parent, ini_name, owner_uid=owner_uid,
            owner_gid=owner_gid, error_sink=error_sink)
        _check_legacy_temp(
            target_fd, parent, meta_name, owner_uid=owner_uid,
            owner_gid=owner_gid, error_sink=error_sink)
        backups = _snapshot_previous_pair(
            target_fd, parent, stage_fd, stage_parent,
            (meta_name, ini_name), owner_uid=owner_uid, owner_gid=owner_gid,
            error_sink=error_sink)
        staged_meta = _create_owned_staged_file(
            stage_fd, stage_parent, sidecar_bytes, owner_uid=owner_uid,
            owner_gid=owner_gid, error_sink=error_sink)
        staged_ini = _create_owned_staged_file(
            stage_fd, stage_parent, ini_bytes, owner_uid=owner_uid,
            owner_gid=owner_gid, error_sink=error_sink)
        return PreparedManagedPair(
            credentials_file=credentials_file, parent=parent,
            ini_name=ini_name, meta_name=meta_name, ini_bytes=ini_bytes,
            sidecar_bytes=sidecar_bytes, owner_uid=owner_uid,
            owner_gid=owner_gid, target_fd=target_fd, stage_fd=stage_fd,
            stage_parent=stage_parent, owns_fds=owns_fds, mount=mount,
            staged_ini=staged_ini, staged_meta=staged_meta,
            backups=backups, error_sink=error_sink)
    except BaseException:
        # Best-effort cleanup of this preparation's own temporaries/backups
        # if staging failed before returning the PreparedManagedPair.
        for staged in (staged_meta, staged_ini):
            if staged is not None and staged.get("name"):
                try:
                    _unlink_relative(
                        stage_fd, stage_parent, staged["name"],
                        operation="cleanup-staged-file",
                        error_sink=error_sink)
                except Exception:
                    pass
        for backup in (backups or {}).values():
            if backup is not None and backup.get("name"):
                try:
                    _unlink_relative(
                        stage_fd, stage_parent, backup["name"],
                        operation="cleanup-previous-backup",
                        error_sink=error_sink)
                except Exception:
                    pass
        for fd in owns_fds:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        raise


def write_managed_pair_v2(credentials_file, ini_bytes, sidecar_row, *,
                          owner_uid, owner_gid=None, fsync_dir=None,
                          staging_dir=None, expected_uid=None,
                          error_sink=None, staging_mount=None):
    """Deliver the broker-managed INI + v2 sidecar pair coherently.

    Wrapper around ``prepare_managed_pair_v2`` + ``publish`` + ``finalize``;
    the broker uses the split API to place its pre-first-rename barrier
    between preparation and publication and to rollback its own generation.
    """
    prepared = prepare_managed_pair_v2(
        credentials_file, ini_bytes, sidecar_row, owner_uid=owner_uid,
        owner_gid=owner_gid, fsync_dir=fsync_dir, staging_dir=staging_dir,
        expected_uid=expected_uid, error_sink=error_sink,
        staging_mount=staging_mount)
    try:
        prepared.publish()
    except BaseException:
        # publish() already cleaned staged names/closed owned descriptors.
        raise
    prepared.finalize()


def revoke_managed_pair(credentials_file, *, fsync_dir=None,
                        expected_uid=None, expected_gid=None,
                        error_sink=None):
    """Revoke one managed pair anchored to its directory descriptor.

    Never follows symlinks when unlinking (dir_fd + unlink of the entry
    itself); reports any failure through ``error_sink`` instead of
    silently swallowing it.
    """
    credentials_file = Path(credentials_file)
    parent = credentials_file.parent
    ok = True
    try:
        dir_fd = _open_anchored_directory(
            parent, expected_uid=expected_uid, expected_gid=expected_gid,
            code="credentials-custody-invalid",
            missing_code="credentials-unavailable")
    except CredentialsError as exc:
        if exc.code != "credentials-unavailable":
            _report_cleanup_failure(
                error_sink, "open-directory", parent, exc)
            ok = False
        else:
            return True
    try:
        for name in (credentials_file.name,
                     credentials_file.name + ".metadata.json"):
            if not _unlink_relative(
                    dir_fd, parent, name, operation="revoke-managed-file",
                    error_sink=error_sink,
                    path_for_log=str(parent / name)):
                ok = False
        if not _fsync_directory_fd(
                dir_fd, parent, required=False, error_sink=error_sink,
                operation="revoke-fsync-directory",
                path_for_log=str(parent)):
            ok = False
    finally:
        if dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass
    return ok


def revoke_managed_pair_if_generation(credentials_file, generation, *,
                                      expected_uid=None, expected_gid=None,
                                      error_sink=None, dir_fd=None):
    """Retire the pair ONLY when it is verifiably the generation named.

    ALTA 5/3 (ronda 3): absence or an unreadable/malformed sidecar does not
    prove ownership of whatever may currently be installed; neither does a
    matching sidecar placement alone (INI bytes must digest to the same
    generation). The check and both unlinks run relative to one anchored
    directory descriptor under the caller's exclusion (broker lock); a
    foreign/newer generation C is left untouched.
    """
    credentials_file = Path(credentials_file)
    parent = credentials_file.parent
    ini_name = _relative_name(credentials_file.name)
    meta_name = ini_name + ".metadata.json"
    owned_fd = False
    if dir_fd is None:
        try:
            dir_fd = _open_anchored_directory(
                parent, expected_uid=expected_uid, expected_gid=expected_gid,
                code="credentials-custody-invalid",
                missing_code="credentials-unavailable")
        except CredentialsError as exc:
            if exc.code != "credentials-unavailable":
                _report_cleanup_failure(
                    error_sink, "open-directory", parent, exc)
            return False
        owned_fd = True
    try:
        # Sidecar must be present, custody-valid JSON and name generation.
        try:
            raw_meta = _read_regular_relative(
                dir_fd, parent, meta_name, expected_uid=expected_uid,
                expected_gid=expected_gid)
        except CredentialsError as exc:
            if exc.code != "credentials-unavailable":
                _report_cleanup_failure(
                    error_sink, "read-sidecar", parent / meta_name, exc)
            return False
        try:
            row = json.loads(
                raw_meta.decode("utf-8"),
                object_pairs_hook=_config_object_no_duplicates)
            meta = _validate_sidecar_v2_row(row)
        except (UnicodeError, ValueError, CredentialsError):
            _report_cleanup_failure(
                error_sink, "validate-sidecar", parent / meta_name,
                CredentialsError("credentials-invalid"))
            return False
        if meta["generation"] != generation:
            return False
        # INI must also be present, custody-valid and digest exactly to
        # generation; otherwise we cannot prove this pair is ours.
        try:
            raw_ini = _read_regular_relative(
                dir_fd, parent, ini_name, expected_uid=expected_uid,
                expected_gid=expected_gid)
            values = _read_ini_terna_from_raw(raw_ini)
        except CredentialsError as exc:
            _report_cleanup_failure(
                error_sink, "read-managed-ini", parent / ini_name, exc)
            return False
        if (values["access_key_id"] != meta["access_key_id"]
                or hashlib.sha256(raw_ini).hexdigest() != generation):
            return False
        ok = True
        for name in (meta_name, ini_name):
            if not _unlink_relative(
                    dir_fd, parent, name, operation="revoke-managed-file",
                    error_sink=error_sink,
                    path_for_log=str(parent / name)):
                ok = False
        if not _fsync_directory_fd(
                dir_fd, parent, required=False, error_sink=error_sink,
                operation="revoke-fsync-directory",
                path_for_log=str(parent)):
            ok = False
        return ok
    finally:
        if owned_fd and dir_fd is not None:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def load_signer_credentials_in_memory(config_or_path, *, role=None, now=None,
                                      clock=None, runner=None,
                                      timeout=SIGNER_TIMEOUT_SECONDS,
                                      expected_uid=0, config_custody=None,
                                      remaining=None, deadline=None,
                                      monotonic=None):
    """Run the exclusive broker emission signer; return its terna in memory.

    BROKER-D12/D13/D17 (D-12 cerrado por indicación Sol High; D-13/D-17
    pendiente Sol MAX): only the broker-exclusive descriptor
    ``bakata-host-agent-broker-base-signer-v1`` is accepted (fixed helper,
    exact emitter role/anchor/profile/region and broker PKI paths under
    root custody). Legacy service v1 labels poller|executor and free-text
    profile/role descriptors are rejected; the base session lives only in
    broker memory and is never written as a service-readable file.
    """
    if config_custody is not None and expected_uid == 0 \
            and type(config_custody) in (tuple, list) \
            and len(config_custody) >= 1 \
            and type(config_custody[0]) is int:
        expected_uid = config_custody[0]
    if isinstance(config_or_path, (str, Path)):
        config = load_broker_base_signer_config(
            config_or_path, expected_uid=expected_uid)
    else:
        config = validate_broker_base_signer_config(config_or_path)
    if config.get("schema") != BROKER_BASE_SIGNER_SCHEMA:
        raise CredentialsError("invalid-provisioned-config")
    if role is not None and role != BROKER_EMITTER_ROLE:
        raise CredentialsError("invalid-provisioned-config")
    # Reject an unprovisioned descriptor before touching the PKI or helper.
    argv = _argv(config)
    validate_broker_pki_custody(config, expected_uid=expected_uid)
    runner = runner or _default_runner
    now_injected = now is not None
    wall = now or dt.datetime.now(dt.timezone.utc)
    if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
        raise CredentialsError("invalid-provisioned-config")
    wall = wall.astimezone(dt.timezone.utc)
    if not Path(argv[0]).is_file():
        raise CredentialsError("signer-unavailable")
    # ALTA 2: compute the remaining budget AFTER validating config/custody
    # and argv, immediately before launching; never use a 0.1 s floor.
    effective_timeout = timeout
    if remaining is None and deadline is not None:
        import time as _time
        mono = monotonic or _time.monotonic
        remaining = lambda: deadline - mono()
    if remaining is not None:
        left = remaining() if callable(remaining) else remaining
        try:
            left = float(left)
        except (TypeError, ValueError):
            raise CredentialsError("invalid-provisioned-config") from None
        if left != left or left <= 0 or left == float("inf"):
            raise CredentialsError("request-deadline-exceeded")
        effective_timeout = min(effective_timeout, left)
    try:
        returncode, stdout, _stderr = runner(argv, effective_timeout)
    except Exception:
        raise CredentialsError("signer-unavailable") from None
    if returncode != 0:
        raise CredentialsError("signer-failed")
    # Sample the guarded broker clock AFTER the helper returns (latency of
    # the signer invocation must not invalidate a fresh 900 s terna).
    if clock is not None:
        sampled = clock()
        if not isinstance(sampled, dt.datetime) or sampled.tzinfo is None:
            raise CredentialsError("invalid-provisioned-config")
        wall = sampled.astimezone(dt.timezone.utc)
    elif not now_injected:
        wall = dt.datetime.now(dt.timezone.utc)
    access, secret, token, expiry = parse_signer_output(
        stdout, now=wall, ttl_seconds=config["ttl_seconds"],
        margin_seconds=config["refresh_margin_seconds"],
        skew_seconds=EXPIRY_SKEW_SECONDS)
    return {"role": config["role"], "access_key_id": access,
            "secret_access_key": secret, "session_token": token,
            "expires_at": expiry, "region": config["region"],
            "ttl_seconds": config["ttl_seconds"],
            "refresh_margin_seconds": config["refresh_margin_seconds"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("ensure", "revoke"):
        sub = commands.add_parser(name)
        sub.add_argument("--config", required=True)
        sub.add_argument("--role", default=None)
    args = parser.parse_args(argv)
    try:
        if args.command == "ensure":
            row = ensure(args.config, role=args.role)
        else:
            row = revoke(args.config)
    except CredentialsError as exc:
        print(json.dumps({"error": exc.code}, sort_keys=True))
        return 1
    print(json.dumps(row, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
