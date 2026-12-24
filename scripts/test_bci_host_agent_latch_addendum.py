"""Offline checks for the CS-1B-4 executor latch addendum (no AWS, no network).

The addendum must stay identical to the already validated broker proposal and
must remain compatible with the bucket Deny guards of ``storage-template.json``.
The IAM evaluator is the repository's own offline model
(``test_bci_host_agent_release_policy``); it is advisory, not an accreditation.
"""
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_sts_broker as broker  # noqa: E402
import test_bci_host_agent_release_policy as rp  # noqa: E402

ADDENDUM = json.loads((ROOT / "infra/iam/bakata-host-agent-executor-latch-addendum.proposed.json")
                      .read_text(encoding="utf-8"))
IDENTITY = rp.load("iam/bakata-host-agent-identity.proposed.json")
BASE = IDENTITY["roles"]["executor"]["inline_policy"]
POLICY = ADDENDUM["policy_document"]
EXECUTOR = broker.EXECUTOR_ROLE_ARN
LATCH = broker.LATCH_ARN
ETAG = rp.CAS_ETAG
OTHER_ETAG = '"' + "b" * 32 + '"'
BUCKET_ARN = rp.BUCKET_ARN
HISTORY = BUCKET_ARN + "/observability/releases/production/dispatch-history/pin.json"
LEDGER = BUCKET_ARN + "/observability/releases/ledger.jsonl"
SLOT = BUCKET_ARN + "/" + rp.PREFIX + "slot.json"
CLAIM = BUCKET_ARN + "/" + rp.PREFIX + "claims/" + "1" * 64 + ".json"


