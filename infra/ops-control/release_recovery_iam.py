"""Exact STS session-policy contracts for the Gen15 recovery IAM adapter.

Offline only. This module renders and validates the least-privilege session
policies declared in the reviewed proposal documents under ``infra/iam``. It
never calls AWS, assumes a session, creates a role, edits a trust policy or
writes a policy.

The layering is deliberate:

- the *identity* policy of an existing role is the maximum permission set;
- the *session* policy passed to ``sts:AssumeRole`` can only narrow it;
- the application still checks exact VersionId, SHA-256, ETag, phase and
  bucket owner, because an IAM condition is not evidence of object content.

No proposal here creates a resource: every referenced role already exists in
``prod-deploy-adapter-binding.json`` or ``collectors-template.json``.
"""
import json
import re
import string
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PROPOSALS = {
    "adapter": "infra/iam/bakata-gen15-recovery-adapter.proposed.json",
    "verifier": "infra/iam/bakata-gen15-verifier-observer.proposed.json",
    "succession": "infra/iam/bakata-gen15-succession.proposed.json",
    "host-agent": "infra/iam/bakata-host-agent-minimal.proposed.json",
}

ACCOUNT = "765761474007"
REGION = "us-east-1"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
BUCKET_ARN = "arn:aws:s3:::" + BUCKET
LATCH_KEY = "observability/releases/production/dispatch-latch.json"
HISTORY_PREFIX = "observability/releases/production/dispatch-history/"
CLOSEOUT_PREFIX = "observability/releases/production/dispatch-closeout/"
RECOVERY_PREFIX = CLOSEOUT_PREFIX + "recovery/"
RECEIPT_PREFIX = "observability/releases/production/receipts/"
LEDGER_KEY = "observability/releases/ledger.jsonl"

CLOSEOUT_ROLE = "arn:aws:iam::" + ACCOUNT + ":role/BakataControlProductionCloseout"
DISPATCHER_ROLE = "arn:aws:iam::" + ACCOUNT + ":role/BakataControlProductionDispatcher"
HOST_EVIDENCE_ROLE = "arn:aws:iam::" + ACCOUNT + ":role/bakata-control-host-evidence"
HOST_ID = "bakata-prod-4gb"
HOST_AGENT_PREFIX = "observability/host-agent/" + HOST_ID + "/"

CID = re.compile(r"[a-f0-9]{64}")
POLICY_VERSION = "2012-10-17"


class InvalidPolicy(ValueError):
    """Fail closed: a malformed or over-broad contract is never rendered."""


def _cid(value):
    if not isinstance(value, str) or CID.fullmatch(value) is None:
        raise InvalidPolicy("invalid-correlation")
    return value


def closeout_key(correlation_id):
    return CLOSEOUT_PREFIX + _cid(correlation_id) + ".json"


def receipt_key(correlation_id):
    return RECEIPT_PREFIX + _cid(correlation_id) + ".json"


def dossier_prefix(correlation_id):
    return RECOVERY_PREFIX + _cid(correlation_id) + "/"


def proposal(name):
    """Load one reviewed proposal document from this checkout."""
    try:
        path = ROOT / PROPOSALS[name]
        document = json.loads(path.read_text(encoding="utf-8"))
    except (KeyError, OSError, ValueError):
        raise InvalidPolicy("proposal-unavailable") from None
    if type(document) is not dict:
        raise InvalidPolicy("proposal-unavailable")
    return document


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


def session_policy(name, contract, **params):
    """Render and validate one exact session contract.

    Parameters are substituted into ``${name}`` placeholders and validated
    before use. A rendered policy that names a different case, prefix or
    object than the validated parameters is rejected.
    """
    document = proposal(name)
    try:
        template = document["session_contracts"][contract]
    except (KeyError, TypeError):
        raise InvalidPolicy("invalid-contract") from None
    policy = _substitute(template["inline_policy_template"], params)
    validate(policy, name=name, contract=contract, **params)
    return policy


