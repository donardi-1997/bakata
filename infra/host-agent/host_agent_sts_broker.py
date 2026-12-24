"""Root host-local STS broker for the Host Agent (interim design).

This service is the single holder of the Host Agent emission session
(the Roles Anywhere base session for ``BakataHostAgentBroker``), the
immutable service/UID/GID/operation table and the root-only anti-replay
ledger. Services talk to it over one root-owned AF_UNIX socket; identity
is derived only from ``SO_PEERCRED`` and must match a table row exactly.
The broker re-reads the slot with its own base session for ``operation``
requests, derives the exact session Policy for the service/operation
from the root-owned proposal, calls ``sts:AssumeRole`` exactly once with
``DurationSeconds=900`` and writes the narrowed terna atomically into the
service's managed 0600 file; the socket response carries metadata only.

This file is implemented offline against the interim design
``deepseek-broker-design.md``. Every deviation or design assumption left
for Sol MAX confirmation is marked ``BROKER-Dn``. It never calls AWS
unless explicitly started with provisioned root custody; tests inject
transport/client doubles and the module itself creates no IAM resource,
credential or host unit. Live enforcement is still A-2/A-5/A-12 gate.

Decision markers (all pending Sol MAX confirmation, interim implementation):
- BROKER-D1: host-local root broker + AF_UNIX socket + SO_PEERCRED TCB
  (root/stage on the same host remains inside the TCB, BROKER-D15).
- BROKER-D2: minimal capabilities CAP_CHOWN/CAP_DAC_OVERRIDE/CAP_FOWNER in
  the inert service template for delivery into service-owned 0700 dirs.
- BROKER-D3: one broker/socket serves poller, executor and stage. Only the
  root peer (0,0) may request release.stage and release.install.
- BROKER-D4: new base role BakataHostAgentBroker and destination trusts
  only-broker are proposal-only (`...-broker.proposed.json`, activation
  false); approved/proposed identity file untouched.
- BROKER-D5: ExternalId and PermissionsBoundary are NOT enforced by the
  default protocol/AssumeRole call (optional defence-in-depth proposal).
- BROKER-D6: slot.json is re-read with the broker base role for
  ``operation`` requests only; ``slot.read`` uses the fixed exact slot
  policy without a slot re-read (no pins exist to compare).
- BROKER-D7: broker-client config v1, split slot/operation files and
  sidecar v2 fields; response/sidecar purpose literals are ``slot-read``
  and ``operation`` (design example fixed ``operation``; slot literal
  chosen here for confirmation).
- BROKER-D8: response carries metadata only; broker writes the managed
  pair atomically with fchown; no secret over the socket.
- BROKER-D9: durable anti-replay/single-flight ledger, 120 s refresh
  margin, 905 s uncertain horizon. Idempotent metadata is returned when a
  fresh issued record's managed file is still intact and matching
  (design §6 last row / AC-18); if missing/mismatched it is rejected
  ``operation-already-issued``. Note: the 905 s uncertain horizon is
  longer than the envelope max window (900 s), so an ``operation`` can
  never still be in-window after its uncertain horizon; it fails closed
  as operation-expired and only ``slot.read`` can recover after horizon.
- BROKER-D10: ``slot.read`` has null operation/operation_id/pins; fixed
  slot policy/naming.
- BROKER-D11: socket 0666 in root 0755 dir, exact (uid,gid) SO_PEERCRED,
  rate limits configurable default 10 requests/min and 4 STS/min per UID,
  connection/read deadlines 3 s/2 s/5 s. The inert unit omits
  ``UnsetEnvironment=AWS_*`` so it cannot erase the explicit neutral AWS
  values (code neutralizes the process env again; marked in unit file).
- BROKER-D12 (cerrado por indicación Sol High; MAX confirma): the broker
  inherits the Roles Anywhere base-session SourceIdentity by design and
  never sends/overwrites SourceIdentity in a chained AssumeRole (if setting
  it were attempted the call fails explicitly); service/operation
  attribution uses the deterministic session name and fixed broker tags.
  Destination trusts omit aws:SourceAccount; the Roles Anywhere trust keeps
  its origin condition.
- BROKER-D13: base signer config/terna held by broker only and kept in
  memory (no base credentials file written by the broker path); service
  PKI/configs to be retired from service UIDs.
- BROKER-D14: legacy manual poll without config is only reachable with
  explicit ``--legacy-manual``; operator session module is out of the
  agent/broker path.
- BROKER-D15: threat model explicitly includes root/stage on the host in
  the TCB; exempting them requires an off-host broker/attestation.
- BROKER-D16: offline tests/evidence do not accredit A-2/A-5/A-12 live;
  no PROD/resource/unit activation here.
- BROKER-D17: migration config v1 -> broker-client v1; v1 signer helper
  seam kept only with explicit test/manual config_custody pin.
- BROKER-D18: operation window ``[not_before, claim_before]``, registry
  epoch re-read each operation, local 5 s monotonic clock guard; no
  external clock/CRL source added.
"""
import argparse
from collections import deque
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import select
import socket
import struct
import sys
import threading
import time

import host_agent_clock as clock_module
import host_agent_credentials as creds
import host_agent_envelope as envelope
import host_agent_iam as iam
import host_agent_install as install
import host_agent_identity as identity
import host_agent_session_policy as session_policy
import host_agent_slot as slot
import host_agent_target as host_target

BROKER_CONFIG_SCHEMA = "bakata-host-agent-sts-broker-config-v1"
BROKER_PROPOSAL_SCHEMA = "bakata-host-agent-broker-proposal-v1"
REQUEST_SCHEMA = "bakata-host-agent-sts-broker-request-v1"
RESPONSE_SCHEMA = "bakata-host-agent-sts-broker-response-v1"
REPLAY_SCHEMA = "bakata-host-agent-sts-broker-replay-v1"
HOST_ID = iam.HOST_ID
ACCOUNT = iam.ACCOUNT
REGION = iam.REGION
BUCKET = iam.BUCKET
PREFIX = iam.PREFIX
SLOT_ARN = iam.SLOT_ARN
POLLER_ROLE_ARN = iam.POLLER_ROLE_ARN
EXECUTOR_ROLE_ARN = iam.EXECUTOR_ROLE_ARN
BROKER_ROLE_ARN = creds.BROKER_EMITTER_ROLE_ARN
BROKER_ROLE_NAME = BROKER_ROLE_ARN.rsplit("/", 1)[1]
# Derived from the selected target (production: the former literals
# ``bakata-host-agent-broker-<host_id>`` for both CN and profile name).
BROKER_CN = host_target.TARGET.broker_cn()
BROKER_ANCHOR_PLACEHOLDER = "${HostAgentBrokerTrustAnchorArn}"
BROKER_PROFILE_NAME = host_target.TARGET.broker_profile()

MAX_FRAME_BYTES = 4096
MAX_AUDIT_LINE_BYTES = 8192
MAX_AUDIT_FILE_BYTES = 512 * 1024
MAX_AUDIT_EVENTS = 256
MAX_STATE_BYTES = 1024 * 1024
MAX_CONFIG_BYTES = 65536
DURATION_SECONDS = 900
TTL_SECONDS = 900
REFRESH_MARGIN_SECONDS = 120
UNCERTAIN_HORIZON_SECONDS = 905
EXPIRY_SKEW_SECONDS = 5
READ_DEADLINE_SECONDS = 3.0
# Broker-side absolute monotonic budget for one request (matches the
# end-to-end budget the client read deadline covers).
REQUEST_BUDGET_SECONDS = creds.BROKER_END_TO_END_BUDGET_SECONDS
RATE_WINDOW_SECONDS = 60.0
# ALTA 2/3 timing budgets share the credentials/constants:
# - signer timeout 30 s, SDK connect/read 5/10 s (S3 and STS one attempt)
# - client read timeout covers the full broker end-to-end budget
# - pending/uncertain retry horizon covers the last possible emission:
#   fresh attempt_at + STS call budget + 900 s + 5 s skew (920 s).
STS_RETRY_EXTRA_SECONDS = creds.STS_RETRY_EXTRA_SECONDS
PENDING_RETRY_SECONDS = DURATION_SECONDS + STS_RETRY_EXTRA_SECONDS
LEGACY_PREPARATION_BUDGET_SECONDS = (
    creds.SIGNER_TIMEOUT_SECONDS + creds.S3_REQUEST_BUDGET_SECONDS
    + creds.STS_REQUEST_BUDGET_SECONDS)
LEGACY_RETRY_SECONDS = (LEGACY_PREPARATION_BUDGET_SECONDS
                        + DURATION_SECONDS + EXPIRY_SKEW_SECONDS)
# BROKER-D9/D11 (pendiente Sol MAX): ledger retention/compaction policy and
# the defensible remote-emission bound are open design decisions. Records
# are kept (permanent operation_id binding), the broker fails closed if the
# bounded ledger would exceed MAX_STATE_BYTES, and no local-clock horizon
# releases an unreconciled pending/uncertain emission. Issuance capacity was
# extended so crossing 999 does not exhaust the deterministic session name
# (still <=64 STS chars).
# H-2 (bounded reconciliation of ``uncertain``/``pending`` records, see
# docs/a12-h2-uncertain-reconciliation.md). The local clock still never
# releases an unreconciled emission; it only delays a release that durable
# evidence already justifies.
# PENDING RATIFICATION (Sol MAX, BROKER-D9/D11): treating an explicit STS
# HTTP 429 / ``Throttling*`` rejection as ``not-emitted`` is a proposed
# design decision, NOT an established or ratified fact. Until MAX ratifies
# it, the release path is an implementation proposal; ``MAX_RECONCILE_RETRIES
# = 0`` disables it (see the doc, section 3). Everything else (503
# ``ServiceUnavailable``, ``RequestTimeTooSkewed``, 5xx, timeouts, malformed
# answers) is ambiguous and stays ``uncertain``. Evidence tags stored in the
# record:
EVIDENCE_NOT_EMITTED = "not-emitted"            # STS rejected explicitly
EVIDENCE_EMITTED_UNPUBLISHED = "emitted-unpublished"  # STS answered, no pair
EVIDENCE_UNKNOWN = "unknown"                    # timeout/5xx/malformed/legacy
MAX_RECONCILE_RETRIES = 1
RECONCILE_BACKOFF_BASE_SECONDS = 30
RECONCILE_BACKOFF_CAP_SECONDS = 120
MAX_RECORD_TRANSITIONS = 8
SERVICES = ("poller", "executor", "stage")
OBSERVE_OPERATIONS = frozenset((
    "observe/host-health", "observe/release-state", "observe/backup-status"))
IMPLEMENTED_OPERATIONS = OBSERVE_OPERATIONS | frozenset(
    ("release.stage", "release.install"))
OPERATIONS_BY_SERVICE = {
    "poller": frozenset(("slot.read",)),
    "executor": frozenset(("slot.read",) + tuple(sorted(OBSERVE_OPERATIONS))),
    "stage": frozenset(("slot.read", "release.stage", "release.install")),
}
_SERVICE_CODE = {"poller": "p", "executor": "e", "stage": "s"}
INSTALL_LATCH_PURPOSE = "release-install-latch"
LATCH_ARN = iam.BUCKET_ARN + "/" + install.LATCH_KEY
_ETAG_RE = re.compile(r'"[0-9a-f]{32}"')
_STS_SESSION_RE = re.compile(r"[\w+=,.@-]{2,64}")
_SOURCE_IDENTITY_RE = re.compile(r"[\w+=,.@-]{2,64}")
_ERROR_RE = re.compile(r"[a-z][a-z0-9-]{0,63}")
_FORBIDDEN_ACTION_PREFIXES = (
    "sts:", "iam:", "ssm:", "ssmmessages:", "ec2messages:", "kms:",
    "secretsmanager:", "s3:List", "s3:Delete", "s3:CopyObject",
    "s3:PutObjectAcl", "s3:PutBucket", "s3:PutLifecycle",
    "s3:PutReplication", "s3:RestoreObject", "s3:GetBucket",
)
_THROTTLE_CODES = frozenset((
    "Throttling", "ThrottlingException", "TooManyRequestsException",
    "RequestLimitExceeded", "SlowDown", "ServiceUnavailable",
    "RequestTimeTooSkewed",
))
_CONFIG_FIELDS = frozenset((
    "schema", "host_id", "socket_path", "state_dir", "identity_registry",
    "proposal_path", "broker_proposal_path", "base_signer_config",
    "services", "rate_limit"))
_SERVICE_FIELDS = frozenset(("uid", "gid", "slot_file", "operation_file"))
_RATE_FIELDS = frozenset(("requests_per_minute", "sts_per_minute"))
_RECORD_FIELDS_REQUIRED = frozenset((
    "service", "kind", "state", "issuance", "attempt_at"))
_REQUEST_FIELDS = frozenset((
    "schema", "kind", "operation", "operation_id", "pins", "ttl_seconds"))
_RESPONSE_FIELDS = (
    "schema", "status", "error", "service", "purpose", "role", "role_arn",
    "credentials_file", "access_key_id", "expires_at", "generation",
    "session_name", "operation_id", "slot_sha256", "source_identity")
