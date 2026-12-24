"""Offline validator for the Host Agent's own IAM identity proposal.

This module renders and validates the least-privilege role and session
contracts declared in ``infra/iam/bakata-host-agent-identity.proposed.json``
(poller and executor). It never calls AWS, creates a session, issues a
certificate or edits a policy: IAM enforcement is proven only by the live
negative tests in ``docs/host-agent-operations-runbook.md``.

Layering mirrors the other Control proposals: the role inline policy is the
maximum prefix bound for one host; an executor session policy, when the
runtime supplies one, narrows claim/receipt access to a single operation.
The runtime builder is ``host_agent_session_policy.build_session_policy``
(exact approval/artifact keys pinned by the operation); the renderer below
renders the proposal template to the same exact shape offline. The poller
has no session narrowing to do: it may read the one slot key.
No trust here is derived from the SSM agent session or its managed-node
role; both roles trust only their own Roles Anywhere profile/certificate.
"""
import json
import re
import string
from pathlib import Path

import host_agent_slot as slot
import host_agent_target as host_target

ROOT = Path(__file__).resolve().parents[2]
PROPOSAL = "infra/iam/bakata-host-agent-identity.proposed.json"

ACCOUNT = slot.ACCOUNT
REGION = slot.REGION
BUCKET = slot.BUCKET
BUCKET_ARN = "arn:aws:s3:::" + BUCKET
HOST_ID = host_target.TARGET.host_id
PREFIX = slot.PREFIX + HOST_ID + "/"
SLOT_KEY = PREFIX + "slot.json"
SLOT_ARN = BUCKET_ARN + "/" + SLOT_KEY
POLLER_ROLE_ARN = host_target.TARGET.role_arn("BakataHostAgentPoller")
EXECUTOR_ROLE_ARN = host_target.TARGET.role_arn("BakataHostAgentExecutor")
POLLER_CN = "bakata-host-agent-poller-" + HOST_ID
EXECUTOR_CN = "bakata-host-agent-executor-" + HOST_ID
# Effective session TTL: the Roles Anywhere profile duration and the
# STS session-contract duration are both 900 s.
SESSION_SECONDS = 900
# IAM role MaxSessionDuration: IAM's minimum (and default) is 3600 s;
# a role maximum of 900 s cannot even be created. The 900 s cap above
# is enforced by the profile/session duration, not by the role max.
ROLE_MAX_SESSION_SECONDS = 3600
HEX64 = re.compile(r"[a-f0-9]{64}")
POLICY_VERSION = "2012-10-17"
ALLOWED_TRUST_ACTIONS = frozenset((
    "sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"))
EXECUTOR_READ_PREFIXES = (PREFIX + "approvals/", PREFIX + "artifacts/")
FORBIDDEN_ACTION_PREFIXES = (
    "ssm:", "ssmmessages:", "ec2messages:", "iam:", "kms:", "secretsmanager:",
    "s3:List", "s3:Delete", "s3:CopyObject", "s3:RestoreObject",
    "s3:PutObjectAcl", "s3:PutBucket", "s3:PutLifecycle", "s3:PutReplication",
)


class InvalidPolicy(ValueError):
    """Fail closed: a malformed or over-broad contract is never rendered."""


def proposal_path():
    return ROOT / PROPOSAL


