"""Offline tests for per-operation executor session narrowing.

Covers ``host_agent_session_policy``: exact keys per operation, rejection
of tampered/widening policies, intersection with the proposed executor
identity policy (no new Allow), the injected STS-like provider (fake that
records the policy it was asked to impose), the runtime's fail-closed
hook, and the poll-signal -> executor sandbox flow with exactly one
execution. No AWS, no network, no real host, no signer binary.
"""
import copy
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_claim as claim  # noqa: E402
import host_agent_cli as cli  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_iam as iam  # noqa: E402
import host_agent_identity as identity  # noqa: E402
import host_agent_observe as observe  # noqa: E402
import host_agent_poll_signal as poll_signal  # noqa: E402
import host_agent_receipt as receipt  # noqa: E402
import host_agent_runtime as runtime  # noqa: E402
import host_agent_session_policy as sp  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_state as state  # noqa: E402

NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)
HOST = "bakata-prod-4gb"
OWNER = "12345678-1234-1234-1234-123456789abc"
OP_A = "a" * 64
OP_B = "b" * 64
NONCE = "c" * 64
APPROVAL_SHA = "d" * 64
DIGEST = "3" * 64
OTHER_DIGEST = "4" * 64
SECRET_SENTINEL = "sentinel-secret-must-not-leak"


def observe_operation(operation_id=OP_A, *, sequence=1, profile="host-health"):
    params = {"profile": profile}
    return {
        "schema": envelope.SCHEMA,
        "operation_id": operation_id,
        "nonce": NONCE,
        "host_id": HOST,
        "host_epoch": 1,
        "sequence": sequence,
        "type": "observe",
        "parameters": params,
        "parameters_sha256": hashlib.sha256(
            envelope.canonical(params)).hexdigest(),
        "not_before": NOW.isoformat(),
        "claim_before": (NOW + dt.timedelta(minutes=15)).isoformat(),
        "approval": {"version_id": "approval-v1", "sha256": APPROVAL_SHA},
    }


def stage_parameters(operation_id=OP_A, digest=DIGEST):
    return {"sha": "1" * 40,
            "ci_run_id": 101, "ci_run_attempt": 1,
            "bpr_run_id": 202, "bpr_run_attempt": 2, "bpr_artifact_id": 303,
            "bpr_artifact_digest": "2" * 64,
            "composite_digest": digest, "composite_version": "version-0001",
            "composite_bytes": 1024,
            "manifest_digest": "5" * 64, "migration_policy_digest": "6" * 64,
            "executor_package_digest": "7" * 64,
            "correlation_id": "8" * 64, "operation_id": operation_id}


def stage_operation(operation_id=OP_A, *, sequence=1, digest=DIGEST):
    params = stage_parameters(operation_id, digest)
    op = observe_operation(operation_id, sequence=sequence)
    op["type"] = "release.stage"
    op["parameters"] = params
    op["parameters_sha256"] = hashlib.sha256(
        envelope.canonical(params)).hexdigest()
    return op


def approval_for(op, owner=OWNER):
    return {
        "schema": envelope.APPROVAL_SCHEMA,
        "operation_id": op["operation_id"],
        "type": op["type"],
        "parameters_sha256": op["parameters_sha256"],
        "host_id": op["host_id"],
        "host_epoch": op["host_epoch"],
        "sequence": op["sequence"],
        "owner_sub": owner,
        "not_before": op["not_before"],
        "claim_before": op["claim_before"],
        "approved_at": op["not_before"],
    }


def arn(key):
    return "arn:aws:s3:::" + slot.BUCKET + "/" + key


def key_of(resource):
    return resource[len("arn:aws:s3:::" + slot.BUCKET + "/"):]


def expanded(policy):
    """(action, resource, condition) triples, ignoring Sid grouping."""
    rows = set()
    for row in policy["Statement"]:
        actions = row["Action"] if isinstance(row["Action"], list) else [row["Action"]]
        resources = (row["Resource"] if isinstance(row["Resource"], list)
                     else [row["Resource"]])
        condition = json.dumps(row.get("Condition", {}), sort_keys=True)
        for action in actions:
            for resource in resources:
                rows.add((action, resource, condition))
    return rows