_PROXY_ENV = frozenset(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"))


class BrokerError(RuntimeError):
    """Fail closed; code is stable and secret-free."""

    def __init__(self, code, status="denied"):
        super().__init__(code)
        self.code = code
        self.status = status


def _unique_object(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row


def _canonical_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _neutralize_process_env():
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith("AWS_") or upper in _PROXY_ENV \
                or upper in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                             "SSL_CERT_FILE", "BOTO_DATA_PATH"):
            os.environ.pop(name, None)
    os.environ["AWS_CONFIG_FILE"] = os.devnull
    os.environ["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
    os.environ["AWS_EC2_METADATA_DISABLED"] = "true"


def _is_int(value, *, positive=False, nonnegative=False):
    if type(value) is not int or isinstance(value, bool):
        return False
    if positive and value <= 0:
        return False
    if nonnegative and value < 0:
        return False
    return True


def _absolute_path(value):
    if (not isinstance(value, str) or not value or len(value) > 4096
            or "\x00" in value or not Path(value).is_absolute()
            or ".." in Path(value).parts):
        return False
    return True


def _load_custody_json(path, *, expected_uid, max_bytes, exact_mode=None,
                       forbid_group_write=False):
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) \
        | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) \
        | getattr(os, "O_BINARY", 0)
    if os.name == "posix":
        try:
            pre = os.lstat(path)
        except OSError:
            raise BrokerError("invalid-broker-config", "unavailable") from None
        import stat as _stat_pre
        if _stat_pre.S_ISLNK(pre.st_mode) or not _stat_pre.S_ISREG(
                pre.st_mode):
            raise BrokerError("invalid-broker-config", "unavailable")
        if not 0 < pre.st_size <= max_bytes:
            raise BrokerError("invalid-broker-config", "unavailable")
    try:
        fd = os.open(path, flags)
    except OSError:
        raise BrokerError("invalid-broker-config", "unavailable") from None
    try:
        info = os.fstat(fd)
        import stat as _stat
        if _stat.S_ISLNK(info.st_mode) or not _stat.S_ISREG(info.st_mode):
            raise BrokerError("invalid-broker-config", "unavailable")
        if os.name == "posix":
            if expected_uid is not None and info.st_uid != expected_uid:
                raise BrokerError("invalid-broker-config", "unavailable")
            if exact_mode is not None \
                    and _stat.S_IMODE(info.st_mode) != exact_mode:
                raise BrokerError("invalid-broker-config", "unavailable")
            if forbid_group_write and _stat.S_IMODE(info.st_mode) & 0o022:
                raise BrokerError("invalid-broker-config", "unavailable")
        if not 0 < info.st_size <= max_bytes:
            raise BrokerError("invalid-broker-config", "unavailable")
        raw = b""
        while len(raw) <= max_bytes:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            raw += chunk
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        return json.loads(raw.decode("utf-8"),
                          object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError):
        raise BrokerError("invalid-broker-config", "unavailable") from None


def _validate_proposal_path(path, *, expected_uid, validator, code):
    try:
        doc = _load_custody_json(path, expected_uid=expected_uid,
                                 max_bytes=MAX_CONFIG_BYTES,
                                 forbid_group_write=True)
    except BrokerError:
        raise BrokerError(code, "unavailable") from None
    try:
        validator(doc)
    except Exception:
        raise BrokerError(code, "unavailable") from None
    return doc


def _latch_statements(*, identity=False):
    account = {"s3:ResourceAccount": ACCOUNT}
    if identity:
        account.update({
            "aws:PrincipalTag/bakata:host": HOST_ID,
            "aws:PrincipalTag/bakata:service": "stage",
            "aws:PrincipalTag/bakata:purpose": INSTALL_LATCH_PURPOSE,
        })
    return [
        {"Sid": "ReadPullLatch", "Effect": "Allow", "Action": "s3:GetObject",
         "Resource": LATCH_ARN, "Condition": {"StringEquals": account}},
        {"Sid": "CasPullLatch", "Effect": "Allow", "Action": "s3:PutObject",
         "Resource": LATCH_ARN, "Condition": {
             "StringEquals": {**account, "s3:x-amz-server-side-encryption": "AES256"},
             "Null": {"s3:if-match": "false"},
             "StringNotEquals": {"s3:if-match": "*"},
         }},
    ]


def validate_broker_proposal(doc):
    """Offline validator for ``bakata-host-agent-broker.proposed.json``."""
    if type(doc) is not dict:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    if (doc.get("schema") != BROKER_PROPOSAL_SCHEMA
            or doc.get("mode") != "offline-candidate"
            or doc.get("activation") is not False
            or doc.get("execution_authority") is not False
            or doc.get("account") != ACCOUNT
            or doc.get("region") != REGION
            or doc.get("bucket") != BUCKET
            or doc.get("host_id") != HOST_ID):
        raise BrokerError("invalid-broker-proposal", "unavailable")
    role = doc.get("role")
    if type(role) is not dict \
            or role.get("role_name") != BROKER_ROLE_NAME \
            or role.get("role_arn") != BROKER_ROLE_ARN \
            or role.get("max_session_duration_seconds") != 3600:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    trust = role.get("trust_policy")
    if type(trust) is not dict or set(trust) != {"Version", "Statement"} \
            or trust.get("Version") != "2012-10-17":
        raise BrokerError("invalid-broker-proposal", "unavailable")
    statements = trust.get("Statement")
    if type(statements) is not list or len(statements) != 1:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    row = statements[0]
    if (type(row) is not dict or row.get("Effect") != "Allow"
            or row.get("Principal") != {
                "Service": "rolesanywhere.amazonaws.com"}):
        raise BrokerError("invalid-broker-proposal", "unavailable")
    actions = row.get("Action")
    if not isinstance(actions, list) or set(actions) != {
            "sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"}:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    condition = row.get("Condition")
    if type(condition) is not dict \
            or set(condition) != {"StringEquals", "ArnEquals"}:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    if condition["StringEquals"] != {
            "aws:SourceAccount": ACCOUNT,
            "aws:PrincipalTag/x509Subject/CN": BROKER_CN}:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    if condition["ArnEquals"] != {
            "aws:SourceArn": BROKER_ANCHOR_PLACEHOLDER}:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    profile = role.get("profile")
    if (type(profile) is not dict or set(profile) != {
            "name", "duration_seconds", "accept_role_session_name",
            "enabled_proposed"}
            or profile.get("name") != BROKER_PROFILE_NAME
            or profile.get("duration_seconds") != DURATION_SECONDS
            or profile.get("accept_role_session_name") is not False
            or profile.get("enabled_proposed") is not False):
        raise BrokerError("invalid-broker-proposal", "unavailable")
    policy = role.get("inline_policy")
    if (type(policy) is not dict
            or set(policy) != {"Version", "Statement"}
            or policy.get("Version") != "2012-10-17"
            or type(policy.get("Statement")) is not list
            or len(policy["Statement"]) != 2):
        raise BrokerError("invalid-broker-proposal", "unavailable")
    read_row, assume_row = policy["Statement"]
    if (type(read_row) is not dict
            or read_row.get("Sid") != "ReadExactSlotForPinRecheck"
            or read_row.get("Effect") != "Allow"
            or read_row.get("Action") != "s3:GetObject"
            or read_row.get("Resource") != SLOT_ARN
            or read_row.get("Condition") != {
                "StringEquals": {"s3:ResourceAccount": ACCOUNT}}):
        raise BrokerError("invalid-broker-proposal", "unavailable")
    if (type(assume_row) is not dict
            or assume_row.get("Sid") != "AssumeOnlyNarrowedHostAgentRoles"
            or assume_row.get("Effect") != "Allow"
            or set(assume_row.get("Action", [])) != {
                "sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"}
            or set(assume_row.get("Resource", [])) != {
                POLLER_ROLE_ARN, EXECUTOR_ROLE_ARN}
            or "Condition" in assume_row):
        raise BrokerError("invalid-broker-proposal", "unavailable")
    destinations = doc.get("destination_roles")
    if type(destinations) is not dict \
            or set(destinations) != {"poller", "executor"}:
        raise BrokerError("invalid-broker-proposal", "unavailable")
    for key, arn in (("poller", POLLER_ROLE_ARN),
                     ("executor", EXECUTOR_ROLE_ARN)):
        dest = destinations[key]
        expected = {"role_arn", "trust_policy"}
        if key == "executor":
            expected.add("install_latch_inline_policy")
        if type(dest) is not dict or set(dest) != expected or dest["role_arn"] != arn:
            raise BrokerError("invalid-broker-proposal", "unavailable")
        if key == "executor" and dest["install_latch_inline_policy"] != {
                "Version": iam.POLICY_VERSION, "Statement": _latch_statements(identity=True)}:
            raise BrokerError("invalid-broker-proposal", "unavailable")
        dest_trust = dest.get("trust_policy")
        if type(dest_trust) is not dict \
                or set(dest_trust) != {"Version", "Statement"}:
            raise BrokerError("invalid-broker-proposal", "unavailable")
        rows = dest_trust.get("Statement")
        if type(rows) is not list or len(rows) != 1:
            raise BrokerError("invalid-broker-proposal", "unavailable")
        dest_row = rows[0]
        if (type(dest_row) is not dict
                or dest_row.get("Effect") != "Allow"
                or dest_row.get("Principal") != {"AWS": BROKER_ROLE_ARN}
                or set(dest_row.get("Action", [])) != {
                    "sts:AssumeRole", "sts:TagSession",
                    "sts:SetSourceIdentity"}):
            raise BrokerError("invalid-broker-proposal", "unavailable")
        if dest_row.get("Condition") != {
                "ArnEquals": {"aws:PrincipalArn": BROKER_ROLE_ARN}}:
            raise BrokerError("invalid-broker-proposal", "unavailable")
        dest_blob = json.dumps(dest_trust, sort_keys=True)
        # BROKER-D12 (cerrado por indicación Sol High; MAX confirma):
        # destination trusts must not require aws:SourceAccount (a
        # service-principal key) nor any other key; only the exact broker
        # principal ARN and ArnEquals condition stay.
        if "aws:SourceAccount" in dest_blob:
            raise BrokerError("invalid-broker-proposal", "unavailable")
        blob = json.dumps(dest_row, sort_keys=True)
        for forbidden in ("rolesanywhere", "ssm.amazonaws.com",
                          "BakataProdSSMRole", "Federated", "aws:userid",
                          '"*"'):
            if forbidden in blob:
                raise BrokerError("invalid-broker-proposal", "unavailable")
    # Exact statements were validated above; reject any wildcard action or
    # resource (the condition value s3:if-none-match="*" is not present in
    # this broker maximum policy).
    for stmt in policy["Statement"]:
        for action in (stmt.get("Action") if isinstance(
                stmt.get("Action"), list) else [stmt.get("Action")]):
            if not isinstance(action, str) or "*" in action or "?" in action:
                raise BrokerError("invalid-broker-proposal", "unavailable")
        resources = stmt.get("Resource")
        resources = resources if isinstance(resources, list) else [resources]
        if any(not isinstance(r, str) or "*" in r or "?" in r
               for r in resources):
            raise BrokerError("invalid-broker-proposal", "unavailable")
    return doc


def validate_config(doc):
    if type(doc) is not dict or set(doc) != _CONFIG_FIELDS:
        raise BrokerError("invalid-broker-config", "unavailable")
    if doc.get("schema") != BROKER_CONFIG_SCHEMA \
            or doc.get("host_id") != HOST_ID:
        raise BrokerError("invalid-broker-config", "unavailable")
    for name in ("socket_path", "state_dir", "identity_registry",
                 "proposal_path", "broker_proposal_path",
                 "base_signer_config"):
        if not _absolute_path(doc.get(name)):
            raise BrokerError("invalid-broker-config", "unavailable")
    services = doc.get("services")
    if type(services) is not dict or set(services) != set(SERVICES):
        raise BrokerError("invalid-broker-config", "unavailable")
    clean_services = {}
    seen_uids = set()
    seen_gids = set()
    parent_dirs = set()
    seen_files = set()
    for service in SERVICES:
        row = services.get(service)
        if type(row) is not dict or set(row) != _SERVICE_FIELDS:
            raise BrokerError("invalid-broker-config", "unavailable")
        uid, gid = row.get("uid"), row.get("gid")
        if service == "stage":
            if uid != 0 or gid != 0:
                raise BrokerError("invalid-broker-config", "unavailable")
        else:
            if not _is_int(uid, positive=True) or not _is_int(gid, positive=True):
                raise BrokerError("invalid-broker-config", "unavailable")
        if not _is_int(uid, nonnegative=True) or not _is_int(gid, nonnegative=True):
            raise BrokerError("invalid-broker-config", "unavailable")
        if uid in seen_uids or gid in seen_gids:
            raise BrokerError("invalid-broker-config", "unavailable")
        seen_uids.add(uid)
        seen_gids.add(gid)
        slot_file = row.get("slot_file")
        operation_file = row.get("operation_file")
        if not _absolute_path(slot_file):
            raise BrokerError("invalid-broker-config", "unavailable")
        slot_name = "aws-credentials" if service == "poller" \
            else "aws-credentials-slot"
        if Path(slot_file).name != slot_name:
            raise BrokerError("invalid-broker-config", "unavailable")
        if service == "poller":
            if operation_file is not None:
                raise BrokerError("invalid-broker-config", "unavailable")
        else:
            if not _absolute_path(operation_file) or Path(
                    operation_file).name != "aws-credentials-operation":
                raise BrokerError("invalid-broker-config", "unavailable")
            if Path(operation_file).parent != Path(slot_file).parent:
                raise BrokerError("invalid-broker-config", "unavailable")
        parent = str(Path(slot_file).parent)
        if parent in parent_dirs:
            raise BrokerError("invalid-broker-config", "unavailable")
        parent_dirs.add(parent)
        for path in (slot_file, operation_file):
            if path is not None:
                if path in seen_files:
                    raise BrokerError("invalid-broker-config", "unavailable")
                seen_files.add(path)
        clean_services[service] = {
            "uid": uid, "gid": gid,
            "slot_file": slot_file, "operation_file": operation_file}
    rate = doc.get("rate_limit")
    if type(rate) is not dict or set(rate) != _RATE_FIELDS:
        raise BrokerError("invalid-broker-config", "unavailable")
    for name in ("requests_per_minute", "sts_per_minute"):
        if not _is_int(rate.get(name), positive=True) or rate[name] > 1000:
            raise BrokerError("invalid-broker-config", "unavailable")
    return {
        "schema": BROKER_CONFIG_SCHEMA, "host_id": doc["host_id"],
        "socket_path": doc["socket_path"], "state_dir": doc["state_dir"],
        "identity_registry": doc["identity_registry"],
        "proposal_path": doc["proposal_path"],
        "broker_proposal_path": doc["broker_proposal_path"],
        "base_signer_config": doc["base_signer_config"],
        "services": clean_services,
        "rate_limit": {"requests_per_minute": rate["requests_per_minute"],
                       "sts_per_minute": rate["sts_per_minute"]},
    }


def load_config(path, *, expected_uid=0):
    doc = _load_custody_json(path, expected_uid=expected_uid,
                             max_bytes=MAX_CONFIG_BYTES, exact_mode=0o600)
    return validate_config(doc)


def _service_role(service):
    return "poller" if service == "poller" else "executor"


