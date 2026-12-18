"""Per-operation executor session policy, built and validated offline.

The executor identity policy in
``infra/iam/bakata-host-agent-identity.proposed.json`` is only the maximum
prefix bound for one host. This module builds the *session* policy for one
already-read operation so that, when a credential provider can impose it
(an STS/broker session taking a ``Policy`` parameter; see
``narrowed_s3_client``), the resulting session can reach exactly:

- ``s3:GetObject`` on the exact slot key (re-read under the local guard);
- ``s3:GetObjectVersion`` on the exact approval key pinned by the
  operation (``approvals/<operation_id>.json``; the application still pins
  VersionId and SHA-256 inside that key);
- ``s3:GetObjectVersion`` on the exact artifact key pinned by a
  ``release.stage`` operation (``artifacts/<composite_digest>.zip``), and
  on no artifact at all for ``observe`` or ``release.install`` (the install
  runs through the fixed privileged installer, which has its own identity);
- ``s3:GetObject`` on the exact claim and receipt keys of this
  ``operation_id`` only;
- ``s3:PutObject`` create-only on those two exact keys, with the same
  conditions as the identity policy (``s3:if-none-match="*"`` and
  ``s3:x-amz-server-side-encryption="AES256"``).

Statements are grouped by (action, condition) -- three statements total --
so the compact JSON stays under the 2048-character STS session-policy
limit a provider must impose; grouping changes no grant.

No ``List*``, ``Delete*``, ``CopyObject``, wildcard action/resource, other
``operation_id``, other host or other prefix is ever generated. The module
validates the generated policy twice before returning it: it must equal the
exact expected statement set for the operation, and every statement must be
covered by the executor identity policy (no new ``Allow`` -- conditions
included). Effective enforcement in AWS still depends on the live
Roles Anywhere/STS provider and is a live-accreditation gate; this module
imports no AWS SDK and never calls AWS itself. Providers are injected, so
offline tests drive the whole construction with fakes that record the
policy they were asked to impose.
"""
import json

import host_agent_catalog as catalog
import host_agent_envelope as envelope
import host_agent_iam as iam
import host_agent_slot as slot

POLICY_VERSION = iam.POLICY_VERSION
BUCKET_ARN = iam.BUCKET_ARN
EXECUTOR_ROLE_ARN = iam.EXECUTOR_ROLE_ARN
ROLE_SESSION_NAME = "bakata-host-agent-executor"
SESSION_DURATION_SECONDS = 900
# sts:AssumeRole Policy parameter limit; a policy that cannot be imposed
# by a provider must fail closed here rather than be truncated. The bound
# is exclusive: a compact policy of exactly 2048 bytes is rejected too
# (the legitimate observe/stage policies are 1608/1793 bytes).
MAX_POLICY_BYTES = 2048


