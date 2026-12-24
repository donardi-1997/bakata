"""Offline authorization replay of the versioned S3 and STS policy documents."""
import fnmatch
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_sts_broker as broker  # noqa: E402


def load(path):
    return json.loads((ROOT / "infra" / path).read_text(encoding="utf-8"))


BUCKET = broker.BUCKET
BUCKET_ARN = "arn:aws:s3:::" + BUCKET
ACCOUNT = broker.ACCOUNT
HOST = broker.HOST_ID
PREFIX = "observability/host-agent/" + HOST + "/"
DISPATCHER = load("iam/bakata-prod-dispatcher.proposed.json")
PULL_BROKER = load("iam/bakata-control-pull-session-broker.proposed.json")
APPROVAL = load("iam/bakata-control-host-pull-approval.proposed.json")
CLOSEOUT = load("iam/bakata-prod-closeout.proposed.json")
SSM_SENDER = load("iam/bakata-prod-execution.proposed.json")
BROKER = load("host-agent/bakata-host-agent-broker.proposed.json")
FENCE = load("iam/bakata-prod-release-fence.proposed.json")
PULL_EPOCH = FENCE["pull_effect_epoch"]
SLOT_WRITER = DISPATCHER["host_pull_slot_writer"]
BASE_BUCKET_POLICY = load("ops-control/storage-template.json")["Resources"][
    "PackagePolicy"]["Properties"]["PolicyDocument"]
CAS_ETAG = '"' + "a" * 32 + '"'


def many(value):
    return value if isinstance(value, list) else [value]


def render_policy(template, **pins):
    json_text = json.dumps(template, separators=(",", ":"))
    for key, value in pins.items():
        json_text = json_text.replace("${" + key + "}", json.dumps(value)[1:-1])
    if "${" in json_text:
        raise AssertionError("Unresolved IAM policy template pin")
    return json.loads(json_text)


def arn_pattern(value):
    if isinstance(value, str):
        return value
    if value == {"Fn::GetAtt": ["PackageBucket", "Arn"]}:
        return BUCKET_ARN
    if value == {"Fn::Sub": "${PackageBucket.Arn}/*"}:
        return BUCKET_ARN + "/*"
    raise AssertionError(f"Unrecognized CloudFormation resource: {value}")


def condition_matches(op, expected, actual):
    if op == "Null":
        return (actual is None) == (expected == "true")
    values = many(expected)
    if op == "ForAllValues:StringEquals":
        return actual is None or all(value in values for value in actual)
    if op == "StringLike":
        return actual is not None and any(fnmatch.fnmatchcase(actual, value)
                                          for value in values)
    if op in ("ArnEquals", "StringEquals", "Bool", "NumericEquals"):
        return actual in values
    if op in ("ArnNotEquals", "StringNotEquals", "StringNotEqualsIfExists"):
        return actual not in values
    raise AssertionError(f"Unmodeled IAM condition: {op}")


def matches(statement, action, resource, context):
    principal = statement.get("Principal", "*")
    if principal != "*" and principal != {"AWS": context.get("aws:principalarn")}:
        return False
    actions = statement.get("Action", statement.get("NotAction"))
    action_match = any(fnmatch.fnmatchcase(action.lower(), pattern.lower())
                       for pattern in many(actions))
    if action_match == ("NotAction" in statement):
        return False
    resources = statement.get("Resource", statement.get("NotResource"))
    if resources is not None:
        resource_match = any(fnmatch.fnmatchcase(resource, arn_pattern(pattern))
                             for pattern in many(resources))
        if resource_match == ("NotResource" in statement):
            return False
    return all(condition_matches(op, expected, context.get(key.lower()))
               for op, terms in statement.get("Condition", {}).items()
               for key, expected in terms.items())


def decision(*policies, action, resource, context):
    context = {key.lower(): value for key, value in context.items()}
    effects = {row["Effect"] for policy in policies for row in policy["Statement"]
               if matches(row, action, resource, context)}
    if "Deny" in effects:
        return "explicitDeny"
    return "allowed" if "Allow" in effects else "implicitDeny"


