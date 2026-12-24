"""Regression tests for the independent review of the pull closeout consumer.

Each class reproduces one finding against the real consumer and asserts the
corrected behavior; none of them skips or bypasses the verifier under test.
"""
import copy
import datetime as dt
import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import release_dispatch_latch as latch  # noqa: E402
import release_pull_closeout as pull  # noqa: E402
import release_receipt_admission as admission  # noqa: E402
import release_request_api as requests  # noqa: E402
import test_bakata_ops_closeout_pull as base  # noqa: E402
import test_bakata_ops_receipt_admission as fx  # noqa: E402

NOW = base.NOW


class EvidenceTimingTests(unittest.TestCase):
    """P0-1: an observation older than the install finishing proves nothing."""

    def setUp(self):
        self.s = base.Scenario()

    def early(self, observed_at):
        return fx.evidence(self.s.plan, observed_at=observed_at)

    def test_observation_before_the_install_completed_is_rejected(self):
        # Install finished 10:40; the plan was created 10:00.
        for observed in ("2026-12-17T10:00:00+00:00",
                         "2026-12-17T10:39:59+00:00",
                         "2026-12-17T10:40:00+00:00"):
            before = len(self.s.fake.puts)
            with self.assertRaises(pull.Blocked):
                self.s.close(evidence=self.early(observed))
            self.assertEqual(len(self.s.fake.puts), before)
            self.assertNotIn(self.s.closeout_key(), self.s.fake.keys)

    def test_observation_after_the_install_is_accepted(self):
        record = self.s.close(evidence=self.early("2026-12-17T10:40:01+00:00"))
        self.assertEqual(record["outcome"], "succeeded-verified")

    def test_the_shared_admission_validator_enforces_the_same_order(self):
        receipt = fx.make_receipt(self.s.plan)
        for observed, accepted in (("2026-12-17T10:00:00+00:00", False),
                                   ("2026-12-17T10:40:00+00:00", False),
                                   ("2026-12-17T10:41:00+00:00", True)):
            value = self.early(observed)
            if accepted:
                admission.validate_evidence(value, plan=self.s.plan,
                                            receipt=receipt, now=NOW)
                continue
            with self.assertRaises(admission.ReceiptRejected) as caught:
                admission.validate_evidence(value, plan=self.s.plan,
                                            receipt=receipt, now=NOW)
            self.assertEqual(caught.exception.code, "evidence-before-install")


class ObserverAttributionTests(unittest.TestCase):
    """P0-1: the independent observation is attributed to a pinned observer."""

    def setUp(self):
        self.s = base.Scenario()
        self.evidence = fx.evidence(self.s.plan)

    def rejects(self, reason=None, *, attestation=None, pinned=None,
                evidence=None):
        evidence = evidence if evidence is not None else self.evidence
        kwargs = {"evidence": evidence,
                  "evidence_attestation": (attestation if attestation is not None
                                           else base.attest(self.s, evidence)),
                  "pinned_keys": pinned if pinned is not None
                  else base.observer_pins()}
        before = len(self.s.fake.puts)
        with self.assertRaises(pull.Blocked) as caught:
            self.s.close(**kwargs)
        self.assertEqual(len(self.s.fake.puts), before)
        self.assertNotIn(self.s.closeout_key(), self.s.fake.keys)
        if reason is not None:
            self.assertEqual(str(caught.exception), reason)

    def test_an_attested_observation_closes(self):
        record = self.s.close()
        self.assertEqual(record["outcome"], "succeeded-verified")

    def test_missing_attestation_is_rejected(self):
        with self.assertRaises(pull.Blocked):
            self.s.close(evidence_attestation=None)
        self.assertNotIn(self.s.closeout_key(), self.s.fake.keys)

    def test_forged_unpinned_revoked_or_cross_purpose_signatures_are_rejected(self):
        good = base.attest(self.s, self.evidence)
        self.rejects("evidence-approval-signature-invalid",
                     attestation=dict(good, signature_b64=base.b64(b"\x00" * 64)))
        stranger = base.Ed25519PrivateKey.generate()
        self.rejects("evidence-approval-key-mismatch",
                     attestation=base.attest(self.s, self.evidence,
                                             private=stranger))
        self.rejects("evidence-approval-key-revoked",
                     pinned=base.observer_pins(revoked=True))
        self.rejects("evidence-approval-key-unpinned", pinned={})
        owner_purpose = base.attest(self.s, self.evidence,
                                    purpose=pull.PURPOSE_ROLLBACK_OWNER)
        self.rejects(attestation=owner_purpose)

    def test_the_install_owner_cannot_attest_their_own_deployment(self):
        owner = admission.validate_approval(self.s.approval)[0]["owner_sub"]
        self.rejects("evidence-observer-not-independent",
                     attestation=base.attest(self.s, self.evidence, signer=owner))

    def test_the_attestation_must_follow_the_install_and_the_observation(self):
        # Install finished 10:40, observation taken 10:50.
        for signed_at, reason in (
                ("2026-12-17T10:39:00+00:00", "evidence-attestation-outside-window"),
                ("2026-12-17T10:45:00+00:00", "evidence-attestation-outside-window"),
                ("2026-12-17T13:00:00+00:00", "evidence-attestation-outside-window")):
            self.rejects(reason, attestation=base.attest(
                self.s, self.evidence, signed_at=signed_at))

    def test_the_attestation_is_bound_to_this_evidence_and_this_receipt(self):
        attested = base.attest(self.s, self.evidence)
        swapped = fx.evidence(self.s.plan, observed_at="2026-12-17T10:51:00+00:00")
        self.rejects("evidence-approval-invalid", evidence=swapped,
                     attestation=attested)
        other_receipt = base.dual.payload_sha256(dict(
            pull.evidence_attestation_payload(
                plan=self.s.plan, operation_id=fx.OP,
                receipt_reference=self.s.reference, evidence=self.evidence),
            receipt_sha256="d" * 64))
        self.rejects("evidence-approval-invalid",
                     attestation=base.attest(self.s, self.evidence,
                                             payload=other_receipt))