def _service_role_arn(service):
    return POLLER_ROLE_ARN if service == "poller" else EXECUTOR_ROLE_ARN


def _operation_kind_profile(label):
    if label in OBSERVE_OPERATIONS:
        return "observe", label.split("/", 1)[1]
    if label == "release.stage":
        return "release.stage", None
    if label == "release.install":
        return "release.install", None
    return None


def _slot_operation_label(operation):
    kind = operation.get("type")
    if kind == "observe":
        params = operation.get("parameters")
        if type(params) is dict and set(params) == {"profile"}:
            profile = params.get("profile")
            label = "observe/" + str(profile)
            return label if label in OBSERVE_OPERATIONS else None
        return None
    if kind == "release.stage":
        return "release.stage"
    if kind == "release.install":
        return "release.install"
    return None


def _validate_pins(request_pins):
    if type(request_pins) is not dict \
            or set(request_pins) != {"slot", "approval"}:
        raise BrokerError("invalid-request")
    slot_pin = request_pins.get("slot")
    approval = request_pins.get("approval")
    if type(slot_pin) is not dict \
            or set(slot_pin) != {"version_id", "sha256", "etag"}:
        raise BrokerError("invalid-request")
    if type(approval) is not dict \
            or set(approval) != {"version_id", "sha256"}:
        raise BrokerError("invalid-request")
    try:
        envelope.opaque_version(slot_pin.get("version_id"))
        envelope.opaque_version(approval.get("version_id"))
    except envelope.Invalid:
        raise BrokerError("invalid-request") from None
    for value in (slot_pin.get("sha256"), approval.get("sha256")):
        if not isinstance(value, str) \
                or creds._HEX64_RE.fullmatch(value) is None:
            raise BrokerError("invalid-request")
    etag = slot_pin.get("etag")
    if not isinstance(etag, str) or _ETAG_RE.fullmatch(etag) is None:
        raise BrokerError("invalid-request")
    return {"slot": {"version_id": slot_pin["version_id"],
                     "sha256": slot_pin["sha256"], "etag": etag},
            "approval": {"version_id": approval["version_id"],
                         "sha256": approval["sha256"]}}


def parse_request(frame, *, service):
    if type(frame) is not bytes:
        raise BrokerError("invalid-request")
    if not frame.endswith(b"\n"):
        raise BrokerError("invalid-request")
    payload = frame[:-1]
    if b"\n" in payload or b"\r" in payload:
        raise BrokerError("invalid-request")
    if not 0 < len(payload) <= MAX_FRAME_BYTES:
        raise BrokerError("invalid-request")
    try:
        row = json.loads(payload.decode("utf-8"),
                         object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError):
        raise BrokerError("invalid-request") from None
    if type(row) is not dict:
        raise BrokerError("invalid-request")
    if _canonical_bytes(row) != payload:
        raise BrokerError("invalid-request")
    # MEDIO: the prohibited SourceIdentity field has one stable rejection
    # code through the real parser entry point (never accepted/ignored).
    if "SourceIdentity" in row:
        raise BrokerError("source-identity-not-settable")
    if set(row) != _REQUEST_FIELDS:
        raise BrokerError("invalid-request")
    if row.get("schema") != REQUEST_SCHEMA:
        raise BrokerError("invalid-request")
    kind = row.get("kind")
    if kind not in ("slot.read", "operation"):
        raise BrokerError("invalid-request")
    ttl = row.get("ttl_seconds")
    if type(ttl) is not int or isinstance(ttl, bool) or ttl != TTL_SECONDS:
        raise BrokerError("invalid-request")
    if kind == "slot.read":
        # BROKER-D10 (pendiente Sol MAX): slot.read carries no operation,
        # operation_id or pins; every service has this baseline policy.
        if (row.get("operation") is not None
                or row.get("operation_id") is not None
                or row.get("pins") is not None):
            raise BrokerError("invalid-request")
        if "slot.read" not in OPERATIONS_BY_SERVICE[service]:
            raise BrokerError("operation-not-allowed-for-service")
        return {"kind": "slot.read", "operation": None,
                "operation_id": None, "pins": None}
    operation = row.get("operation")
    operation_id = row.get("operation_id")
    if not isinstance(operation, str) or not operation:
        raise BrokerError("invalid-request")
    if operation not in IMPLEMENTED_OPERATIONS:
        raise BrokerError("unsupported-operation")
    if operation not in OPERATIONS_BY_SERVICE[service]:
        raise BrokerError("operation-not-allowed-for-service")
    if not isinstance(operation_id, str) \
            or creds._HEX64_RE.fullmatch(operation_id) is None:
        raise BrokerError("invalid-request")
    pins = _validate_pins(row.get("pins"))
    return {"kind": "operation", "operation": operation,
            "operation_id": operation_id, "pins": pins}


def _actions(row):
    action = row.get("Action")
    if isinstance(action, str):
        return [action]
    if isinstance(action, list) and action and all(
            isinstance(item, str) for item in action):
        return list(action)
    raise BrokerError("policy-not-derivable")


def _resources(row):
    resource = row.get("Resource")
    if isinstance(resource, str):
        return [resource]
    if isinstance(resource, list) and resource and all(
            isinstance(item, str) for item in resource):
        return list(resource)
    raise BrokerError("policy-not-derivable")


def _validate_policy_shape(policy):
    if (type(policy) is not dict
            or set(policy) != {"Version", "Statement"}
            or policy.get("Version") != iam.POLICY_VERSION
            or type(policy.get("Statement")) is not list
            or not policy["Statement"]):
        raise BrokerError("policy-not-derivable")
    try:
        raw = _canonical_bytes(policy)
    except (TypeError, ValueError):
        raise BrokerError("policy-not-derivable") from None
    if len(raw) >= session_policy.MAX_POLICY_BYTES:
        raise BrokerError("session-policy-too-large")
    seen = set()
    for row in policy["Statement"]:
        if (type(row) is not dict
                or not {"Sid", "Effect", "Action", "Resource"} <= set(row)
                or not set(row) <= {"Sid", "Effect", "Action", "Resource",
                                    "Condition"}
                or row.get("Effect") != "Allow"
                or not isinstance(row.get("Sid"), str) or not row["Sid"]
                or row["Sid"] in seen):
            raise BrokerError("policy-not-derivable")
        seen.add(row["Sid"])
        actions = _actions(row)
        resources = _resources(row)
        for action in actions:
            if not action or "*" in action or "?" in action:
                raise BrokerError("policy-not-derivable")
            if action == "*" or any(action.startswith(prefix)
                                    for prefix in _FORBIDDEN_ACTION_PREFIXES):
                raise BrokerError("policy-not-derivable")
        for resource in resources:
            if (not resource or not resource.startswith(
                    iam.BUCKET_ARN + "/" + PREFIX)
                    or "*" in resource or "?" in resource):
                raise BrokerError("policy-not-derivable")
        condition = row.get("Condition")
        if type(condition) is not dict \
                or set(condition) != {"StringEquals"}:
            raise BrokerError("policy-not-derivable")
        equals = condition.get("StringEquals")
        if type(equals) is not dict \
                or equals.get("s3:ResourceAccount") != ACCOUNT:
            raise BrokerError("policy-not-derivable")
        allowed_keys = {"s3:ResourceAccount"}
        if "s3:PutObject" in actions:
            if equals.get("s3:if-none-match") != "*" \
                    or equals.get("s3:x-amz-server-side-encryption") \
                    != "AES256":
                raise BrokerError("policy-not-derivable")
            allowed_keys |= {"s3:if-none-match",
                             "s3:x-amz-server-side-encryption"}
        if set(equals) != allowed_keys:
            raise BrokerError("policy-not-derivable")
    return raw


def derive_slot_policy(identity_proposal):
    try:
        policy = iam.render_poller_session(identity_proposal)
    except Exception:
        raise BrokerError("policy-not-derivable") from None
    _validate_policy_shape(policy)
    try:
        session_policy.assert_policy_within_identity(
            policy, identity_proposal)
    except session_policy.SessionPolicyError:
        raise BrokerError("policy-not-derivable") from None
    return policy, _canonical_bytes(policy).decode("utf-8")


def derive_operation_policy(operation, identity_proposal):
    try:
        policy = session_policy.build_session_policy(
            operation, host_id=HOST_ID, identity_policy=identity_proposal)
    except session_policy.SessionPolicyError as exc:
        if exc.code in ("session-policy-too-large",
                        "identity-policy-unavailable"):
            raise BrokerError(exc.code) from None
        raise BrokerError("policy-not-derivable") from None
    except Exception:
        raise BrokerError("policy-not-derivable") from None
    _validate_policy_shape(policy)
    return policy, _canonical_bytes(policy).decode("utf-8")


def derive_install_policy(operation, identity_proposal):
    """Combine the exact delivery and latch grants for the install session."""
    if type(operation) is not dict or operation.get("type") != "release.install":
        raise BrokerError("policy-not-derivable")
    policy, _ = derive_operation_policy(operation, identity_proposal)
    read_latch, cas_latch = _latch_statements()
    policy["Statement"].append(cas_latch)
    for statement in policy["Statement"]:
        # IAM Sid is optional. Drop it to stay within the STS size limit.
        del statement["Sid"]
        if statement["Action"] == read_latch["Action"]:
            statement["Resource"].append(read_latch["Resource"])
    raw = _canonical_bytes(policy)
    if len(raw) >= session_policy.MAX_POLICY_BYTES:
        raise BrokerError("session-policy-too-large")
    return policy, raw.decode("utf-8")


def _session_hash(service, kind, operation_id):
    payload = ("bakata-host-agent-sts-broker-session-v1\x00" + service
               + "\x00" + kind + "\x00" + (operation_id or ""))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _session_name(service, kind, operation_id, issuance):
    # BROKER-D12 (cerrado por indicación Sol High; MAX confirma): the
    # deterministic session name is the service/operation attribution;
    # issuance comes only from the durable ledger. BROKER-D9 (pendiente
    # Sol MAX): extended issuance capacity avoids exhaustion at 1000 while
    # keeping the full STS name <=64 chars.
    if not _is_int(issuance, positive=True) \
            or issuance > creds.MAX_ISSUANCE:
        raise BrokerError("issuance-exhausted")
    digest = _session_hash(service, kind, operation_id)
    purpose_code = "s" if kind == "slot.read" else "o"
    name = "bakata-ha-{}-{}-{}-{}".format(
        _SERVICE_CODE[service], purpose_code, digest[:32], issuance)
    if len(name) > 64 \
            or creds._SESSION_NAME_RE.fullmatch(name) is None \
            or _STS_SESSION_RE.fullmatch(name) is None:
        raise BrokerError("issuance-exhausted")
    return name


def _tag_purpose(kind, operation):
    if kind == "slot.read":
        return "slot-read"
    if operation.startswith("observe/"):
        return "observe"
    if operation == "release.install":
        return INSTALL_LATCH_PURPOSE
    return "release-stage"


def _assume_role_kwargs(role_arn, session_name, policy_json, tags):
    # BROKER-D12 (cerrado por indicación Sol High; MAX confirma): the
    # Roles Anywhere SourceIdentity is inherited; never set/overwrite it.
    return {
        "RoleArn": role_arn,
        "RoleSessionName": session_name,
        "Policy": policy_json,
        "DurationSeconds": DURATION_SECONDS,
        "Tags": tags,
    }


def _tags(service, kind, operation, operation_id):
    return [
        {"Key": "bakata:host", "Value": HOST_ID},
        {"Key": "bakata:service", "Value": service},
        {"Key": "bakata:purpose", "Value": _tag_purpose(kind, operation)},
        {"Key": "bakata:operation_id",
         "Value": operation_id if kind == "operation" else "slot"},
    ]


def _parse_sts_expiry(value):
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise BrokerError("sts-uncertain", "uncertain")
        return value.astimezone(dt.timezone.utc)
    if isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise BrokerError("sts-uncertain", "uncertain") from None
        if parsed.tzinfo is None:
            raise BrokerError("sts-uncertain", "uncertain")
        return parsed.astimezone(dt.timezone.utc)
    raise BrokerError("sts-uncertain", "uncertain")


def validate_sts_response(response, *, role_arn, session_name, wall):
    if type(response) is not dict:
        raise BrokerError("sts-uncertain", "uncertain")
    credentials = response.get("Credentials")
    if type(credentials) is not dict:
        raise BrokerError("sts-uncertain", "uncertain")
    access = credentials.get("AccessKeyId")
    secret = credentials.get("SecretAccessKey")
    token = credentials.get("SessionToken")
    for value in (access, secret, token):
        if (not isinstance(value, str) or not value.strip()
                or "\r" in value or "\n" in value):
            raise BrokerError("sts-uncertain", "uncertain")
    expiry = _parse_sts_expiry(credentials.get("Expiration"))
    if expiry <= wall + dt.timedelta(seconds=REFRESH_MARGIN_SECONDS):
        raise BrokerError("sts-uncertain", "uncertain")
    try:
        expiry = creds.effective_expiry(
            expiry, now=wall, ttl_seconds=DURATION_SECONDS,
            skew_seconds=EXPIRY_SKEW_SECONDS)
    except ValueError:
        raise BrokerError("sts-uncertain", "uncertain") from None
    user = response.get("AssumedRoleUser")
    if user is not None:
        if type(user) is not dict:
            raise BrokerError("sts-uncertain", "uncertain")
        role_name = role_arn.rsplit("/", 1)[-1]
        expected = "arn:aws:sts::{}:assumed-role/{}/{}".format(
            ACCOUNT, role_name, session_name)
        if user.get("Arn") != expected:
            raise BrokerError("sts-uncertain", "uncertain")
    metadata = response.get("ResponseMetadata")
    request_id = None
    if type(metadata) is dict and isinstance(metadata.get("RequestId"), str):
        request_id = metadata["RequestId"]
    return {"access_key_id": access, "secret_access_key": secret,
            "session_token": token, "expires_at": expiry,
            "request_id": request_id}


