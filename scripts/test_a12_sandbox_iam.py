"""Offline tests for the sandbox-only A12 IAM / bucket-policy alignment.

No AWS call is made: the CLI is replaced by an in-memory fake. The S3 keys
the code really produces (Host Agent and Control modules, loaded in a
subprocess with the sandbox target selected) are evaluated against the
reviewed documents by a small local IAM evaluator.
"""
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import a12_sandbox_iam as tool  # noqa: E402

DOCS = ROOT / "infra" / "iam" / "sandbox-c8"
ACCOUNT = "765761474007"
BUCKET = "bakata-sbx-c8-storage"
BUCKET_ARN = "arn:aws:s3:::" + BUCKET
EXECUTOR_ROLE = "bakata-sbx-c8-executor"
EXECUTOR_ADDENDUM = "sandbox-executor-latch-addendum"
SANDBOX_TARGET = {
    "account": ACCOUNT,
    "approval_publisher_role_name": "bakata-sbx-c8-approval",
    "broker_cn": "bakata-sbx-c8-broker",
    "broker_profile": "bakata-sbx-c8-broker",
    "broker_role_name": "bakata-sbx-c8-broker",
    "bucket": BUCKET,
    "closeout_role_name": "bakata-sbx-c8-closeout",
    "executor_role_name": "bakata-sbx-c8-executor",
    "host_id": "bakata-sbx-c8-sandbox",
    "poller_role_name": "bakata-sbx-c8-poller",
    "role_suffix": "SbxC8",
    "schema": "bakata-host-agent-sandbox-target-v1",
    "slot_writer_role_name": "bakata-sbx-c8-slot-writer",
}
OP = "a" * 64
DIGEST = "b" * 64
CREATE = {"s3:if-none-match": "*", "s3:x-amz-server-side-encryption": "AES256"}
CAS = {"s3:if-match": '"etag-1"', "s3:x-amz-server-side-encryption": "AES256"}

KEY_SCRIPT = r"""
import json, sys
root, bucket_doc, poller_doc, executor_doc = sys.argv[1:5]
for folder in ("infra/ops-control", "scripts", "infra/host-agent"):
    sys.path.insert(0, root + "/" + folder)
import host_agent_slot as s
import host_agent_target as t
import host_agent_bucket_guards as g
import host_agent_iam as iam
import host_agent_install as install
import host_agent_sts_broker as broker
import release_dispatch_latch as latch
import release_host_pull as hp
import release_request_api as requests
op, digest, host = "a" * 64, "b" * 64, t.TARGET.host_id
out = {
    "host": host, "bucket": t.TARGET.bucket, "hp_bucket": hp.BUCKET,
    "slot": s.slot_key(host), "approval": s.approval_key(host, op),
    "claim": s.claim_key(host, op), "receipt": s.receipt_key(host, op),
    "artifact": s.artifact_key(host, digest),
    "hp_slot": hp.SLOT_KEY, "hp_approval": hp.approval_key(op),
    "slot_writer": hp.SLOT_WRITER_ROLE, "approval_writer": hp.APPROVAL_WRITER_ROLE,
    "executor": g.EXECUTOR_ROLE_ARN, "dispatcher": g.DISPATCHER_ROLE_ARN,
    "approved": list(g.APPROVED_GUARDS),
    "latch": latch.KEY, "host_latch": install.LATCH_KEY,
    "intent": latch._pull_intent_key(op), "intake": requests._key(op),
    "history": latch.HISTORY_PREFIX + op + ".json",
    "install_tag_context": {
        "aws:PrincipalTag/" + tag["Key"]: tag["Value"]
        for tag in broker._tags("stage", "operation", "release.install", op)
    },
}
bucket = json.load(open(bucket_doc))
rows = [r for r in bucket["Statement"] if r["Sid"] in g.REQUIRED_SIDS]
swapped = json.loads(json.dumps(rows).replace(hp.SLOT_WRITER_ROLE, g.DISPATCHER_ROLE_ARN))
g.validate_guards({"Version": "2012-10-17", "Statement": swapped})
out["guards_valid_with_dispatcher_swap"] = True
iam._validate_poller_policy(json.load(open(poller_doc)))
iam._validate_executor_policy(json.load(open(executor_doc)))
out["host_iam_validators"] = True
print(json.dumps(out))
"""


def load(name):
    return json.loads((DOCS / name).read_text(encoding="utf-8"))


# --- a small local IAM evaluator -------------------------------------------

_NEGATED = {"StringNotEquals", "ArnNotEquals"}


def _glob(pattern, value):
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*").replace(r"\?", "."),
                        value) is not None


def _listed(value):
    return value if isinstance(value, list) else [value]


def conditions_hold(condition, ctx):
    for operator, terms in condition.items():
        base = operator[:-len("IfExists")] if operator.endswith("IfExists") else operator
        if_exists = base != operator
        for key, wanted in terms.items():
            wanted = [str(item) for item in _listed(wanted)]
            have = ctx.get(key)
            if base == "Null":
                if (have is None) != (wanted[0] == "true"):
                    return False
                continue
            if have is None:
                if if_exists or base in _NEGATED:
                    continue
                return False
            have = str(have)
            if base in ("StringEquals", "ArnEquals", "NumericEquals"):
                ok = have in wanted
            elif base == "Bool":
                ok = have.lower() in [item.lower() for item in wanted]
            elif base == "StringLike":
                ok = any(_glob(item, have) for item in wanted)
            elif base in _NEGATED:
                ok = have not in wanted
            else:
                raise AssertionError("unmodelled operator " + operator)
            if not ok:
                return False
    return True


def applies(statement, action, resource, ctx):
    assert "NotAction" not in statement and "NotResource" not in statement
    return (any(_glob(item, action) for item in _listed(statement["Action"]))
            and any(_glob(item, resource) for item in _listed(statement["Resource"]))
            and conditions_hold(statement.get("Condition", {}), ctx))


def evaluate(identity, bucket_policy, role_arn, action, resource, ctx):
    context = {"s3:ResourceAccount": ACCOUNT, "aws:SecureTransport": "true",
               "aws:PrincipalAccount": ACCOUNT}
    context.update(ctx)
    context["aws:PrincipalArn"] = role_arn
    for statement in bucket_policy["Statement"]:
        assert statement["Principal"] == "*"
        if statement["Effect"] == "Deny" and applies(statement, action, resource, context):
            return False
    return any(statement["Effect"] == "Allow"
               and applies(statement, action, resource, context)
               for statement in identity["Statement"])