class RollbackGrantTests(unittest.TestCase):
    """P1-a: the ordinary pull install can prove its rollback authorization."""

    def setUp(self):
        self.h = base.RollbackReleaseTests()
        self.h.setUp()
        self.s = base.Scenario(receipt_state="failed")
        record, recovery, self.plan2, self.pin2 = self.h.prepare(self.s)
        self.h.release(self.s, record, recovery)
        self.store = pull.PullDispatchLatch(self.s.fake,
                                            pinned_keys=self.h.pinned(), now=NOW)
        self.claim = self.store.reserve(self.plan2["correlation_id"], run_id=303,
                                        run_attempt=1, now=NOW, **self.pin2)

    def grant(self, claim=None, store=None, cid=None):
        return pull.verify_rollback_grant(
            store or self.store,
            predecessor_correlation_id=cid or self.s.cid,
            claim=claim or self.claim)

    def test_the_signed_release_proves_the_reserved_successor(self):
        proof = self.grant()
        self.assertEqual(proof["transport"], "host-pull")
        self.assertEqual(proof["successor_correlation_id"],
                         self.plan2["correlation_id"])
        self.assertEqual(proof["successor_generation"], base.GEN + 1)
        self.assertIs(proof["execution_authorized"], False)

    def test_without_independent_pins_the_grant_is_unverifiable(self):
        with self.assertRaises(pull.Blocked) as caught:
            self.grant(store=pull.PullDispatchLatch(self.s.fake))
        self.assertEqual(str(caught.exception), "rollback-grant-unverifiable")

    def test_a_forged_release_yields_no_grant(self):
        record = requests._json(self.s.fake.keys[self.s.closeout_key()][-1]["Body"])
        forged = dict(record, owner_approval=dict(
            record["owner_approval"], signature_b64=base.b64(b"\x00" * 64)))
        self.s.fake.seed(self.s.closeout_key(), requests._canonical(forged))
        with self.assertRaises(pull.Blocked) as caught:
            self.grant()
        self.assertEqual(str(caught.exception), "rollback-grant-unverifiable")

    def test_only_the_signed_successor_row_matches(self):
        row = self.claim["row"]
        for change in ({"correlation_id": "e" * 64}, {"request_sha256": "e" * 64},
                       {"generation": base.GEN + 2}, {"phase": "send-intent"}):
            with self.assertRaises(pull.Blocked) as caught:
                self.grant(dict(self.claim, row=dict(row, **change)))
            self.assertEqual(str(caught.exception), "rollback-grant-mismatch")

    def test_a_success_closeout_is_not_a_rollback_grant(self):
        scenario = base.Scenario()
        scenario.close()
        store = pull.PullDispatchLatch(scenario.fake, pinned_keys=self.h.pinned())
        with self.assertRaises(pull.Blocked) as caught:
            pull.verify_rollback_grant(store, predecessor_correlation_id=scenario.cid,
                                       claim=self.claim)
        self.assertEqual(str(caught.exception), "rollback-grant-missing")