def _classify_sts_exception(exc):
    response = getattr(exc, "response", None)
    details = {"sts_error_code": None, "sts_request_id": None,
               "sts_http_status": None}
    if type(response) is dict:
        metadata = response.get("ResponseMetadata")
        if type(metadata) is dict:
            if isinstance(metadata.get("RequestId"), str):
                details["sts_request_id"] = metadata["RequestId"]
            status = metadata.get("HTTPStatusCode")
            if type(status) is int and not isinstance(status, bool):
                details["sts_http_status"] = status
        error = response.get("Error")
        if type(error) is dict and isinstance(error.get("Code"), str):
            details["sts_error_code"] = error["Code"]
        status = details["sts_http_status"]
        code = details["sts_error_code"]
        if (status is not None and 400 <= status < 500
                and code not in _THROTTLE_CODES):
            return BrokerError("sts-denied", "denied"), details
    return BrokerError("sts-uncertain", "uncertain"), details


def _sts_not_emitted(details):
    """True only for an explicit STS throttling rejection (PENDING Sol MAX
    ratification, BROKER-D9/D11; see the H-2 doc).

    Deliberately narrow: a structured error response carrying an HTTP
    status that is 429 or whose code starts with ``Throttling``
    (``Throttling``, ``ThrottlingException``). ``ServiceUnavailable`` (503),
    ``RequestTimeTooSkewed``, ``TooManyRequestsException``, other 5xx,
    timeouts, malformed bodies and anything without a response stay
    ambiguous (the request may have been served and the answer lost).
    ``_THROTTLE_CODES`` keeps its separate meaning: not a definitive
    denial.
    """
    status = details.get("sts_http_status")
    if type(status) is not int or isinstance(status, bool):
        return False
    code = details.get("sts_error_code")
    return status == 429 or (isinstance(code, str)
                             and code.startswith("Throttling"))