class BuildExactPolicyTests(unittest.TestCase):
    def test_observe_policy_is_exact_and_has_no_artifact(self):
        policy = sp.build_session_policy(
            observe_operation(), host_id=HOST)
        rows = expanded(policy)
        prefix = slot.PREFIX + HOST + "/"
        self.assertEqual(
            {resource for _a, resource, _c in rows},
            {arn(prefix + "slot.json"),
             arn(prefix + "approvals/" + OP_A + ".json"),
             arn(prefix + "claims/" + OP_A + ".json"),
             arn(prefix + "receipts/" + OP_A + ".json")})
        self.assertEqual({a for a, _r, _c in rows},
                         {"s3:GetObject", "s3:GetObjectVersion",
                          "s3:PutObject"})
        for _action, resource, _cond in rows:
            self.assertNotIn("*", resource)
            self.assertNotIn(OP_B, resource)
            self.assertNotIn(OTHER_DIGEST, resource)
        self.assertFalse(any("/artifacts/" in r for _a, r, _c in rows))
        for action, _resource, condition in rows:
            parsed = json.loads(condition)
            equals = parsed["StringEquals"]
            self.assertEqual(equals["s3:ResourceAccount"], slot.ACCOUNT)
            if action == "s3:PutObject":
                self.assertEqual(equals["s3:if-none-match"], "*")
                self.assertEqual(
                    equals["s3:x-amz-server-side-encryption"], "AES256")
        raw = sp.session_policy_json(observe_operation())
        self.assertLess(len(raw.encode()), sp.MAX_POLICY_BYTES)
        self.assertEqual(json.loads(raw), policy)

    def test_stage_policy_pins_only_the_pinned_artifact(self):
        policy = sp.build_session_policy(stage_operation())
        rows = expanded(policy)
        prefix = slot.PREFIX + HOST + "/"
        self.assertIn(arn(prefix + "artifacts/" + DIGEST + ".zip"),
                      {r for _a, r, _c in rows})
        versioned = {r for a, r, _c in rows if a == "s3:GetObjectVersion"}
        self.assertEqual(
            versioned,
            {arn(prefix + "approvals/" + OP_A + ".json"),
             arn(prefix + "artifacts/" + DIGEST + ".zip")})
        for _action, resource, _cond in rows:
            self.assertNotIn("*", resource)
            self.assertNotIn(OTHER_DIGEST, resource)
            self.assertNotIn(OP_B, resource)
        self.assertLess(
            len(sp.session_policy_json(stage_operation()).encode()),
            sp.MAX_POLICY_BYTES)

    def test_policy_size_bound_is_exclusive(self):
        # Legitimate policies are 1608 (observe) / 1793 (stage) bytes, so
        # the bound was hardened to >=: exactly MAX_POLICY_BYTES bytes is
        # rejected as too large, not only strictly larger policies.
        observe_size = len(
            sp.session_policy_json(observe_operation()).encode())
        self.assertLess(observe_size, 2048)
        with patch.object(sp, "MAX_POLICY_BYTES", observe_size):
            with self.assertRaises(sp.SessionPolicyError) as caught:
                sp.build_session_policy(observe_operation())
        self.assertEqual(caught.exception.code, "session-policy-too-large")

    def test_non_proposal_host_rejected_even_with_exact_invented_policy(self):
        invented = "other-host"
        op_bad = dict(observe_operation(), host_id=invented)
        # A policy that is exact for the invented host (only the host
        # differs from the legitimate exact policy) is still rejected:
        # _operation_parts pins host_id to iam.HOST_ID (monohost).
        invented_policy = copy.deepcopy(
            sp.build_session_policy(observe_operation()))
        for row in invented_policy["Statement"]:
            row["Resource"] = [
                resource.replace(HOST, invented)
                for resource in row["Resource"]]
        scenarios = [
            lambda: sp.validate_session_policy(invented_policy, op_bad),
            lambda: sp.build_session_policy(op_bad),
            lambda: sp.build_session_policy(
                observe_operation(), host_id=invented),
            lambda: sp.build_session_policy_for_operation_id(
                OP_A, host_id=invented),
            lambda: sp.session_policy_resources(op_bad),
        ]
        for index, scenario in enumerate(scenarios):
            with self.subTest(scenario=index):
                with self.assertRaises(
                        sp.SessionPolicyError) as caught:
                    scenario()
                self.assertEqual(caught.exception.code, "invalid-host-id")

    def test_policy_for_op_a_does_not_validate_for_op_b(self):
        policy_a = sp.build_session_policy(observe_operation(OP_A))
        with self.assertRaises(sp.SessionPolicyError):
            sp.validate_session_policy(policy_a, observe_operation(OP_B))
        resources_b = sp.session_policy_resources(observe_operation(OP_B))
        flat_b = json.dumps(resources_b)
        self.assertIn(OP_B, flat_b)
        self.assertNotIn(OP_A, flat_b)

    def test_invalid_operations_are_rejected(self):
        good_observe = observe_operation()
        good_stage = stage_operation()
        cases = []
        for bad_id in ("", "A" * 64, "a" * 63, "a" * 65, OP_A + "/x",
                       "../" + OP_A, "*", None, 42):
            cases.append(dict(good_observe, operation_id=bad_id))
        cases.append(dict(good_observe, host_id="Bad Host"))
        cases.append(dict(good_observe, host_id="other-host"))
        cases.append(dict(good_observe, type="shell.exec"))
        cases.append(dict(good_observe, type="release.install"))
        cases.append(observe_operation(profile="bcs"))
        # observe must not pin an artifact
        extra = copy.deepcopy(good_observe)
        extra["parameters"] = {"profile": "host-health",
                               "composite_digest": DIGEST}
        cases.append(extra)
        # stage pins must be well formed and agree with the envelope id
        cases.append(stage_operation(digest="Z" * 64))
        cases.append(stage_operation(digest="3" * 63))
        bad_stage = copy.deepcopy(good_stage)
        bad_stage["parameters"] = stage_parameters(
            operation_id=OP_B, digest=DIGEST)
        cases.append(bad_stage)
        bad_stage = copy.deepcopy(good_stage)
        bad_stage["parameters"] = dict(
            good_stage["parameters"], composite_version="null")
        cases.append(bad_stage)
        # approval reference must be present and pinned-shaped
        for approval in (None, {}, {"version_id": "v1"},
                         {"version_id": "v1", "sha256": "XYZ"},
                         {"version_id": "v 1", "sha256": APPROVAL_SHA},
                         {"version_id": "v1", "sha256": APPROVAL_SHA,
                          "path": "/tmp"}):
            cases.append(dict(good_observe, approval=approval))
        cases.append("not-an-operation")
        cases.append(None)
        for index, bad in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(sp.SessionPolicyError):
                    sp.build_session_policy(bad)
        with self.assertRaises(sp.SessionPolicyError):
            sp.build_session_policy(good_observe, host_id="other-host")
        with self.assertRaises(sp.SessionPolicyError):
            sp.build_session_policy(good_observe, host_id="../other")

    def test_build_by_operation_id_requires_valid_digests(self):
        policy = sp.build_session_policy_for_operation_id(
            OP_A, host_id=HOST, artifact_digests=(DIGEST,))
        self.assertEqual(policy, sp.build_session_policy(stage_operation()))
        for bad in (("Z" * 64,), ("3" * 63,), (DIGEST, DIGEST), (None,)):
            with self.assertRaises(sp.SessionPolicyError):
                sp.build_session_policy_for_operation_id(
                    OP_A, host_id=HOST, artifact_digests=bad)
        with self.assertRaises(sp.SessionPolicyError):
            sp.build_session_policy_for_operation_id(
                "A" * 64, host_id=HOST)