class ForgedReleaseTests(unittest.TestCase):
    """P0-2: the consumer of the grant verifies the signatures itself."""

    def setUp(self):
        self.h = base.RollbackReleaseTests()
        self.h.setUp()
        self.s = base.Scenario(receipt_state="failed")
        self.record, self.recovery, self.plan2, self.pin2 = self.h.prepare(self.s)

    def plant(self, record):
        """What a publisher with write access to the slot could store."""
        self.s.fake.seed(self.s.closeout_key(), requests._canonical(record))

    def reserve(self, store):
        return store.reserve(self.plan2["correlation_id"], run_id=303,
                             run_attempt=1, now=NOW, **self.pin2)

    def assert_held(self, store):
        before = [put for put in self.s.fake.puts if put["Key"] == latch.KEY]
        with self.assertRaises(latch.Blocked):
            self.reserve(store)
        after = [put for put in self.s.fake.puts if put["Key"] == latch.KEY]
        self.assertEqual(before, after, "a forged release moved the latch")

    def test_a_forged_signature_never_releases_the_generation(self):
        forged = dict(self.record, owner_approval=dict(
            self.record["owner_approval"], signature_b64=base.b64(b"\x00" * 64)))
        self.plant(forged)
        self.assert_held(pull.PullDispatchLatch(self.s.fake))

    def test_a_record_signed_by_unpinned_keys_never_releases(self):
        stranger = self.h.pinned(owner=base.Ed25519PrivateKey.generate(),
                                 verifier=base.Ed25519PrivateKey.generate())
        self.plant(self.record)
        self.assert_held(pull.PullDispatchLatch(self.s.fake,
                                                pinned_keys=stranger))

    def test_without_independent_pins_a_release_is_never_trusted(self):
        self.plant(self.record)
        self.assert_held(pull.PullDispatchLatch(self.s.fake))

    def test_a_tampered_successor_pin_invalidates_the_signatures(self):
        other = ("f" * 64)
        self.plant(dict(self.record, successor_request_sha256=other))
        self.assert_held(pull.PullDispatchLatch(
            self.s.fake, pinned_keys=self.h.pinned()))

    def test_a_properly_signed_release_with_pins_frees_exactly_the_successor(self):
        self.h.release(self.s, self.record, self.recovery)
        claim = self.reserve(pull.PullDispatchLatch(
            self.s.fake, pinned_keys=self.h.pinned()))
        self.assertEqual(claim["row"]["phase"], "reserved")
        self.assertEqual(claim["row"]["correlation_id"],
                         self.plan2["correlation_id"])