class ReplayState:
    """Durable root-only anti-replay ledger with lifetime process lock.

    ALTA 3: an exclusive non-blocking lock is acquired on
    ``state_dir/lock`` (root-only 0600, O_NOFOLLOW) BEFORE loading the
    ledger and held for the entire broker lifetime, so two broker
    instances sharing a ledger can never emit twice (threading.Lock alone
    is insufficient across processes). Startup fails closed with
    ``state-locked`` if another process holds the lock.
    """

    def __init__(self, state_dir, *, expected_uid, fsync_dir=None,
                 error_sink=None):
        self.state_dir = Path(state_dir)
        self.expected_uid = expected_uid
        self.fsync_dir = fsync_dir or creds._default_fsync_dir
        self.error_sink = error_sink
        try:
            info = os.lstat(self.state_dir)
        except OSError:
            raise BrokerError("state-invalid", "unavailable") from None
        import stat as _stat
        if _stat.S_ISLNK(info.st_mode) or not _stat.S_ISDIR(info.st_mode):
            raise BrokerError("state-invalid", "unavailable")
        if os.name == "posix":
            if (expected_uid is not None and info.st_uid != expected_uid) \
                    or _stat.S_IMODE(info.st_mode) != 0o700:
                raise BrokerError("state-invalid", "unavailable")
        self._dir_gid = info.st_gid
        self._lock_fd = None
        self._windows_lock = False
        self._acquire_lifetime_lock()
        try:
            self.state_path = self.state_dir / "replay.json"
            self.records = {}
            if os.path.lexists(self.state_path):
                try:
                    doc = _load_custody_json(
                        self.state_path, expected_uid=expected_uid,
                        max_bytes=MAX_STATE_BYTES, exact_mode=0o600)
                except BrokerError:
                    raise BrokerError("state-invalid", "unavailable") from None
                if type(doc) is not dict \
                        or set(doc) != {"schema", "records"} \
                        or doc.get("schema") != REPLAY_SCHEMA \
                        or type(doc.get("records")) is not dict:
                    raise BrokerError("state-invalid", "unavailable")
                for key, record in doc["records"].items():
                    if not isinstance(key, str) or type(record) is not dict:
                        raise BrokerError("state-invalid", "unavailable")
                    if not _RECORD_FIELDS_REQUIRED <= set(record):
                        raise BrokerError("state-invalid", "unavailable")
                    if record.get("state") not in (
                            "pending", "issued", "failed", "uncertain"):
                        raise BrokerError("state-invalid", "unavailable")
                    if not _is_int(record.get("issuance"), positive=True):
                        raise BrokerError("state-invalid", "unavailable")
                    self._parse_record_time(record.get("attempt_at"))
                    if record.get("retry_not_before") is not None:
                        self._parse_record_time(record["retry_not_before"])
                    if record.get("expires_at") is not None:
                        self._parse_record_time(record["expires_at"])
                    if record.get("sts_deadline_at") is not None:
                        self._parse_record_time(record["sts_deadline_at"])
                self.records = doc["records"]
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _parse_record_time(value):
        try:
            parsed = dt.datetime.fromisoformat(
                str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            raise BrokerError("state-invalid", "unavailable") from None
        if parsed.tzinfo is None:
            raise BrokerError("state-invalid", "unavailable")
        return parsed.astimezone(dt.timezone.utc)

    def _acquire_lifetime_lock(self):
        lock_path = self.state_dir / "lock"
        flags = (os.O_RDWR | os.O_CREAT
                 | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_CLOEXEC", 0))
        if os.name == "posix":
            try:
                pre = os.lstat(lock_path)
            except FileNotFoundError:
                pre = None
            except OSError:
                raise BrokerError("state-invalid", "unavailable") from None
            if pre is not None:
                import stat as _stat_pre
                if _stat_pre.S_ISLNK(pre.st_mode) \
                        or not _stat_pre.S_ISREG(pre.st_mode):
                    raise BrokerError("state-invalid", "unavailable")
        try:
            fd = os.open(lock_path, flags, 0o600)
        except OSError:
            raise BrokerError("state-invalid", "unavailable") from None
        try:
            import stat as _stat
            info = os.fstat(fd)
            if _stat.S_ISLNK(info.st_mode) or not _stat.S_ISREG(info.st_mode):
                raise BrokerError("state-invalid", "unavailable")
            if os.name == "posix":
                if (self.expected_uid is not None
                        and info.st_uid != self.expected_uid) \
                        or _stat.S_IMODE(info.st_mode) != 0o600:
                    raise BrokerError("state-invalid", "unavailable")
                import fcntl
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise BrokerError("state-locked", "unavailable") from None
                except OSError:
                    raise BrokerError("state-invalid", "unavailable") from None
            else:
                try:
                    import msvcrt
                    if os.fstat(fd).st_size == 0:
                        os.write(fd, b"\0")
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    self._windows_lock = True
                except OSError:
                    raise BrokerError("state-locked", "unavailable") from None
                except ImportError:
                    pass
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        self._lock_fd = fd

    def close(self):
        fd = getattr(self, "_lock_fd", None)
        if fd is None:
            return
        self._lock_fd = None
        try:
            if os.name == "posix":
                try:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except Exception:
                    pass
            elif getattr(self, "_windows_lock", False):
                try:
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def save(self):
        doc = {"schema": REPLAY_SCHEMA, "records": self.records}
        raw = _canonical_bytes(doc)
        if len(raw) > MAX_STATE_BYTES:
            raise BrokerError("state-invalid", "unavailable")
        try:
            creds._atomic_write_owned(
                self.state_path, raw, self.fsync_dir,
                owner_uid=self.expected_uid, owner_gid=self._dir_gid,
                expected_uid=self.expected_uid,
                error_sink=self.error_sink)
        except creds.CredentialsError:
            raise BrokerError("state-invalid", "unavailable") from None


class Broker:
    """Sequential root broker core; transport/injection seams for tests.

    BROKER-D1/D2/D3/D11/D15: root host-local TCB, minimal capabilities,
    one broker for poller/executor/stage, socket 0666 + exact SO_PEERCRED
    and explicit rate/timeout limits. The response carries metadata only
    (BROKER-D8); no secrets cross the socket or audit (BROKER-D16 offline).
    """

    def __init__(self, config, *, expected_uid=0, clock_guard=None,
                 now=None, monotonic=None, fsync_dir=None,
                 base_provider=None, s3_client_factory=None,
                 sts_client_factory=None, identity_loader=None,
                 audit_sink=None, log_sink=None, audit_log=False,
                 validate_directories=True, pair_writer=None):
        self.config = validate_config(config)
        self.expected_uid = expected_uid
        self.fsync_dir = fsync_dir or creds._default_fsync_dir
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._monotonic = monotonic or time.monotonic
        self.clock = clock_guard or clock_module.ClockGuard(
            self._now, self._monotonic, max_skew_seconds=5.0)
        self.identity_loader = identity_loader
        self._audit_sink = audit_sink
        self._log_sink = log_sink if log_sink is not None else None
        self._audit_log = audit_log
        self._audit_file = self.config["state_dir"] and (
            Path(self.config["state_dir"]) / "audit.jsonl")
        self.audit_events = deque(maxlen=MAX_AUDIT_EVENTS)
        self._identity_proposal = _validate_proposal_path(
            self.config["proposal_path"], expected_uid=expected_uid,
            validator=iam.validate_proposal,
            code="identity-policy-unavailable")
        self._broker_proposal = _validate_proposal_path(
            self.config["broker_proposal_path"], expected_uid=expected_uid,
            validator=validate_broker_proposal,
            code="invalid-broker-proposal")
        self.state = ReplayState(
            self.config["state_dir"], expected_uid=expected_uid,
            fsync_dir=self.fsync_dir,
            error_sink=self._record_cleanup_failure)
        self._audit_gid = self.state._dir_gid
        self._staging_dirs = {}
        self._validate_directories = bool(validate_directories)
        try:
            if validate_directories:
                for service in SERVICES:
                    entry = self.config["services"][service]
                    for key in ("slot_file", "operation_file"):
                        path = entry[key]
                        if path is None:
                            continue
                        try:
                            creds._validate_target_directory(
                                Path(path).parent, entry["uid"], entry["gid"])
                        except creds.CredentialsError:
                            raise BrokerError(
                                "invalid-broker-custody", "unavailable") from None
            # ALTA 5: staging root root:root 0700 INSIDE each destination's
            # mount, opened RELATIVE to the validated destination descriptor
            # and kept open through preflight/commit/cleanup (no reopen by
            # path). Distinct/missing mount IDs fail closed before STS.
            staging_gid = (self.state._dir_gid if os.name == "posix" else None)
            for service in SERVICES:
                entry = self.config["services"][service]
                for key in ("slot_file", "operation_file"):
                    path = entry[key]
                    if path is None:
                        continue
                    parent = Path(path).parent
                    if parent in self._staging_dirs:
                        continue
                    try:
                        self._staging_dirs[parent] = \
                            creds.open_staging_mount(
                                parent,
                                parent / creds.BROKER_STAGING_DIRNAME,
                                expected_uid=self.expected_uid,
                                expected_gid=staging_gid,
                                target_uid=(entry["uid"] if os.name == "posix"
                                            and validate_directories else None),
                                target_gid=(entry["gid"] if os.name == "posix"
                                            and validate_directories else None),
                                create_missing=True)
                    except creds.CredentialsError as exc:
                        code = (exc.code if exc.code == "staging-mount-mismatch"
                                else "invalid-broker-custody")
                        raise BrokerError(code, "unavailable") from None
        except BaseException:
            self.state.close()
            raise
        self.peer_table = {}
        for service in SERVICES:
            entry = self.config["services"][service]
            self.peer_table[(entry["uid"], entry["gid"])] = service
        self.base_provider = base_provider
        self.s3_client_factory = s3_client_factory
        self.sts_client_factory = sts_client_factory
        self.pair_writer = pair_writer or creds.write_managed_pair_v2
        self.staging_dir = Path(self.config["state_dir"])
        self._base_cache = None
        self._requests = {uid: deque() for uid in
                          (0, *[self.config["services"][s]["uid"]
                                for s in SERVICES])}
        self._sts_emissions = {uid: deque() for uid in
                               (0, *[self.config["services"][s]["uid"]
                                     for s in SERVICES])}
        self._lock = threading.RLock()
        self._file_lock = None
        self._neutralize_env()

    def close(self):
        state = getattr(self, "state", None)
        if state is not None:
            state.close()
        for mount in list(getattr(self, "_staging_dirs", {}).values()):
            try:
                mount.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _record_cleanup_failure(self, event):
        """Audit/log cleanup failures instead of silently swallowing them."""
        row = {"event": "sts-broker-cleanup-failed"}
        if type(event) is dict:
            for key in ("operation", "path", "error"):
                if key in event:
                    row[key] = event[key]
        try:
            row["time_utc"] = self._now().astimezone(
                dt.timezone.utc).isoformat()
        except Exception:
            pass
        self._emit_audit(row)

    def _neutralize_env(self):
        # Broker builds S3/STS clients only from its explicit base terna
        # with pinned TLS/sdk config; never ambient environment values.
        _neutralize_process_env()

    # -- audit ----------------------------------------------------------
    def _emit_audit(self, event):
        try:
            line = json.dumps(event, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            return
        if len(line.encode("utf-8")) > MAX_AUDIT_LINE_BYTES:
            return
        self.audit_events.append(dict(event))
        if self._audit_sink is not None:
            try:
                self._audit_sink(dict(event))
            except Exception:
                pass
        if self._log_sink is not None:
            try:
                self._log_sink(line + "\n")
            except Exception:
                pass
        if self._audit_log and self._audit_file is not None:
            self._append_audit_file(line)

    def _append_audit_file(self, line):
        path = Path(self._audit_file)
        try:
            import stat as _stat
            if os.name == "posix":
                try:
                    pre = os.lstat(path)
                except FileNotFoundError:
                    pre = None
                if pre is not None and (
                        _stat.S_ISLNK(pre.st_mode)
                        or not _stat.S_ISREG(pre.st_mode)):
                    return
            if path.exists() and path.stat().st_size > MAX_AUDIT_FILE_BYTES:
                backup = Path(str(path) + ".1")
                try:
                    os.replace(path, backup)
                except OSError:
                    pass
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
                | getattr(os, "O_CLOEXEC", 0), 0o600)
            try:
                info = os.fstat(fd)
                if not _stat.S_ISREG(info.st_mode):
                    return
                if os.name == "posix":
                    if _stat.S_IMODE(info.st_mode) != 0o600:
                        return
                    if self.expected_uid is not None \
                            and info.st_uid != self.expected_uid:
                        return
                    if info.st_gid != self._audit_gid:
                        return
                os.write(fd, (line + "\n").encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass

    # -- base credentials / AWS clients ---------------------------------
    def _base_credentials(self, wall, *, deadline=None):
        if self._base_cache is not None:
            expiry = self._base_cache.get("expires_at")
            if isinstance(expiry, dt.datetime) and expiry.tzinfo is not None \
                    and expiry - wall > dt.timedelta(
                        seconds=REFRESH_MARGIN_SECONDS):
                return self._base_cache
        if self.base_provider is not None:
            try:
                row = self.base_provider(wall)
            except Exception:
                raise BrokerError(
                    "base-credentials-unavailable", "unavailable") from None
        else:
            remaining = None
            if deadline is not None:
                remaining = lambda: deadline - self._monotonic()
            try:
                # ALTA 1: never pass a pre-helper fixed now; the real loader
                # samples the guarded clock AFTER the helper returns and
                # computes the remaining timeout right before launching,
                # without a 0.1 s floor (ALTA 2 ronda 3).
                row = creds.load_signer_credentials_in_memory(
                    self.config["base_signer_config"],
                    expected_uid=self.expected_uid,
                    clock=self._fresh_clock,
                    timeout=creds.SIGNER_TIMEOUT_SECONDS,
                    remaining=remaining)
            except creds.CredentialsError as exc:
                if exc.code == "request-deadline-exceeded":
                    raise BrokerError("request-deadline-exceeded",
                                      "unavailable") from None
                raise BrokerError(
                    "base-credentials-unavailable", "unavailable") from None
        if deadline is not None and self._monotonic() >= deadline:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        # Sample the guarded clock after any provider/helper work and apply
        # the single effective-expiration contract (clamped to TTL).
        post_wall = self._fresh_clock()
        if type(row) is not dict:
            raise BrokerError("base-credentials-unavailable", "unavailable")
        for name in ("access_key_id", "secret_access_key", "session_token"):
            if not isinstance(row.get(name), str) or not row[name]:
                raise BrokerError(
                    "base-credentials-unavailable", "unavailable")
        expiry = row.get("expires_at")
        if not isinstance(expiry, dt.datetime) or expiry.tzinfo is None:
            raise BrokerError("base-credentials-unavailable", "unavailable")
        try:
            effective = creds.effective_expiry(
                expiry, now=post_wall, ttl_seconds=DURATION_SECONDS,
                skew_seconds=EXPIRY_SKEW_SECONDS)
        except ValueError:
            raise BrokerError(
                "base-credentials-unavailable", "unavailable") from None
        clean = dict(row)
        clean["expires_at"] = effective
        self._base_cache = clean
        return self._base_cache

    def _remaining_for_sdk(self, deadline):
        if deadline is None:
            return None
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        return remaining

    def _factory_with_deadline(self, factory, base, deadline):
        import inspect
        try:
            params = inspect.signature(factory).parameters
            accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD
                             for p in params.values())
        except (TypeError, ValueError):
            params, accepts_kw = {}, True
        if accepts_kw or "deadline" in params:
            return factory(base, deadline=deadline)
        if accepts_kw or "remaining" in params:
            return factory(base, remaining=self._remaining_for_sdk(deadline))
        return factory(base)

    def _sdk_config_for_deadline(self, deadline):
        from host_agent_sdk import DeadlineExpired, pinned_config
        remaining = self._remaining_for_sdk(deadline)
        try:
            config = pinned_config(deadline_remaining=remaining)
        except DeadlineExpired as exc:
            raise BrokerError(exc.code, "unavailable") from None
        return config

    def _s3_client(self, base, deadline=None):
        # BROKER-D11 (pendiente Sol MAX): the per-request absolute deadline
        # bounds the complete SDK operation (connect/read/body checked by
        # SlotReader+call_with_deadline), never fixed 5/10 s defaults.
        if self.s3_client_factory is not None:
            try:
                return self._factory_with_deadline(
                    self.s3_client_factory, base, deadline)
            except BrokerError:
                raise
            except Exception:
                raise BrokerError("slot-unavailable", "unavailable") from None
        self._neutralize_env()
        import boto3
        from host_agent_sdk import provisioned_session, verify_kwarg
        config = self._sdk_config_for_deadline(deadline)
        session = provisioned_session(
            boto3, aws_access_key_id=base["access_key_id"],
            aws_secret_access_key=base["secret_access_key"],
            aws_session_token=base["session_token"], region_name=REGION)
        return session.client("s3", region_name=REGION,
                              config=config, **verify_kwarg())

    def _sts_client(self, base, deadline=None):
        if self.sts_client_factory is not None:
            try:
                return self._factory_with_deadline(
                    self.sts_client_factory, base, deadline)
            except BrokerError:
                raise
            except Exception:
                raise BrokerError(
                    "base-credentials-unavailable", "unavailable") from None
        self._neutralize_env()
        import boto3
        from host_agent_sdk import provisioned_session, verify_kwarg
        config = self._sdk_config_for_deadline(deadline)
        session = provisioned_session(
            boto3, aws_access_key_id=base["access_key_id"],
            aws_secret_access_key=base["secret_access_key"],
            aws_session_token=base["session_token"], region_name=REGION)
        return session.client("sts", region_name=REGION,
                              config=config, **verify_kwarg())

    # -- slot re-read / identity ----------------------------------------
    def _load_identity(self):
        if self.identity_loader is not None:
            try:
                row = self.identity_loader()
            except Exception:
                raise BrokerError(
                    "operation-environment-invalid", "unavailable") from None
        else:
            try:
                row = identity.HostIdentity.load(
                    self.config["identity_registry"],
                    expected_uid=(0 if self.expected_uid is None
                                  else self.expected_uid))
            except Exception:
                raise BrokerError(
                    "operation-environment-invalid", "unavailable") from None
        if row.host_id != HOST_ID:
            raise BrokerError("operation-environment-invalid", "denied")
        return row

    def _fresh_clock(self):
        try:
            wall = self.clock.check()
        except envelope.Invalid:
            raise BrokerError("clock-not-synchronized") from None
        if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
            raise BrokerError("clock-not-synchronized")
        return wall.astimezone(dt.timezone.utc)

    def _read_slot_delivery(self, base, wall, *, deadline=None):
        # BROKER-D13 (pendiente Sol MAX): broker base terna comes from its
        # own in-memory provider; BROKER-D18 window/epoch are checked in
        # _match_operation with the freshly re-read registry.
        s3 = self._s3_client(base, deadline=deadline)
        reader = slot.SlotReader(
            s3, HOST_ID, deadline=deadline, monotonic=self._monotonic)
        from host_agent_sdk import DeadlineExpired, call_with_deadline
        try:
            result = call_with_deadline(
                reader.read, deadline=deadline, monotonic=self._monotonic,
                closer=getattr(s3, "close", None))
        except DeadlineExpired as exc:
            if exc.code == "request-deadline-exceeded":
                raise BrokerError("request-deadline-exceeded",
                                  "unavailable") from None
            raise BrokerError("slot-unavailable", "unavailable") from None
        except slot.SlotInvalid:
            raise BrokerError("slot-invalid") from None
        except slot.SlotUnavailable:
            raise BrokerError("slot-unavailable", "unavailable") from None
        if not isinstance(result, slot.Delivery):
            # idle/suspended slot state: no operation to narrow.
            raise BrokerError("slot-unavailable")
        return result

    def _validate_operation_at(self, operation, registry, wall, *,
                               expected_label=None):
        if operation.get("host_id") != registry.host_id:
            raise BrokerError("operation-environment-invalid")
        if operation.get("host_epoch") != registry.epoch:
            raise BrokerError("host-epoch-mismatch")
        if expected_label is not None \
                and _slot_operation_label(operation) != expected_label:
            raise BrokerError("operation-mismatch")
        try:
            envelope.valid_at(operation, wall)
        except envelope.Invalid as exc:
            code = str(exc)
            if code not in ("operation-not-yet-valid", "operation-expired"):
                code = "operation-mismatch"
            raise BrokerError(code) from None

    def _match_operation(self, delivery, request, wall):
        pins = request["pins"]
        slot_pin = pins["slot"]
        if (delivery.version_id != slot_pin["version_id"]
                or delivery.sha256 != slot_pin["sha256"]
                or delivery.etag != slot_pin["etag"]):
            raise BrokerError("slot-pin-mismatch")
        operation = delivery.operation
        if operation.get("operation_id") != request["operation_id"]:
            raise BrokerError("operation-mismatch")
        if operation.get("approval") != pins["approval"]:
            raise BrokerError("operation-mismatch")
        registry = self._load_identity()
        self._validate_operation_at(
            operation, registry, wall, expected_label=request["operation"])
        return operation, registry

    # -- replay/idempotency helpers -------------------------------------
    def _state_key(self, service, kind, operation_id):
        if kind == "slot.read":
            return "slot:" + service
        return "operation:" + operation_id

    @staticmethod
    def _pins_fingerprint(kind, operation_id, pins):
        if kind == "slot.read":
            return None
        return hashlib.sha256(_canonical_bytes(
            {"operation_id": operation_id, "pins": pins})).hexdigest()

    def _record_pins_match(self, record, service, request):
        if record.get("service") != service:
            return False
        if request["kind"] == "slot.read":
            return record.get("kind") == "slot.read"
        if record.get("kind") != "operation":
            return False
        if record.get("operation_id") != request["operation_id"]:
            return False
        return record.get("pins") == request["pins"]

    def _client_config_view(self, service):
        entry = self.config["services"][service]
        files = {"slot": entry["slot_file"]}
        if entry["operation_file"] is not None:
            files["operation"] = entry["operation_file"]
        return {"schema": creds.BROKER_CLIENT_SCHEMA,
                "role": _service_role(service),
                "broker_socket": self.config["socket_path"],
                "credentials_files": files,
                "ttl_seconds": TTL_SECONDS,
                "refresh_margin_seconds": REFRESH_MARGIN_SECONDS,
                "region": REGION,
                "owner_uid": (entry["uid"] if os.name == "posix" else None),
                "owner_gid": (entry["gid"] if os.name == "posix" else None)}

    def _idempotent_response_if_intact(self, service, request, record, wall):
        if record.get("state") != "issued":
            return None
        if not record.get("generation") or not record.get("session_name"):
            return None
        try:
            expiry = dt.datetime.fromisoformat(
                str(record.get("expires_at")).replace("Z", "+00:00"))
            if expiry.tzinfo is None:
                return None
        except ValueError:
            return None
        kind = request["kind"]
        purpose = "slot" if kind == "slot.read" else "operation"
        try:
            snapshot = creds.read_managed_credentials_v2(
                self._client_config_view(service), purpose=purpose,
                role=_service_role(service), now=wall,
                operation_id=(None if kind == "slot.read"
                              else request["operation_id"]),
                slot_sha256=(None if kind == "slot.read"
                             else request["pins"]["slot"]["sha256"]))
        except creds.CredentialsError:
            return None
        if (snapshot["generation"] != record.get("generation")
                or snapshot["session_name"] != record.get("session_name")
                or snapshot["access_key_id"] != record.get("access_key_id")
                or snapshot["expires_at"].astimezone(
                    dt.timezone.utc).isoformat() != record.get("expires_at")):
            return None
        entry = self.config["services"][service]
        return {
            "schema": RESPONSE_SCHEMA, "status": "ok", "error": None,
            "service": service,
            "purpose": "slot-read" if kind == "slot.read" else "operation",
            "role": _service_role(service),
            "role_arn": _service_role_arn(service),
            "credentials_file": (entry["slot_file"]
                                 if purpose == "slot"
                                 else entry["operation_file"]),
            "access_key_id": snapshot["access_key_id"],
            "expires_at": snapshot["expires_at"].astimezone(
                dt.timezone.utc).isoformat(),
            "generation": snapshot["generation"],
            "session_name": snapshot["session_name"],
            "operation_id": (None if kind == "slot.read"
                             else request["operation_id"]),
            "slot_sha256": (None if kind == "slot.read"
                            else request["pins"]["slot"]["sha256"]),
            # BROKER-D12 (cerrado por indicación Sol High; MAX confirma):
            # SourceIdentity is inherited from Roles Anywhere, never set.
            "source_identity": None,
        }

    def _check_record_horizon(self, record, wall):
        state_name = record.get("state")
        if state_name not in ("pending", "uncertain"):
            return
        # ALTA 2 horizonte (ronda 3):
        # BROKER-D9/D11 (pendiente Sol MAX): no defensible remote-emission
        # bound/reconciliation evidence exists yet; the local clock alone
        # must NEVER release an unreconciled remote emission. Existing/legacy
        # records (including ones without sts_deadline_at/retry_not_before)
        # stay blocked until explicit reconciliation; the persisted fixed
        # bound is not shortened for prior records nor extended after
        # exceptions.
        del wall
        raise BrokerError("operation-uncertain", "uncertain")

    # -- H-2: bounded reconciliation of pending/uncertain records ---------
    def _note_transition(self, record, new_state, reason, wall):
        """Bounded durable transition log (in the record) + audit event."""
        old_state = record.get("state")
        log = list(record.get("transitions") or ())[
            -(MAX_RECORD_TRANSITIONS - 1):]
        stamp = wall.astimezone(dt.timezone.utc).isoformat()
        log.append({"at": stamp, "from": old_state, "to": new_state,
                    "reason": reason})
        record["transitions"] = log
        record["state"] = new_state
        self._emit_audit({
            "event": "sts-broker-reconcile", "time_utc": stamp,
            "service": record.get("service"), "kind": record.get("kind"),
            "operation_id": record.get("operation_id"),
            "issuance": record.get("issuance"),
            "from": old_state, "to": new_state, "reason": reason,
            "reconcile_retries": record.get("reconcile_retries", 0)})

    def _reconcile_alert(self, record, reason, wall):
        """One alert per (record, reason); manual procedure in the doc."""
        if record.get("alert_reason") == reason:
            return
        stamp = wall.astimezone(dt.timezone.utc).isoformat()
        record["alert_reason"] = reason
        self._emit_audit({
            "event": "sts-broker-reconcile-alert", "time_utc": stamp,
            "service": record.get("service"), "kind": record.get("kind"),
            "operation_id": record.get("operation_id"),
            "issuance": record.get("issuance"),
            "state": record.get("state"), "reason": reason,
            "action": "manual-reconciliation-required"})
        try:
            self.state.save()
        except BrokerError:
            pass

    def _published_emission(self, service, request, record):
        """Return the on-disk pair snapshot IF it is this record's session.

        Read-only evidence that the emission happened AND was published:
        the managed pair is fully custody-validated (expiry check off, an
        expired session still proves it was emitted) and its sidecar
        ``session_name`` equals the record's deterministic session name.
        """
        if not record.get("session_name"):
            return None
        kind = request["kind"]
        try:
            snapshot = creds.read_managed_credentials_v2(
                self._client_config_view(service),
                purpose=("slot" if kind == "slot.read" else "operation"),
                role=_service_role(service),
                operation_id=(None if kind == "slot.read"
                              else request["operation_id"]),
                slot_sha256=(None if kind == "slot.read"
                             else request["pins"]["slot"]["sha256"]),
                check_expiry=False)
        except creds.CredentialsError:
            return None
        if snapshot.get("session_name") != record.get("session_name"):
            return None
        return snapshot

    @staticmethod
    def _reconcile_backoff(retries):
        return min(RECONCILE_BACKOFF_BASE_SECONDS * (2 ** retries),
                   RECONCILE_BACKOFF_CAP_SECONDS)

    def _reconcile_record(self, service, request, key, record, wall, audit):
        """BROKER-D9/D11 H-2: decide a pending/uncertain record durably.

        1. Emission recorded as published -> adopt it (never re-emit).
        2. Explicit STS rejection recorded (``not-emitted``) -> release to
           ``failed`` once the bounded backoff passed, at most
           ``MAX_RECONCILE_RETRIES`` times per episode.
        3. Anything else stays blocked (alert; manual procedure).
        The local clock alone never releases; it only delays case 2.
        """
        if record.get("state") not in ("pending", "uncertain"):
            return record
        snapshot_before = copy.deepcopy(record)

        def commit(candidate):
            self.state.records[key] = candidate
            try:
                self.state.save()
            except BrokerError:
                self.state.records[key] = snapshot_before
                raise
            return candidate

        published = self._published_emission(service, request, record)
        if published is not None:
            candidate = copy.deepcopy(record)
            self._note_transition(
                candidate, "issued", "reconcile-adopted-published", wall)
            candidate.update({
                "expires_at": published["expires_at"].astimezone(
                    dt.timezone.utc).isoformat(),
                "generation": published["generation"],
                "access_key_id": published["access_key_id"],
                "error": None})
            candidate.pop("reconcile_retries", None)
            candidate.pop("alert_reason", None)
            audit["reconciliation"] = "adopted"
            return commit(candidate)
        if (record["state"] == "uncertain"
                and record.get("emission_evidence") == EVIDENCE_NOT_EMITTED):
            retries = record.get("reconcile_retries", 0)
            if not _is_int(retries, nonnegative=True) \
                    or retries >= MAX_RECONCILE_RETRIES:
                audit["reconciliation"] = "retries-exhausted"
                self._reconcile_alert(
                    record, "reconcile-retries-exhausted", wall)
                raise BrokerError("operation-uncertain", "uncertain")
            try:
                marked = ReplayState._parse_record_time(
                    record.get("uncertain_at"))
            except BrokerError:
                audit["reconciliation"] = "evidence-incomplete"
                self._reconcile_alert(record, "evidence-incomplete", wall)
                raise BrokerError("operation-uncertain", "uncertain") \
                    from None
            if wall < marked + dt.timedelta(
                    seconds=self._reconcile_backoff(retries)):
                audit["reconciliation"] = "backoff"
                raise BrokerError("operation-uncertain", "uncertain")
            candidate = copy.deepcopy(record)
            self._note_transition(
                candidate, "failed", "reconcile-released-not-emitted", wall)
            candidate["error"] = "reconcile-released"
            candidate["reconcile_retries"] = retries + 1
            candidate.pop("alert_reason", None)
            audit["reconciliation"] = "released"
            return commit(candidate)
        reason = ("emitted-credentials-unrecoverable"
                  if record.get("emission_evidence")
                  == EVIDENCE_EMITTED_UNPUBLISHED
                  else "emission-ambiguous")
        audit["reconciliation"] = reason
        self._reconcile_alert(record, reason, wall)
        self._check_record_horizon(record, wall)
        return record

    def _stabilize_uncertain_bound(self, pending, fallback_wall=None):
        # BROKER-D9/D11 (pendiente Sol MAX): fill a missing conservative
        # informational bound once; never extend an existing fixed bound
        # after a late exception, and never shorten prior records. The
        # bound is informational only: pending/uncertain remains blocked
        # by _check_record_horizon until reconciliation.
        if pending.get("retry_not_before") is not None:
            return
        try:
            attempt = ReplayState._parse_record_time(
                pending.get("attempt_at"))
        except BrokerError:
            attempt = fallback_wall
        if attempt is None:
            return
        pending["retry_not_before"] = (
            attempt + dt.timedelta(seconds=LEGACY_RETRY_SECONDS)).astimezone(
                dt.timezone.utc).isoformat()

    def _raise_uncertain_with_conservative_retry(
            self, pending, fallback_wall=None):
        self._stabilize_uncertain_bound(pending, fallback_wall)

    def _revoke_pair(self, purpose_file):
        try:
            creds.revoke_managed_pair(
                purpose_file, fsync_dir=self.fsync_dir,
                error_sink=self._record_cleanup_failure)
        except Exception as exc:
            self._record_cleanup_failure({
                "operation": "revoke-managed-pair",
                "path": str(purpose_file),
                "error": type(exc).__name__})

    def _budget_error(self, deadline):
        if deadline is not None and self._monotonic() >= deadline:
            return BrokerError("request-deadline-exceeded", "unavailable")
        return None

    def _require_budget(self, deadline):
        error = self._budget_error(deadline)
        if error is not None:
            raise error

    def _delivery_error(self, delivery_check, deadline):
        error = self._budget_error(deadline)
        if error is not None:
            return error
        if delivery_check is not None:
            try:
                deliverable = delivery_check()
            except Exception:
                deliverable = False
            if not deliverable:
                return BrokerError("delivery-failed", "unavailable")
        return self._budget_error(deadline)

    def _check_staging_before_emission(self, purpose_file, entry):
        parent = Path(purpose_file).parent
        mount = self._staging_dirs.get(parent)
        if mount is None:
            raise BrokerError("invalid-broker-custody", "unavailable")
        try:
            mount.verify_correspondence()
        except creds.CredentialsError as exc:
            code = (exc.code if exc.code == "staging-mount-mismatch"
                    else "invalid-broker-custody")
            raise BrokerError(code, "unavailable") from None
        return mount

    def _write_managed_pair(self, purpose_file, ini_bytes, sidecar, entry):
        import inspect
        kwargs = {
            "owner_uid": entry["uid"], "owner_gid": entry["gid"],
            "fsync_dir": self.fsync_dir,
        }
        try:
            params = inspect.signature(self.pair_writer).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD
                             for p in params.values())
        except (TypeError, ValueError):
            params, has_var_kw = {}, True
        mount = self._staging_dirs.get(Path(purpose_file).parent)
        if has_var_kw or "staging_dir" in params:
            kwargs["staging_dir"] = str(
                mount.staging_dir if mount is not None else self.staging_dir)
        if has_var_kw or "staging_mount" in params:
            kwargs["staging_mount"] = mount
        if has_var_kw or "expected_uid" in params:
            kwargs["expected_uid"] = self.expected_uid
        if has_var_kw or "error_sink" in params:
            kwargs["error_sink"] = self._record_cleanup_failure
        self.pair_writer(purpose_file, ini_bytes, sidecar, **kwargs)

    def _check_rate(self, bucket, uid, wall_mono, limit):
        queue = bucket.get(uid)
        if queue is None:
            queue = deque()
            bucket[uid] = queue
        cutoff = wall_mono - RATE_WINDOW_SECONDS
        while queue and queue[0] <= cutoff:
            queue.popleft()
        if len(queue) >= limit:
            raise BrokerError("rate-limited")
        queue.append(wall_mono)

    # -- central control barrier ----------------------------------------
    def _control_barrier(self, request, operation, *, deadline=None,
                         sts_deadline_mono=None, expiry=None,
                         delivery_check=None, expiry_error=None,
                         require_margin=True, mount=None):
        """One centralized barrier: re-read identity -> sample clock ->
        validate window/epoch/expiry/margin/budget/correspondence/disconnect
        -> return the sample for the caller to act on.

        BROKER-D18 (pendiente Sol MAX): window is inclusive
        [not_before, claim_before], epoch/identity are re-read every time.
        Applied before STS, before the first publication rename, and at the
        common ok output (including idempotent replay).
        """
        registry = self._load_identity()
        wall = self._fresh_clock()
        now_mono = self._monotonic()
        if sts_deadline_mono is not None and now_mono >= sts_deadline_mono:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        if deadline is not None and now_mono >= deadline:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        if operation is not None:
            self._validate_operation_at(
                operation, registry, wall,
                expected_label=request["operation"])
        if expiry is not None:
            exp = expiry
            if isinstance(exp, str):
                try:
                    exp = dt.datetime.fromisoformat(
                        exp.replace("Z", "+00:00"))
                except ValueError:
                    raise BrokerError(
                        "state-invalid", "unavailable") from None
            if not isinstance(exp, dt.datetime) or exp.tzinfo is None:
                raise BrokerError("state-invalid", "unavailable")
            default_code = ("operation-expired" if operation is not None
                            else "operation-already-issued")
            try:
                effective = creds.effective_expiry(
                    exp, now=wall, ttl_seconds=TTL_SECONDS, skew_seconds=0)
            except ValueError:
                raise BrokerError(expiry_error or default_code) from None
            if require_margin and effective <= wall + dt.timedelta(
                    seconds=REFRESH_MARGIN_SECONDS):
                raise BrokerError(expiry_error or default_code)
        if mount is not None:
            try:
                mount.verify_correspondence()
            except creds.CredentialsError as exc:
                code = (exc.code if exc.code == "staging-mount-mismatch"
                        else "invalid-broker-custody")
                raise BrokerError(code, "unavailable") from None
        if delivery_check is not None:
            try:
                deliverable = bool(delivery_check())
            except Exception:
                deliverable = False
            if not deliverable:
                raise BrokerError("delivery-failed", "unavailable")
        now_mono = self._monotonic()
        if sts_deadline_mono is not None and now_mono >= sts_deadline_mono:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        if deadline is not None and now_mono >= deadline:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        return wall, registry

    def _set_pending_failed(self, key, pending, barrier_snapshot, code):
        snapshot = dict(barrier_snapshot)
        pending["state"] = "failed"
        pending["error"] = code
        # A definitive failure ends the uncertain episode (H-2 retry budget).
        pending.pop("reconcile_retries", None)
        self.state.records[key] = pending
        try:
            self.state.save()
            return True
        except BrokerError:
            self.state.records[key] = snapshot
            return False

    def _set_pending_uncertain(self, key, pending, barrier_snapshot, code,
                               evidence=EVIDENCE_UNKNOWN):
        snapshot = dict(barrier_snapshot)
        pending["state"] = "uncertain"
        pending["error"] = code
        # H-2 durable evidence for the bounded reconciliation.
        pending["emission_evidence"] = evidence
        try:
            pending["uncertain_at"] = self._now().astimezone(
                dt.timezone.utc).isoformat()
        except Exception:
            pass
        log = list(pending.get("transitions") or ())[
            -(MAX_RECORD_TRANSITIONS - 1):]
        log.append({"at": pending.get("uncertain_at"), "from": "pending",
                    "to": "uncertain", "reason": code,
                    "evidence": evidence})
        pending["transitions"] = log
        self._stabilize_uncertain_bound(pending)
        self.state.records[key] = pending
        try:
            self.state.save()
            return True
        except BrokerError:
            self.state.records[key] = snapshot
            return False

    # -- main request flow ----------------------------------------------
    def _dispatch(self, service, request, wall, audit, *, deadline=None,
                  delivery_check=None):
        kind = request["kind"]
        operation_id = request["operation_id"]
        pins = request["pins"]
        if pins is not None:
            audit["pins_sha256"] = self._pins_fingerprint(
                kind, operation_id, pins)
            audit["slot_version_id"] = pins["slot"]["version_id"]
            audit["slot_etag"] = pins["slot"]["etag"]
            audit["slot_sha256"] = pins["slot"]["sha256"]
            audit["approval_sha256"] = pins["approval"]["sha256"]
        key = self._state_key(service, kind, operation_id)
        record = self.state.records.get(key)
        if record is not None:
            if not self._record_pins_match(record, service, request):
                raise BrokerError("operation-id-reused")
            # Pending/uncertain record: no local-clock release without a
            # defensible remote bound/reconciliation (BROKER-D9/D11). H-2:
            # bounded reconciliation adopts a published emission, releases
            # an explicitly rejected one once, or stays blocked (alert).
            record = self._reconcile_record(
                service, request, key, record, wall, audit)
        operation = None
        registry = None
        base = None
        if kind == "operation":
            # BROKER-D6 (pendiente Sol MAX): independent slot re-read with
            # the broker base role before any Policy/AssumeRole.
            base = self._base_credentials(wall, deadline=deadline)
            self._require_budget(deadline)
            delivery = self._read_slot_delivery(base, wall, deadline=deadline)
            read_wall = self._fresh_clock()
            operation, registry = self._match_operation(
                delivery, request, read_wall)
            audit["slot_version_id"] = delivery.version_id
            audit["slot_etag"] = delivery.etag
            audit["slot_sha256"] = delivery.sha256
            if record is not None and record.get("pins") != pins:
                raise BrokerError("operation-id-reused")
            derive = (derive_install_policy if request["operation"] == "release.install"
                      else derive_operation_policy)
            policy, policy_json = derive(operation, self._identity_proposal)
            decision_wall = self._fresh_clock()
            self._validate_operation_at(
                operation, self._load_identity(), decision_wall,
                expected_label=request["operation"])
        else:
            self._load_identity()
            decision_wall = self._fresh_clock()
            policy, policy_json = derive_slot_policy(self._identity_proposal)
        self._require_budget(deadline)
        # Common ok replay path: prepare metadata response, then the common
        # final barrier runs immediately before return/send (no I/O between
        # the barrier and the ok action). Pair verification is fresh-read;
        # any delay crossing window/epoch/margin is caught by that barrier.
        if record is not None:
            if record.get("state") == "issued":
                try:
                    expires = ReplayState._parse_record_time(
                        record.get("expires_at"))
                except BrokerError:
                    raise BrokerError(
                        "state-invalid", "unavailable") from None
                if decision_wall < expires - dt.timedelta(
                        seconds=REFRESH_MARGIN_SECONDS):
                    idem = self._idempotent_response_if_intact(
                        service, request, record, decision_wall)
                    if idem is None:
                        raise BrokerError("operation-already-issued")
                    audit["idempotent_replay"] = True
                    audit["generation"] = idem["generation"]
                    audit["expires_at"] = idem["expires_at"]
                    audit["session_name"] = idem["session_name"]
                    audit["role_arn"] = _service_role_arn(service)
                    audit["duration_seconds"] = DURATION_SECONDS
                    audit["issuance"] = record.get("issuance")
                    ctx = {
                        "replay": True, "service": service,
                        "request": request, "operation": operation,
                        "purpose_file": None, "owned_generation": None,
                        "expires_at": idem["expires_at"],
                        "record_key": key,
                        "expiry_error": ("operation-expired"
                                         if operation is not None
                                         else "operation-already-issued"),
                    }
                    return idem, ctx
        audit["policy_sha256"] = hashlib.sha256(
            policy_json.encode("utf-8")).hexdigest()
        audit["policy_bytes"] = len(policy_json.encode("utf-8"))
        audit["role_arn"] = _service_role_arn(service)
        audit["duration_seconds"] = DURATION_SECONDS
        issuance = (record["issuance"] + 1) if record is not None else 1
        session_name = _session_name(service, kind, operation_id, issuance)
        tags = _tags(service, kind, request.get("operation"), operation_id)
        audit["session_name"] = session_name
        # BROKER-D12 (cerrado por indicación Sol High; MAX confirma): the
        # inherited Roles Anywhere SourceIdentity is not overwritten and no
        # deterministic SourceIdentity is sent; attribution is session name
        # + fixed broker tags only.
        audit["source_identity"] = None
        audit["tags"] = ["%s=%s" % (tag["Key"], tag["Value"]) for tag in tags]
        audit["issuance"] = issuance
        # STS emission rate limit per UID (checked before mutating state).
        self._check_rate(self._sts_emissions,
                         self.config["services"][service]["uid"],
                         decision_wall.timestamp(),
                         self.config["rate_limit"]["sts_per_minute"])
        entry = self.config["services"][service]
        purpose_file = entry["slot_file"] if kind == "slot.read" \
            else entry["operation_file"]
        # Preparation (base/S3/policy/staging custody) finishes BEFORE the
        # STS subdeadline is fixed. Only the fixed 15 s STS step (pending
        # save + re-read + AssumeRole) consumes that subdeadline.
        if base is None:
            base = self._base_credentials(decision_wall, deadline=deadline)
        self._require_budget(deadline)
        mount = self._check_staging_before_emission(purpose_file, entry)
        now_mono = self._monotonic()
        if deadline is not None and now_mono >= deadline:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        sts_deadline_mono = now_mono + creds.STS_REQUEST_BUDGET_SECONDS
        if deadline is not None:
            sts_deadline_mono = min(sts_deadline_mono, deadline)
        if sts_deadline_mono <= now_mono:
            raise BrokerError("request-deadline-exceeded", "unavailable")
        # ALTA 2 horizonte: fix and persist the exact STS subdeadline used
        # before saving pending; no extension after a late exception and no
        # shortening of prior records (BROKER-D9/D11 pendiente Sol MAX).
        attempt_wall = self._fresh_clock()
        remaining_secs = max(0.0, sts_deadline_mono - self._monotonic())
        sts_deadline_wall = attempt_wall + dt.timedelta(seconds=remaining_secs)
        sts_deadline_iso = sts_deadline_wall.astimezone(
            dt.timezone.utc).isoformat()
        retry_not_before = (sts_deadline_wall + dt.timedelta(
            seconds=DURATION_SECONDS + EXPIRY_SKEW_SECONDS)).astimezone(
                dt.timezone.utc).isoformat()
        sts = self._sts_client(base, deadline=sts_deadline_mono)
        attempt_iso = attempt_wall.astimezone(dt.timezone.utc).isoformat()
        pending = {
            "service": service, "kind": kind,
            "operation_id": operation_id,
            "operation": request.get("operation"),
            "pins": pins,
            "issuance": issuance, "state": "pending",
            "attempt_at": attempt_iso,
            "sts_deadline_at": sts_deadline_iso,
            "retry_not_before": retry_not_before,
            "session_name": session_name,
            "source_identity": None,
            "role_arn": _service_role_arn(service),
            "expires_at": None, "generation": None,
            "access_key_id": None, "error": None,
        }
        if record is not None:
            pending["first_attempt_at"] = record.get(
                "first_attempt_at", record.get("attempt_at"))
            # H-2: the single reconciliation retry budget and the bounded
            # transition log follow the record across the retry.
            if record.get("reconcile_retries"):
                pending["reconcile_retries"] = record["reconcile_retries"]
            if record.get("transitions"):
                pending["transitions"] = list(
                    record["transitions"])[-(MAX_RECORD_TRANSITIONS - 1):]
        self.state.records[key] = pending
        try:
            # ALTA 4: mandatory durable barrier before any STS call.
            self.state.save()
        except BaseException:
            if record is None:
                self.state.records.pop(key, None)
            else:
                self.state.records[key] = record
            raise
        audit["attempt_at"] = attempt_iso
        audit["sts_deadline_at"] = sts_deadline_iso
        audit["retry_not_before"] = retry_not_before
        pending_barrier = dict(pending)
        # Central pre-STS barrier AFTER pending: identity -> clock ->
        # window/epoch/expiry/budget/subdeadline -> observable disconnect.
        # Expiry/margin does not exist before STS; window/epoch do.
        try:
            self._control_barrier(
                request, operation, deadline=deadline,
                sts_deadline_mono=sts_deadline_mono,
                delivery_check=delivery_check, mount=mount)
        except BrokerError as exc:
            self._set_pending_failed(
                key, pending, pending_barrier, exc.code)
            raise
        call_kwargs = _assume_role_kwargs(
            _service_role_arn(service), session_name, policy_json, tags)
        # BROKER-D5 (pendiente Sol MAX): ExternalId and PermissionsBoundary
        # are not added by default. BROKER-D12 (cerrado por indicación Sol
        # High; MAX confirma): SourceIdentity is inherited from Roles
        # Anywhere and must not be set in a chained AssumeRole.
        from host_agent_sdk import DeadlineExpired, call_with_deadline
        try:
            response = call_with_deadline(
                sts.assume_role, deadline=sts_deadline_mono,
                monotonic=self._monotonic, kwargs=call_kwargs,
                closer=getattr(sts, "close", None),
                late_result_check=False)
        except DeadlineExpired as exc:
            if not exc.invoked:
                self._set_pending_failed(
                    key, pending, pending_barrier, "request-deadline-exceeded")
                raise BrokerError(
                    "request-deadline-exceeded", "unavailable") from None
            # The call may have reached STS: preserve barrier (uncertain),
            # never release on local clock; no publication.
            self._set_pending_uncertain(
                key, pending, pending_barrier, "request-deadline-exceeded")
            raise BrokerError(
                "request-deadline-exceeded", "unavailable") from None
        except Exception as exc:
            error, details = _classify_sts_exception(exc)
            audit.update(details)
            if error.status == "denied":
                self._set_pending_failed(key, pending, pending_barrier,
                                         error.code)
            else:
                self._set_pending_uncertain(
                    key, pending, pending_barrier, error.code,
                    evidence=(EVIDENCE_NOT_EMITTED
                              if _sts_not_emitted(details)
                              else EVIDENCE_UNKNOWN))
            raise error from None
        response_wall = None
        try:
            response_wall = self._fresh_clock()
            if operation is not None:
                self._validate_operation_at(
                    operation, self._load_identity(), response_wall,
                    expected_label=request["operation"])
            parsed = validate_sts_response(
                response, role_arn=_service_role_arn(service),
                session_name=session_name, wall=response_wall)
            now_mono = self._monotonic()
            if now_mono >= sts_deadline_mono or (
                    deadline is not None and now_mono >= deadline):
                raise BrokerError("request-deadline-exceeded", "unavailable")
        except BrokerError as exc:
            audit.update({"sts_request_id": None})
            self._set_pending_uncertain(
                key, pending, pending_barrier, exc.code)
            raise
        audit["sts_request_id"] = parsed["request_id"]
        ini = ("[default]\n"
               "aws_access_key_id = %s\n"
               "aws_secret_access_key = %s\n"
               "aws_session_token = %s\n"
               "region = %s\n") % (
                   parsed["access_key_id"], parsed["secret_access_key"],
                   parsed["session_token"], REGION)
        ini_bytes = ini.encode("utf-8")
        generation = hashlib.sha256(ini_bytes).hexdigest()
        sidecar = {
            "schema": creds.META_SCHEMA_V2,
            "role": _service_role(service),
            "access_key_id": parsed["access_key_id"],
            "expires_at": parsed["expires_at"].astimezone(
                dt.timezone.utc).isoformat(),
            "role_arn": _service_role_arn(service),
            "session_name": session_name,
            "purpose": "slot-read" if kind == "slot.read" else "operation",
            "operation_id": (None if kind == "slot.read" else operation_id),
            "slot_sha256": (None if kind == "slot.read"
                            else pins["slot"]["sha256"]),
            "generation": generation,
        }
        prepared = None
        if self.pair_writer is None:
            try:
                prepared = creds.prepare_managed_pair_v2(
                    purpose_file, ini_bytes, sidecar,
                    owner_uid=entry["uid"], owner_gid=entry["gid"],
                    fsync_dir=self.fsync_dir,
                    staging_dir=str(mount.staging_dir),
                    expected_uid=self.expected_uid,
                    error_sink=self._record_cleanup_failure,
                    staging_mount=mount)
            except Exception as exc:
                code = getattr(exc, "code", None)
                if code not in ("credentials-write-failed",
                                "staging-mount-mismatch"):
                    code = "credentials-write-failed"
                self._set_pending_uncertain(
                    key, pending, pending_barrier, code,
                    evidence=EVIDENCE_EMITTED_UNPUBLISHED)
                raise BrokerError(code, "unavailable") from None
        # Pre-FIRST-RENAME barrier: after STS, response validation and
        # staging preparation; before any publication rename. Checks
        # identity/epoch/window/expiry/margin/budget/mount/disconnect.
        try:
            self._control_barrier(
                request, operation, deadline=deadline,
                expiry=sidecar["expires_at"], delivery_check=delivery_check,
                expiry_error=("operation-expired"
                              if operation is not None
                              else "operation-already-issued"),
                mount=mount)
        except BrokerError as exc:
            if prepared is not None:
                prepared.abort()
            self._set_pending_uncertain(
                key, pending, pending_barrier, exc.code,
                evidence=EVIDENCE_EMITTED_UNPUBLISHED)
            raise
        try:
            if prepared is not None:
                prepared.publish()
            else:
                self._write_managed_pair(
                    purpose_file, ini_bytes, sidecar, entry)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code not in ("credentials-write-failed",
                            "staging-mount-mismatch"):
                code = "credentials-write-failed"
            if prepared is not None:
                prepared.abort()
            self._set_pending_uncertain(
                key, pending, pending_barrier, code,
                evidence=EVIDENCE_EMITTED_UNPUBLISHED)
            raise BrokerError(code, "unavailable") from None
        # Emission published: the uncertain episode (if any) is over.
        for stale in ("reconcile_retries", "emission_evidence",
                      "uncertain_at", "alert_reason"):
            pending.pop(stale, None)
        pending.update({
            "state": "issued",
            "expires_at": sidecar["expires_at"],
            "generation": generation,
            "access_key_id": parsed["access_key_id"],
            "error": None,
        })
        self.state.records[key] = pending
        try:
            self.state.save()
        except BrokerError:
            # Transition save failed: disk remains pending (barrier) and
            # own publication is rolled back/restored if verifiable.
            if prepared is not None:
                prepared.rollback_after_commit()
            else:
                try:
                    creds.revoke_managed_pair_if_generation(
                        purpose_file, generation,
                        expected_uid=(entry["uid"] if os.name == "posix"
                                      else None),
                        expected_gid=(entry["gid"] if os.name == "posix"
                                      else None),
                        error_sink=self._record_cleanup_failure,
                        dir_fd=mount.target_fd)
                except Exception:
                    pass
            self.state.records[key] = dict(pending_barrier)
            raise
        if prepared is not None:
            prepared.finalize()
        audit["generation"] = generation
        audit["expires_at"] = sidecar["expires_at"]
        response = {
            "schema": RESPONSE_SCHEMA, "status": "ok", "error": None,
            "service": service,
            "purpose": sidecar["purpose"],
            "role": _service_role(service),
            "role_arn": sidecar["role_arn"],
            "credentials_file": purpose_file,
            "access_key_id": sidecar["access_key_id"],
            "expires_at": sidecar["expires_at"],
            "generation": generation,
            "session_name": session_name,
            "operation_id": sidecar["operation_id"],
            "slot_sha256": sidecar["slot_sha256"],
            # BROKER-D12 (cerrado por indicación Sol High; MAX confirma):
            # inherited Roles Anywhere identity, never overwritten here.
            "source_identity": None,
        }
        ctx = {
            "replay": False, "service": service, "request": request,
            "operation": operation, "purpose_file": purpose_file,
            "owned_generation": generation, "expires_at": sidecar["expires_at"],
            "record_key": key, "prepared": prepared, "entry": entry,
            "mount": mount,
            "expiry_error": ("operation-expired" if operation is not None
                             else "operation-already-issued"),
        }
        return response, ctx

    def _error_response(self, service, parsed_request, error):
        role = _service_role(service) if service in SERVICES else None
        return {
            "schema": RESPONSE_SCHEMA, "status": error.status,
            "error": error.code if _ERROR_RE.fullmatch(error.code)
            else "internal-error",
            "service": service if service in SERVICES else None,
            "purpose": (None if parsed_request is None else
                        ("slot-read" if parsed_request["kind"] == "slot.read"
                         else "operation")),
            "role": role,
            "role_arn": (_service_role_arn(service)
                         if service in SERVICES else None),
            "credentials_file": None,
            "access_key_id": None, "expires_at": None, "generation": None,
            "session_name": None,
            "operation_id": None,
            "slot_sha256": None,
            "source_identity": None,
        }

    def _process_locked(self, peer, frame, *, deadline, delivery_check):
        pid = peer.get("pid")
        uid = peer.get("uid")
        gid = peer.get("gid")
        service = None
        if _is_int(pid, positive=True) and _is_int(uid, nonnegative=True) \
                and _is_int(gid, nonnegative=True):
            service = self.peer_table.get((uid, gid))
        if service is None:
            audit = {
                "event": "sts-broker", "time_utc": dt.datetime.now(
                    dt.timezone.utc).isoformat(),
                "peer_pid": pid, "peer_uid": uid, "peer_gid": gid,
                "service": None, "kind": None, "operation": None,
                "operation_id": None, "status": "denied",
                "error": "unauthorized-peer",
            }
            return {"ok": False, "response": None, "ctx": None,
                    "audit": audit}
        audit = {
            "event": "sts-broker", "peer_pid": pid, "peer_uid": uid,
            "peer_gid": gid, "service": service, "kind": None,
            "operation": None, "operation_id": None, "pins_sha256": None,
            "slot_version_id": None, "slot_etag": None, "slot_sha256": None,
            "approval_sha256": None, "policy_sha256": None,
            "policy_bytes": None, "role_arn": _service_role_arn(service),
            "duration_seconds": DURATION_SECONDS, "session_name": None,
            "tags": None, "source_identity": None, "generation": None,
            "expires_at": None, "status": None, "error": None,
            "sts_request_id": None, "sts_error_code": None,
            "sts_http_status": None, "issuance": None,
        }
        parsed_request = None
        try:
            try:
                wall = self.clock.check()
            except envelope.Invalid:
                raise BrokerError("clock-not-synchronized") from None
            audit["time_utc"] = wall.isoformat()
            self._check_rate(self._requests, uid, wall.timestamp(),
                             self.config["rate_limit"][
                                 "requests_per_minute"])
            parsed_request = parse_request(frame, service=service)
            audit["kind"] = parsed_request["kind"]
            audit["operation"] = parsed_request["operation"]
            audit["operation_id"] = parsed_request["operation_id"]
            self._require_budget(deadline)
            response, ctx = self._dispatch(
                service, parsed_request, wall, audit,
                deadline=deadline, delivery_check=delivery_check)
            return {"ok": True, "response": response, "ctx": ctx,
                    "audit": audit, "service": service,
                    "request": parsed_request}
        except BrokerError as exc:
            audit["status"] = exc.status
            audit["error"] = exc.code
            if not audit.get("time_utc"):
                try:
                    audit["time_utc"] = self._now().astimezone(
                        dt.timezone.utc).isoformat()
                except Exception:
                    pass
            return {"ok": False,
                    "response": self._error_response(
                        service, parsed_request, exc),
                    "ctx": None, "audit": audit}
        except Exception:
            audit["status"] = "unavailable"
            audit["error"] = "internal-error"
            if not audit.get("time_utc"):
                try:
                    audit["time_utc"] = dt.datetime.now(
                        dt.timezone.utc).isoformat()
                except Exception:
                    pass
            return {"ok": False,
                    "response": self._error_response(
                        service, parsed_request,
                        BrokerError("internal-error", "unavailable")),
                    "ctx": None, "audit": audit}

    def _last_ok_barrier(self, outcome, deadline, delivery_check):
        ctx = outcome["ctx"]
        self._control_barrier(
            ctx["request"], ctx["operation"], deadline=deadline,
            expiry=ctx["expires_at"], delivery_check=delivery_check,
            expiry_error=ctx.get("expiry_error"),
            mount=(None if ctx.get("replay") else ctx.get("mount")))

    def _retire_new_generation_locked(self, ctx, error_code):
        if ctx.get("replay"):
            return False
        key = ctx.get("record_key")
        record = self.state.records.get(key) if key is not None else None
        if isinstance(record, dict) and record.get("state") == "issued" \
                and record.get("generation") == ctx.get("owned_generation"):
            record["state"] = "uncertain"
            record["error"] = error_code
            record["emission_evidence"] = EVIDENCE_EMITTED_UNPUBLISHED
            try:
                record["uncertain_at"] = self._now().astimezone(
                    dt.timezone.utc).isoformat()
            except Exception:
                pass
            self._stabilize_uncertain_bound(record)
            self.state.records[key] = record
            try:
                self.state.save()
            except BrokerError:
                # Disk may still say issued, but own generation is retired
                # below: replay intact-check fails closed, never emits STS.
                pass
        prepared = ctx.get("prepared")
        if prepared is not None:
            try:
                prepared.rollback_after_commit()
            except Exception:
                pass
            return True
        entry = ctx.get("entry")
        mount = ctx.get("mount")
        try:
            creds.revoke_managed_pair_if_generation(
                ctx["purpose_file"], ctx["owned_generation"],
                expected_uid=(entry["uid"] if entry is not None
                              and os.name == "posix" else None),
                expected_gid=(entry["gid"] if entry is not None
                              and os.name == "posix" else None),
                error_sink=self._record_cleanup_failure,
                dir_fd=(mount.target_fd if mount is not None
                        and os.name == "posix" else None))
        except Exception:
            pass
        return True

    def _handle_ok_barrier_failure_locked(self, outcome, exc):
        ctx = outcome["ctx"]
        audit = outcome["audit"]
        self._retire_new_generation_locked(ctx, exc.code)
        audit["status"] = exc.status
        audit["error"] = exc.code if _ERROR_RE.fullmatch(exc.code) \
            else "internal-error"
        outcome["response"] = self._error_response(
            ctx["service"], ctx["request"], exc)
        outcome["ok"] = False
        outcome["ctx"] = None
        return outcome

    def _handle_delivery_failure_locked(self, outcome, reason):
        ctx = outcome.get("ctx")
        audit = outcome["audit"]
        if ctx is None:
            return
        if ctx.get("replay"):
            # Failed replay must NOT retire another generation.
            audit["status"] = "unavailable"
            audit["error"] = reason if _ERROR_RE.fullmatch(reason) \
                else "delivery-failed"
        else:
            self._retire_new_generation_locked(ctx, reason)
            audit["status"] = "uncertain"
            audit["error"] = reason if _ERROR_RE.fullmatch(reason) \
                else "delivery-failed"
        outcome["ok"] = False
        outcome["ctx"] = None

    def _finish_error_send(self, conn, response, deadline):
        if response is None:
            return False
        raw = _canonical_bytes(response) + b"\n"
        if len(raw) > MAX_FRAME_BYTES + 1:
            return False
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            return False
        try:
            conn.settimeout(remaining)
            conn.sendall(raw)
            if self._monotonic() > deadline:
                return False
            try:
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            return True
        except Exception:
            return False

    def process_request(self, peer, frame, *, deadline=None,
                        delivery_check=None):
        """Process one authorized/unauthorized peer frame; None = closed."""
        if deadline is None:
            deadline = self._monotonic() + REQUEST_BUDGET_SECONDS
        with self._lock:
            outcome = self._process_locked(
                peer, frame, deadline=deadline,
                delivery_check=delivery_check)
            if not outcome["ok"]:
                self._emit_audit(outcome["audit"])
                return outcome["response"]
            try:
                self._last_ok_barrier(outcome, deadline, delivery_check)
            except BrokerError as exc:
                self._handle_ok_barrier_failure_locked(outcome, exc)
                self._emit_audit(outcome["audit"])
                return outcome["response"]
            outcome["audit"]["status"] = "ok"
            outcome["audit"]["error"] = None
            self._emit_audit(outcome["audit"])
            return outcome["response"]

    # -- socket transport -----------------------------------------------
    def _peer_from_connection(self, conn):
        if not hasattr(socket, "SO_PEERCRED"):
            raise BrokerError("peer-credentials-unavailable", "unavailable")
        size = struct.calcsize("3i")
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, size)
        pid, uid, gid = struct.unpack("3i", raw)
        return {"pid": pid, "uid": uid, "gid": gid}

    def _connection_alive(self, conn):
        if conn is None or os.name != "posix" \
                or not hasattr(select, "poll") or not hasattr(conn, "fileno"):
            return True
        try:
            poller = select.poll()
            poller.register(
                conn, select.POLLHUP | select.POLLERR | select.POLLNVAL)
            events = poller.poll(0)
        except Exception:
            return True
        for _fd, event in events:
            if event & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                return False
        return True

    def handle_connection(self, conn):
        deadline = self._monotonic() + REQUEST_BUDGET_SECONDS
        try:
            peer = self._peer_from_connection(conn)
        except Exception:
            try:
                conn.close()
            except OSError:
                pass
            return
        # Identity from SO_PEERCRED only; unauthorized peers are closed
        # without reading a frame, touching files or calling STS.
        authorized = (self.peer_table.get((peer["uid"], peer["gid"]))
                      if _is_int(peer["pid"], positive=True) else None)
        if authorized is None:
            try:
                self.process_request(peer, b"", deadline=deadline)
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
            return
        outcome = None
        sent_ok = False
        try:
            read_deadline = min(
                deadline, self._monotonic() + READ_DEADLINE_SECONDS)
            buf = bytearray()
            while len(buf) < MAX_FRAME_BYTES + 1:
                remaining = read_deadline - self._monotonic()
                if remaining <= 0:
                    raise TimeoutError("frame-read-deadline-expired")
                conn.settimeout(remaining)
                chunk = conn.recv(MAX_FRAME_BYTES + 1 - len(buf))
                if not chunk:
                    break
                buf.extend(chunk)
                if b"\n" in buf:
                    break

            def delivery_check():
                return (self._monotonic() < deadline
                        and self._connection_alive(conn))

            with self._lock:
                outcome = self._process_locked(
                    peer, bytes(buf), deadline=deadline,
                    delivery_check=delivery_check)
                if not outcome["ok"]:
                    self._emit_audit(outcome["audit"])
                    self._finish_error_send(
                        conn, outcome["response"], deadline)
                    return
                response = outcome["response"]
                raw = _canonical_bytes(response) + b"\n"
                if len(raw) > MAX_FRAME_BYTES + 1:
                    exc = BrokerError("response-too-large", "unavailable")
                    self._handle_ok_barrier_failure_locked(outcome, exc)
                    self._emit_audit(outcome["audit"])
                    self._finish_error_send(
                        conn, outcome["response"], deadline)
                    return
                # Prepare raw response BEFORE the final barrier; after the
                # barrier only sendall runs (audit I/O is emitted after the
                # effective delivery result is known).
                try:
                    self._last_ok_barrier(outcome, deadline, delivery_check)
                except BrokerError as exc:
                    self._handle_ok_barrier_failure_locked(outcome, exc)
                    self._emit_audit(outcome["audit"])
                    self._finish_error_send(
                        conn, outcome["response"], deadline)
                    return
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    self._handle_delivery_failure_locked(
                        outcome, "request-deadline-exceeded")
                    self._emit_audit(outcome["audit"])
                    return
                try:
                    conn.settimeout(remaining)
                    conn.sendall(raw)
                    if self._monotonic() > deadline:
                        raise TimeoutError("response-deadline-expired")
                except Exception:
                    self._handle_delivery_failure_locked(
                        outcome, "delivery-failed")
                    self._emit_audit(outcome["audit"])
                    return
                sent_ok = True
                outcome["audit"]["status"] = "ok"
                outcome["audit"]["error"] = None
                self._emit_audit(outcome["audit"])
                try:
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
        except Exception:
            if outcome is not None and outcome.get("ok") and not sent_ok:
                with self._lock:
                    self._handle_delivery_failure_locked(
                        outcome, "delivery-failed")
                    self._emit_audit(outcome["audit"])
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def serve(self, listen_socket):
        if os.name != "posix" or not hasattr(socket, "SO_PEERCRED"):
            raise BrokerError("peer-credentials-unavailable", "unavailable")
        while True:
            try:
                conn, _address = listen_socket.accept()
            except KeyboardInterrupt:
                break
            except OSError:
                break
            self.handle_connection(conn)