class SessionPolicyError(ValueError):
    """Fail closed; ``code`` is a stable, secret-free reason string."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class SessionPolicyUnavailable(SessionPolicyError):
    """The injected provider cannot impose the narrowed session."""


def _read_condition():
    return {"StringEquals": {"s3:ResourceAccount": slot.ACCOUNT}}


def _write_condition():
    return {"StringEquals": {
        "s3:ResourceAccount": slot.ACCOUNT,
        "s3:if-none-match": "*",
        "s3:x-amz-server-side-encryption": "AES256"}}


def _statement(sid, action, resources, condition):
    if isinstance(resources, str):
        resources = [resources]
    return {"Sid": sid, "Effect": "Allow", "Action": action,
            "Resource": [BUCKET_ARN + "/" + resource
                         for resource in resources],
            "Condition": condition}


def _policy(operation_id, host_id, artifact_digests):
    prefix = slot.PREFIX + host_id + "/"
    versioned = [prefix + "approvals/" + operation_id + ".json"]
    versioned += [prefix + "artifacts/" + digest + ".zip"
                  for digest in artifact_digests]
    statements = [
        _statement("ReadExactObjects", "s3:GetObject", [
            prefix + "slot.json",
            prefix + "claims/" + operation_id + ".json",
            prefix + "receipts/" + operation_id + ".json",
        ], _read_condition()),
        _statement("ReadPinnedObjectVersions", "s3:GetObjectVersion",
                   versioned, _read_condition()),
        _statement("CreateExactClaimReceipt", "s3:PutObject", [
            prefix + "claims/" + operation_id + ".json",
            prefix + "receipts/" + operation_id + ".json",
        ], _write_condition()),
    ]
    return {"Version": POLICY_VERSION, "Statement": statements}


def _check_host(host_id):
    # Monohost proposal: only the host pinned by the executor identity
    # proposal may ever be narrowed to, never any well-formed host id.
    if host_id != iam.HOST_ID:
        raise SessionPolicyError("invalid-host-id")
    return host_id


def _check_digests(digests):
    checked = []
    for digest in digests:
        if not envelope._matches(digest, envelope.HEX64):
            raise SessionPolicyError("invalid-artifact-digest")
        if digest in checked:
            raise SessionPolicyError("invalid-artifact-digest")
        checked.append(digest)
    return tuple(checked)


def _operation_parts(operation, host_id):
    """Return (operation_id, host_id, artifact_digests) or fail closed."""
    if type(operation) is not dict:
        raise SessionPolicyError("invalid-operation")
    operation_id = operation.get("operation_id")
    if not envelope._matches(operation_id, envelope.HEX64):
        raise SessionPolicyError("invalid-operation-id")
    operation_host = _check_host(operation.get("host_id"))
    if host_id is not None:
        _check_host(host_id)
        if host_id != operation_host:
            raise SessionPolicyError("host-mismatch")
    approval = operation.get("approval")
    if type(approval) is not dict or set(approval) != {"version_id", "sha256"}:
        raise SessionPolicyError("invalid-approval-reference")
    try:
        envelope.opaque_version(approval.get("version_id"))
    except envelope.Invalid:
        raise SessionPolicyError("invalid-approval-reference") from None
    if not envelope._matches(approval.get("sha256"), envelope.HEX64):
        raise SessionPolicyError("invalid-approval-reference")
    kind = operation.get("type")
    params = operation.get("parameters")
    if kind == catalog.OBSERVE:
        if type(params) is not dict or set(params) != {"profile"}:
            raise SessionPolicyError("invalid-operation")
        if not catalog.profile_supported(params.get("profile")):
            raise SessionPolicyError("unsupported-operation")
        return operation_id, operation_host, ()
    if kind in (catalog.RELEASE_STAGE, catalog.RELEASE_INSTALL):
        expected = (catalog.RELEASE_INSTALL_PARAMETERS
                    if kind == catalog.RELEASE_INSTALL
                    else catalog.RELEASE_STAGE_PARAMETERS)
        if type(params) is not dict or set(params) != set(expected):
            raise SessionPolicyError("invalid-operation")
        if params.get("operation_id") != operation_id:
            raise SessionPolicyError("invalid-operation-id")
        try:
            envelope.opaque_version(params.get("composite_version"))
        except envelope.Invalid:
            raise SessionPolicyError("invalid-artifact-version") from None
        if kind == catalog.RELEASE_INSTALL:
            # release.install executes through the fixed privileged
            # installer: the Host Agent itself never reads the staged
            # artifact, so its session is granted no artifact key at all.
            return operation_id, operation_host, ()
        return (operation_id, operation_host,
                _check_digests((params.get("composite_digest"),)))
    raise SessionPolicyError("unsupported-operation")


def _string_list(value):
    if isinstance(value, str) and value:
        return (value,)
    if (isinstance(value, list) and value
            and all(isinstance(item, str) and item for item in value)):
        return tuple(value)
    raise SessionPolicyError("policy-not-exact")


def _normalized(policy):
    """Statement set as (Sid, actions, sorted resources, condition) tuples."""
    if (type(policy) is not dict or set(policy) != {"Version", "Statement"}
            or policy.get("Version") != POLICY_VERSION
            or type(policy.get("Statement")) is not list
            or not policy["Statement"]):
        raise SessionPolicyError("policy-not-exact")
    seen = set()
    rows = []
    for row in policy["Statement"]:
        if (type(row) is not dict
                or not {"Sid", "Effect", "Action", "Resource"} <= set(row)
                or not set(row) <= {
                    "Sid", "Effect", "Action", "Resource", "Condition"}
                or row["Effect"] != "Allow"
                or not isinstance(row["Sid"], str) or not row["Sid"]
                or row["Sid"] in seen):
            raise SessionPolicyError("policy-not-exact")
        seen.add(row["Sid"])
        condition = row.get("Condition", {})
        if type(condition) is not dict:
            raise SessionPolicyError("policy-not-exact")
        rows.append((row["Sid"], _string_list(row["Action"]),
                     tuple(sorted(_string_list(row["Resource"]))),
                     json.dumps(condition, sort_keys=True)))
    if len(rows) != len(set(rows)):
        raise SessionPolicyError("policy-not-exact")
    return set(rows)


def _identity_policy(identity_policy):
    """Return the executor identity policy dict, or fail closed."""
    if identity_policy is None:
        try:
            doc = iam.load_proposal()
            iam.validate_proposal(doc)
        except Exception:
            raise SessionPolicyError(
                "identity-policy-unavailable") from None
        return doc["roles"]["executor"]["inline_policy"]
    if type(identity_policy) is dict and "roles" in identity_policy:
        try:
            iam.validate_proposal(identity_policy)
        except Exception:
            raise SessionPolicyError(
                "identity-policy-unavailable") from None
        try:
            return identity_policy["roles"]["executor"]["inline_policy"]
        except (KeyError, TypeError):
            raise SessionPolicyError(
                "identity-policy-unavailable") from None
    if (type(identity_policy) is dict
            and set(identity_policy) == {"Version", "Statement"}):
        # A raw inline policy is accepted only if it is itself a valid
        # executor identity policy; a manipulated one (e.g. an added
        # ListBucket Allow) must never widen the coverage check below.
        try:
            iam._validate_executor_policy(identity_policy)
        except Exception:
            raise SessionPolicyError(
                "identity-policy-unavailable") from None
        return identity_policy
    raise SessionPolicyError("identity-policy-unavailable")


def _identity_rows(policy):
    if (type(policy) is not dict or set(policy) != {"Version", "Statement"}
            or policy.get("Version") != POLICY_VERSION
            or type(policy.get("Statement")) is not list
            or not policy["Statement"]):
        raise SessionPolicyError("identity-policy-unavailable")
    rows = []
    for row in policy["Statement"]:
        if (type(row) is not dict or row.get("Effect") != "Allow"
                or "Action" not in row or "Resource" not in row):
            raise SessionPolicyError("identity-policy-unavailable")
        condition = row.get("Condition", {})
        if type(condition) is not dict:
            raise SessionPolicyError("identity-policy-unavailable")
        rows.append((_string_list(row["Action"]),
                     _string_list(row["Resource"]), condition))
    return rows


def _covers(pattern, resource):
    if pattern == resource:
        return True
    if pattern.endswith("/*") and "*" not in resource:
        return resource.startswith(pattern[:-1])
    return False


def assert_policy_within_identity(policy, identity_policy=None):
    """True iff every session Allow is covered by the identity policy.

    Coverage means: same action, a resource pattern that is exact or a
    single trailing ``/*`` covering the session resource, and a condition
    identical to the covering identity statement's condition (so a session
    policy can never weaken create-only/encryption conditions). Returns
    True; raises :class:`SessionPolicyError` otherwise.
    """
    session_rows = _normalized(policy)
    identity_rows = _identity_rows(_identity_policy(identity_policy))
    for _sid, actions, resources, condition in session_rows:
        # A grouped session statement may span several identity statements
        # (e.g. slot + claim + receipt reads); coverage is per resource,
        # with action and condition matching the covering statement.
        for resource in resources:
            covered = any(
                set(actions) <= set(id_actions)
                and condition == json.dumps(id_condition, sort_keys=True)
                and any(_covers(pattern, resource)
                        for pattern in id_resources)
                for id_actions, id_resources, id_condition in identity_rows)
            if not covered:
                raise SessionPolicyError("policy-widens-identity-policy")
    return True


def validate_session_policy(policy, operation, *, host_id=None,
                            identity_policy=None):
    """Exactness + subset validation for one operation. Returns policy."""
    operation_id, host, digests = _operation_parts(operation, host_id)
    expected = _policy(operation_id, host, digests)
    if _normalized(policy) != _normalized(expected):
        raise SessionPolicyError("policy-not-exact")
    assert_policy_within_identity(policy, identity_policy)
    return policy


# Backwards-readable alias: this validator is the identity-intersection check.
validate_against_identity_policy = assert_policy_within_identity


def _build(operation_id, host_id, artifact_digests, identity_policy):
    policy = _policy(operation_id, host_id, artifact_digests)
    raw = json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) >= MAX_POLICY_BYTES:
        raise SessionPolicyError("session-policy-too-large")
    assert_policy_within_identity(policy, identity_policy)
    return policy


def build_session_policy(operation, *, host_id=None, identity_policy=None):
    """Build (and validate) the exact session policy for one operation."""
    operation_id, host, digests = _operation_parts(operation, host_id)
    return _build(operation_id, host, digests, identity_policy)


def build_session_policy_for_operation_id(operation_id, *, host_id,
                                          artifact_digests=(),
                                          identity_policy=None):
    """Build by id + explicit pinned digests (no operation envelope).

    Exists for offline rendering/tests; the executor runtime always uses
    :func:`build_session_policy` with the operation read from the slot, so
    digests can only come from its pinned ``release.stage`` parameters.
    """
    if not envelope._matches(operation_id, envelope.HEX64):
        raise SessionPolicyError("invalid-operation-id")
    return _build(operation_id, _check_host(host_id),
                  _check_digests(tuple(artifact_digests)), identity_policy)


build_executor_session_policy = build_session_policy
render_session_policy = build_session_policy


def session_policy_json(operation, *, host_id=None, identity_policy=None):
    """Canonical JSON string of :func:`build_session_policy`."""
    policy = build_session_policy(
        operation, host_id=host_id, identity_policy=identity_policy)
    return json.dumps(policy, sort_keys=True, separators=(",", ":"))


def session_policy_resources(operation, *, host_id=None):
    """Exact resources of the generated policy, grouped by action."""
    operation_id, host, digests = _operation_parts(operation, host_id)
    grouped = {}
    for row in _policy(operation_id, host, digests)["Statement"]:
        grouped.setdefault(row["Action"], set()).update(row["Resource"])
    return {action: sorted(resources)
            for action, resources in grouped.items()}


def _credentials(response):
    try:
        creds = response["Credentials"]
        values = {name: creds[name] for name in (
            "AccessKeyId", "SecretAccessKey", "SessionToken")}
    except Exception:
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported") from None
    for value in values.values():
        if (not isinstance(value, str) or not value.strip()
                or "\r" in value or "\n" in value):
            raise SessionPolicyUnavailable(
                "session-policy-provider-unsupported")
    return values


def narrowed_s3_client(operation, *, host_id=None, sts_client_factory,
                       s3_client_factory, role_arn=None,
                       duration_seconds=SESSION_DURATION_SECONDS,
                       identity_policy=None):
    """Ask an injected provider for a session narrowed to this operation.

    ``sts_client_factory()`` must return a client whose ``assume_role``
    accepts the standard STS parameters; the exact policy JSON built here
    is passed as ``Policy`` and recorded by test fakes. ``s3_client_factory``
    receives the assumed credentials dict and returns the S3 client. Any
    provider failure, missing capability or malformed response raises
    :class:`SessionPolicyUnavailable` (fail closed: callers must not fall
    back to a wider client). No credential value is ever put in an error.
    """
    if not callable(sts_client_factory) or not callable(s3_client_factory):
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported")
    if role_arn is not None and role_arn != EXECUTOR_ROLE_ARN:
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported")
    if (type(duration_seconds) is not int
            or not 0 < duration_seconds <= SESSION_DURATION_SECONDS):
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported")
    policy_json = session_policy_json(
        operation, host_id=host_id, identity_policy=identity_policy)
    try:
        sts = sts_client_factory()
    except Exception:
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported") from None
    if sts is None or not hasattr(sts, "assume_role"):
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported")
    try:
        response = sts.assume_role(
            Policy=policy_json, RoleArn=role_arn or EXECUTOR_ROLE_ARN,
            RoleSessionName=ROLE_SESSION_NAME,
            DurationSeconds=duration_seconds)
    except Exception:
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported") from None
    credentials = _credentials(response)
    try:
        client = s3_client_factory(credentials)
    except Exception:
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported") from None
    if client is None:
        raise SessionPolicyUnavailable(
            "session-policy-provider-unsupported")
    return client
