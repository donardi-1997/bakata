"""Offline candidate IAM/KMS policy fragments for the synthetic credential lab.

Fixed example account only. No boto3, CLI, template, attachment or deployment.
These fragments require a reader that supplies both VersionId and VersionStage.
ECS native injection cannot be assumed compatible. Always NO-GO.
"""
from datetime import datetime,timezone
import re

from .research_fixture_secret_versions import pair_bindings

ACCOUNT="111122223333"
REGION="us-east-1"
VERSION="2012-10-17"
SERVICE="secretsmanager."+REGION+".amazonaws.com"
FIELDS={"binding","secret_arn","key_arn","execution_role_arn"}


def checked(value,role,*,now):
    if not isinstance(value,dict) or set(value)!=FIELDS:
        raise ValueError("Exact fixture policy inputs required")
    # Pair binding is validated by build_candidate before this function.
    b=value["binding"]
    d=b["descriptor"]
    if d["role"]!=role:
        raise ValueError("Role mismatch")
    run=d["run"]
    prefix=f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:bakata/research/fixture/{run}/{role}-"
    role_arn=f"arn:aws:iam::{ACCOUNT}:role/bk-{run}-{role}-exec"
    if (not isinstance(value["secret_arn"],str)
        or not re.fullmatch(re.escape(prefix)+r"[A-Za-z0-9]{6}",value["secret_arn"])
        or not isinstance(value["key_arn"],str)
        or not re.fullmatch(f"arn:aws:kms:{REGION}:{ACCOUNT}:key/"+r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",value["key_arn"])
        or value["execution_role_arn"]!=role_arn):
        raise ValueError("Exact example-account resource identities required")
    return value


def _policy(statements):
    return {"Version":VERSION,"Statement":statements}


def _conditions(values,until):
    return {"StringEquals":values,"DateLessThan":{"aws:CurrentTime":until}}


def _fragments(value):
    b=value["binding"]
    d=b["descriptor"]
    until=datetime.fromtimestamp(d["until"],timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    secret,key,role=value["secret_arn"],value["key_arn"],value["execution_role_arn"]
    sm=_conditions({"secretsmanager:VersionId":b["version"],"secretsmanager:VersionStage":"AWSCURRENT"},until)
    kms=_conditions({"kms:ViaService":SERVICE,"kms:CallerAccount":ACCOUNT,
        "kms:EncryptionContext:SecretARN":secret,
        "kms:EncryptionContext:SecretVersionId":b["version"]},until)
    return {
        "execution_role_arn":role,
        "trust":_policy([{"Effect":"Allow","Principal":{"Service":"ecs-tasks.amazonaws.com"},
            "Action":"sts:AssumeRole","Condition":{"StringEquals":{"aws:SourceAccount":ACCOUNT}}}]),
        "credential_identity_policy":_policy([
            {"Sid":"ReadPinnedCurrentVersion","Effect":"Allow","Action":"secretsmanager:GetSecretValue",
             "Resource":secret,"Condition":sm},
            {"Sid":"DecryptPinnedSecretThroughService","Effect":"Allow","Action":"kms:Decrypt",
             "Resource":key,"Condition":kms}]),
        # Resource "*" in a KEY policy denotes the key to which it is
        # attached, not permission to decrypt using every key in the account.
        "key_arn":key,
        "key_policy_fragment":{"Sid":"AllowExactFixtureExecutionRole","Effect":"Allow",
             "Principal":{"AWS":role},"Action":"kms:Decrypt","Resource":"*","Condition":kms},
        "secret_arn":secret
    }


def build_candidate(proxy,worker,*,now):
    if any(not isinstance(v,dict) or set(v)!=FIELDS for v in (proxy,worker)):
        raise ValueError("Exact fixture policy inputs required")
    pair=pair_bindings(proxy["binding"],worker["binding"],now=now)
    p=checked(dict(proxy,binding=pair["proxy"]),"proxy",now=now)
    w=checked(dict(worker,binding=pair["worker"]),"worker",now=now)
    if p["key_arn"]==w["key_arn"]:
        raise ValueError("Distinct example role keys required")
    return {"schema":"bakata-fixture-credential-policy-v1","mode":"offline-example-only",
            "decision":"NO-GO","live_authorized":False,"provider_queries":0,
            "ecs_native_injection_compatible":False,
            "proxy":_fragments(p),"worker":_fragments(w)}


def validate_candidate(candidate,proxy,worker,*,now):
    """Reject any drift from the exact reviewed fragment shape."""
    if candidate!=build_candidate(proxy,worker,now=now):
        raise ValueError("Fixture policy drift")
    return {"decision":"NO-GO","exact_fragments":True,"live_authorized":False}