def activated_socket():
    """Validate systemd socket activation (LISTEN_PID/LISTEN_FDS=1, fd 3)."""
    if os.name != "posix" or not hasattr(socket, "SO_PEERCRED"):
        raise BrokerError("peer-credentials-unavailable", "unavailable")
    if os.environ.get("LISTEN_PID") != str(os.getpid()) \
            or os.environ.get("LISTEN_FDS") != "1":
        raise BrokerError("socket-activation-invalid", "unavailable")
    try:
        sock = socket.socket(fileno=3)
    except OSError:
        raise BrokerError("socket-activation-invalid", "unavailable") from None
    try:
        if sock.family != socket.AF_UNIX:
            raise BrokerError("socket-activation-invalid", "unavailable")
        if (sock.type & socket.SOCK_STREAM) != socket.SOCK_STREAM:
            raise BrokerError("socket-activation-invalid", "unavailable")
        acceptconn = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        if acceptconn != 1:
            raise BrokerError("socket-activation-invalid", "unavailable")
    except BrokerError:
        sock.close()
        raise
    except OSError:
        sock.close()
        raise BrokerError("socket-activation-invalid", "unavailable") from None
    return sock


def from_config_path(config_path, *, expected_uid=0, **kwargs):
    config = load_config(config_path, expected_uid=expected_uid)
    return Broker(config, expected_uid=expected_uid, **kwargs)


def main(argv=None):
    # BROKER-D1/D11/D15/D16 (pendiente Sol MAX): root host-local service
    # entrypoint, socket activation from LISTEN_PID/LISTEN_FDS/fd3 only;
    # offline tests do not accredit live A-2/A-5/A-12.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        broker = from_config_path(args.config, expected_uid=0,
                                  audit_log=True,
                                  log_sink=sys.stderr.write)
        sock = activated_socket()
        broker.serve(sock)
    except BrokerError as exc:
        print(json.dumps({"error": exc.code}, sort_keys=True),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