def canonical_sha(document):
    return hashlib.sha256(json.dumps(document, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


class LatchAddendumTests(unittest.TestCase):
    def setUp(self):
        self.tags = {tag["Key"]: tag["Value"] for tag in
                     broker._tags("stage", "operation", "release.install", "1" * 64)}
        self.session = {"Statement": broker._latch_statements()}

    def put(self, *, tags=None, headers=None, resource=LATCH, role=EXECUTOR,
            policies=(POLICY,), session="default", secure="true", account=None,
            identity_only=False):
        headers = ({"s3:if-match": ETAG, "s3:x-amz-server-side-encryption": "AES256"}
                   if headers is None else headers)
        context = dict(rp.s3_context(role, self.tags if tags is None else tags, secure=secure),
                       **headers)
        if account:
            context["s3:ResourceAccount"] = account
        if identity_only:
            return rp.decision(*policies, action="s3:PutObject", resource=resource,
                               context=context)
        return rp.s3_decision(policies, "s3:PutObject", resource, context,
                              session=self.session if session == "default" else session)

    def get(self, *, action="s3:GetObject", tags=None, resource=LATCH, identity_only=False,
            policies=(POLICY,), session="default"):
        context = rp.s3_context(EXECUTOR, self.tags if tags is None else tags)
        if identity_only:
            return rp.decision(*policies, action=action, resource=resource, context=context)
        return rp.s3_decision(policies, action, resource, context,
                              session=self.session if session == "default" else session)

    # --- Document identity -------------------------------------------------
    def test_document_is_exactly_the_validated_broker_addendum(self):
        executor = rp.BROKER["destination_roles"]["executor"]
        self.assertEqual(POLICY, executor["install_latch_inline_policy"])
        self.assertEqual(POLICY, {"Version": "2012-10-17",
                                  "Statement": broker._latch_statements(identity=True)})
        self.assertEqual(ADDENDUM["policy_document_canonical_sha256"], canonical_sha(POLICY))
        self.assertEqual(ADDENDUM["policy_name"], "HostAgentInstallLatch")
        self.assertEqual(ADDENDUM["base_policy_name"], "HostAgentBaseOnly")
        self.assertEqual(ADDENDUM["role_arn"], EXECUTOR)
        self.assertIs(ADDENDUM["activation"], False)
        self.assertIs(ADDENDUM["execution_authority"], False)
        self.assertEqual(ADDENDUM["rollback"]["operator_action"], "iam:DeleteRolePolicy")

    def test_addendum_is_additive_over_the_base_policy(self):
        base_sids = [row["Sid"] for row in BASE["Statement"]]
        sids = [row["Sid"] for row in POLICY["Statement"]]
        self.assertEqual(sids, ["ReadPullLatch", "CasPullLatch"])
        self.assertFalse(set(base_sids) & set(sids))
        self.assertEqual(len(base_sids), 7)
        for row in BASE["Statement"]:
            self.assertNotIn(LATCH, rp.many(row["Resource"]))
        for action in ("s3:GetObject", "s3:PutObject"):
            self.assertEqual(rp.decision(BASE, action=action, resource=LATCH,
                                         context=rp.s3_context(EXECUTOR, self.tags)),
                             "implicitDeny")
        # Inline-policy aggregate limit for a role is 10240 non-whitespace chars.
        total = len(json.dumps(BASE, separators=(",", ":"))) + len(
            json.dumps(POLICY, separators=(",", ":")))
        self.assertLess(total, 10240)

    def test_no_wildcards_and_only_the_two_latch_actions(self):
        for row in POLICY["Statement"]:
            self.assertEqual(row["Effect"], "Allow")
            self.assertEqual(row["Resource"], LATCH)
            self.assertNotIn("*", row["Action"])
            self.assertNotIn("*", row["Resource"])
        self.assertEqual([row["Action"] for row in POLICY["Statement"]],
                         ["s3:GetObject", "s3:PutObject"])

    # --- Positive path -------------------------------------------------------
    def test_install_session_reads_and_cas_only_with_all_conditions(self):
        self.assertEqual(self.get(), "allowed")
        self.assertEqual(self.put(), "allowed")
        self.assertEqual(self.put(headers={"s3:if-match": OTHER_ETAG,
                                           "s3:x-amz-server-side-encryption": "AES256"}),
                         "allowed")

    # --- Negative matrix: PutObject on the latch ----------------------------
    def test_cas_denied_per_missing_or_wrong_tag(self):
        for key in ("bakata:host", "bakata:service", "bakata:purpose"):
            missing = {k: v for k, v in self.tags.items() if k != key}
            wrong = dict(self.tags, **{key: "wrong"})
            for tags in (missing, wrong):
                self.assertEqual(self.put(tags=tags, identity_only=True), "implicitDeny", key)
                self.assertEqual(self.put(tags=tags), "explicitDeny", key)
        for purpose in ("slot-read", "observe", "release-stage"):
            tags = dict(self.tags, **{"bakata:purpose": purpose})
            self.assertEqual(self.put(tags=tags), "explicitDeny", purpose)
        for service in ("executor", "poller"):
            tags = dict(self.tags, **{"bakata:service": service})
            self.assertEqual(self.put(tags=tags), "explicitDeny", service)

    def test_cas_denied_per_header_condition(self):
        sse = {"s3:x-amz-server-side-encryption": "AES256"}
        cases = {
            "if-match absent": sse,
            "if-match wildcard": {**sse, "s3:if-match": "*"},
            "create via if-none-match": {**sse, "s3:if-none-match": "*"},
            "if-match plus if-none-match": {**sse, "s3:if-match": ETAG, "s3:if-none-match": "*"},
            "sse absent": {"s3:if-match": ETAG},
            "sse kms": {"s3:if-match": ETAG, "s3:x-amz-server-side-encryption": "aws:kms"},
            "sse empty": {"s3:if-match": ETAG, "s3:x-amz-server-side-encryption": ""},
        }
        for name, headers in cases.items():
            self.assertEqual(self.put(headers=headers), "explicitDeny", name)
        # Both headers: the Allow does not exclude it; only the bucket Deny does.
        self.assertEqual(self.put(headers=cases["if-match plus if-none-match"],
                                  identity_only=True), "allowed")
        # The identity grant alone also refuses what the bucket would refuse for
        # these four: the Allow itself does not depend on the bucket guard.
        for name in ("if-match absent", "if-match wildcard", "sse absent", "sse kms"):
            self.assertEqual(self.put(headers=cases[name], identity_only=True),
                             "implicitDeny", name)

    def test_cas_denied_without_tls_other_account_or_session_scope(self):
        self.assertEqual(self.put(secure="false"), "explicitDeny")
        self.assertEqual(self.put(account="000000000000", identity_only=True), "implicitDeny")
        stage_only = {"Statement": [self.session["Statement"][0]]}
        self.assertEqual(self.put(session=stage_only), "implicitDeny")
        read_only = {"Statement": [row for row in broker._latch_statements()
                                   if row["Sid"] == "ReadPullLatch"]}
        self.assertEqual(self.put(session=read_only), "implicitDeny")

    def test_cas_without_addendum_or_other_principal_is_denied(self):
        self.assertEqual(self.put(policies=(BASE,)), "implicitDeny")
        for role in (broker.POLLER_ROLE_ARN, rp.BROKER["role"]["role_arn"],
                     rp.PULL_BROKER["role_arn"], rp.APPROVAL["role_arn"]):
            self.assertEqual(self.put(role=role), "explicitDeny", role)

    def test_cas_denied_on_any_other_key(self):
        for resource in (HISTORY, LEDGER, SLOT, CLAIM,
                         BUCKET_ARN + "/observability/releases/production/dispatch-latch.json.bak",
                         BUCKET_ARN + "/observability/releases/production/other.json"):
            self.assertIn(self.put(resource=resource), ("explicitDeny", "implicitDeny"))
            self.assertNotEqual(self.put(resource=resource), "allowed", resource)

    # --- Negative matrix: reads and other actions ---------------------------
    def test_read_denied_per_missing_or_wrong_tag(self):
        for key in ("bakata:host", "bakata:service", "bakata:purpose"):
            missing = {k: v for k, v in self.tags.items() if k != key}
            wrong = dict(self.tags, **{key: "wrong"})
            for tags in (missing, wrong):
                self.assertEqual(self.get(tags=tags), "implicitDeny", key)
        stage = dict(self.tags, **{"bakata:purpose": "release-stage"})
        self.assertEqual(self.get(tags=stage), "implicitDeny")

    def test_no_version_list_delete_copy_or_other_object_access(self):
        for action in ("s3:GetObjectVersion", "s3:ListBucket", "s3:ListBucketVersions",
                       "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:PutObjectTagging",
                       "s3:PutObjectAcl", "s3:GetObjectTagging", "s3:AbortMultipartUpload"):
            self.assertEqual(self.get(action=action, identity_only=True), "implicitDeny", action)
        for action in ("s3:DeleteObject", "s3:DeleteObjectVersion"):
            self.assertEqual(self.get(action=action), "explicitDeny", action)
        for resource in (HISTORY, LEDGER, SLOT):
            self.assertNotEqual(self.get(resource=resource), "allowed", resource)
        for action in ("ssm:SendCommand", "iam:CreateRole", "kms:Decrypt", "sts:AssumeRole",
                       "secretsmanager:GetSecretValue"):
            self.assertEqual(self.get(action=action, identity_only=True), "implicitDeny", action)

    # --- Compatibility with the effective bucket Deny guards ----------------
    def test_bucket_deny_guards_present_and_shaped_as_documented(self):
        statements = {row["Sid"]: row for row in rp.BASE_BUCKET_POLICY["Statement"]}
        required = ("DenyForeignDispatchLatchWriter", "DenyExecutorLatchWithoutInstallPurpose",
                    "DenyExecutorLatchWithoutStageService", "DenyExecutorLatchWithoutPinnedHost",
                    "DenyExecutorLatchWithoutMatch", "DenyUnconditionalDispatchLatchWrite",
                    "DenyInvalidDispatchLatchCreate", "DenyWildcardDispatchLatchMatch",
                    "DenyDualDispatchLatchConditions", "DenyUnencryptedDispatchWrite",
                    "DenyDispatchDeletion")
        for sid in required:
            self.assertEqual(statements[sid]["Effect"], "Deny", sid)
        allowed = statements["DenyForeignDispatchLatchWriter"]["Condition"]["ArnNotEquals"][
            "aws:PrincipalArn"]
        self.assertIn(EXECUTOR, allowed)
        for sid, key, value in (
                ("DenyExecutorLatchWithoutInstallPurpose", "aws:PrincipalTag/bakata:purpose",
                 "release-install-latch"),
                ("DenyExecutorLatchWithoutStageService", "aws:PrincipalTag/bakata:service",
                 "stage"),
                ("DenyExecutorLatchWithoutPinnedHost", "aws:PrincipalTag/bakata:host",
                 "bakata-prod-4gb")):
            self.assertEqual(statements[sid]["Condition"]["StringNotEqualsIfExists"],
                             {key: value}, sid)
        self.assertEqual(statements["DenyExecutorLatchWithoutMatch"]["Condition"]["Null"],
                         {"s3:if-match": "true"})
        self.assertEqual(statements["DenyWildcardDispatchLatchMatch"]["Condition"],
                         {"StringEquals": {"s3:if-match": "*"}})
        self.assertEqual(statements["DenyUnencryptedDispatchWrite"]["Condition"],
                         {"StringNotEqualsIfExists": {"s3:x-amz-server-side-encryption":
                                                      "AES256"}})
        # Every Allow condition of the addendum is a subset the Deny guards accept.
        cas = POLICY["Statement"][1]["Condition"]
        self.assertEqual(cas["StringEquals"]["s3:x-amz-server-side-encryption"], "AES256")
        self.assertEqual(cas["Null"], {"s3:if-match": "false"})
        self.assertEqual(cas["StringNotEquals"], {"s3:if-match": "*"})


if __name__ == "__main__":
    unittest.main()