def _statements(policy):
    if (type(policy) is not dict or set(policy) != {"Version", "Statement"}
            or policy.get("Version") != POLICY_VERSION
            or type(policy.get("Statement")) is not list or not policy["Statement"]):
        raise InvalidPolicy("invalid-policy")
    seen = set()
    for row in policy["Statement"]:
        if (type(row) is not dict
                or not {"Sid", "Effect", "Action", "Resource"} <= set(row)
                or not set(row) <= {"Sid", "Effect", "Action", "Resource", "Condition"}):
            raise InvalidPolicy("invalid-statement")
        if row["Effect"] != "Allow" or not isinstance(row["Sid"], str) or not row["Sid"]:
            raise InvalidPolicy("invalid-statement")
        if row["Sid"] in seen:
            raise InvalidPolicy("duplicate-sid")
        seen.add(row["Sid"])
    return policy["Statement"]


def _actions(row):
    action = row.get("Action")
    if isinstance(action, str):
        return [action]
    if (isinstance(action, list) and action
            and all(isinstance(item, str) for item in action)):
        return action
    raise InvalidPolicy("invalid-action")


def _resources(row):
    resource = row.get("Resource")
    if isinstance(resource, str):
        return [resource]
    if (isinstance(resource, list) and resource
            and all(isinstance(item, str) for item in resource)):
        return resource
    raise InvalidPolicy("invalid-resource")


def _keys(row):
    """Object keys (never the bucket itself) addressed by one statement."""
    keys = []
    for resource in _resources(row):
        if resource == BUCKET_ARN:
            continue
        if not resource.startswith(BUCKET_ARN + "/"):
            raise InvalidPolicy("invalid-resource")
        keys.append(resource[len(BUCKET_ARN) + 1:])
    return keys


def _condition(row):
    condition = row.get("Condition", {})
    if type(condition) is not dict:
        raise InvalidPolicy("invalid-condition")
    return condition


def _denied(action):
    if action == "s3:ListBucket":
        return True
    return any(action.startswith(prefix) for prefix in (
        "ssm:", "iam:", "sts:", "kms:", "s3:Delete", "s3:PutBucketPolicy",
        "s3:PutLifecycleConfiguration", "s3:PutObjectAcl", "s3:PutBucketAcl",
        "s3:CopyObject", "s3:RestoreObject", "s3:PutReplicationConfiguration"))


def _assert_case(policy, *correlation_ids):
    expected = {_cid(item) for item in correlation_ids}
    found = set(re.findall(r"[a-f0-9]{64}", json.dumps(policy, sort_keys=True)))
    if found != expected:
        raise InvalidPolicy("case-mismatch")


def _assert_object_condition(row, *, sse=False):
    condition = _condition(row)
    equals = condition.get("StringEquals")
    if type(equals) is not dict or equals.get("s3:ResourceAccount") != ACCOUNT:
        raise InvalidPolicy("missing-resource-account")
    if sse and equals.get("s3:x-amz-server-side-encryption") != "AES256":
        raise InvalidPolicy("missing-encryption")
    if "s3:prefix" in equals:
        prefix = equals["s3:prefix"]
        if not isinstance(prefix, str) or not prefix or prefix.endswith("*"):
            raise InvalidPolicy("broad-prefix")


def _assert_absence_list(row, *, dossier_pattern=None):
    if _actions(row) != ["s3:ListBucketVersions"]:
        raise InvalidPolicy("invalid-absence-list")
    if _resources(row) != [BUCKET_ARN]:
        raise InvalidPolicy("invalid-absence-list")
    condition = _condition(row)
    equals = condition.get("StringEquals")
    if type(equals) is not dict or equals.get("s3:ResourceAccount") != ACCOUNT:
        raise InvalidPolicy("invalid-absence-list")
    # Exact absence conditions (F9): one key at most, and every pagination
    # knob provably absent -- a delimiter/marker/start-after anywhere in
    # the condition, a missing Null guard, or max-keys != 1 all block.
    if condition.get("NumericEquals") != {"s3:max-keys": "1"}:
        raise InvalidPolicy("invalid-absence-list")
    if condition.get("NumericLessThanEquals") is not None \
            or condition.get("NumericGreaterThanEquals") is not None:
        raise InvalidPolicy("invalid-absence-list")
    if condition.get("Null") != {
            "s3:delimiter": "true", "s3:key-marker": "true",
            "s3:version-id-marker": "true", "s3:start-after": "true"}:
        raise InvalidPolicy("invalid-absence-list")
    for forbidden in ("s3:delimiter", "s3:start-after", "s3:key-marker",
                      "s3:version-id-marker"):
        if any(forbidden in values for operator, values in condition.items()
               if operator != "Null" and type(values) is dict):
            raise InvalidPolicy("invalid-absence-list")
    like = condition.get("StringLike")
    if like is not None:
        # The one bounded wildcard form: a single-key dossier listing for
        # exactly this case (``<...>/recovery/<cid>/*``, ``MaxKeys<=1``
        # above). It is accepted only where the caller declares that exact
        # pattern; any other StringLike prefix is a case-scope mismatch.
        if ("s3:prefix" in equals or type(like) is not dict
                or set(like) != {"s3:prefix"} or dossier_pattern is None
                or like.get("s3:prefix") != dossier_pattern):
            raise InvalidPolicy("case-mismatch")
        return like["s3:prefix"]
    prefix = equals.get("s3:prefix")
    if (not isinstance(prefix, str) or not prefix or "*" in prefix
            or "?" in prefix):
        raise InvalidPolicy("broad-prefix")
    return prefix