ADMIN = {"Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]}


def role_arn(name):
    return "arn:aws:iam::" + ACCOUNT + ":role/" + name


# --- fake AWS CLI ------------------------------------------------------------

class FakeAws:
    """Executes the tool's aws argv against an in-memory account."""

    def __init__(self, bucket_raw, roles):
        self.bucket_raw = bucket_raw
        self.roles = roles
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        words = [w for w in argv[1:]]
        service_at = next(i for i, w in enumerate(words) if w in ("s3api", "iam"))
        service, verb = words[service_at], words[service_at + 1]
        rest = words[service_at + 2:]
        opts = {rest[i]: rest[i + 1] for i in range(0, len(rest) - 1, 2)
                if rest[i].startswith("--")}
        role = self.roles.get(opts.get("--role-name"))
        if (service, verb) == ("s3api", "get-bucket-policy"):
            return 0, self.bucket_raw + "\n", ""
        if (service, verb) == ("s3api", "put-bucket-policy"):
            self.bucket_raw = self._file(opts["--policy"])
            return 0, "", ""
        if verb == "list-role-policies":
            return 0, json.dumps(sorted(role["policies"])), ""
        if verb == "get-role-policy":
            return 0, json.dumps(role["policies"][opts["--policy-name"]]), ""
        if verb == "get-role":
            return 0, json.dumps(role["trust"]), ""
        if verb == "list-attached-role-policies":
            return 0, "[]", ""
        if verb == "put-role-policy":
            role["policies"][opts["--policy-name"]] = json.loads(
                self._file(opts["--policy-document"]))
            return 0, "", ""
        if verb == "delete-role-policy":
            del role["policies"][opts["--policy-name"]]
            return 0, "", ""
        if verb == "update-assume-role-policy":
            role["trust"] = json.loads(self._file(opts["--policy-document"]))
            return 0, "", ""
        raise AssertionError("unexpected aws call: " + " ".join(argv))

    @staticmethod
    def _file(url):
        assert url.startswith("file://")
        return Path(url[len("file://"):]).read_text(encoding="utf-8")

    def mutating(self):
        return [c for c in self.calls
                if any(w.startswith(("put-", "update-", "delete-")) for w in c)]


def old_world():
    """A plausible current account: old prefixes, same generic guards."""
    bucket = load("bucket-policy.json")
    generic = [r for r in bucket["Statement"] if r["Sid"] in tool.GENERIC_SIDS]
    old = {"Version": "2012-10-17", "Statement": generic + [{
        "Sid": "DenyUnconditionalClaimReceiptWrite", "Effect": "Deny",
        "Principal": "*", "Action": "s3:PutObject",
        "Resource": [BUCKET_ARN + "/claims/*", BUCKET_ARN + "/receipts/*"],
        "Condition": {"Null": {"s3:if-none-match": "true"}}}]}
    raw = json.dumps(old, indent=3, sort_keys=True)  # deliberately odd bytes

    def old_policy(prefix):
        return {"Version": "2012-10-17", "Statement": [{
            "Sid": "Old", "Effect": "Allow", "Action": "s3:GetObject",
            "Resource": BUCKET_ARN + "/" + prefix}]}

    def role(trust_doc, name):
        return {"trust": trust_doc, "policies": {name: old_policy("slot/*")}}

    def trust(name):
        doc = load(name)
        return {"Version": doc["Version"], "Statement": [doc["Statement"][0]]}

    world = FakeAws(raw, {
        "bakata-sbx-c8-poller": role(trust("approval-trust.json"), "sandbox-slot-read"),
        "bakata-sbx-c8-executor": role(trust("approval-trust.json"), "sandbox-executor"),
        "bakata-sbx-c8-approval": role(trust("approval-trust.json"), "sandbox-approval"),
        "bakata-sbx-c8-slot-writer": role(trust("slot-writer-trust.json"),
                                          "sandbox-slot-writer"),
    })
    world.roles[EXECUTOR_ROLE]["policies"][EXECUTOR_ADDENDUM] = old_policy("old-latch.json")
    return world


def run_tool(argv, aws=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = tool.main(argv, runner=aws if aws is not None else _forbidden)
    return code, out.getvalue(), err.getvalue()


def _forbidden(argv):
    raise AssertionError("aws must not be called: " + " ".join(argv))


class KeyFixture(unittest.TestCase):
    keys = None

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        target = Path(cls.tmp.name) / "target.json"
        target.write_text(json.dumps(SANDBOX_TARGET), encoding="utf-8")
        env = {"BAKATA_HOST_AGENT_SANDBOX_TARGET": str(target),
               "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
        done = subprocess.run(
            [sys.executable, "-B", "-c", KEY_SCRIPT, str(ROOT), str(DOCS / "bucket-policy.json"),
             str(DOCS / "poller.json"), str(DOCS / "executor.json")],
            capture_output=True, text=True, env=env, cwd=cls.tmp.name)
        if done.returncode != 0:
            raise AssertionError(done.stderr[-3000:])
        cls.keys = json.loads(done.stdout)
        cls.bucket = load("bucket-policy.json")
        cls.policies = {name: load(name + ".json")
                        for name in ("poller", "executor", "slot-writer", "approval")}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class CodeKeysAgainstPolicies(KeyFixture):
    def can(self, role, action, key=None, ctx=None, identity=None, principal=None):
        resource = BUCKET_ARN if key is None else BUCKET_ARN + "/" + key
        return evaluate(identity or self.policies[role], self.bucket,
                        principal or role_arn("bakata-sbx-c8-" + (role or "x")),
                        action, resource, ctx or {})

    def test_code_keys_use_the_new_prefix_and_sandbox_names(self):
        k = self.keys
        prefix = "observability/host-agent/bakata-sbx-c8-sandbox/"
        self.assertEqual(k["bucket"], BUCKET)
        self.assertEqual(k["hp_bucket"], BUCKET)
        self.assertEqual(k["slot"], prefix + "slot.json")
        self.assertEqual(k["hp_slot"], k["slot"])
        self.assertEqual(k["approval"], k["hp_approval"])
        self.assertEqual(k["approval"], prefix + "approvals/" + OP + ".json")
        self.assertEqual(k["claim"], prefix + "claims/" + OP + ".json")
        self.assertEqual(k["receipt"], prefix + "receipts/" + OP + ".json")
        self.assertEqual(k["artifact"], prefix + "artifacts/" + DIGEST + ".zip")
        self.assertEqual(k["slot_writer"], role_arn("bakata-sbx-c8-slot-writer"))
        self.assertEqual(k["approval_writer"], role_arn("bakata-sbx-c8-approval"))
        self.assertEqual(k["executor"], role_arn("bakata-sbx-c8-executor"))

    def test_poller_reads_only_the_slot(self):
        k = self.keys
        self.assertTrue(self.can("poller", "s3:GetObject", k["slot"]))
        for other in ("approval", "claim", "receipt", "artifact"):
            self.assertFalse(self.can("poller", "s3:GetObject", k[other]), other)
        self.assertFalse(self.can("poller", "s3:GetObjectVersion", k["approval"]))
        self.assertFalse(self.can("poller", "s3:PutObject", k["slot"], CAS))
        self.assertFalse(self.can("poller", "s3:PutObject", k["claim"], CREATE))
        self.assertFalse(self.can("poller", "s3:GetObject", "slot/slot.json"))

    def test_executor_reads_pinned_inputs_and_creates_claim_and_receipt_only(self):
        k = self.keys
        self.assertTrue(self.can("executor", "s3:GetObject", k["slot"]))
        self.assertTrue(self.can("executor", "s3:GetObject", k["claim"]))
        self.assertTrue(self.can("executor", "s3:GetObjectVersion", k["approval"]))
        self.assertTrue(self.can("executor", "s3:GetObjectVersion", k["artifact"]))
        for kind in ("claim", "receipt"):
            self.assertTrue(self.can("executor", "s3:PutObject", k[kind], CREATE), kind)
            self.assertFalse(self.can("executor", "s3:PutObject", k[kind],
                                      {"s3:x-amz-server-side-encryption": "AES256"}), kind)
            self.assertFalse(self.can("executor", "s3:PutObject", k[kind],
                                      {"s3:if-none-match": "*"}), kind)
            self.assertFalse(self.can("executor", "s3:PutObject", k[kind],
                                      dict(CREATE, **{"s3:x-amz-server-side-encryption": "aws:kms"})))
        for kind in ("slot", "approval", "artifact"):
            self.assertFalse(self.can("executor", "s3:PutObject", k[kind], CREATE), kind)
        for action in ("s3:DeleteObject", "s3:DeleteObjectVersion"):
            self.assertFalse(self.can("executor", action, k["claim"]))
        self.assertFalse(self.can("executor", "s3:GetObject", "claims/" + OP + ".json"))

    def test_approval_publisher_creates_approvals_only(self):
        k = self.keys
        self.assertTrue(self.can("approval", "s3:PutObject", k["approval"], CREATE))
        self.assertTrue(self.can("approval", "s3:GetObject", k["approval"]))
        self.assertTrue(self.can("approval", "s3:GetObjectVersion", k["approval"]))
        self.assertFalse(self.can("approval", "s3:PutObject", k["approval"],
                                  {"s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(self.can("approval", "s3:PutObject", k["approval"],
                                  dict(CREATE, **{"s3:if-match": '"e"'})))
        for kind in ("slot", "claim", "receipt", "artifact"):
            self.assertFalse(self.can("approval", "s3:PutObject", k[kind], CREATE), kind)

    def test_approval_publisher_lists_versions_only_for_one_approval_key(self):
        key = self.keys["approval"]
        action = "s3:ListBucketVersions"
        exact = {"s3:prefix": key, "s3:max-keys": "1"}
        self.assertTrue(self.can("approval", action, ctx=exact))
        for changes in ({"s3:prefix": None}, {"s3:prefix": ""},
                        {"s3:prefix": key.rsplit("/", 1)[0] + "/"},
                        {"s3:prefix": key[:-6] + ".json"},
                        {"s3:prefix": key + ".bak"}, {"s3:prefix": self.keys["claim"]},
                        {"s3:max-keys": "2"}, {"s3:max-keys": None},
                        {"s3:delimiter": "/"}, {"s3:ResourceAccount": "0" * 12}):
            with self.subTest(changes=changes):
                self.assertFalse(self.can("approval", action, ctx=dict(exact, **changes)))
        self.assertFalse(self.can("approval", "s3:ListBucket", ctx=exact))
        self.assertFalse(self.can("slot-writer", action, ctx=exact))
        self.assertFalse(evaluate(self.policies["approval"], self.bucket,
                                  role_arn("bakata-sbx-c8-approval"), action,
                                  "arn:aws:s3:::bakata-prod-test", exact))

    def test_slot_writer_preserves_slot_and_artifact_publication(self):
        k = self.keys
        put = "s3:PutObject"
        self.assertTrue(self.can("slot-writer", put, k["slot"], CREATE))
        self.assertTrue(self.can("slot-writer", put, k["slot"], CAS))
        self.assertTrue(self.can("slot-writer", put, k["artifact"], CREATE))
        self.assertFalse(self.can("slot-writer", put, k["slot"], {}))
        self.assertFalse(self.can("slot-writer", put, k["slot"],
                                  {"s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(self.can("slot-writer", put, k["slot"],
                                  {"s3:if-match": "*", "s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(self.can("slot-writer", put, k["slot"], dict(CREATE, **{"s3:if-match": '"e"'})))
        self.assertFalse(self.can("slot-writer", put, k["slot"],
                                  {"s3:if-match": '"e"'}))
        for kind in ("claim", "receipt", "approval"):
            self.assertFalse(self.can("slot-writer", put, k[kind], CREATE), kind)
        self.assertTrue(self.can("slot-writer", "s3:GetObject", k["slot"]))
        self.assertTrue(self.can("slot-writer", "s3:GetObjectVersion", k["artifact"]))
        listing = {"s3:prefix": k["slot"], "s3:max-keys": "1"}
        self.assertTrue(self.can("slot-writer", "s3:ListBucketVersions", None, listing))
        self.assertFalse(self.can("slot-writer", "s3:ListBucketVersions", None,
                                  {"s3:prefix": "", "s3:max-keys": "1"}))

    def test_slot_writer_install_records_are_create_only(self):
        k = self.keys
        for kind in ("intent", "intake", "history"):
            key = k[kind]
            with self.subTest(kind=kind):
                self.assertTrue(self.can("slot-writer", "s3:PutObject", key, CREATE))
                for bad in (CAS, {}, dict(CREATE, **{"s3:if-match": '"etag-1"'}),
                            {"s3:if-none-match": "*"},
                            dict(CREATE, **{"s3:if-none-match": "wrong"})):
                    self.assertFalse(self.can("slot-writer", "s3:PutObject", key, bad))
                self.assertFalse(self.can("slot-writer", "s3:PutObject", key + ".bak", CREATE))
                self.assertFalse(self.can("slot-writer", "s3:DeleteObject", key))
        self.assertTrue(self.can("slot-writer", "s3:GetObject", k["intent"]))
        self.assertTrue(self.can("slot-writer", "s3:GetObject", k["claim"]))
        self.assertTrue(self.can("slot-writer", "s3:GetObjectVersion", k["intake"]))
        for kind in ("intent", "history", "claim", "slot"):
            self.assertFalse(self.can("slot-writer", "s3:GetObjectVersion", k[kind]))
        for kind in ("intake", "history"):
            self.assertFalse(self.can("slot-writer", "s3:GetObject", k[kind]))

    def test_slot_writer_can_bootstrap_and_cas_only_the_exact_latch(self):
        key = self.keys["latch"]
        self.assertTrue(self.can("slot-writer", "s3:GetObject", key))
        self.assertTrue(self.can("slot-writer", "s3:GetObjectVersion", key))
        for context in (CREATE, CAS):
            self.assertTrue(self.can("slot-writer", "s3:PutObject", key, context))
            self.assertFalse(self.can("slot-writer", "s3:PutObject", key + ".bak", context))
        for bad in ({}, {"s3:if-match": '"etag-1"'},
                    dict(CAS, **{"s3:if-match": "*"}),
                    dict(CAS, **{"s3:if-none-match": "*"})):
            self.assertFalse(self.can("slot-writer", "s3:PutObject", key, bad))

    def test_slot_writer_version_listing_matches_install_requests(self):
        for kind, limits in (("intent", {"1"}), ("claim", {"1"}),
                             ("latch", {"1", "2"}), ("slot", {"1", "2"}),
                             ("intake", set()), ("history", set()), ("approval", set())):
            key = self.keys[kind]
            for limit in ("1", "2", "3", None):
                context = {"s3:prefix": key, "s3:max-keys": limit}
                with self.subTest(kind=kind, limit=limit):
                    self.assertEqual(
                        self.can("slot-writer", "s3:ListBucketVersions", ctx=context),
                        limit in limits)
                    self.assertFalse(self.can("slot-writer", "s3:ListBucket", ctx=context))
                    self.assertFalse(self.can("slot-writer", "s3:ListBucketVersions",
                                              ctx=dict(context, **{"s3:delimiter": "/"})))
                    self.assertFalse(self.can("slot-writer", "s3:ListBucketVersions",
                                              ctx=dict(context, **{"s3:prefix": key + ".bak"})))
            self.assertFalse(self.can("slot-writer", "s3:ListBucketVersions", ctx={
                "s3:prefix": key.rsplit("/", 1)[0] + "/", "s3:max-keys": "1"}))

    def test_host_install_addendum_grants_only_stage_install_latch_read_and_cas(self):
        k = self.keys
        self.assertEqual(k["latch"], k["host_latch"])
        name = "executor-latch-addendum.json"
        identity = load(name) if (DOCS / name).exists() else {"Statement": []}
        tool.check_sandbox_only(name, identity)
        tags = k["install_tag_context"]
        key = k["host_latch"]
        self.assertFalse(self.can("executor", "s3:GetObject", key, tags))
        self.assertTrue(self.can("executor", "s3:GetObject", key, tags, identity=identity))
        self.assertTrue(self.can("executor", "s3:PutObject", key, dict(tags, **CAS),
                                 identity=identity))
        for action, context in (("s3:GetObject", tags), ("s3:PutObject", dict(tags, **CAS))):
            for tag in ("bakata:host", "bakata:service", "bakata:purpose"):
                condition = "aws:PrincipalTag/" + tag
                for wrong in (None, "wrong"):
                    self.assertFalse(self.can("executor", action, key,
                                              dict(context, **{condition: wrong}),
                                              identity=identity))
            self.assertFalse(self.can("executor", action, key + ".bak", context, identity=identity))
            self.assertFalse(self.can("executor", action, key,
                                      dict(context, **{"s3:ResourceAccount": "0" * 12}),
                                      identity=identity))
        for bad in (CREATE, {}, {"s3:if-match": '"etag-1"'},
                    dict(CAS, **{"s3:if-match": "*"}),
                    dict(CAS, **{"s3:if-none-match": "*"})):
            self.assertFalse(self.can("executor", "s3:PutObject", key, dict(tags, **bad),
                                      identity=identity))
        for action in ("s3:GetObjectVersion", "s3:DeleteObject", "s3:ListBucketVersions"):
            self.assertFalse(self.can("executor", action, key, tags, identity=identity))

    def test_bucket_policy_alone_fences_even_an_admin(self):
        k = self.keys
        admin = role_arn("some-admin")

        def can(action, key, ctx=None):
            return self.can(None, action, key, ctx, identity=ADMIN, principal=admin)

        self.assertFalse(can("s3:PutObject", k["claim"], CREATE))
        self.assertFalse(can("s3:PutObject", k["receipt"], CREATE))
        self.assertFalse(can("s3:PutObject", k["slot"], CAS))
        self.assertFalse(can("s3:PutObject", k["artifact"], CREATE))
        self.assertFalse(can("s3:PutObject", k["approval"], CREATE))
        for key in ("slot", "claim", "approval", "artifact"):
            self.assertFalse(can("s3:DeleteObject", k[key]))
            self.assertFalse(can("s3:DeleteObjectVersion", k[key]))
        self.assertFalse(can("s3:GetObject", k["slot"], {"aws:SecureTransport": "false"}))
        self.assertTrue(can("s3:GetObject", k["slot"]))

    def test_bucket_policy_enforces_conditions_even_for_the_right_principal(self):
        k = self.keys

        def as_role(role, key, ctx):
            return self.can(None, "s3:PutObject", k[key], ctx, identity=ADMIN,
                            principal=role_arn("bakata-sbx-c8-" + role))

        self.assertTrue(as_role("executor", "claim", CREATE))
        self.assertFalse(as_role("executor", "claim", {"s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(as_role("executor", "receipt", {"s3:if-none-match": "*"}))
        self.assertTrue(as_role("approval", "approval", CREATE))
        self.assertFalse(as_role("approval", "approval", {"s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(as_role("approval", "approval", {"s3:if-none-match": "*"}))
        self.assertFalse(as_role("executor", "approval", CREATE))
        self.assertTrue(as_role("slot-writer", "slot", CREATE))
        self.assertTrue(as_role("slot-writer", "slot", CAS))
        self.assertFalse(as_role("slot-writer", "slot", {}))
        self.assertFalse(as_role("slot-writer", "slot", {"s3:if-match": "*", "s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(as_role("slot-writer", "slot", dict(CREATE, **{"s3:if-match": '"e"'})))
        self.assertFalse(as_role("slot-writer", "slot", {"s3:if-none-match": "*"}))
        self.assertFalse(as_role("slot-writer", "claim", CREATE))
        self.assertFalse(as_role("slot-writer", "artifact", {"s3:x-amz-server-side-encryption": "AES256"}))
        self.assertFalse(as_role("slot-writer", "artifact", {"s3:if-none-match": "*"}))

    def test_old_prefixes_are_no_longer_reachable_by_any_role(self):
        for role in ("poller", "executor", "slot-writer", "approval"):
            for key in ("slot/slot.json", "approvals/" + OP + ".json",
                        "claims/" + OP + ".json", "receipts/" + OP + ".json",
                        "artifacts/" + DIGEST):
                for action in ("s3:GetObject", "s3:GetObjectVersion"):
                    self.assertFalse(self.can(role, action, key), (role, key))
                self.assertFalse(self.can(role, "s3:PutObject", key, CREATE), (role, key))

    def test_host_own_validators_accept_the_sandbox_documents(self):
        # Subprocess already ran: poller/executor pass host_agent_iam, and the
        # six approved guards validate once the sandbox slot writer stands in
        # for the production dispatcher (the only intentional difference).
        self.assertTrue(self.keys["host_iam_validators"])
        self.assertTrue(self.keys["guards_valid_with_dispatcher_swap"])

    def test_four_guards_equal_the_host_approved_guards_verbatim(self):
        by_sid = {row["Sid"]: row for row in self.bucket["Statement"]}
        approved = {row["Sid"]: row for row in self.keys["approved"]}
        for sid in ("DenyForeignHostAgentWriter", "DenyNonConditionalHostAgentWrite",
                    "DenyUnencryptedHostAgentWrite", "DenyHostAgentDeletion"):
            self.assertEqual(by_sid[sid], approved[sid], sid)
        for sid in ("DenyHostAgentSlotOverwrite", "DenyForeignHostAgentArtifactWriter"):
            self.assertEqual(
                by_sid[sid]["Condition"]["ArnNotEquals"]["aws:PrincipalArn"],
                role_arn("bakata-sbx-c8-slot-writer"))
            self.assertNotEqual(by_sid[sid], approved[sid])
            self.assertEqual(
                json.loads(json.dumps(by_sid[sid]).replace(
                    role_arn("bakata-sbx-c8-slot-writer"), self.keys["dispatcher"])),
                approved[sid])


class DocumentHygiene(unittest.TestCase):
    NAMES = ("bucket-policy.json", "poller.json", "executor.json", "slot-writer.json",
             "approval.json", "slot-writer-trust.json", "approval-trust.json",
             "broker-slot-read.json", "executor-latch-addendum.json")

    def strings(self, node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for key, value in node.items():
                yield key
                yield from self.strings(value)
        elif isinstance(node, list):
            for value in node:
                yield from self.strings(value)

    def test_documents_exist_and_are_valid_json_without_duplicate_keys(self):
        def no_dupes(pairs):
            row = {}
            for key, value in pairs:
                self.assertNotIn(key, row)
                row[key] = value
            return row
        for name in self.NAMES:
            doc = json.loads((DOCS / name).read_text(encoding="utf-8"),
                             object_pairs_hook=no_dupes)
            self.assertEqual(doc["Version"], "2012-10-17", name)
            sids = [s["Sid"] for s in doc["Statement"]]
            self.assertEqual(len(sids), len(set(sids)), name)

    def test_no_document_references_production(self):
        forbidden = ("bakata-prod", "bakatahostagent", "bakatacontrol", "bakata-control",
                     "e2v3ayi3y7c3", "packagebucket")
        for name in self.NAMES:
            for text in self.strings(load(name)):
                for bad in forbidden:
                    self.assertNotIn(bad, text.lower(), (name, text))
                if text.startswith("arn:aws:s3:::"):
                    self.assertEqual(text[len("arn:aws:s3:::"):].split("/")[0], BUCKET)

    def test_every_role_arn_is_a_sandbox_role_or_the_named_sso_role(self):
        for name in self.NAMES:
            for text in self.strings(load(name)):
                if ":role/" in text:
                    role = text.split(":role/", 1)[1]
                    self.assertTrue(role.startswith("bakata-sbx-c8-")
                                    or text == tool.SSO_ROLE_ARN, (name, text))
                    self.assertIn("::" + ACCOUNT + ":", text)

    def test_role_policies_have_no_wildcard_actions_or_resources(self):
        for name in ("poller", "executor", "slot-writer", "approval", "broker-slot-read",
                     "executor-latch-addendum"):
            for row in load(name + ".json")["Statement"]:
                self.assertEqual(row["Effect"], "Allow")
                for action in row["Action"] if isinstance(row["Action"], list) else [row["Action"]]:
                    self.assertNotIn("*", action, (name, row["Sid"]))
                for res in row["Resource"] if isinstance(row["Resource"], list) else [row["Resource"]]:
                    self.assertNotEqual(res, "*")
                    self.assertTrue(res.startswith(BUCKET_ARN), (name, res))
                self.assertIn("s3:ResourceAccount", row["Condition"]["StringEquals"])

    def test_trusts_allow_only_the_exact_operator_sessions_and_preserve_broker(self):
        expected = {
            "slot-writer-trust.json": ["bco-pull-slot", "bco-pull-intent"],
            "approval-trust.json": ["bco-pull-approval"],
        }
        for name, sessions in expected.items():
            rows = load(name)["Statement"]
            extra = [r for r in rows if r["Principal"] == {"AWS": tool.SSO_ROLE_ARN}]
            self.assertEqual(len(extra), len(sessions), name)
            self.assertEqual(len(rows), len(sessions) + 1, name)
            self.assertEqual({r["Condition"]["StringEquals"]["sts:RoleSessionName"] for r in extra},
                             set(sessions))
            for row in extra:
                self.assertEqual(row["Effect"], "Allow")
                self.assertEqual(row["Action"], "sts:AssumeRole")
                self.assertEqual(row["Condition"], {"StringEquals": {
                    "sts:RoleSessionName": row["Condition"]["StringEquals"]["sts:RoleSessionName"]}})
            other = [r for r in rows if r not in extra][0]
            broker = role_arn("bakata-sbx-c8-broker")
            self.assertEqual(other["Effect"], "Allow")
            self.assertEqual(other["Principal"], {"AWS": broker})
            self.assertEqual(sorted(other["Action"]),
                              ["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"])
            self.assertEqual(other["Condition"], {"ArnEquals": {"aws:PrincipalArn": broker}})


class ToolBehaviour(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.snap = str(Path(self.tmp.name) / "snap")
        self.world = old_world()

    def take_snapshot(self):
        code, out, err = run_tool(["snapshot", "--out", self.snap], self.world)
        self.assertEqual(code, 0, out + err)

    def apply_args(self, *extra):
        return ["apply", "--snapshot-dir", self.snap, "--confirm", BUCKET, *extra]

    def test_snapshot_is_read_only_and_refuses_existing_or_in_repo_dirs(self):
        self.take_snapshot()
        verbs = {w for call in self.world.calls for w in call}
        self.assertFalse(self.world.mutating())
        self.assertTrue({"get-bucket-policy", "get-role-policy", "get-role"} <= verbs)
        self.assertEqual(self.world.calls[0][0], "aws")
        before = len(self.world.calls)
        code, _, err = run_tool(["snapshot", "--out", self.snap], self.world)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.world.calls), before)
        inside = ROOT / "a12-snapshot-should-not-exist"
        code, _, _ = run_tool(["snapshot", "--out", str(inside)], self.world)
        self.assertNotEqual(code, 0)
        self.assertFalse(inside.exists())

    def test_apply_refuses_without_snapshot_confirm_or_with_wrong_confirm(self):
        for argv in (["apply", "--execute", "--confirm", BUCKET],
                     ["apply", "--snapshot-dir", str(Path(self.tmp.name) / "none"),
                      "--execute", "--confirm", BUCKET],
                     ["apply", "--snapshot-dir", self.snap, "--execute"]):
            code, _, _ = run_tool(argv)
            self.assertNotEqual(code, 0, argv)
        self.take_snapshot()
        before = len(self.world.calls)
        code, _, _ = run_tool(["apply", "--snapshot-dir", self.snap, "--execute",
                               "--confirm", "bakata-control-storage-packagebucket-e2v3ayi3y7c3"],
                              self.world)
        self.assertNotEqual(code, 0)
        code, _, _ = run_tool(["apply", "--snapshot-dir", self.snap, "--execute",
                               "--confirm", BUCKET + "x"], self.world)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.world.calls), before)

    def test_dry_run_prints_every_command_and_never_calls_aws(self):
        self.take_snapshot()
        code, out, err = run_tool(self.apply_args())
        self.assertEqual(code, 0, err)
        self.assertIn("put-bucket-policy", out)
        self.assertEqual(out.count("put-role-policy"), 5)
        self.assertEqual(out.count("update-assume-role-policy"), 2)
        self.assertIn("dry-run", out)
        self.assertLess(out.index("put-bucket-policy"), out.index("put-role-policy"))
        self.assertLess(out.rindex("put-role-policy"), out.index("update-assume-role-policy"))

    def test_apply_execute_installs_documents_in_documented_order_and_verifies(self):
        self.take_snapshot()
        self.world.calls.clear()
        code, out, err = run_tool(self.apply_args("--execute"), self.world)
        self.assertEqual(code, 0, out + err)
        order = [next(w for w in c if w.startswith(("put-", "update-")))
                 for c in self.world.mutating()]
        self.assertEqual(order, ["put-bucket-policy"] + ["put-role-policy"] * 5
                         + ["update-assume-role-policy"] * 2)
        policy_names = [call[call.index("--policy-name") + 1]
                        for call in self.world.mutating() if "put-role-policy" in call]
        self.assertEqual(policy_names, ["sandbox-slot-read", "sandbox-executor",
                                       EXECUTOR_ADDENDUM, "sandbox-approval",
                                       "sandbox-slot-writer"])
        self.assertEqual(json.loads(self.world.bucket_raw), load("bucket-policy.json"))
        for role in ("poller", "approval", "slot-writer"):
            state = self.world.roles["bakata-sbx-c8-" + role]
            self.assertEqual(list(state["policies"].values()), [load(role + ".json")])
        self.assertEqual(self.world.roles[EXECUTOR_ROLE]["policies"], {
            "sandbox-executor": load("executor.json"),
            EXECUTOR_ADDENDUM: load("executor-latch-addendum.json")})
        self.assertEqual([call[call.index("--policy-name") + 1] for call in self.world.calls
                          if "get-role-policy" in call and EXECUTOR_ROLE in call],
                         ["sandbox-executor", EXECUTOR_ADDENDUM] * 2)
        self.assertEqual(self.world.roles["bakata-sbx-c8-slot-writer"]["trust"],
                         load("slot-writer-trust.json"))
        self.assertIn("verified", out)
        # Overwrites the existing policy names (no new names, nothing removed).
        self.assertEqual(sorted(self.world.roles["bakata-sbx-c8-poller"]["policies"]),
                         ["sandbox-slot-read"])
        self.assertEqual(sorted(self.world.roles["bakata-sbx-c8-slot-writer"]["policies"]),
                         ["sandbox-slot-writer"])

    def test_revert_restores_the_snapshot_exactly(self):
        original_bucket = self.world.bucket_raw
        original_roles = json.loads(json.dumps(self.world.roles))
        self.take_snapshot()
        self.assertEqual((Path(self.snap) / "bucket-policy.json").read_text(encoding="utf-8"),
                         original_bucket)
        run_tool(self.apply_args("--execute"), self.world)
        self.assertNotEqual(self.world.bucket_raw, original_bucket)
        code, out, err = run_tool(["revert", "--snapshot-dir", self.snap, "--confirm", BUCKET],
                                  self.world)
        self.assertEqual(code, 0, err)
        self.assertNotEqual(self.world.bucket_raw, original_bucket, "dry-run must not mutate")
        self.assertLess(out.index("--policy-name " + EXECUTOR_ADDENDUM),
                        out.index("--policy-name sandbox-executor "))
        code, out, err = run_tool(["revert", "--snapshot-dir", self.snap, "--confirm", BUCKET,
                                   "--execute"], self.world)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.world.bucket_raw, original_bucket)
        self.assertEqual(self.world.roles, original_roles)

    def test_revert_refuses_a_tampered_snapshot(self):
        self.take_snapshot()
        path = Path(self.snap) / "bucket-policy.json"
        path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
        before = len(self.world.calls)
        code, _, _ = run_tool(["revert", "--snapshot-dir", self.snap, "--confirm", BUCKET,
                               "--execute"], self.world)
        self.assertNotEqual(code, 0)
        self.assertEqual(len(self.world.calls), before)

    def test_apply_refuses_when_existing_generic_guards_or_trust_would_be_lost(self):
        # A generic guard differing from the reviewed document.
        policy = json.loads(self.world.bucket_raw)
        policy["Statement"][0]["Condition"] = {"Bool": {"aws:SecureTransport": "false"}}
        self.world.bucket_raw = json.dumps(policy)
        self.take_snapshot()
        self.world.calls.clear()
        code, out, err = run_tool(self.apply_args("--execute"), self.world)
        self.assertNotEqual(code, 0)
        self.assertFalse(self.world.mutating())
        self.assertIn(policy["Statement"][0]["Sid"], out + err)

    def test_apply_refuses_when_existing_trust_statement_is_not_preserved(self):
        self.world.roles["bakata-sbx-c8-approval"]["trust"]["Statement"][0]["Sid"] = "Unknown"
        self.take_snapshot()
        self.world.calls.clear()
        code, out, err = run_tool(self.apply_args("--execute"), self.world)
        self.assertNotEqual(code, 0)
        self.assertFalse(self.world.mutating())

    def test_apply_refuses_documents_that_reference_production(self):
        self.take_snapshot()
        bad = Path(self.tmp.name) / "docs"
        bad.mkdir()
        for name in DocumentHygiene.NAMES:
            (bad / name).write_text((DOCS / name).read_text(encoding="utf-8"), encoding="utf-8")
        text = (bad / "executor.json").read_text(encoding="utf-8")
        for poison in ("arn:aws:s3:::bakata-control-storage-packagebucket-e2v3ayi3y7c3/x",
                       "arn:aws:iam::765761474007:role/BakataHostAgentExecutor",
                       "observability/host-agent/bakata-prod-4gb/slot.json"):
            (bad / "executor.json").write_text(
                text.replace(BUCKET_ARN + "/observability/host-agent/bakata-sbx-c8-sandbox/slot.json",
                             poison, 1), encoding="utf-8")
            self.world.calls.clear()
            code, out, err = run_tool(self.apply_args("--execute", "--docs-dir", str(bad)),
                                      self.world)
            self.assertNotEqual(code, 0, poison)
            self.assertFalse(self.world.mutating(), poison)

    def test_plan_validates_addendum_against_production_arns(self):
        bad = Path(self.tmp.name) / "docs"
        bad.mkdir()
        for name in DocumentHygiene.NAMES:
            (bad / name).write_text((DOCS / name).read_text(encoding="utf-8"), encoding="utf-8")
        addendum = bad / "executor-latch-addendum.json"
        addendum.write_text(addendum.read_text(encoding="utf-8").replace(
            BUCKET_ARN, "arn:aws:s3:::bakata-prod-test", 1), encoding="utf-8")
        self.assertEqual(run_tool(["plan", "--docs-dir", str(bad)]), (
            2, "", "error: executor-latch-addendum.json references production ('bakata-prod')\n"))

    def test_plan_is_offline_and_summarises_changes_and_the_trust_choice(self):
        self.take_snapshot()
        self.assertEqual(sorted(call[call.index("--policy-name") + 1] for call in self.world.calls
                                if "get-role-policy" in call and EXECUTOR_ROLE in call),
                         ["sandbox-executor", EXECUTOR_ADDENDUM])
        before = len(self.world.calls)
        code, out, err = run_tool(["plan", "--current-dir", self.snap])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertEqual(len(self.world.calls), before)
        self.assertIn(
            "== role bakata-sbx-c8-executor inline policy sandbox-executor-latch-addendum"
            " (put-role-policy overwrite)\n  added:   CasPullLatch, ReadPullLatch"
            "\n  removed: Old\n  changed: -\n", out)
        self.assertNotIn("PROBLEM:", out)
        for needle in ("bucket policy", "DenyHostAgentSlotOverwrite", "DenyUnconditionalClaimReceiptWrite",
                       "poller", "executor", "approval", "slot-writer", "sts:RoleSessionName",
                       "AWSReservedSSO_CodexAdmin_417a2623f73c16e0"):
            self.assertIn(needle, out)
        code, out, _ = run_tool(["plan"])
        self.assertEqual(code, 0)
        self.assertIn("sts:RoleSessionName", out)
        self.assertIn(EXECUTOR_ADDENDUM, out)

    def test_apply_refuses_snapshot_without_executor_addendum(self):
        # Absence that the snapshot does not record is still a refusal.
        del self.world.roles[EXECUTOR_ROLE]["policies"][EXECUTOR_ADDENDUM]
        self.take_snapshot()
        self.edit_manifest(lambda manifest: manifest.pop("absent", None))
        before = len(self.world.calls)
        state = json.dumps((self.world.bucket_raw, self.world.roles), sort_keys=True)
        message = "executor snapshot lacks inline policy " + EXECUTOR_ADDENDUM
        self.assertEqual(run_tool(self.apply_args(), self.world), (
            2, "REFUSED: " + message + "\n",
            "error: sync infra/iam/sandbox-c8 with the snapshot, re-review, retry\n"))
        code, out, err = run_tool(["plan", "--current-dir", self.snap], self.world)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("  PROBLEM: " + message + "\n", out)
        self.assertEqual(len(self.world.calls), before)
        self.assertEqual(json.dumps((self.world.bucket_raw, self.world.roles), sort_keys=True),
                         state)

    def assert_apply_refused_without_writes(self):
        root = Path(self.snap)
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        self.world.calls.clear()
        code, out, err = run_tool(self.apply_args("--execute"), self.world)
        self.assertEqual(code, 2, out + err)
        self.assertFalse(self.world.calls)
        self.assertEqual({p: p.read_bytes() for p in root.rglob("*") if p.is_file()}, before)

    def test_apply_refuses_executor_addendum_not_backed_by_snapshot(self):
        self.take_snapshot()
        root = Path(self.snap)
        path = root / tool.MANIFEST
        manifest = json.loads(path.read_text(encoding="utf-8"))
        rel = manifest["roles"]["executor"]["policies"][EXECUTOR_ADDENDUM]
        del manifest["sha256"][rel]
        (root / rel).unlink()
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assert_apply_refused_without_writes()

    def test_apply_refuses_unindexed_bucket_policy_or_trust(self):
        self.take_snapshot()
        path = Path(self.snap) / tool.MANIFEST
        original = path.read_text(encoding="utf-8")
        manifest = json.loads(original)
        for rel in (manifest["bucket_policy"], manifest["roles"]["approval"]["trust"]):
            with self.subTest(rel=rel):
                changed = json.loads(original)
                del changed["sha256"][rel]
                path.write_text(json.dumps(changed), encoding="utf-8")
                self.assert_apply_refused_without_writes()

    def edit_manifest(self, change):
        path = Path(self.snap) / tool.MANIFEST
        manifest = json.loads(path.read_text(encoding="utf-8"))
        change(manifest)
        path.write_text(json.dumps(manifest), encoding="utf-8")

    def manifest(self):
        return json.loads((Path(self.snap) / tool.MANIFEST).read_text(encoding="utf-8"))

    def state(self):
        return json.dumps((self.world.bucket_raw, self.world.roles), sort_keys=True)

    def revert_args(self, *extra):
        return ["revert", "--snapshot-dir", self.snap, "--confirm", BUCKET, *extra]

    def snapshot_without_addendum(self):
        del self.world.roles[EXECUTOR_ROLE]["policies"][EXECUTOR_ADDENDUM]
        self.take_snapshot()

    def executor_policies(self):
        return self.world.roles[EXECUTOR_ROLE]["policies"]

    def deletes(self):
        return [c for c in self.world.calls if "delete-role-policy" in c]

    def test_snapshot_records_absence_explicitly(self):
        self.snapshot_without_addendum()
        manifest = self.manifest()
        self.assertEqual(manifest["absent"], [EXECUTOR_ADDENDUM])
        self.assertNotIn(EXECUTOR_ADDENDUM, manifest["roles"]["executor"]["policies"])

    def test_snapshot_records_nothing_absent_when_addendum_exists(self):
        self.take_snapshot()
        self.assertEqual(self.manifest()["absent"], [])

    def test_plan_shows_create_for_absent_and_overwrite_for_present(self):
        self.snapshot_without_addendum()
        code, out, err = run_tool(["plan", "--current-dir", self.snap])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("inline policy " + EXECUTOR_ADDENDUM + " (put-role-policy create)\n"
                      "  statements: CasPullLatch, ReadPullLatch\n", out)
        self.assertIn("inline policy sandbox-executor (put-role-policy overwrite)", out)
        self.assertNotIn("PROBLEM:", out)

    def test_absent_addendum_is_created_then_deleted_by_revert(self):
        del self.executor_policies()[EXECUTOR_ADDENDUM]
        original_bucket = self.world.bucket_raw
        original_roles = json.loads(json.dumps(self.world.roles))
        self.take_snapshot()
        code, out, err = run_tool(self.apply_args("--execute"), self.world)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.executor_policies()[EXECUTOR_ADDENDUM],
                         load("executor-latch-addendum.json"))
        before = self.state()
        self.world.calls.clear()
        code, out, err = run_tool(self.revert_args())
        self.assertEqual(code, 0, err)
        self.assertIn("delete-role-policy", out)
        self.assertEqual(self.state(), before)
        code, out, err = run_tool(self.revert_args("--execute"), self.world)
        self.assertEqual(code, 0, out + err)
        self.assertEqual([(c[c.index("--role-name") + 1], c[c.index("--policy-name") + 1])
                          for c in self.deletes()], [(EXECUTOR_ROLE, EXECUTOR_ADDENDUM)])
        self.assertEqual(self.world.bucket_raw, original_bucket)
        self.assertEqual(self.world.roles, original_roles)

    def test_revert_skips_delete_when_addendum_was_never_created(self):
        self.snapshot_without_addendum()
        original = self.state()
        code, out, err = run_tool(self.revert_args("--execute"), self.world)
        self.assertEqual(code, 0, out + err)
        self.assertFalse(self.deletes())
        self.assertEqual(json.loads(self.state()), json.loads(original))

    def test_revert_refuses_to_delete_a_policy_it_did_not_create(self):
        self.snapshot_without_addendum()
        run_tool(self.apply_args("--execute"), self.world)
        self.executor_policies()[EXECUTOR_ADDENDUM] = load("poller.json")
        before = self.state()
        self.world.calls.clear()
        code, out, err = run_tool(self.revert_args("--execute"), self.world)
        self.assertEqual(code, 2, out + err)
        self.assertIn(EXECUTOR_ADDENDUM, err)
        self.assertFalse(self.world.mutating())
        self.assertEqual(self.state(), before)

    def test_revert_fails_when_the_deleted_policy_is_still_there(self):
        self.snapshot_without_addendum()
        run_tool(self.apply_args("--execute"), self.world)

        def ignore_delete(argv):
            if "delete-role-policy" in argv:
                return 0, "", ""
            return self.world(argv)

        code, out, _ = run_tool(self.revert_args("--execute"), ignore_delete)
        self.assertEqual(code, 1, out)
        self.assertIn("MISMATCH", out)

    def test_revert_never_deletes_a_policy_present_in_the_snapshot(self):
        self.take_snapshot()
        run_tool(self.apply_args("--execute"), self.world)
        code, out, err = run_tool(self.revert_args("--execute"), self.world)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("delete-role-policy", out)
        self.assertFalse(self.deletes())

    def test_commands_refuse_an_inconsistent_absent_record(self):
        self.take_snapshot()
        original = (Path(self.snap) / tool.MANIFEST).read_text(encoding="utf-8")

        def drop_reference(manifest):
            del manifest["roles"]["executor"]["policies"][EXECUTOR_ADDENDUM]
            manifest["absent"] = [EXECUTOR_ADDENDUM]

        changes = {
            "present and absent": lambda m: m.update(absent=[EXECUTOR_ADDENDUM]),
            "foreign name": lambda m: m.update(absent=["sandbox-executor"]),
            "not a list": lambda m: m.update(absent=EXECUTOR_ADDENDUM),
            "captured file disowned": drop_reference,
        }
        for label, change in changes.items():
            (Path(self.snap) / tool.MANIFEST).write_text(original, encoding="utf-8")
            self.edit_manifest(change)
            for argv in (self.apply_args("--execute"), self.revert_args("--execute"),
                         ["plan", "--current-dir", self.snap]):
                with self.subTest(label=label, command=argv[0]):
                    self.world.calls.clear()
                    code, out, err = run_tool(argv, self.world)
                    self.assertEqual(code, 2, out + err)
                    self.assertFalse(self.world.calls)

    def test_apply_refuses_when_live_state_differs_from_snapshot(self):
        other = {"Version": "2012-10-17", "Statement": []}

        def addendum_appeared(world):
            world.roles[EXECUTOR_ROLE]["policies"][EXECUTOR_ADDENDUM] = other

        def extra_policy(world):
            world.roles["bakata-sbx-c8-poller"]["policies"]["extra"] = other

        def changed_policy(world):
            world.roles["bakata-sbx-c8-approval"]["policies"]["sandbox-approval"] = other

        def changed_trust(world):
            world.roles["bakata-sbx-c8-slot-writer"]["trust"] = other

        def changed_bucket(world):
            world.bucket_raw = json.dumps(other)

        for number, drift in enumerate((addendum_appeared, extra_policy, changed_policy,
                                        changed_trust, changed_bucket)):
            with self.subTest(drift=drift.__name__):
                self.world = old_world()
                self.snap = str(Path(self.tmp.name) / ("snap%d" % number))
                self.snapshot_without_addendum()
                drift(self.world)
                before = self.state()
                self.world.calls.clear()
                code, out, err = run_tool(self.apply_args("--execute"), self.world)
                self.assertEqual(code, 2, out + err)
                self.assertIn("REFUSED: live ", out)
                self.assertFalse(self.world.mutating())
                self.assertEqual(self.state(), before)

    def test_every_command_targets_only_sandbox_names(self):
        self.take_snapshot()
        run_tool(self.apply_args("--execute"), self.world)
        for call in self.world.calls:
            for word in call:
                self.assertNotIn("bakata-prod", word)
                self.assertNotIn("BakataHostAgent", word)
                self.assertNotIn("e2v3ayi3y7c3", word)
            if "--role-name" in call:
                self.assertTrue(call[call.index("--role-name") + 1].startswith("bakata-sbx-c8-"))
            if "--bucket" in call:
                self.assertEqual(call[call.index("--bucket") + 1], BUCKET)


if __name__ == "__main__":
    unittest.main()