class ValidatorTamperTests(unittest.TestCase):
    def setUp(self):
        self.op = stage_operation()
        self.policy = sp.build_session_policy(self.op)

    def assert_tamper_rejected(self, mutate):
        tampered = copy.deepcopy(self.policy)
        mutate(tampered)
        with self.assertRaises(sp.SessionPolicyError):
            sp.validate_session_policy(tampered, self.op)

    def test_widened_resources_rejected(self):
        def widen_approvals(policy):
            for row in policy["Statement"]:
                if row["Action"] == "s3:GetObjectVersion":
                    row["Resource"] = [
                        r.replace(OP_A + ".json", "*") for r in row["Resource"]]
        self.assert_tamper_rejected(widen_approvals)

        def other_claim(policy):
            for row in policy["Statement"]:
                row["Resource"] = [r.replace("claims/" + OP_A,
                                             "claims/" + OP_B)
                                   if isinstance(r, str) else r
                                   for r in row["Resource"]]
        self.assert_tamper_rejected(other_claim)

        def other_host(policy):
            for row in policy["Statement"]:
                row["Resource"] = [r.replace(HOST, "other-host")
                                   for r in row["Resource"]]
        self.assert_tamper_rejected(other_host)

        def other_artifact(policy):
            for row in policy["Statement"]:
                row["Resource"] = [r.replace(DIGEST, OTHER_DIGEST)
                                   for r in row["Resource"]]
        self.assert_tamper_rejected(other_artifact)

    def test_forbidden_actions_and_weaker_conditions_rejected(self):
        def list_bucket(policy):
            policy["Statement"].append({
                "Sid": "ListAll", "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": "arn:aws:s3:::" + slot.BUCKET,
                "Condition": {"StringEquals": {
                    "s3:ResourceAccount": slot.ACCOUNT}}})
        self.assert_tamper_rejected(list_bucket)

        def delete_write(policy):
            for row in policy["Statement"]:
                if row["Action"] == "s3:PutObject":
                    row["Action"] = "s3:DeleteObject"
        self.assert_tamper_rejected(delete_write)

        def unconditional_write(policy):
            for row in policy["Statement"]:
                if row["Action"] == "s3:PutObject":
                    row["Condition"]["StringEquals"].pop(
                        "s3:if-none-match", None)
        self.assert_tamper_rejected(unconditional_write)

        def unencrypted_write(policy):
            for row in policy["Statement"]:
                if row["Action"] == "s3:PutObject":
                    row["Condition"]["StringEquals"][
                        "s3:x-amz-server-side-encryption"] = "aws:kms"
        self.assert_tamper_rejected(unencrypted_write)

    def test_missing_or_extra_statements_rejected(self):
        def drop_receipt_write(policy):
            for row in policy["Statement"]:
                if row["Action"] == "s3:PutObject":
                    row["Resource"] = [r for r in row["Resource"]
                                       if "/receipts/" not in r]
        self.assert_tamper_rejected(drop_receipt_write)

        def extra_statement(policy):
            extra = copy.deepcopy(policy["Statement"][0])
            extra["Sid"] = "ExtraRead"
            policy["Statement"].append(extra)
        self.assert_tamper_rejected(extra_statement)