def s3_decision(identities, action, resource, context, *, session=None, bucket_extra=()):
    bucket_policy = {"Statement": [*BASE_BUCKET_POLICY["Statement"], *bucket_extra]}
    read = dict(action=action, resource=resource, context=context)
    identity = decision(*identities, **read)
    boundary = decision(session, **read) if session else "allowed"
    bucket = decision(bucket_policy, **read)
    if "explicitDeny" in (identity, boundary, bucket):
        return "explicitDeny"
    return "allowed" if identity == boundary == "allowed" else "implicitDeny"


def s3_context(role, tags=(), *, secure="true"):
    return {"aws:PrincipalArn": role, "s3:ResourceAccount": ACCOUNT,
            "aws:SecureTransport": secure,
            **{"aws:PrincipalTag/" + key: value for key, value in dict(tags).items()}}


class AccessDenied(Exception):
    response = {"Error": {"Code": "AccessDenied"}}


class PolicyS3:
    """Deny before calling the object-store fixture, including versioned reads."""

    def __init__(self, store, role, *policies, tags=(), session=None, bucket_extra=(),
                 hide_missing=False):
        self.store = store
        self.policies = policies
        self.context = s3_context(role, tags)
        self.session = session
        self.bucket_extra = bucket_extra
        self.hide_missing = hide_missing

    def _require(self, action, request, **extra):
        resource = BUCKET_ARN + ("/" + request["Key"] if "Key" in request else "")
        if request["Bucket"] != BUCKET or s3_decision(
                self.policies, action, resource, dict(self.context, **extra),
                session=self.session, bucket_extra=self.bucket_extra) != "allowed":
            raise AccessDenied()

    def get_object(self, **request):
        action = "s3:GetObjectVersion" if "VersionId" in request else "s3:GetObject"
        self._require(action, request)
        try:
            return self.store.get_object(**request)
        except Exception as exc:
            if (self.hide_missing
                    and getattr(exc, "response", {}).get("Error", {}).get("Code") == "NoSuchKey"):
                raise AccessDenied() from None
            raise

    def put_object(self, **request):
        header_keys = {"IfMatch": "s3:if-match", "IfNoneMatch": "s3:if-none-match",
                       "ServerSideEncryption": "s3:x-amz-server-side-encryption"}
        self._require("s3:PutObject", request,
                      **{key: request[name] for name, key in header_keys.items()
                         if name in request})
        return self.store.put_object(**request)

    def list_object_versions(self, **request):
        params = {"Prefix": "s3:prefix", "MaxKeys": "s3:max-keys",
                  "Delimiter": "s3:delimiter"}
        self._require("s3:ListBucketVersions", request,
                      **{key: str(request[name]) for name, key in params.items()
                         if name in request})
        return self.store.list_object_versions(**request)


