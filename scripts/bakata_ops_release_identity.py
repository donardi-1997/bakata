"""Offline identity proposal validation. No AWS calls or role assumption."""
import json
from pathlib import Path

from bakata_ops_targets import ACCOUNT, REGION, DESTINATIONS, UNPROVISIONED
REPOSITORY = "donardi-1997/bakata"
PREFIX = "repo:donardi-1997@306037785/bakata@1472601840:environment:"
PROVIDER = f"arn:aws:iam::{ACCOUNT}:oidc-provider/token.actions.githubusercontent.com"
TARGETS = {target: (d.preflight_role, d.managed_instance) for target, d in DESTINATIONS.items()}
PATH = "infra/iam/bakata-release-identity.proposed.json"
PRODUCTION_APPROVAL = {
    "mode": "single-owner-explicit-dispatch",
    "requester": "donardi-1997", "requester_id": 306037785,
    "explicit_request_required": True, "required_event": "workflow_dispatch",
    "manual_approval_required": False, "prevent_self_review": False,
    "administrator_bypass": False, "allowed_ref": "refs/heads/main",
    "live_protection_verified": False,
}


def expected_role(target):
    if isinstance(target, str) and target in UNPROVISIONED:
        raise ValueError("target-not-provisioned")
    name, instance = TARGETS[target]
    return {
        "role_arn": f"arn:aws:iam::{ACCOUNT}:role/{name}",
        "environment": target,
        "managed_instance": instance,
        "trust_policy": {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Principal": {"Federated": PROVIDER},
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {"StringEquals": {
                "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
                "token.actions.githubusercontent.com:sub": PREFIX + target,
                "token.actions.githubusercontent.com:ref": "refs/heads/main",
                "token.actions.githubusercontent.com:environment": target,
            }},
        }]},
        "inline_policy": {"Version": "2012-10-17", "Statement": [{
            "Sid": "ReadManagedInstanceInventory", "Effect": "Allow",
            "Action": ["ssm:DescribeInstanceInformation"], "Resource": "*",
            "Condition": {"StringEquals": {"aws:RequestedRegion": REGION}},
        }]},
        "execution_authority": False,
    }


def expected_contract():
    return {
        "schema": "bakata-bco-release-identity-v1", "mode": "offline-candidate",
        "account": ACCOUNT, "region": REGION, "repository": REPOSITORY,
        "session_seconds": 900, "activation": False,
        "roles": {target: expected_role(target) for target in TARGETS},
        "production_approval": dict(PRODUCTION_APPROVAL),
    }


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate-identity-policy-key")
        result[key] = value
    return result


def validate(root):
    path = Path(root) / PATH
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("identity-proposal-unavailable")
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if value != expected_contract() or value["activation"] is not False or any(
        role["execution_authority"] is not False for role in value["roles"].values()
    ):
        raise ValueError("identity-proposal-scope-drift")
    return value


def candidate(target):
    role = expected_role(target)
    return {
        "role_arn": role["role_arn"], "environment": target,
        "session_seconds": 900, "mode": "read-only-preflight-proposal",
        "environment_protection_verified": False,
        "required_ref": "refs/heads/main",
        "oidc_claims_verified": False,
        "role_provisioned_verified": False, "execution_authority": False,
        "activation": "not-configured" if target == "production" else "paused",
        "approval_policy": dict(PRODUCTION_APPROVAL) if target == "production" else None,
    }


EXECUTION_PATH = "infra/iam/bakata-prod-execution.proposed.json"


def expected_execution_contract():
    """Restricted execution proposal, deliberately without a usable trust policy."""
    node = DESTINATIONS["production"].managed_instance
    prefix = f"arn:aws:ssm:{REGION}:{ACCOUNT}"
    return {
        "schema": "bakata-bco-prod-execution-identity-v1",
        "mode": "offline-candidate", "activation": False,
        "role_arn": f"arn:aws:iam::{ACCOUNT}:role/BakataReleaseProductionExecution",
        "trust_policy": None,
        "required_oidc_claims": {
            "aud": "sts.amazonaws.com", "sub": PREFIX + "production",
            "repository_id": "1472601840", "repository_owner_id": "306037785",
            "ref": "refs/heads/main", "environment": "production",
            "workflow": "Bakatá Control deploy",
        },
        "dispatcher_actor_id": None, "dispatcher_identity_verified": False,
        "document": {
            "name": "Bakata-Prod-Deploy", "version": "2", "hash_type": "Sha256",
            "hash": "3b12b7af8c458c1fa5401626ef91df171439c8a40db4fae3934d78e804821cc9",
        },
        "inline_policy": {"Version": "2012-10-17", "Statement": [{
            "Sid": "SendOnlyReviewedProductionDocumentToRegisteredNode",
            "Effect": "Allow", "Action": "ssm:SendCommand",
            "Resource": [prefix + ":document/Bakata-Prod-Deploy",
                         prefix + ":managed-instance/" + node],
        }]},
        "receipt_channel": "not-configured", "execution_authority": False,
    }


def validate_execution(root):
    """Fail closed on any expansion, activation or unreviewed identity."""
    path = Path(root) / EXECUTION_PATH
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("execution-proposal-unavailable")
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    if value != expected_execution_contract():
        raise ValueError("execution-proposal-scope-drift")
    return value
