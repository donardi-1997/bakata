"""Control pull session broker core: exact purpose -> exact role, tagged.

Offline contract only. The AWS Lambda wiring is not part of this unit. The
caller can never supply tags, a role ARN or raw IAM substitutions: the only
free inputs are the purpose (already verified) and the session policy text
selected by the trusted function.
"""
import json
import os
from pathlib import Path

SESSION_TAG = "bakata:purpose"
SESSION_SECONDS = 900
MAX_SESSION_NAME = 64

DISPATCHER_ROLE = "arn:aws:iam::765761474007:role/BakataControlProductionDispatcher"
CLOSEOUT_ROLE = "arn:aws:iam::765761474007:role/BakataControlProductionCloseout"

DISPATCHER_PURPOSES = frozenset((
    "release-pull-slot-writer", "release-pull-succession",
    "release-pull-grant-reader", "release-pull-intent",
    "release-pull-intent-recovery"))
CLOSEOUT_PURPOSES = frozenset(("release-pull-closeout",))

PURPOSE_ROLE = {purpose: DISPATCHER_ROLE for purpose in DISPATCHER_PURPOSES}
PURPOSE_ROLE.update({purpose: CLOSEOUT_ROLE for purpose in CLOSEOUT_PURPOSES})


class Refused(ValueError):
    """Fail closed; never carries caller input into the session."""


def select_role(purpose):
    """The exact role for one known purpose; anything else is refused."""
    if type(purpose) is not str or purpose not in PURPOSE_ROLE:
        raise Refused("session-purpose-not-issued")
    return PURPOSE_ROLE[purpose]


def build_assume_request(purpose, *, policy, session_name="bakata-control-pull"):
    """The exact STS kwargs; tags and duration are not caller-controlled."""
    role = select_role(purpose)
    if type(policy) is not str or not policy.strip():
        raise Refused("session-policy-required")
    if (type(session_name) is not str or not session_name
            or len(session_name) > MAX_SESSION_NAME
            or not session_name.replace("-", "").replace("_", "").isalnum()):
        raise Refused("invalid-session-name")
    return {"RoleArn": role, "RoleSessionName": session_name,
            "DurationSeconds": SESSION_SECONDS, "Policy": policy,
            "Tags": [{"Key": SESSION_TAG, "Value": purpose}]}


POLICY_REFERENCE = {
    "release-pull-closeout":
        "bakata-prod-closeout.proposed.json#inline_policy",
    "release-pull-slot-writer":
        "bakata-prod-dispatcher.proposed.json#host_pull_slot_writer.session_policy",
    "release-pull-succession":
        "bakata-prod-release-fence.proposed.json#pull_effect_epoch.dispatcher_succession_session_policy_template",
    "release-pull-grant-reader":
        "bakata-prod-release-fence.proposed.json#pull_effect_epoch.dispatcher_grant_reader_policy_template (extraordinary) or #pull_effect_epoch.dispatcher_rollback_grant_policy_template (rollback)",
    "release-pull-intent":
        "bakata-prod-release-fence.proposed.json#pull_effect_epoch.dispatcher_intent_session_policy_template",
    "release-pull-intent-recovery":
        "bakata-prod-release-fence.proposed.json#pull_effect_epoch.orphaned_intent_recovery.session_policy_template",
}


def select_policy(purpose):
    """The reviewed policy document for one known purpose; never caller input."""
    select_role(purpose)
    return POLICY_REFERENCE[purpose]


CREDENTIAL_FIELDS = ("AccessKeyId", "SecretAccessKey", "SessionToken",
                     "Expiration")


def issue_session(sts, purpose, *, policy, session_name="bakata-control-pull"):
    """Assume exactly the selected role; never return partial credentials."""
    request = build_assume_request(purpose, policy=policy,
                                   session_name=session_name)
    response = sts.assume_role(**request)
    credentials = (response.get("Credentials")
                   if type(response) is dict else None)
    if type(credentials) is not dict or not all(
            credentials.get(field) for field in CREDENTIAL_FIELDS):
        raise Refused("session-credentials-unavailable")
    expiration = credentials.get("Expiration")
    if hasattr(expiration, "isoformat"):
        credentials = dict(credentials)
        credentials["Expiration"] = expiration.isoformat()
    return credentials


IAM_ROOT = Path(os.environ.get("BAKATA_IAM_ROOT")
                or Path(__file__).resolve().parents[1] / "iam")


def _document(reference):
    name, _, path = reference.partition("#")
    if not name or not path or " or " in reference:
        raise Refused("session-policy-ambiguous")
    node = json.loads((IAM_ROOT / name).read_text(encoding="utf-8"))
    for part in path.split("."):
        if type(node) is not dict or part not in node:
            raise Refused("session-policy-unavailable")
        node = node[part]
    return node


def render_policy(purpose):
    """Canonical session policy for one verified purpose, from reviewed docs."""
    select_role(purpose)
    return json.dumps(_document(POLICY_REFERENCE[purpose]), sort_keys=True,
                      separators=(",", ":"))


def lambda_handler(event, sts):
    """Trusted entrypoint: only the verified purpose crosses the boundary."""
    if type(event) is not dict or set(event) != {"purpose"}:
        raise Refused("invalid-broker-event")
    purpose = event["purpose"]
    return issue_session(sts, purpose, policy=render_policy(purpose))


def aws_lambda_handler(event, context=None):
    """AWS entrypoint: the STS client is created here, never passed by a caller."""
    import boto3
    return lambda_handler(event, boto3.client("sts"))