class IdentityIntersectionTests(unittest.TestCase):
    def setUp(self):
        self.doc = iam.load_proposal()
        self.identity = self.doc["roles"]["executor"]["inline_policy"]

    def test_generated_policy_adds_no_allow_beyond_identity(self):
        identity_rows = expanded(self.identity)
        for op in (observe_operation(), stage_operation()):
            with self.subTest(type=op["type"]):
                policy = sp.build_session_policy(op)
                self.assertIs(
                    sp.assert_policy_within_identity(policy, self.identity),
                    True)
                self.assertIs(
                    sp.assert_policy_within_identity(policy, self.doc), True)
                self.assertIs(sp.validate_session_policy(policy, op), policy)
                for action, resource, condition in expanded(policy):
                    # Independent cover check: some identity Allow with the
                    # same action+condition whose pattern is exact or the
                    # single trailing /* prefix bound covers this resource.
                    covered = False
                    for id_action, id_resource, id_condition in identity_rows:
                        if id_action != action or id_condition != condition:
                            continue
                        if id_resource == resource:
                            covered = True
                        elif (id_resource.endswith("/*")
                              and resource.startswith(id_resource[:-1])
                              and "*" not in resource):
                            covered = True
                    self.assertTrue(covered, (action, resource))
                self.assertLessEqual(
                    {a for a, _r, _c in expanded(policy)},
                    {a for a, _r, _c in identity_rows})

    def test_widening_beyond_identity_is_rejected_directly(self):
        policy = sp.build_session_policy(observe_operation())
        widened = copy.deepcopy(policy)
        for row in widened["Statement"]:
            if row["Action"] == "s3:PutObject":
                row["Resource"] = row["Resource"] + [
                    arn(slot.slot_key(HOST))]
        with self.assertRaises(sp.SessionPolicyError) as caught:
            sp.assert_policy_within_identity(widened, self.identity)
        self.assertEqual(caught.exception.code,
                         "policy-widens-identity-policy")

        widened = copy.deepcopy(policy)
        for row in widened["Statement"]:
            if row["Action"] == "s3:GetObject":
                row["Resource"] = row["Resource"] + [
                    arn("observability/host-agent/other-host/slot.json")]
        with self.assertRaises(sp.SessionPolicyError):
            sp.assert_policy_within_identity(widened, self.doc)

    def test_manipulated_raw_identity_is_rejected(self):
        # M-1: a raw {Version, Statement} identity is validated with
        # iam._validate_executor_policy before any coverage check, so an
        # identity manipulated to add ListBucket can never make an exact
        # session policy validate as "within identity".
        policy = sp.build_session_policy(observe_operation())
        manipulated = copy.deepcopy(self.identity)
        manipulated["Statement"].append({
            "Sid": "ListAll", "Effect": "Allow",
            "Action": "s3:ListBucket",
            "Resource": "arn:aws:s3:::" + slot.BUCKET,
            "Condition": {"StringEquals": {
                "s3:ResourceAccount": slot.ACCOUNT}}})
        with self.assertRaises(sp.SessionPolicyError) as caught:
            sp.assert_policy_within_identity(policy, manipulated)
        self.assertEqual(caught.exception.code,
                         "identity-policy-unavailable")
        with self.assertRaises(sp.SessionPolicyError) as caught:
            sp.validate_session_policy(
                policy, observe_operation(), identity_policy=manipulated)
        self.assertEqual(caught.exception.code,
                         "identity-policy-unavailable")
        with self.assertRaises(sp.SessionPolicyError) as caught:
            sp.build_session_policy(
                observe_operation(), identity_policy=manipulated)
        self.assertEqual(caught.exception.code,
                         "identity-policy-unavailable")
        self.assertNotIn("ListBucket", str(caught.exception))

    def test_iam_template_render_matches_runtime_builder(self):
        self.assertEqual(
            iam.render_executor_session(OP_A),
            sp.build_session_policy(observe_operation()))
        self.assertEqual(
            iam.render_executor_session(OP_A, artifact_digests=(DIGEST,)),
            sp.build_session_policy(stage_operation()))