class ReleasePolicyTests(unittest.TestCase):
    def setUp(self):
        self.executor = BROKER["destination_roles"]["executor"]
        self.install_tags = {tag["Key"]: tag["Value"] for tag in
                             broker._tags("stage", "operation", "release.install", "1" * 64)}

    def cas(self, role, *policies, tags=(), resource=broker.LATCH_ARN,
            bucket_extra=(), session=None, headers=None, secure="true"):
        headers = ({"s3:if-match": CAS_ETAG, "s3:x-amz-server-side-encryption": "AES256"}
                   if headers is None else headers)
        return s3_decision(policies, "s3:PutObject", resource,
                           dict(s3_context(role, tags, secure=secure), **headers),
                           session=session, bucket_extra=bucket_extra)

    def test_install_cas_requires_role_session_policy_tags_and_exact_headers(self):
        policy = self.executor["install_latch_inline_policy"]
        session = {"Statement": broker._latch_statements()}
        role = self.executor["role_arn"]
        self.assertEqual(self.cas(role, policy, session=session,
                                  tags=self.install_tags), "allowed")
        for key in ("bakata:host", "bakata:service", "bakata:purpose"):
            for tags in ({k: v for k, v in self.install_tags.items() if k != key},
                         dict(self.install_tags, **{key: "wrong"})):
                self.assertEqual(self.cas(role, policy, session=session, tags=tags),
                                 "explicitDeny", tags)
        for changes in ({}, {"s3:if-match": "*"}, {"s3:if-none-match": "*"},
                        {"s3:if-match": CAS_ETAG, "s3:if-none-match": "*"}):
            headers = {"s3:x-amz-server-side-encryption": "AES256", **changes}
            self.assertEqual(self.cas(role, policy, session=session,
                                      tags=self.install_tags, headers=headers), "explicitDeny")
        for headers in ({"s3:if-match": CAS_ETAG},
                        {"s3:if-match": CAS_ETAG, "s3:x-amz-server-side-encryption": "aws:kms"}):
            self.assertEqual(self.cas(role, policy, session=session,
                                      tags=self.install_tags, headers=headers), "explicitDeny")
        self.assertEqual(self.cas(role, policy, session=session,
                                  tags=self.install_tags, secure="false"), "explicitDeny")
        stage_only = {"Statement": [session["Statement"][0]]}
        self.assertEqual(self.cas(role, policy, session=stage_only,
                                  tags=self.install_tags), "implicitDeny")
        history = BUCKET_ARN + "/observability/releases/production/dispatch-history/pin.json"
        self.assertEqual(self.cas(role, policy, tags=self.install_tags, resource=history),
                         "explicitDeny")
        for document in (APPROVAL, CLOSEOUT, SSM_SENDER, BROKER["role"]):
            self.assertEqual(self.cas(document["role_arn"], document["inline_policy"],
                                      tags=self.install_tags), "explicitDeny")

    def test_epoch_excludes_legacy_sender_and_cas_and_pins_the_pull_intent(self):
        dispatcher = DISPATCHER["role_arn"]
        policy = DISPATCHER["inline_policy"]
        epoch_guard = (PULL_EPOCH["bucket_dispatcher_fence_statement"],)
        session = render_policy(PULL_EPOCH["dispatcher_intent_session_policy_template"],
                                verified_reserved_latch_etag=CAS_ETAG)
        tags = {"bakata:purpose": "release-pull-intent"}
        reservation_fence = render_policy(PULL_EPOCH["bucket_reservation_fence_statements_template"],
                                          verified_predecessor_latch_etag=CAS_ETAG)
        succession_tags = {"bakata:purpose": "release-pull-succession"}
        self.assertEqual(self.cas(dispatcher, policy), "allowed")
        self.assertEqual(self.cas(dispatcher, policy, bucket_extra=reservation_fence),
                         "explicitDeny")
        self.assertEqual(self.cas(dispatcher, policy, tags=succession_tags,
                                  bucket_extra=reservation_fence), "allowed")
        self.assertEqual(self.cas(dispatcher, policy, tags=succession_tags,
                                  bucket_extra=reservation_fence, headers={
                                      "s3:if-match": '"' + "b" * 32 + '"',
                                      "s3:x-amz-server-side-encryption": "AES256"}), "explicitDeny")
        self.assertEqual(self.cas(dispatcher, policy, tags=succession_tags,
                                  bucket_extra=epoch_guard), "explicitDeny")
        self.assertEqual(self.cas(dispatcher, policy, bucket_extra=epoch_guard), "explicitDeny")
        self.assertEqual(self.cas(dispatcher, policy, SLOT_WRITER["inline_policy"],
                                  tags=SLOT_WRITER["session_tags"]), "explicitDeny")
        self.assertEqual(self.cas(dispatcher, policy, tags=tags, session=session,
                                  bucket_extra=epoch_guard), "allowed")
        self.assertEqual(self.cas(dispatcher, policy, tags=tags, session=session,
                                  bucket_extra=epoch_guard, headers={
                                      "s3:if-match": '"' + "b" * 32 + '"',
                                      "s3:x-amz-server-side-encryption": "AES256"}), "implicitDeny")
        for sender in PULL_EPOCH["ssm_sender_roles"]:
            for arn in SSM_SENDER["inline_policy"]["Statement"][0]["Resource"]:
                request = dict(action="ssm:SendCommand", resource=arn,
                               context={"aws:PrincipalArn": sender})
                self.assertEqual(decision(SSM_SENDER["inline_policy"], **request), "allowed")
                self.assertEqual(decision(SSM_SENDER["inline_policy"],
                                          PULL_EPOCH["ssm_sender_deny_policy"], **request),
                                 "explicitDeny")
        fenced = (FENCE["bucket_fence_statement"],)
        self.assertEqual(self.cas(dispatcher, policy, bucket_extra=fenced), "explicitDeny")
        self.assertEqual(self.cas(self.executor["role_arn"],
                                  self.executor["install_latch_inline_policy"], bucket_extra=fenced,
                                  tags=self.install_tags), "explicitDeny")

    def test_projectors_cannot_write_foreign_keys_or_omit_preconditions(self):
        slot = BUCKET_ARN + "/" + PREFIX + "slot.json"
        artifact = BUCKET_ARN + "/" + PREFIX + "artifacts/composite.zip"
        approval = BUCKET_ARN + "/" + PREFIX + "approvals/operation.json"
        slot_tags = SLOT_WRITER["session_tags"]
        projection = [DISPATCHER["inline_policy"], SLOT_WRITER["inline_policy"],
                      SLOT_WRITER["identity_fence_policy"]]
        create = {"s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}
        for obj in (slot, artifact):
            self.assertEqual(self.cas(DISPATCHER["role_arn"], *projection, resource=obj,
                                      tags=slot_tags, headers=create), "allowed")
            self.assertEqual(self.cas(DISPATCHER["role_arn"], *projection, resource=obj,
                                      headers=create), "explicitDeny")
            self.assertEqual(self.cas(APPROVAL["role_arn"], APPROVAL["inline_policy"],
                                      tags=slot_tags, resource=obj, headers=create), "explicitDeny")
        self.assertEqual(self.cas(DISPATCHER["role_arn"], *projection, resource=slot,
                                  tags=slot_tags), "allowed")
        self.assertEqual(self.cas(DISPATCHER["role_arn"], *projection, resource=artifact,
                                  tags=slot_tags), "explicitDeny")
        self.assertEqual(self.cas(DISPATCHER["role_arn"], *projection, resource=approval,
                                  tags=slot_tags, headers=create), "explicitDeny")
        self.assertEqual(self.cas(APPROVAL["role_arn"], APPROVAL["inline_policy"],
                                  resource=approval, headers=create), "allowed")
        self.assertEqual(self.cas(APPROVAL["role_arn"], APPROVAL["inline_policy"],
                                  resource=approval), "explicitDeny")

    def test_cfn_preserves_approved_guards_and_requires_ledger_create_or_cas(self):
        approved = load("iam/bakata-host-agent-bucket-guards.approved.json")
        for statement in approved["Statement"]:
            self.assertIn(statement, BASE_BUCKET_POLICY["Statement"])
        ledger = BUCKET_ARN + "/observability/releases/ledger.jsonl"
        role = CLOSEOUT["role_arn"]
        policy = CLOSEOUT["inline_policy"]
        self.assertEqual(self.cas(role, policy, resource=ledger), "allowed")
        create = {"s3:x-amz-server-side-encryption": "AES256", "s3:if-none-match": "*"}
        self.assertEqual(self.cas(role, policy, resource=ledger, headers=create), "allowed")
        self.assertEqual(self.cas(DISPATCHER["role_arn"], DISPATCHER["inline_policy"],
                                  resource=ledger, headers=create), "explicitDeny")
        for condition in ({}, {"s3:if-none-match": CAS_ETAG}, {"s3:if-match": "*"},
                          {"s3:if-match": CAS_ETAG, "s3:if-none-match": "*"}):
            self.assertEqual(self.cas(role, policy, resource=ledger, headers={
                "s3:x-amz-server-side-encryption": "AES256", **condition}), "explicitDeny")

    def test_control_broker_is_the_only_issuer_of_tagged_dispatcher_sessions(self):
        role = DISPATCHER["role_arn"]
        trust = DISPATCHER["trust_policy"]
        issuer = PULL_BROKER["inline_policy"]
        legacy = "arn:aws:iam::765761474007:role/BakataReleaseProductionDeploy"
        dispatcher_purposes = issuer["Statement"][0]["Condition"][
            "StringEquals"]["aws:RequestTag/bakata:purpose"]
        for purpose in dispatcher_purposes:
            context = {"aws:PrincipalArn": PULL_BROKER["role_arn"],
                       "lambda:SourceFunctionArn": PULL_BROKER["function_arn"],
                       "aws:TagKeys": ["bakata:purpose"], "aws:RequestTag/bakata:purpose": purpose}
            for action in ("sts:AssumeRole", "sts:TagSession"):
                request = dict(action=action, resource=role)
                self.assertEqual(decision(trust, context=context, **request), "allowed")
                self.assertEqual(decision(issuer, context=context, **request), "allowed")
                for changes in ({"aws:TagKeys": ["bakata:purpose", "other"]},
                                {"aws:RequestTag/bakata:purpose": "wrong"},
                                {"sts:TransitiveTagKeys": ["bakata:purpose"]}):
                    spoofed = dict(context, **changes)
                    self.assertEqual(decision(trust, context=spoofed, **request), "implicitDeny")
                    self.assertEqual(decision(issuer, context=spoofed, **request), "implicitDeny")
                self.assertEqual(decision(trust, context=dict(
                    context, **{"aws:PrincipalArn": legacy}), **request), "implicitDeny")
                self.assertEqual(decision(issuer, context=dict(
                    context, **{"lambda:SourceFunctionArn": "wrong"}), **request), "implicitDeny")
        request = dict(action="sts:AssumeRole", resource=role)
        self.assertEqual(decision(trust, context={"aws:PrincipalArn": legacy}, **request), "allowed")
        self.assertEqual(decision(trust, context={
            "aws:PrincipalArn": legacy, "aws:PrincipalTag/bakata:purpose": "release-pull-slot-writer"
        }, **request), "implicitDeny")

    def test_slot_writer_cannot_poison_history_even_without_sts_session_policy(self):
        role = DISPATCHER["role_arn"]
        base = DISPATCHER["inline_policy"]
        identities = (base, SLOT_WRITER["inline_policy"], SLOT_WRITER["identity_fence_policy"])
        history = BUCKET_ARN + "/observability/releases/production/dispatch-history/pin.json"
        headers = {"s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}
        tags = SLOT_WRITER["session_tags"]
        self.assertEqual(self.cas(role, base, tags=tags, resource=history, headers=headers),
                         "allowed")
        session_policy = SLOT_WRITER["session_policy"]
        self.assertLessEqual(len(json.dumps(session_policy, separators=(",", ":"))), 2048)
        for session in (None, session_policy):
            self.assertEqual(self.cas(role, *identities, tags=tags, session=session,
                                      resource=history, headers=headers), "explicitDeny")
            context = s3_context(role, tags)
            self.assertEqual(s3_decision(identities, "s3:GetObjectVersion", history,
                                         context, session=session), "explicitDeny")
            self.assertEqual(s3_decision(identities, "s3:ListBucketVersions", BUCKET_ARN,
                                         dict(context, **{"s3:prefix": broker.install.LATCH_KEY,
                                                          "s3:max-keys": "1"}),
                                         session=session), "explicitDeny")
            self.assertEqual(decision(*identities, action="sts:AssumeRole", resource=role,
                                      context=context), "explicitDeny")

    def test_control_broker_is_the_only_issuer_of_tagged_closeout_sessions(self):
        role = CLOSEOUT["role_arn"]
        trust = CLOSEOUT["trust_policy"]
        issuer = PULL_BROKER["inline_policy"]
        self.assertEqual(
            PULL_BROKER["session_policy_documents"]["release-pull-closeout"],
            "bakata-prod-closeout.proposed.json#inline_policy")
        context = {"aws:PrincipalArn": PULL_BROKER["role_arn"],
                   "lambda:SourceFunctionArn": PULL_BROKER["function_arn"],
                   "aws:TagKeys": ["bakata:purpose"],
                   "aws:RequestTag/bakata:purpose": "release-pull-closeout"}
        for action in ("sts:AssumeRole", "sts:TagSession"):
            request = dict(action=action, resource=role)
            self.assertEqual(decision(trust, context=context, **request), "allowed")
            self.assertEqual(decision(issuer, context=context, **request), "allowed")
            for changes in ({"aws:TagKeys": ["bakata:purpose", "other"]},
                            {"aws:RequestTag/bakata:purpose": "wrong"},
                            {"sts:TransitiveTagKeys": ["bakata:purpose"]}):
                spoofed = dict(context, **changes)
                self.assertEqual(decision(trust, context=spoofed, **request), "implicitDeny")
                self.assertEqual(decision(issuer, context=spoofed, **request), "implicitDeny")
            self.assertEqual(decision(issuer, context=dict(
                context, **{"lambda:SourceFunctionArn": "wrong"}), **request), "implicitDeny")

    def test_closeout_can_read_only_pinned_pull_inputs_and_list_receipt_versions(self):
        policy = CLOSEOUT["inline_policy"]
        context = s3_context(CLOSEOUT["role_arn"])
        for key in (broker.install.LATCH_KEY, "observability/releases/production/requests/op.json",
                    PREFIX + "slot.json", PREFIX + "approvals/op.json",
                    PREFIX + "claims/op.json", PREFIX + "receipts/op.json"):
            resource = BUCKET_ARN + "/" + key
            self.assertEqual(s3_decision((policy,), "s3:GetObjectVersion", resource, context),
                             "allowed")
            self.assertEqual(self.cas(CLOSEOUT["role_arn"], policy, resource=resource), "explicitDeny")
        for prefix, maximum, expected in ((PREFIX + "receipts/op.json", "2", "allowed"),
                                           (PREFIX + "claims/op.json", "2", "implicitDeny"),
                                           (PREFIX + "receipts/op.json", "3", "implicitDeny")):
            self.assertEqual(s3_decision((policy,), "s3:ListBucketVersions", BUCKET_ARN,
                                         dict(context, **{"s3:prefix": prefix, "s3:max-keys": maximum})),
                             expected)

    def test_real_broker_tags_meet_both_sts_identity_and_destination_trust(self):
        rollout = BROKER["tagged_sts_rollout"]
        cases = (("poller", "slot.read", None), ("executor", "slot.read", None),
                 ("stage", "slot.read", None), ("stage", "operation", "release.stage"),
                 ("stage", "operation", "release.install"),
                 ("executor", "operation", "observe/host-health"))
        for service, kind, operation in cases:
            destination = "poller" if service == "poller" else "executor"
            arn = BROKER["destination_roles"][destination]["role_arn"]
            policies = rollout["broker_inline_policy"], rollout[destination + "_trust_policy"]
            tags = {row["Key"]: row["Value"] for row in
                    broker._tags(service, kind, operation, "1" * 64)}
            context = {"aws:PrincipalArn": BROKER["role"]["role_arn"],
                       "aws:TagKeys": list(tags),
                       **{"aws:RequestTag/" + key: value for key, value in tags.items()}}
            changes = [{"aws:TagKeys": [*tags, "unexpected"]},
                       {"aws:RequestTag/bakata:host": "wrong"},
                       {"aws:RequestTag/bakata:operation_id": "1"},
                       {"sts:TransitiveTagKeys": list(tags)}]
            changes.extend({"aws:RequestTag/" + key: None} for key in tags)
            for action in ("sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"):
                for policy in policies:
                    self.assertEqual(decision(policy, action=action, resource=arn,
                                              context=context), "allowed")
                    for change in changes:
                        self.assertEqual(decision(policy, action=action, resource=arn,
                                                  context=dict(context, **change)), "implicitDeny")
            spoofed = dict(context, **{"aws:PrincipalArn": SSM_SENDER["role_arn"]})
            self.assertEqual(decision(policies[1], action="sts:AssumeRole", resource=arn,
                                      context=spoofed), "implicitDeny")
            crossed = dict(context, **{"aws:RequestTag/bakata:purpose": (
                "release-install-latch" if kind == "slot.read" or service == "executor"
                else "observe")})
            self.assertEqual(decision(policies[1], action="sts:TagSession", resource=arn,
                                      context=crossed), "implicitDeny")


if __name__ == "__main__":
    unittest.main()