class LedgerRecoveryTests(unittest.TestCase):
    """P1-b: a lost ledger write must be completable after the next reserve."""

    def test_closeout_without_ledger_row_is_completed_after_the_next_reserve(self):
        import bakata_ops_closeout as closer
        s = base.Scenario()
        original = s.fake.put_object

        def flaky(**kwargs):
            if kwargs["Key"] == base.ledger.STORAGE_KEY:
                raise TimeoutError("lost ledger response")
            return original(**kwargs)
        s.fake.put_object = flaky

        def run():
            return closer.execute_pull(
                client=s.fake, plan=s.plan, approval=s.approval, host=s.host,
                receipt_reference=s.reference,
                reservation_pin=s.reservation_pin,
                evidence=fx.evidence(s.plan), now=NOW,
                **base.attestation_kwargs(s))

        with self.assertRaises(closer.Blocked):
            run()
        self.assertIn(s.closeout_key(), s.fake.keys)
        # The verified closeout legitimately releases the next generation...
        plan2, _, pin2 = base.ReleaseTests().second_request(s)
        claim = pull.PullDispatchLatch(s.fake).reserve(
            plan2["correlation_id"], run_id=202, run_attempt=1, now=NOW, **pin2)
        self.assertEqual(claim["row"]["generation"], base.GEN + 1)
        # ...and the missing ledger row must still be projectable.
        s.fake.put_object = original
        summary = run()
        self.assertEqual(summary["ledger_state"], "appended")
        rows = base.ledger.parse(
            s.fake.keys[base.ledger.STORAGE_KEY][-1]["Body"].decode("utf-8"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["operation_id"], fx.OP)

    def test_the_projected_row_carries_the_attested_evidence_digest(self):
        import bakata_ops_closeout as closer
        s = base.Scenario()
        evidence = fx.evidence(s.plan)
        closer.execute_pull(
            client=s.fake, plan=s.plan, approval=s.approval, host=s.host,
            receipt_reference=s.reference, reservation_pin=s.reservation_pin,
            evidence=evidence, now=NOW, **base.attestation_kwargs(s, evidence))
        row, = base.ledger.parse(
            s.fake.keys[base.ledger.STORAGE_KEY][-1]["Body"].decode("utf-8"))
        self.assertEqual(row["evidence_sha256"], pull.evidence_sha256(evidence))

    def test_a_new_closeout_still_requires_the_current_latch(self):
        s = base.Scenario()
        row = base.latch_row(s.reservation, "reconciliation-required",
                             "2026-12-17T11:30:00+00:00")
        s.fake.seed(latch.KEY, requests._canonical(row))
        with self.assertRaises(pull.Blocked) as caught:
            s.close()
        self.assertEqual(str(caught.exception), "latch-not-current-successor")
        self.assertNotIn(s.closeout_key(), s.fake.keys)


class SnapshotTests(unittest.TestCase):
    """P1-c: the pins that were validated are the state that is CASed."""

    def test_a_latch_that_moves_between_validation_and_cas_never_releases(self):
        s = base.Scenario()
        s.close()
        plan2, _, pin2 = base.ReleaseTests().second_request(s)
        moved = base.latch_row(s.reservation, "reconciliation-required",
                               "2026-12-17T11:45:00+00:00")
        original = s.fake.get_object
        state = {"current_reads": 0}

        def racing(Bucket, Key, VersionId=None, **kwargs):
            result = original(Bucket=Bucket, Key=Key, VersionId=VersionId, **kwargs)
            if Key == latch.KEY and VersionId is None:
                state["current_reads"] += 1
                if state["current_reads"] == 1:
                    # Another writer swaps the latch right after the pins were
                    # read: whoever reads "current" again sees a different row.
                    s.fake.seed(latch.KEY, requests._canonical(moved))
            return result
        s.fake.get_object = racing
        with self.assertRaises(latch.Blocked):
            pull.PullDispatchLatch(s.fake).reserve(
                plan2["correlation_id"], run_id=202, run_attempt=1, now=NOW,
                **pin2)
        s.fake.get_object = original
        # The CAS carried the validated snapshot's ETag, so it could not
        # overwrite the row that appeared meanwhile.
        self.assertEqual(latch.DispatchLatch(s.fake).inspect()["row"], moved)


BUCKET_ARN = "arn:aws:s3:::" + requests.BUCKET


def _policy_statements(path, *keys):
    import json
    document = json.loads((ROOT / path).read_text(encoding="utf-8"))
    for key in keys:
        document = document[key]
    return document


def _allowed(statements, action, resource, context):
    """Minimal IAM evaluation for the S3 request keys the consumer uses."""
    import fnmatch
    for statement in statements:
        actions = statement["Action"]
        actions = [actions] if isinstance(actions, str) else actions
        resources = statement["Resource"]
        resources = [resources] if isinstance(resources, str) else resources
        if (statement["Effect"] != "Allow" or action not in actions
                or not any(fnmatch.fnmatchcase(resource, item)
                           for item in resources)):
            continue
        if all(_condition(op, key, expected, context)
               for op, keys in statement.get("Condition", {}).items()
               for key, expected in keys.items()):
            return True
    return False


def _condition(operator, key, expected, context):
    import fnmatch
    if key not in {"s3:prefix", "s3:max-keys", "s3:delimiter", "s3:key-marker",
                   "s3:version-id-marker", "s3:start-after", "s3:if-none-match",
                   "s3:if-match"}:
        return True     # account/SSE: not part of what the consumer varies
    value = context.get(key)
    if operator == "Null":
        return (value is None) == (expected == "true")
    if value is None:
        return False
    expected = expected if isinstance(expected, list) else [expected]
    if operator in ("StringEquals", "NumericEquals"):
        return str(value) in [str(item) for item in expected]
    if operator == "StringLike":
        return any(fnmatch.fnmatchcase(str(value), item) for item in expected)
    raise AssertionError("unmodelled operator " + operator)


class IamCoverageTests(unittest.TestCase):
    """P1-d: every S3 call the consumer makes is granted, or documented as not."""

    def record(self, fake, calls):
        original_get, original_list, original_put = (
            fake.get_object, fake.list_object_versions, fake.put_object)

        def get(**kwargs):
            version = kwargs.get("VersionId")
            calls.append(("s3:GetObjectVersion" if version else "s3:GetObject",
                          BUCKET_ARN + "/" + kwargs["Key"], {}))
            return original_get(**kwargs)

        def listing(**kwargs):
            context = {"s3:prefix": kwargs["Prefix"],
                       "s3:max-keys": kwargs["MaxKeys"]}
            for name, key in (("KeyMarker", "s3:key-marker"),
                              ("VersionIdMarker", "s3:version-id-marker"),
                              ("StartAfter", "s3:start-after"),
                              ("Delimiter", "s3:delimiter")):
                if kwargs.get(name) is not None:
                    context[key] = kwargs[name]
            calls.append(("s3:ListBucketVersions", BUCKET_ARN, context))
            return original_list(**kwargs)

        def put(**kwargs):
            context = {}
            if kwargs.get("IfNoneMatch") is not None:
                context["s3:if-none-match"] = kwargs["IfNoneMatch"]
            if kwargs.get("IfMatch") is not None:
                context["s3:if-match"] = kwargs["IfMatch"]
            calls.append(("s3:PutObject", BUCKET_ARN + "/" + kwargs["Key"],
                          context))
            return original_put(**kwargs)
        fake.get_object, fake.list_object_versions, fake.put_object = (
            get, listing, put)

    def consumer_calls(self):
        import bakata_ops_closeout as closer
        calls = []
        s = base.Scenario()
        self.record(s.fake, calls)
        evidence = fx.evidence(s.plan)
        closer.execute_pull(
            client=s.fake, plan=s.plan, approval=s.approval, host=s.host,
            receipt_reference=s.reference, reservation_pin=s.reservation_pin,
            evidence=evidence, now=NOW, **base.attestation_kwargs(s, evidence))
        h = base.RollbackReleaseTests()
        h.setUp()
        for seeded in (True, False):
            scenario = base.Scenario(receipt_state="failed", seed_receipt=seeded)
            self.record(scenario.fake, calls)
            record, recovery, _, _ = h.prepare(
                scenario, receipt_state=None if seeded else "absent")
            h.release(scenario, record, recovery)
        return calls

    def test_the_proposal_alone_covers_the_consumer_and_absorbs_the_delta(self):
        calls = self.consumer_calls()
        current = _policy_statements("infra/iam/bakata-prod-closeout.proposed.json",
                                     "inline_policy", "Statement")
        delta = _policy_statements("docs/host-pull-closeout-iam-delta.json",
                                   "statements")
        self.assertTrue(calls)
        # The versioned reads and absence listings that motivated the delta are
        # still exercised, so the coverage check below cannot pass vacuously.
        self.assertEqual({call[0] for call in calls},
                         {"s3:GetObject", "s3:GetObjectVersion",
                          "s3:ListBucketVersions", "s3:PutObject"})
        # The proposal now grants every call the consumer makes on its own.
        uncovered = [call for call in calls if not _allowed(current, *call)]
        self.assertEqual(uncovered, [], uncovered)
        # The historical delta adds nothing the proposal does not already grant.
        changed = [call for call in calls
                   if _allowed(current, *call) != _allowed(current + delta, *call)]
        self.assertEqual(changed, [], changed)

    def test_the_delta_grants_nothing_beyond_reads_of_pinned_objects(self):
        delta = _policy_statements("docs/host-pull-closeout-iam-delta.json",
                                   "statements")
        for statement in delta:
            self.assertEqual(statement["Effect"], "Allow")
            self.assertIn(statement["Action"],
                          ("s3:GetObjectVersion", "s3:ListBucketVersions"))
        written = [call for call in self.consumer_calls()
                   if call[0] == "s3:PutObject"]
        keys = {call[1] for call in written}
        self.assertEqual(
            {key.rsplit("/", 1)[0] for key in keys},
            {BUCKET_ARN + "/observability/releases",
             BUCKET_ARN + "/observability/releases/production/dispatch-closeout"})
        for _, _, context in written:
            self.assertEqual(context, {"s3:if-none-match": "*"})


if __name__ == "__main__":
    unittest.main()