class FakeSTS:
    def __init__(self, calls, *, fail=False, malformed=False):
        self.calls = calls
        self.fail = fail
        self.malformed = malformed

    def assume_role(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.fail:
            raise RuntimeError("provider down " + SECRET_SENTINEL)
        if self.malformed:
            return {}
        return {"Credentials": {
            "AccessKeyId": "AKIAFAKEOFFLINE",
            "SecretAccessKey": "fake-secret-offline",
            "SessionToken": "fake-token-offline",
            "Expiration": "2026-12-16T12:15:00+00:00"}}


class NarrowedClientProviderTests(unittest.TestCase):
    def test_provider_receives_exact_policy_and_returns_client(self):
        op = stage_operation()
        calls = []
        seen_credentials = []
        sentinel = object()

        def s3_factory(credentials):
            seen_credentials.append(dict(credentials))
            return sentinel

        client = sp.narrowed_s3_client(
            op, host_id=HOST,
            sts_client_factory=lambda: FakeSTS(calls),
            s3_client_factory=s3_factory)
        self.assertIs(client, sentinel)
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(calls[0]["Policy"]),
                         sp.build_session_policy(op))
        self.assertEqual(calls[0]["RoleArn"], iam.EXECUTOR_ROLE_ARN)
        self.assertEqual(calls[0]["DurationSeconds"], 900)
        self.assertEqual(calls[0]["RoleSessionName"],
                         sp.ROLE_SESSION_NAME)
        self.assertEqual(set(seen_credentials[0]),
                         {"AccessKeyId", "SecretAccessKey", "SessionToken"})

    def test_provider_failures_fail_closed_without_leaking(self):
        op = observe_operation()

        def raising_s3_factory(credentials):
            raise RuntimeError(SECRET_SENTINEL)

        scenarios = [
            ("sts-raises", lambda: FakeSTS([], fail=True),
             lambda creds: object()),
            ("sts-malformed", lambda: FakeSTS([], malformed=True),
             lambda creds: object()),
            ("no-sts-method", lambda: object(),
             lambda creds: object()),
            ("s3-returns-none", lambda: FakeSTS([]),
             lambda creds: None),
            ("s3-raises", lambda: FakeSTS([]), raising_s3_factory),
        ]
        for name, sts_factory, s3_factory in scenarios:
            with self.subTest(scenario=name):
                with self.assertRaises(
                        sp.SessionPolicyUnavailable) as caught:
                    sp.narrowed_s3_client(
                        op, sts_client_factory=sts_factory,
                        s3_client_factory=s3_factory)
                self.assertEqual(caught.exception.code,
                                 "session-policy-provider-unsupported")
                self.assertNotIn(SECRET_SENTINEL, str(caught.exception))
        with self.assertRaises(sp.SessionPolicyUnavailable):
            sp.narrowed_s3_client(
                op, sts_client_factory=lambda: FakeSTS([]),
                s3_client_factory=lambda creds: object(),
                duration_seconds=901)
        with self.assertRaises(sp.SessionPolicyUnavailable):
            sp.narrowed_s3_client(
                op, sts_client_factory=None,
                s3_client_factory=lambda creds: object())
        with self.assertRaises(sp.SessionPolicyUnavailable):
            sp.narrowed_s3_client(
                op, sts_client_factory=lambda: FakeSTS([]),
                s3_client_factory=lambda creds: object(),
                role_arn="arn:aws:iam::765761474007:role/OtherRole")


class FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self._counter = 0

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        key = kwargs["Key"]
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise FakeError("PreconditionFailed")
        body = kwargs["Body"]
        if isinstance(body, str):
            body = body.encode()
        body = bytes(body)
        self._counter += 1
        import base64
        record = {
            "Body": body, "VersionId": "version-%04d" % self._counter,
            "ETag": '"' + hashlib.md5(body).hexdigest() + '"',
            "ChecksumSHA256": base64.b64encode(
                hashlib.sha256(body).digest()).decode(),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "ContentType": kwargs.get("ContentType"),
        }
        self.objects.setdefault(key, []).append(record)
        return {name: record[name] for name in (
            "VersionId", "ETag", "ChecksumSHA256", "ServerSideEncryption")}

    def get_object(self, **kwargs):
        self.gets.append(dict(kwargs))
        versions = self.objects.get(kwargs["Key"], [])
        if kwargs.get("VersionId") is not None:
            versions = [row for row in versions
                        if row["VersionId"] == kwargs["VersionId"]]
        if not versions:
            raise FakeError("NoSuchKey")
        record = versions[-1]
        return {
            "Body": io.BytesIO(record["Body"]),
            "ContentLength": len(record["Body"]),
            "VersionId": record["VersionId"], "ETag": record["ETag"],
            "ChecksumSHA256": record["ChecksumSHA256"],
            "ServerSideEncryption": record["ServerSideEncryption"],
            "ContentType": record["ContentType"],
        }

    def put_raw(self, key, body, **extra):
        return self.put_object(
            Bucket=slot.BUCKET, Key=key, Body=body,
            ContentType="application/json", ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256", **extra)


class DelegatingClient:
    """Narrowed-client double: distinct object delegating to FakeS3."""

    def __init__(self, inner):
        self.inner = inner

    def get_object(self, **kwargs):
        return self.inner.get_object(**kwargs)

    def put_object(self, **kwargs):
        return self.inner.put_object(**kwargs)


class NullHandle:
    def release(self):
        pass


class FakeClock:
    def __init__(self):
        self.mono = 1000.0

    def now(self):
        return NOW

    def monotonic(self):
        return self.mono


def make_local(root):
    return state.LocalState(
        root, lock_factory=lambda path: NullHandle(),
        fsync_dir=lambda path: None)


def publish(s3, op):
    raw = envelope.canonical(approval_for(op))
    result = s3.put_raw(slot.approval_key(HOST, op["operation_id"]), raw)
    op = dict(op, approval={"version_id": result["VersionId"],
                            "sha256": envelope.digest(raw)})
    s3.put_raw(slot.slot_key(HOST), envelope.canonical(op))
    return op


def make_agent(s3, root, factory_marker, *, observe_calls=None):
    clock = FakeClock()
    local = make_local(root)
    calls = observe_calls if observe_calls is not None else []

    def observe_fn(op):
        calls.append(op["operation_id"])
        return {"schema": observe.OBSERVATION_SCHEMA,
                "profile": op["parameters"]["profile"],
                "captured": NOW.isoformat()}

    kwargs = {}
    if factory_marker is not None:
        kwargs["session_policy_client_factory"] = factory_marker
    agent = runtime.Agent(
        identity.HostIdentity(HOST, 1),
        slot.SlotReader(s3, HOST), slot.ApprovalReader(s3, HOST),
        claim.ClaimStore(s3, HOST), local, receipt.ReceiptStore(s3, HOST),
        observe_fn, now=clock.now, monotonic=clock.monotonic, **kwargs)
    return agent, local, calls


class RuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.s3 = FakeS3()

    def test_executor_runs_once_through_narrowed_client(self):
        publish(self.s3, observe_operation())
        policies = []
        wrapper = DelegatingClient(self.s3)

        def factory(operation):
            policies.append(sp.build_session_policy(operation, host_id=HOST))
            return wrapper

        agent, local, calls = make_agent(self.s3, self.root, factory)
        result = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(calls, [OP_A])
        self.assertEqual(len(policies), 1)
        self.assertEqual(policies[0],
                         sp.build_session_policy(observe_operation()))
        # Executor stores were swapped to the narrowed client; the slot
        # reader stays on the base client that only reads the slot.
        self.assertIs(agent.approvals.client, wrapper)
        self.assertIs(agent.claims.client, wrapper)
        self.assertIs(agent.receipts.client, wrapper)
        self.assertIs(agent.slot.client, self.s3)
        # Replay: the existing receipt is reconciled through a second
        # ask for the *same* operation's exact policy; no execution.
        replay = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(replay["state"], "done")
        self.assertEqual(calls, [OP_A])
        self.assertEqual(len(policies), 2)
        self.assertEqual(policies[1], policies[0])
        self.assertTrue(local.consumed(OP_A))

    def test_missing_or_failing_factory_blocks_without_claim(self):
        def raising(operation):
            raise sp.SessionPolicyUnavailable(
                "session-policy-provider-unsupported")

        scenarios = [
            ("no-factory", None),
            ("factory-raises", raising),
            ("factory-returns-none", lambda operation: None),
        ]
        for name, factory in scenarios:
            with self.subTest(scenario=name):
                root = Path(tempfile.mkdtemp())
                s3 = FakeS3()
                publish(s3, observe_operation())
                agent, local, calls = make_agent(s3, root, factory)
                result = agent.process(slot.SlotReader(s3, HOST).read())
                self.assertEqual(result["state"], "blocked")
                self.assertEqual(result["reason"],
                                 "session-policy-unavailable")
                self.assertFalse(result["executed"])
                self.assertEqual(calls, [])
                self.assertNotIn(slot.claim_key(HOST, OP_A), s3.objects)
                self.assertNotIn(slot.receipt_key(HOST, OP_A), s3.objects)
                self.assertFalse(local.consumed(OP_A))
                self.assertIsNone(local.high_water())

    def test_failed_factory_clears_previous_narrowed_clients(self):
        # O-1: delivery 1 narrows ok; delivery 2's factory fails (raises,
        # then -- after a fresh ok delivery -- returns None). Each
        # blocked delivery must clear every executor store (and the
        # stage client's) so nothing can reuse delivery 1/3's client.
        publish(self.s3, observe_operation())
        wrapper = DelegatingClient(self.s3)
        mode = {"behavior": "ok"}

        def factory(operation):
            if mode["behavior"] == "raise":
                raise RuntimeError(SECRET_SENTINEL)
            if mode["behavior"] == "none":
                return None
            return wrapper

        agent, _local, calls = make_agent(self.s3, self.root, factory)
        stage_stub = types.SimpleNamespace(client=self.s3)
        agent.stage = stage_stub
        op_c = "e" * 64
        op_d = "f" * 64

        def assert_cleared():
            self.assertIsNone(agent.approvals.client)
            self.assertIsNone(agent.claims.client)
            self.assertIsNone(agent.receipts.client)
            self.assertIsNone(stage_stub.client)
            self.assertIsNot(agent.approvals.client, wrapper)

        def assert_narrowed():
            self.assertIs(agent.approvals.client, wrapper)
            self.assertIs(agent.claims.client, wrapper)
            self.assertIs(agent.receipts.client, wrapper)
            self.assertIs(stage_stub.client, wrapper)

        first = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(first["state"], "succeeded")
        assert_narrowed()

        publish(self.s3, observe_operation(OP_B, sequence=2))
        mode["behavior"] = "raise"
        second = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(second["state"], "blocked")
        self.assertEqual(second["reason"], "session-policy-unavailable")
        self.assertFalse(second["executed"])
        assert_cleared()
        self.assertNotIn(slot.claim_key(HOST, OP_B), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, OP_B), self.s3.objects)

        publish(self.s3, observe_operation(op_c, sequence=3))
        mode["behavior"] = "ok"
        third = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(third["state"], "succeeded")
        assert_narrowed()

        publish(self.s3, observe_operation(op_d, sequence=4))
        mode["behavior"] = "none"
        fourth = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(fourth["state"], "blocked")
        self.assertEqual(fourth["reason"], "session-policy-unavailable")
        self.assertFalse(fourth["executed"])
        assert_cleared()
        self.assertNotIn(slot.claim_key(HOST, op_d), self.s3.objects)
        self.assertNotIn(slot.receipt_key(HOST, op_d), self.s3.objects)
        self.assertEqual(calls, [OP_A, op_c])

    def test_poll_signal_then_executor_exactly_once(self):
        publish(self.s3, observe_operation())
        signaler = poll_signal.PollSignaler(
            slot.SlotReader(self.s3, HOST), make_local(self.root),
            now=lambda: NOW)
        signaled = signaler.signal_once()
        self.assertEqual(signaled["state"], "ready")
        self.assertIs(signaled["signaled"], True)
        self.assertNotIn(slot.claim_key(HOST, OP_A), self.s3.objects)

        policies = []

        def factory(operation):
            policies.append(sp.build_session_policy(operation, host_id=HOST))
            return DelegatingClient(self.s3)

        agent, _local, calls = make_agent(self.s3, self.root, factory)
        result = agent.process(slot.SlotReader(self.s3, HOST).read())
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(calls, [OP_A])
        self.assertEqual(len(policies), 1)
        self.assertEqual(expanded(policies[0]),
                         expanded(sp.build_session_policy(
                             observe_operation())))