def load_proposal(path=None):
    try:
        document = json.loads((path or proposal_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise InvalidPolicy("proposal-unavailable") from None
    if type(document) is not dict:
        raise InvalidPolicy("proposal-unavailable")
    return document


def _actions(row):
    action = row.get("Action")
    if isinstance(action, str):
        return [action]
    if isinstance(action, list) and action and all(
            isinstance(item, str) for item in action):
        return list(action)
    raise InvalidPolicy("invalid-action")


def _resources(row):
    resource = row.get("Resource")
    if isinstance(resource, str):
        return [resource]
    if isinstance(resource, list) and resource and all(
            isinstance(item, str) for item in resource):
        return list(resource)
    raise InvalidPolicy("invalid-resource")


def _statements(policy):
    if (type(policy) is not dict or set(policy) != {"Version", "Statement"}
            or policy.get("Version") != POLICY_VERSION
            or type(policy.get("Statement")) is not list
            or not policy["Statement"]):
        raise InvalidPolicy("invalid-policy")
    seen = set()
    for row in policy["Statement"]:
        if (type(row) is not dict
                or not {"Sid", "Effect", "Action", "Resource"} <= set(row)
                or not set(row) <= {"Sid", "Effect", "Action", "Resource", "Condition"}
                or row["Effect"] != "Allow"
                or not isinstance(row["Sid"], str) or not row["Sid"]
                or row["Sid"] in seen):
            raise InvalidPolicy("invalid-statement")
        seen.add(row["Sid"])
    return policy["Statement"]


def _equals(row):
    condition = row.get("Condition", {})
    if type(condition) is not dict or set(condition) != {"StringEquals"}:
        raise InvalidPolicy("invalid-condition")
    equals = condition["StringEquals"]
    if type(equals) is not dict or equals.get("s3:ResourceAccount") != ACCOUNT:
        raise InvalidPolicy("missing-resource-account")
    return equals


def _keys(row):
    keys = []
    for resource in _resources(row):
        if not resource.startswith(BUCKET_ARN + "/"):
            raise InvalidPolicy("invalid-resource")
        keys.append(resource[len(BUCKET_ARN) + 1:])
    return keys


def _assert_no_forbidden(actions):
    for action in actions:
        if action == "*" or any(action.startswith(p) for p in FORBIDDEN_ACTION_PREFIXES):
            raise InvalidPolicy("forbidden-action")


def _assert_create_only(row):
    equals = _equals(row)
    if equals.get("s3:if-none-match") != "*" or equals.get(
            "s3:x-amz-server-side-encryption") != "AES256":
        raise InvalidPolicy("unconditional-write")


def _validate_trust(role, *, cn, anchor_placeholder):
    trust = role.get("trust_policy")
    if type(trust) is not dict or set(trust) != {"Version", "Statement"}:
        raise InvalidPolicy("invalid-trust")
    blob = json.dumps(trust, sort_keys=True)
    for forbidden in ("BakataProdSSMRole", "mi-00a0a0f9c8820db5c",
                      "ssm.amazonaws.com", "aws:userid", '"AWS"', '"Federated"'):
        if forbidden in blob:
            raise InvalidPolicy("ssm-bound-trust")
    rows = trust["Statement"]
    if type(rows) is not list or len(rows) != 1:
        raise InvalidPolicy("invalid-trust")
    row = rows[0]
    if row.get("Effect") != "Allow" or row.get("Principal") != {
            "Service": "rolesanywhere.amazonaws.com"}:
        raise InvalidPolicy("invalid-trust-principal")
    if set(_actions(row)) != ALLOWED_TRUST_ACTIONS:
        # Exactly AssumeRole + TagSession + SetSourceIdentity, under
        # the same service principal, CN and anchor conditions: the
        # tagging/source-identity actions let a reviewed broker
        # session stay attributable without widening any S3 grant.
        raise InvalidPolicy("invalid-trust-action")
    condition = row.get("Condition", {})
    equals = condition.get("StringEquals", {}) if type(condition) is dict else {}
    if equals.get("aws:SourceAccount") != ACCOUNT or equals.get(
            "aws:PrincipalTag/x509Subject/CN") != cn:
        raise InvalidPolicy("invalid-trust-condition")
    arn_equals = condition.get("ArnEquals", {}) if type(condition) is dict else {}
    if arn_equals.get("aws:SourceArn") != anchor_placeholder:
        raise InvalidPolicy("invalid-trust-anchor")
    if set(condition) != {"StringEquals", "ArnEquals"}:
        raise InvalidPolicy("invalid-trust-condition")


def _validate_profile(role, *, name):
    profile = role.get("profile")
    if type(profile) is not dict or profile.get("name") != name or profile.get(
            "duration_seconds") != SESSION_SECONDS or profile.get(
            "accept_role_session_name") is not False or profile.get(
            "enabled_proposed") is not False:
        raise InvalidPolicy("invalid-profile")


def _validate_poller_policy(policy):
    rows = _statements(policy)
    if len(rows) != 1:
        raise InvalidPolicy("poller-not-minimal")
    row = rows[0]
    _assert_no_forbidden(_actions(row))
    if _actions(row) != ["s3:GetObject"] or _keys(row) != [SLOT_KEY]:
        raise InvalidPolicy("poller-scope")
    _equals(row)
    return policy


def _validate_executor_policy(policy, *, operation_id=None):
    rows = _statements(policy)
    allowed_reads = {SLOT_KEY, PREFIX + "claims/*", PREFIX + "receipts/*"}
    allowed_versioned = {PREFIX + "approvals/*", PREFIX + "artifacts/*"}
    allowed_writes = {PREFIX + "claims/*", PREFIX + "receipts/*"}
    if operation_id is not None:
        allowed_reads = {SLOT_KEY, PREFIX + "claims/" + operation_id + ".json",
                         PREFIX + "receipts/" + operation_id + ".json"}
        allowed_writes = {PREFIX + "claims/" + operation_id + ".json",
                          PREFIX + "receipts/" + operation_id + ".json"}
    writes = set()
    for row in rows:
        actions = _actions(row)
        _assert_no_forbidden(actions)
        keys = _keys(row)
        for key in keys:
            if not key.startswith(PREFIX) or ".." in key.split("/"):
                raise InvalidPolicy("unauthorized-key")
        if actions == ["s3:GetObject"]:
            if not set(keys) <= allowed_reads:
                raise InvalidPolicy("unauthorized-read")
            _equals(row)
        elif actions == ["s3:GetObjectVersion"]:
            if operation_id is None:
                if not set(keys) <= allowed_versioned:
                    raise InvalidPolicy("unauthorized-versioned-read")
            else:
                # Session form: exact pinned keys only, never /* prefixes.
                # The digest is validated in depth by
                # host_agent_session_policy against the operation pins.
                approval_exact = PREFIX + "approvals/" + operation_id + ".json"
                artifact_prefix = PREFIX + "artifacts/"
                for key in keys:
                    if key == approval_exact:
                        continue
                    if (key.startswith(artifact_prefix)
                            and key.endswith(".zip")
                            and HEX64.fullmatch(
                                key[len(artifact_prefix):-4])):
                        continue
                    raise InvalidPolicy("unauthorized-versioned-read")
            _equals(row)
        elif actions == ["s3:PutObject"]:
            if not set(keys) <= allowed_writes:
                raise InvalidPolicy("unauthorized-write")
            _assert_create_only(row)
            writes.update(keys)
        else:
            raise InvalidPolicy("executor-action")
    if operation_id is not None and writes != allowed_writes:
        raise InvalidPolicy("executor-session-incomplete")
    return policy


def validate_proposal(document=None):
    """Validate the whole proposal envelope; return it unchanged if valid."""
    doc = document if document is not None else load_proposal()
    if (doc.get("schema") != "bakata-host-agent-identity-v1"
            or doc.get("mode") != "offline-candidate"
            or doc.get("activation") is not False
            or doc.get("execution_authority") is not False
            or doc.get("account") != ACCOUNT or doc.get("region") != REGION
            or doc.get("bucket") != BUCKET or doc.get("host_id") != HOST_ID
            or doc.get("host_prefix") != PREFIX):
        raise InvalidPolicy("invalid-proposal")
    # The slot constants must stay aligned with the runtime readers.
    if slot.slot_key(HOST_ID) != SLOT_KEY:
        raise InvalidPolicy("slot-mismatch")
    roles = doc.get("roles")
    if type(roles) is not dict or set(roles) != {"poller", "executor"}:
        raise InvalidPolicy("invalid-roles")
    poller, executor = roles["poller"], roles["executor"]
    if poller.get("role_arn") != POLLER_ROLE_ARN or executor.get(
            "role_arn") != EXECUTOR_ROLE_ARN:
        raise InvalidPolicy("invalid-role-arn")
    if POLLER_ROLE_ARN == EXECUTOR_ROLE_ARN:
        raise InvalidPolicy("roles-not-separated")
    for role in (poller, executor):
        if role.get("max_session_duration_seconds") != ROLE_MAX_SESSION_SECONDS:
            raise InvalidPolicy("invalid-role-max-session-duration")
    _validate_trust(poller, cn=POLLER_CN,
                    anchor_placeholder="${HostAgentPollerTrustAnchorArn}")
    _validate_trust(executor, cn=EXECUTOR_CN,
                    anchor_placeholder="${HostAgentExecutorTrustAnchorArn}")
    _validate_profile(poller, name=POLLER_CN)
    _validate_profile(executor, name=EXECUTOR_CN)
    _validate_poller_policy(poller.get("inline_policy"))
    _validate_executor_policy(executor.get("inline_policy"))
    contracts = doc.get("session_contracts")
    if type(contracts) is not dict or set(contracts) != {"poller", "executor"}:
        raise InvalidPolicy("invalid-session-contracts")
    if contracts["poller"].get("role_arn") != POLLER_ROLE_ARN or contracts[
            "executor"].get("role_arn") != EXECUTOR_ROLE_ARN:
        raise InvalidPolicy("invalid-session-role")
    for contract in contracts.values():
        if contract.get("max_session_duration_seconds") != SESSION_SECONDS:
            raise InvalidPolicy("session-too-long")
    _validate_poller_policy(contracts["poller"].get("inline_policy_template"))
    rendered = render_executor_session("0" * 64, doc)
    _validate_executor_policy(rendered, operation_id="0" * 64)
    # The artifact statement is dropped when no digest is pinned; render
    # once with a dummy digest too so its exact shape is validated here.
    rendered = render_executor_session(
        "0" * 64, doc, artifact_digests=("1" * 64,))
    _validate_executor_policy(rendered, operation_id="0" * 64)
    return doc


def _substitute(value, mapping):
    if isinstance(value, str):
        try:
            return string.Template(value).substitute(mapping)
        except (KeyError, ValueError):
            raise InvalidPolicy("invalid-template") from None
    if isinstance(value, list):
        return [_substitute(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, mapping) for key, item in value.items()}
    return value


def render_poller_session(document=None):
    """The poller's only session policy: read the exact slot key."""
    doc = validate_proposal(document)
    policy = doc["session_contracts"]["poller"]["inline_policy_template"]
    return _validate_poller_policy(json.loads(json.dumps(policy)))


_CONSOLIDATED_SIDS = {
    "s3:GetObject": "ReadExactObjects",
    "s3:GetObjectVersion": "ReadPinnedObjectVersions",
    "s3:PutObject": "CreateExactClaimReceipt",
}


def _consolidate(rows):
    """Group by (action, condition): same grants, STS-size session policy."""
    grouped = {}
    order = []
    for row in rows:
        actions = _actions(row)
        key = (tuple(actions),
               json.dumps(row.get("Condition", {}), sort_keys=True))
        if key not in grouped:
            grouped[key] = {
                "Sid": _CONSOLIDATED_SIDS.get(actions[0], row["Sid"]),
                "Effect": "Allow",
                "Action": actions[0] if len(actions) == 1 else actions,
                "Resource": [],
                "Condition": json.loads(json.dumps(
                    row.get("Condition", {}))),
            }
            order.append(key)
        grouped[key]["Resource"].extend(_resources(row))
    return [grouped[key] for key in order]


def render_executor_session(operation_id, document=None, artifact_digests=()):
    """Narrow the executor session to exact keys for one operation.

    Claim/receipt keys are pinned by ``operation_id``; the approval key is
    pinned by the same id; artifact keys appear only for each explicitly
    pinned ``artifact_digests`` entry (the runtime derives at most one,
    from the ``release.stage`` parameters). A template still carrying
    ``approvals/*``/``artifacts/*`` or ``${artifact_digest}`` placeholders
    is rendered to the same exact keys, never to a prefix grant.
    """
    if not isinstance(operation_id, str) or HEX64.fullmatch(operation_id) is None:
        raise InvalidPolicy("invalid-operation-id")
    digests = tuple(artifact_digests or ())
    for digest in digests:
        if not isinstance(digest, str) or HEX64.fullmatch(digest) is None:
            raise InvalidPolicy("invalid-artifact-digest")
    if len(set(digests)) != len(digests):
        raise InvalidPolicy("invalid-artifact-digest")
    doc = document if document is not None else load_proposal()
    template = doc["session_contracts"]["executor"]["inline_policy_template"]
    rows = []
    for row in template["Statement"]:
        resources = _resources(row)
        is_artifact = any("${artifact_digest}" in resource
                          or resource.endswith("/artifacts/*")
                          for resource in resources)
        if is_artifact:
            if not digests:
                continue
            for index, digest in enumerate(digests):
                expanded = dict(row)
                expanded["Resource"] = [
                    resource.replace("${artifact_digest}", digest).replace(
                        "artifacts/*", "artifacts/" + digest + ".zip")
                    for resource in resources]
                if index:
                    expanded["Sid"] = row["Sid"] + str(index + 1)
                rows.append(_substitute(
                    expanded, {"operation_id": operation_id}))
            continue
        rendered = _substitute(row, {"operation_id": operation_id})
        rendered_resources = []
        for resource in _resources(rendered):
            if resource.endswith("/approvals/*"):
                resource = (resource[:-len("/*")] + "/" + operation_id
                            + ".json")
            rendered_resources.append(resource)
        rendered["Resource"] = (rendered_resources[0]
                                if isinstance(row["Resource"], str)
                                else rendered_resources)
        rows.append(rendered)
    policy = {"Version": POLICY_VERSION, "Statement": _consolidate(rows)}
    return _validate_executor_policy(policy, operation_id=operation_id)