def _assert_create_only(row):
    equals = _condition(row).get("StringEquals")
    if type(equals) is not dict or equals.get("s3:if-none-match") != "*":
        raise InvalidPolicy("unconditional-write")
    if equals.get("s3:x-amz-server-side-encryption") != "AES256":
        raise InvalidPolicy("missing-encryption")


def _assert_cas(row):
    condition = _condition(row)
    if condition.get("Null") != {"s3:if-match": "false",
                                 "s3:if-none-match": "true"}:
        raise InvalidPolicy("invalid-cas")
    if condition.get("StringNotEquals") != {"s3:if-match": "*"}:
        raise InvalidPolicy("invalid-cas")
    if condition.get("StringEquals", {}).get(
            "s3:x-amz-server-side-encryption") != "AES256":
        raise InvalidPolicy("missing-encryption")


def validate(policy, *, name, contract, **params):
    """Enforce the closed shape, exact case and action limits of a contract."""
    rows = _statements(policy)
    correlation_id = params.get("correlation_id")
    # Only the adapter case may list versions under its own dossier prefix
    # (``StringLike`` ``<...>/recovery/<cid>/*``); every other contract
    # keeps the exact-key ``StringEquals`` absence listings only.
    dossier_pattern = None
    if name == "adapter" and contract == "adapter" and correlation_id is not None:
        dossier_pattern = RECOVERY_PREFIX + _cid(correlation_id) + "/*"
    for row in rows:
        for action in _actions(row):
            if _denied(action):
                raise InvalidPolicy("forbidden-action")
            if action not in ("s3:GetObject", "s3:GetObjectVersion",
                              "s3:ListBucketVersions", "s3:PutObject"):
                raise InvalidPolicy("unknown-action")
        if "s3:ListBucketVersions" in _actions(row):
            _assert_absence_list(row, dossier_pattern=dossier_pattern)
        else:
            if any(resource == BUCKET_ARN for resource in _resources(row)):
                raise InvalidPolicy("bucket-resource-for-object-action")
            _assert_object_condition(
                row, sse="s3:PutObject" in _actions(row))
            # F5: a pinned latch read must present a VersionId.
            if ("s3:GetObjectVersion" in _actions(row)
                    and _keys(row) == [LATCH_KEY]
                    and _condition(row).get("Null") != {"s3:VersionId": "false"}):
                raise InvalidPolicy("missing-version-id")
        if "s3:PutObject" in _actions(row):
            if name == "adapter" and contract == "adapter":
                _assert_create_only(row)
            elif name == "succession" and contract == "succession":
                keys = _keys(row)
                if keys and all(key == LATCH_KEY for key in keys):
                    _assert_cas(row)
                else:
                    _assert_create_only(row)
            else:
                _assert_create_only(row)

    if name == "adapter" and contract == "adapter":
        cid = _cid(correlation_id)
        _assert_case(policy, cid)
        exact = {LATCH_KEY, closeout_key(cid)}
        prefix = dossier_prefix(cid)
        for row in rows:
            for key in _keys(row):
                if key not in exact and not key.startswith(prefix):
                    raise InvalidPolicy("unauthorized-key")
            for action in _actions(row):
                if action == "s3:PutObject":
                    if any(key in (LATCH_KEY, LEDGER_KEY)
                           or key.startswith(HISTORY_PREFIX)
                           or key.startswith(RECEIPT_PREFIX) for key in _keys(row)):
                        raise InvalidPolicy("unauthorized-write")
            if "s3:ListBucketVersions" in _actions(row):
                listed = _assert_absence_list(
                    row, dossier_pattern=RECOVERY_PREFIX + cid + "/*")
                if listed not in (closeout_key(cid),
                                  RECOVERY_PREFIX + cid + "/*"):
                    raise InvalidPolicy("unauthorized-prefix")
        if any(key == LEDGER_KEY for row in rows for key in _keys(row)):
            raise InvalidPolicy("unauthorized-key")

    elif name == "succession" and contract == "succession":
        predecessor, successor = _cid(params.get("predecessor_cid")), _cid(
            params.get("successor_cid"))
        if predecessor == successor:
            raise InvalidPolicy("invalid-succession")
        _assert_case(policy, predecessor, successor)
        exact = {LATCH_KEY, closeout_key(predecessor),
                 HISTORY_PREFIX + successor + ".json",
                 "observability/releases/production/requests/" + successor + ".json"}
        for row in rows:
            for key in _keys(row):
                if key not in exact:
                    raise InvalidPolicy("unauthorized-key")
        writes = {key for row in rows if "s3:PutObject" in _actions(row)
                  for key in _keys(row)}
        if writes != {LATCH_KEY, HISTORY_PREFIX + successor + ".json"}:
            raise InvalidPolicy("unauthorized-write")
        if any(key == LEDGER_KEY for row in rows for key in _keys(row)):
            raise InvalidPolicy("unauthorized-key")

    elif name == "verifier":
        cid = _cid(correlation_id)
        _assert_case(policy, cid)
        exact = {LATCH_KEY, closeout_key(cid), receipt_key(cid)}
        prefix = dossier_prefix(cid)
        prefixes = []
        for row in rows:
            if "s3:PutObject" in _actions(row):
                raise InvalidPolicy("verifier-write")
            for key in _keys(row):
                if key not in exact and not key.startswith(prefix):
                    raise InvalidPolicy("unauthorized-key")
            if "s3:ListBucketVersions" in _actions(row):
                prefixes.append(_assert_absence_list(row))
        if sorted(prefixes) != sorted([closeout_key(cid), receipt_key(cid)]):
            raise InvalidPolicy("unauthorized-prefix")

    elif name == "host-agent":
        operation = params.get("operation_id")
        if operation is not None:
            _cid(operation)
        for row in rows:
            for key in _keys(row):
                if not key.startswith(HOST_AGENT_PREFIX) or ".." in key.split("/"):
                    raise InvalidPolicy("unauthorized-key")
            if "s3:ListBucketVersions" in _actions(row):
                raise InvalidPolicy("host-agent-list")
        if contract == "poller":
            for row in rows:
                if _actions(row) != ["s3:GetObject"]:
                    raise InvalidPolicy("poller-action")
                if _keys(row) != [HOST_AGENT_PREFIX + "slot.json"]:
                    raise InvalidPolicy("unauthorized-key")
        elif contract == "execution":
            if not isinstance(operation, str):
                raise InvalidPolicy("invalid-operation")
            readable = {HOST_AGENT_PREFIX + "slot.json",
                        HOST_AGENT_PREFIX + "claims/" + operation + ".json"}
            for row in rows:
                actions, keys = _actions(row), _keys(row)
                if "s3:PutObject" in actions:
                    if not set(keys) <= {
                            HOST_AGENT_PREFIX + "claims/" + operation + ".json",
                            HOST_AGENT_PREFIX + "receipts/" + operation + ".json"}:
                        raise InvalidPolicy("unauthorized-write")
                elif actions == ["s3:GetObject"]:
                    if not set(keys) <= readable:
                        raise InvalidPolicy("unauthorized-key")
                elif actions == ["s3:GetObjectVersion"]:
                    if not all(key.startswith((HOST_AGENT_PREFIX + "approvals/",
                                               HOST_AGENT_PREFIX + "artifacts/"))
                               for key in keys):
                        raise InvalidPolicy("unauthorized-key")
                else:
                    raise InvalidPolicy("host-agent-action")
        else:
            raise InvalidPolicy("invalid-contract")
    else:
        raise InvalidPolicy("invalid-contract")
    return policy