class CliWiringTests(unittest.TestCase):
    def test_agent_built_by_cli_uses_injected_narrowed_factory(self):
        root = Path(tempfile.mkdtemp())
        s3 = FakeS3()
        publish(s3, observe_operation())
        policies = []

        def factory(operation):
            policies.append(sp.build_session_policy(operation, host_id=HOST))
            return s3

        args = types.SimpleNamespace(
            registry="unused-registry", state_dir=str(root),
            no_stage=True, stage_only=False, profile=None,
            status_root=str(root), backup_evidence=None)
        clock = FakeClock()
        real_local_state = state.LocalState

        def fake_local_state(path, **kwargs):
            return real_local_state(
                path, lock_factory=lambda p: NullHandle(),
                fsync_dir=lambda p: None)

        stub = {"schema": observe.OBSERVATION_SCHEMA,
                "profile": "host-health", "captured": NOW.isoformat()}
        with patch.object(cli.identity.HostIdentity, "load",
                          return_value=identity.HostIdentity(HOST, 1)), \
                patch.object(cli.state, "LocalState", fake_local_state), \
                patch.object(cli.observe, "execute", return_value=stub):
            agent = cli._agent(args, s3, clock.now,
                               session_policy_client_factory=factory)
            self.assertIs(agent.session_policy_client_factory, factory)
            result = agent.process(slot.SlotReader(s3, HOST).read())
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(policies), 1)
        self.assertEqual(policies[0],
                         sp.build_session_policy(observe_operation()))

    def test_default_factory_records_policy_via_fake_boto3(self):
        shared_s3 = FakeS3()
        sts_calls = []
        session_kwargs = []

        class FakeSTS:
            def assume_role(self, **kwargs):
                sts_calls.append(dict(kwargs))
                return {"Credentials": {
                    "AccessKeyId": "AKIAFAKEOFFLINE",
                    "SecretAccessKey": "fake-secret-offline",
                    "SessionToken": "fake-token-offline",
                    "Expiration": "2026-12-16T12:15:00+00:00"}}

        class FakeSession:
            def __init__(self, *args, **kwargs):
                session_kwargs.append(dict(kwargs))

            def client(self, service, **kwargs):
                if service == "sts":
                    return FakeSTS()
                if service == "s3":
                    return shared_s3
                raise AssertionError("unexpected service " + service)

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = FakeSession
        fake_config_module = types.ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_config_module.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config_module
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("AWS_")
               and k != cli.CREDENTIALS_CONFIG_ENV}
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.dict(os.environ, env, clear=True):
            factory = cli._default_session_policy_client_factory(HOST, None)
            client = factory(observe_operation())
        self.assertIs(client, shared_s3)
        self.assertEqual(len(sts_calls), 1)
        self.assertEqual(json.loads(sts_calls[0]["Policy"]),
                         sp.build_session_policy(observe_operation()))
        self.assertEqual(len(session_kwargs), 2)
        self.assertEqual(session_kwargs[1]["aws_access_key_id"],
                         "AKIAFAKEOFFLINE")

    def test_default_factory_provider_failure_is_unavailable(self):
        class FakeSession:
            def __init__(self, *args, **kwargs):
                pass

            def client(self, service, **kwargs):
                if service == "sts":
                    class Boom:
                        def assume_role(self, **kw):
                            raise RuntimeError(SECRET_SENTINEL)
                    return Boom()
                return object()

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = FakeSession
        fake_config_module = types.ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                pass

        fake_config_module.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config_module
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("AWS_")
               and k != cli.CREDENTIALS_CONFIG_ENV}
        with patch.dict(sys.modules, {"boto3": fake_boto3,
                                      "botocore": fake_botocore,
                                      "botocore.config": fake_config_module}), \
                patch.dict(os.environ, env, clear=True):
            factory = cli._default_session_policy_client_factory(HOST, None)
            with self.assertRaises(sp.SessionPolicyUnavailable) as caught:
                factory(observe_operation())
        self.assertNotIn(SECRET_SENTINEL, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
