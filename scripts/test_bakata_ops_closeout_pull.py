"""Offline tests for the Control pull closeout consumer and rollback release.

Everything runs against an in-memory versioned S3 double and in-process
Ed25519 fixture keys. No AWS, network, SSM, host or real key is touched; the
tests assert real terminal records and real rejections (no skips, no bypass of
the verifier under test).
"""
import base64
import copy
import datetime as dt
import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import release_center as center  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_dual_approval as dual  # noqa: E402
import release_host_pull as host_pull  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_pull_closeout as pull  # noqa: E402
import release_receipt_admission as admission  # noqa: E402
import release_receipt_transport as transport  # noqa: E402
import release_request_api as requests  # noqa: E402
import test_bakata_ops_receipt_admission as fx  # noqa: E402

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
except ImportError:  # pragma: no cover - CI fixture has the dependency
    Ed25519PrivateKey = None

T0 = "2026-12-17T10:29:00+00:00"
T1 = "2026-12-17T10:31:00+00:00"
NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
SUBJECT = "12345678-1234-1234-1234-123456789abc"
NONCE = "9" * 64
GEN = 5
SSM_FIELDS = {"command_id", "managed_node", "document", "document_version"}


class Missing(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class Versioned(fx.FakeS3):
    """FakeS3 with ETag, current-version reads and conditional writes."""

    def __init__(self):
        super().__init__()
        self.puts = []
        self.fail_put = None

    def get_object(self, Bucket, Key, VersionId=None, ExpectedBucketOwner=None,
                   ChecksumMode=None):
        self.reads.append((Key, VersionId))
        rows = [row for row in self.keys.get(Key, []) if not row["DeleteMarker"]]
        if VersionId is not None:
            rows = [row for row in rows if row["VersionId"] == VersionId]
        else:
            rows = rows[-1:]
        if not rows:
            raise fx.FakeError("NoSuchVersion" if VersionId else "NoSuchKey")
        row = rows[-1]
        return {"Body": fx.Body(row["Body"]), "ContentLength": len(row["Body"]),
                "VersionId": row["VersionId"], "ContentType": row["ContentType"],
                "ETag": '"' + hashlib.md5(row["Body"]).hexdigest() + '"',
                "ServerSideEncryption": row["ServerSideEncryption"],
                "ChecksumSHA256": row["ChecksumSHA256"]}

    def etag(self, key, version):
        for row in self.keys[key]:
            if row["VersionId"] == version:
                return '"' + hashlib.md5(row["Body"]).hexdigest() + '"'
        raise KeyError(version)

    def put_object(self, Bucket, Key, Body, ExpectedBucketOwner=None,
                   ContentType=None, ServerSideEncryption=None,
                   ChecksumAlgorithm=None, ChecksumSHA256=None,
                   IfNoneMatch=None, IfMatch=None):
        self.puts.append({"Key": Key, "IfNoneMatch": IfNoneMatch,
                          "IfMatch": IfMatch, "Body": Body})
        if self.fail_put is not None:
            raise self.fail_put
        live = [row for row in self.keys.get(Key, []) if not row["DeleteMarker"]]
        if IfNoneMatch == "*" and live:
            raise fx.FakeError("PreconditionFailed")
        if IfMatch is not None and (
                not live or '"' + hashlib.md5(live[-1]["Body"]).hexdigest() + '"'
                != IfMatch):
            raise fx.FakeError("PreconditionFailed")
        if IfNoneMatch is None and IfMatch is None:
            raise AssertionError("unconditional write")
        version = self.seed(Key, Body)
        return {"VersionId": version, "ChecksumSHA256": ChecksumSHA256,
                "ServerSideEncryption": "AES256",
                "ETag": self.etag(Key, version)}


def sha(value):
    return hashlib.sha256(requests._canonical(value)).hexdigest()


def reservation_for(plan):
    pins = {name: plan[name] for name in requests.PINS if name != "target"}
    pins["target"] = "production"
    return requests.reservation(pins, SUBJECT, fx.CREATED)


def latch_row(reservation, phase, updated_at, *, generation=GEN, nonce=NONCE,
              run_id=101, run_attempt=1):
    return {"schema": latch.SCHEMA, "target": "production",
            "correlation_id": reservation["correlation_id"],
            "request_sha256": sha(reservation), "generation": generation,
            "nonce": nonce, "run_id": run_id, "run_attempt": run_attempt,
            "phase": phase, "command_id": None, "updated_at": updated_at,
            "execution_authorized": False}


class Scenario:
    """One admitted pull install: reservation, latch pair, slot, claim, receipt."""

    def __init__(self, *, receipt_state="succeeded", seed_receipt=True,
                 install_pins=None):
        self.fake = Versioned()
        self.plan = fx.make_plan()
        self.cid = self.plan["correlation_id"]
        self.reservation = reservation_for(self.plan)
        raw = requests._canonical(self.reservation)
        self.reservation_pin = {
            "version_id": self.fake.seed(requests.PREFIX + self.cid + ".json", raw,
                                         version="intake-v1"),
            "request_sha256": hashlib.sha256(raw).hexdigest()}
        before = latch_row(self.reservation, "send-intent", T0)
        after = latch_row(self.reservation, "reconciliation-required", T1)
        self.before_version = self.fake.seed(
            latch.KEY, requests._canonical(before), version="latch-v-before")
        self.after_version = self.fake.seed(
            latch.KEY, requests._canonical(after), version="latch-v-after")
        self.before_etag = self.fake.etag(latch.KEY, self.before_version)
        self.after_etag = self.fake.etag(latch.KEY, self.after_version)
        pins = install_pins or {
            "latch_generation": GEN, "latch_nonce": NONCE,
            "reserve_pins": [self.reservation_pin["request_sha256"]]}
        self.approval = fx.signed_approval(
            type=admission.RELEASE_INSTALL, install_pins=pins)
        self.host = {"host_id": fx.HOST, "host_epoch": 3}
        self.receipt_state = receipt_state
        self.reference = None
        self.receipt = None
        # The signed approval object the pinned slot references.
        akey = (transport.HOST_PREFIX + fx.HOST + "/approvals/" + fx.OP + ".json")
        approved = self.fake.seed(akey, requests._canonical(self.approval["row"]),
                                  version=self.approval["version_id"])
        assert approved == self.approval["version_id"]
        if seed_receipt:
            self.publish(receipt_state)

    def observation(self):
        latch_pins = {"generation": GEN, "phase_before": "send-intent",
                      "phase_after": "reconciliation-required",
                      "version_id_before": self.before_version,
                      "etag_before": self.before_etag,
                      "version_id_after": self.after_version,
                      "etag_after": self.after_etag}
        return fx.install_accreditation(self.plan, latch=latch_pins)

    def publish(self, state, *, claim_overrides=None):
        kwargs = {"operation_type": admission.RELEASE_INSTALL,
                  "approval_row_value": self.approval["row"]}
        if state == "succeeded":
            kwargs["observation"] = self.observation()
        else:
            kwargs.update(state=state, reason="install-failed"
                          if state == "failed" else "latch-busy")
        row = fx.make_receipt(self.plan, **kwargs)
        delivery = fx.seed_delivery(self.fake, self.plan, row)
        claim = {
            "schema": pull.CLAIM_SCHEMA, "operation_id": row["operation_id"],
            "nonce": row["nonce"], "host_id": row["host_id"],
            "host_epoch": row["host_epoch"], "sequence": row["sequence"],
            "type": admission.RELEASE_INSTALL,
            "parameters_sha256": self.approval["row"]["approval"][
                "parameters_sha256"],
            "slot_version_id": delivery["slot_version_id"],
            "slot_etag": '"' + "a" * 32 + '"',
            "slot_sha256": delivery["slot_sha256"],
            "approval_version_id": self.approval["version_id"],
            "approval_sha256": self.approval["sha256"],
            "claimed_at": "2026-12-17T10:30:00+00:00",
            "not_before": "2026-12-17T10:25:00+00:00",
            "claim_before": "2026-12-17T10:40:00+00:00",
            "execution_deadline": "2026-12-17T10:32:00+00:00",
            "claimed_by": row["host_id"]}
        claim.update(claim_overrides or {})
        claim_raw = requests._canonical(claim)
        claim_key = (transport.HOST_PREFIX + row["host_id"] + "/claims/"
                     + row["operation_id"] + ".json")
        claim_version = self.fake.seed(claim_key, claim_raw)
        row.update(delivery, claim_version_id=claim_version,
                   claim_sha256=hashlib.sha256(claim_raw).hexdigest())
        raw = requests._canonical(row)
        key = transport.host_receipt_key(row["host_id"], row["operation_id"])
        version = self.fake.seed(key, raw)
        self.reference = {"version_id": version,
                          "receipt_sha256": hashlib.sha256(raw).hexdigest()}
        self.receipt = row
        return row

    def close(self, **overrides):
        evidence = overrides.get("evidence", fx.evidence(self.plan))
        args = dict(plan=self.plan, approval=self.approval, host=self.host,
                    receipt_reference=self.reference,
                    reservation_pin=self.reservation_pin,
                    evidence=evidence,
                    evidence_attestation=attest(self, evidence),
                    pinned_keys=observer_pins(), now=NOW)
        args.update(overrides)
        return pull.close(self.fake, **args)

    def closeout_key(self):
        return latch.CLOSEOUT_PREFIX + self.cid + ".json"


OBSERVER_SUB = "cccccccc-1111-2222-3333-444444444444"
OBSERVER_KEY = Ed25519PrivateKey.generate() if Ed25519PrivateKey else None


def _public(private):
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


VERIFIER_KEY = Ed25519PrivateKey.generate() if Ed25519PrivateKey else None
HOST_IDENTITY_KEY = Ed25519PrivateKey.generate() if Ed25519PrivateKey else None


def _pin(private, *, revoked=False):
    raw = _public(private)
    return {"public_key_b64": base64.b64encode(raw).decode("ascii"),
            "fingerprint": hashlib.sha256(raw).hexdigest(), "revoked": revoked,
            "valid_from": "2026-01-01T00:00:00+00:00",
            "valid_until": "2027-12-31T00:00:00+00:00"}


def observer_pins(private=None, *, revoked=False, verifier=None,
                  host_identity=None):
    """Observer key pinned outside the dossier (role ``observer``).

    Also carries the independence exclusions the closeout requires: the
    verifier pins and the Host-identity fingerprints (exclusion list only).
    """
    return {"observer": {"observer-key-1": _pin(private or OBSERVER_KEY,
                                                revoked=revoked)},
            "verifier": {"verifier-key-1": _pin(verifier or VERIFIER_KEY)},
            "host-identity": {"host-identity-1": _pin(
                host_identity or HOST_IDENTITY_KEY)}}


def attest(scenario, evidence, *, private=None, signer=None,
           signed_at="2026-12-17T10:55:00+00:00",
           purpose=pull.PURPOSE_EVIDENCE_OBSERVER, payload=None):
    """Independent observer attestation over the exact evidence."""
    private = private or OBSERVER_KEY
    payload = payload or dual.payload_sha256(pull.evidence_attestation_payload(
        plan=scenario.plan, operation_id=fx.OP,
        receipt_reference=scenario.reference, evidence=evidence))
    raw = _public(private)
    message = dual.signing_message(role="observer", purpose=purpose,
                                   payload_sha256=payload)
    return {"schema": dual.SCHEMA, "purpose": purpose, "role": "observer",
            "signer_id": signer or OBSERVER_SUB, "key_id": "observer-key-1",
            "fingerprint": hashlib.sha256(raw).hexdigest(),
            "payload_sha256": payload,
            "signature_b64": base64.b64encode(private.sign(message)).decode("ascii"),
            "signed_at": signed_at, "execution_authorized": False}


def attestation_kwargs(scenario, evidence=None):
    evidence = evidence if evidence is not None else fx.evidence(scenario.plan)
    return {"evidence_attestation": attest(scenario, evidence),
            "pinned_keys": observer_pins()}


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class ObserverIndependenceTests(unittest.TestCase):
    """BC-7: the observer is not the owner, the verifier nor the Host identity."""

    def setUp(self):
        self.s = Scenario()
        self.evidence = fx.evidence(self.s.plan)

    def rejects(self, reason, *, pinned=None, attestation=None):
        kwargs = {"evidence": self.evidence,
                  "evidence_attestation": (attestation if attestation is not None
                                           else attest(self.s, self.evidence)),
                  "pinned_keys": pinned if pinned is not None else observer_pins()}
        before = len(self.s.fake.puts)
        with self.assertRaises(pull.Blocked) as caught:
            self.s.close(**kwargs)
        self.assertEqual(str(caught.exception), reason)
        self.assertEqual(len(self.s.fake.puts), before)
        self.assertNotIn(self.s.closeout_key(), self.s.fake.keys)

    def test_the_distinct_observer_closes(self):
        self.assertEqual(self.s.close()["outcome"], "succeeded-verified")

    def test_observer_equal_to_owner_is_rejected(self):
        owner = admission.validate_approval(self.s.approval)[0]["owner_sub"]
        self.rejects("evidence-observer-not-independent",
                     attestation=attest(self.s, self.evidence, signer=owner))
        # Same key as the pinned owner is rejected even under another identity.
        pinned = dict(observer_pins(), owner=observer_pins()["observer"])
        self.rejects("evidence-observer-not-independent", pinned=pinned)

    def test_observer_equal_to_verifier_is_rejected(self):
        self.rejects("evidence-observer-not-independent",
                     pinned=observer_pins(verifier=OBSERVER_KEY))

    def test_observer_equal_to_host_identity_is_rejected(self):
        self.rejects("evidence-observer-not-independent",
                     pinned=observer_pins(host_identity=OBSERVER_KEY))

    def test_missing_verifier_or_host_identity_exclusions_fail_closed(self):
        for role in ("verifier", "host-identity"):
            pins = {name: value for name, value in observer_pins().items()
                    if name != role}
            self.rejects("evidence-observer-independence-unavailable", pinned=pins)
            self.rejects("evidence-observer-independence-unavailable",
                         pinned=dict(pins, **{role: {}}))

    def test_exclusions_apply_only_after_the_signature_is_authentic(self):
        good = attest(self.s, self.evidence)
        self.rejects("evidence-approval-signature-invalid",
                     attestation=dict(good, signature_b64=b64(b"\x00" * 64)))
        self.rejects("evidence-approval-key-revoked",
                     pinned=observer_pins(revoked=True))

    def test_observer_signature_cannot_be_replayed_on_other_evidence(self):
        other = fx.evidence(self.s.plan, observed_at="2026-12-17T10:51:00+00:00")
        before = len(self.s.fake.puts)
        with self.assertRaises(pull.Blocked) as caught:
            self.s.close(evidence=other,
                         evidence_attestation=attest(self.s, self.evidence),
                         pinned_keys=observer_pins())
        self.assertEqual(str(caught.exception), "evidence-approval-invalid")
        self.assertEqual(len(self.s.fake.puts), before)

    def test_purpose_is_accepted_only_for_the_observer_role(self):
        for purpose in (pull.PURPOSE_ROLLBACK_OWNER, pull.PURPOSE_ROLLBACK_VERIFIER):
            with self.assertRaises(pull.Blocked):
                self.s.close(evidence_attestation=attest(
                    self.s, self.evidence, purpose=purpose))
        # An owner/verifier-role approval never validates as the observer's.
        forged = dict(attest(self.s, self.evidence), role="verifier")
        with self.assertRaises(pull.Blocked):
            self.s.close(evidence_attestation=forged)
        self.assertNotIn(self.s.closeout_key(), self.s.fake.keys)


class ContractTests(unittest.TestCase):
    def test_closed_fields_match_the_documented_contract(self):
        self.assertEqual(pull.FIELDS, {
            "schema", "transport", "correlation_id", "generation",
            "operation_id", "latch_version_id", "latch_etag", "latch_sha256",
            "receipt_version", "receipt_sha256", "outcome", "closed_at",
            "execution_authorized"})
        self.assertFalse(pull.FIELDS & SSM_FIELDS)
        self.assertFalse(pull.ROLLBACK_FIELDS & SSM_FIELDS)
        self.assertEqual(pull.SCHEMA, "bakata-control-pull-dispatch-closeout-v1")
        for schema in pull.PULL_SCHEMAS:
            self.assertNotIn(schema, (latch.CLOSEOUT_SCHEMA,
                                      latch.FAILURE_CLOSEOUT_SCHEMA,
                                      latch.EXTRA_CLOSEOUT_SCHEMA))

    def test_claim_fields_mirror_the_host_producer(self):
        import host_agent_claim
        self.assertEqual(pull.CLAIM_FIELDS, host_agent_claim.FIELDS)
        self.assertEqual(pull.CLAIM_SCHEMA, host_agent_claim.SCHEMA)

    def test_readme_lists_the_exact_closeout_fields(self):
        text = (ROOT / "infra/host-agent/README.md").read_text(encoding="utf-8")
        section = text.split("### Control pull closeout contract")[1][:900]
        for name in pull.FIELDS - {"schema"}:
            self.assertIn("`%s`" % name, section)


class CloseTests(unittest.TestCase):
    def setUp(self):
        self.s = Scenario()

    def rejects(self, reason=None, scenario=None, **overrides):
        scenario = scenario or self.s
        before = len(scenario.fake.puts)
        with self.assertRaises(pull.Blocked) as caught:
            scenario.close(**overrides)
        self.assertEqual(len(scenario.fake.puts), before, "blocked closeout wrote")
        if reason is not None:
            self.assertEqual(str(caught.exception), reason)
        return str(caught.exception)

    def test_real_closeout_is_created_once_without_ssm_identity(self):
        record = self.s.close()
        self.assertEqual(len(self.s.fake.puts), 1)
        put = self.s.fake.puts[0]
        self.assertEqual(put["Key"], self.s.closeout_key())
        self.assertEqual(put["IfNoneMatch"], "*")
        self.assertIsNone(put["IfMatch"])
        self.assertFalse(set(record) & SSM_FIELDS)
        self.assertEqual(record["schema"], pull.SCHEMA)
        self.assertEqual(record["transport"], "host-pull")
        self.assertEqual(record["outcome"], "succeeded-verified")
        self.assertIs(record["execution_authorized"], False)
        self.assertEqual(record["generation"], GEN)
        self.assertEqual(record["operation_id"], fx.OP)
        self.assertEqual(record["latch_version_id"], self.s.after_version)
        self.assertEqual(record["latch_etag"], self.s.after_etag)
        self.assertEqual(record["latch_sha256"], sha(latch_row(
            self.s.reservation, "reconciliation-required", T1)))
        self.assertEqual(record["receipt_version"], self.s.reference["version_id"])
        self.assertEqual(record["receipt_sha256"], self.s.reference["receipt_sha256"])
        stored = requests._json(self.s.fake.keys[self.s.closeout_key()][-1]["Body"])
        self.assertEqual(set(stored), pull.FIELDS)
        pull.validate_closeout(stored)

    def test_rerun_is_idempotent_and_never_writes_twice(self):
        first = self.s.close()
        second = self.s.close(now=NOW + dt.timedelta(minutes=5))
        self.assertEqual(len(self.s.fake.puts), 1)
        self.assertEqual(second["closed_at"], first["closed_at"])
        self.assertEqual(second["version_id"], first["version_id"])

    def test_pull_reader_recognizes_it_and_the_ssm_reader_does_not(self):
        self.s.close()
        record = pull.PullDispatchLatch(self.s.fake).read_closeout(self.s.cid)
        self.assertEqual(record["schema"], pull.SCHEMA)
        self.assertIsNone(record["command_id"])
        with self.assertRaises(latch.Blocked):
            latch.DispatchLatch(self.s.fake).read_closeout(self.s.cid)

    def test_receipt_must_be_a_succeeded_install(self):
        for state in ("failed", "blocked"):
            with self.subTest(state=state):
                scenario = Scenario(receipt_state=state)
                self.rejects("receipt-not-succeeded", scenario=scenario)

    def test_receipt_pin_mismatch_and_absence_block(self):
        self.rejects(receipt_reference=dict(self.s.reference,
                                            receipt_sha256="e" * 64))
        self.rejects(receipt_reference=dict(self.s.reference,
                                            version_id="no-such-version"))

    def test_latch_must_still_be_the_pinned_successor(self):
        # A newer latch version (e.g. a later generation) is not this closeout.
        self.s.fake.seed(latch.KEY, requests._canonical(latch_row(
            self.s.reservation, "reconciliation-required",
            "2026-12-17T11:00:00+00:00")))
        self.rejects("latch-not-current-successor")

    def test_predecessor_and_successor_pins_are_checked_by_version_and_etag(self):
        for field, value in (("etag_before", '"' + "0" * 32 + '"'),
                             ("etag_after", '"' + "0" * 32 + '"')):
            with self.subTest(field=field):
                scenario = Scenario(seed_receipt=False)
                observation = scenario.observation()
                observation["latch"][field] = value
                scenario.observation = lambda o=observation: o
                scenario.publish("succeeded")
                self.rejects("latch-binding-mismatch", scenario=scenario)

    def test_latch_phase_chain_must_be_send_intent_then_reconciliation(self):
        scenario = Scenario(seed_receipt=False)
        # Swap: the "before" pin names a reconciliation row, not send-intent.
        observation = scenario.observation()
        observation["latch"]["version_id_before"] = scenario.after_version
        observation["latch"]["etag_before"] = scenario.after_etag
        observation["latch"]["version_id_after"] = scenario.before_version
        observation["latch"]["etag_after"] = scenario.before_etag
        scenario.observation = lambda: observation
        scenario.publish("succeeded")
        self.rejects(scenario=scenario)

    def test_latch_row_must_carry_the_signed_install_pins(self):
        for pins in ({"latch_generation": GEN, "latch_nonce": "7" * 64,
                      "reserve_pins": None},
                     {"latch_generation": GEN, "latch_nonce": NONCE,
                      "reserve_pins": ["6" * 64]}):
            with self.subTest(pins=pins):
                pins = dict(pins)
                if pins["reserve_pins"] is None:
                    pins["reserve_pins"] = [fx.INSTALL_PINS["reserve_pins"][0]]
                scenario = Scenario(install_pins=pins)
                self.rejects("latch-binding-mismatch", scenario=scenario)

    def test_ssm_command_on_the_latch_is_not_a_pull_generation(self):
        scenario = Scenario(seed_receipt=False)
        row = latch_row(scenario.reservation, "reconciliation-required", T1)
        row["command_id"] = "11111111-2222-3333-4444-555555555555"
        scenario.after_version = scenario.fake.seed(
            latch.KEY, requests._canonical(row), version="latch-v-ssm")
        scenario.after_etag = scenario.fake.etag(latch.KEY, scenario.after_version)
        scenario.publish("succeeded")
        self.rejects("latch-binding-mismatch", scenario=scenario)

    def test_claim_must_be_the_durable_one_the_receipt_repeats(self):
        for override in ({"nonce": "d" * 64}, {"slot_sha256": "e" * 64},
                         {"approval_sha256": "f" * 64},
                         {"parameters_sha256": "c" * 64},
                         {"claimed_by": "someone-else"},
                         {"type": "release.stage"}):
            with self.subTest(override=override):
                scenario = Scenario(seed_receipt=False)
                scenario.publish("succeeded", claim_overrides=override)
                self.rejects("claim-binding-mismatch" if "claimed_by" not in override
                             and "type" not in override else "claim-invalid",
                             scenario=scenario)

    def test_missing_claim_blocks(self):
        key = (transport.HOST_PREFIX + fx.HOST + "/claims/" + fx.OP + ".json")
        del self.s.fake.keys[key]
        self.rejects("pinned-object-absent")

    def test_approval_pin_must_equal_the_stored_object(self):
        wrong = dict(self.s.approval, sha256="1" * 64)
        with self.assertRaises(pull.Blocked):
            self.s.close(approval=wrong)

    def test_independent_evidence_is_mandatory_and_must_pass(self):
        self.rejects(evidence=None)
        bad = fx.evidence(self.s.plan, runtime_observed_sha256="e" * 64)
        self.rejects(evidence=bad)
        checks = {name: "pass" for name in ledger.PROD_CHECKS}
        checks[sorted(checks)[0]] = "fail"
        self.rejects(evidence=fx.evidence(self.s.plan, checks=checks))

    def test_reservation_pin_must_name_the_admitted_request(self):
        self.rejects(reservation_pin=dict(self.s.reservation_pin,
                                          request_sha256="a" * 64))
        self.rejects(reservation_pin={"version_id": "intake-v1"})

    def test_conflicting_existing_terminal_blocks_without_overwrite(self):
        self.s.fake.seed(self.s.closeout_key(), requests._canonical(
            {"schema": latch.CLOSEOUT_SCHEMA}))
        self.assertRaises(pull.Blocked, self.s.close)
        self.assertEqual(self.s.fake.puts, [])

    def test_lost_write_response_blocks_without_retry(self):
        self.s.fake.fail_put = TimeoutError("lost")
        with self.assertRaises(pull.Blocked) as caught:
            self.s.close()
        self.assertEqual(str(caught.exception), "closeout-reconciliation-required")
        self.assertEqual(len(self.s.fake.puts), 1)

    def test_sha_mismatch_with_plan_is_rejected(self):
        other = fx.make_plan()
        other = dict(other, sha=fx.OTHER_SHA)
        self.rejects(plan=other)

    def test_degraded_deployment_never_closes_as_success(self):
        # Receipt says succeeded but independent evidence disagrees: no record.
        self.rejects(evidence=fx.evidence(self.s.plan,
                                          runtime_observed_sha256="0" * 63 + "1"))
        self.assertNotIn(self.s.closeout_key(), self.s.fake.keys)


class ReleaseTests(unittest.TestCase):
    """The ordinary reserve path frees only a verified pull terminal."""

    def second_request(self, scenario, sha="9" * 40):
        ci = {"verified": True, "run_id": 111, "attempt": 1}
        artifact = {"state": "listed", "artifact_id": 404, "run_id": 212,
                    "attempt": 2, "github_digest": "sha256:" + "3" * 64}
        plan = center.plan(sha, "production", ci, artifact, now=fx.CREATED)
        reservation = reservation_for(plan)
        raw = requests._canonical(reservation)
        version = scenario.fake.seed(
            requests.PREFIX + plan["correlation_id"] + ".json", raw)
        return plan, reservation, {"version_id": version,
                                   "request_sha256": hashlib.sha256(raw).hexdigest()}

    def reserve(self, scenario, plan, pin, **kwargs):
        store = pull.PullDispatchLatch(scenario.fake)
        return store.reserve(plan["correlation_id"], run_id=202, run_attempt=1,
                             now=NOW, **pin, **kwargs)

    def test_unclosed_pull_generation_holds_the_target(self):
        scenario = Scenario()
        plan, _, pin = self.second_request(scenario)
        with self.assertRaises(latch.Blocked) as caught:
            self.reserve(scenario, plan, pin)
        self.assertEqual(str(caught.exception), "target-held")

    def test_verified_closeout_releases_the_next_generation(self):
        scenario = Scenario()
        scenario.close()
        plan, _, pin = self.second_request(scenario)
        claim = self.reserve(scenario, plan, pin)
        self.assertEqual(claim["row"]["generation"], GEN + 1)
        self.assertEqual(claim["row"]["phase"], "reserved")
        self.assertEqual(claim["row"]["correlation_id"], plan["correlation_id"])

    def test_plain_ssm_latch_cannot_release_it(self):
        scenario = Scenario()
        scenario.close()
        plan, _, pin = self.second_request(scenario)
        with self.assertRaises(latch.Blocked):
            latch.DispatchLatch(scenario.fake).reserve(
                plan["correlation_id"], run_id=202, run_attempt=1, now=NOW, **pin)

    def test_closeout_pinned_to_an_older_latch_version_never_releases(self):
        scenario = Scenario()
        scenario.close()
        # The latch moved on (a newer version of the same generation): the
        # stored closeout no longer pins the current row.
        row = latch_row(scenario.reservation, "reconciliation-required",
                        "2026-12-17T11:30:00+00:00")
        scenario.fake.seed(latch.KEY, requests._canonical(row))
        plan, _, pin = self.second_request(scenario)
        with self.assertRaises(latch.Blocked) as caught:
            self.reserve(scenario, plan, pin)
        self.assertEqual(str(caught.exception), "target-held")

    def test_ssm_lanes_cannot_be_combined_with_a_pull_terminal(self):
        scenario = Scenario()
        scenario.close()
        plan, _, pin = self.second_request(scenario)
        with self.assertRaises(latch.Blocked):
            self.reserve(scenario, plan, pin, recovery_pin={"x": 1})


class LedgerProjectionTests(unittest.TestCase):
    """The verified-success row exists only after a real pull closeout."""

    def setUp(self):
        import bakata_ops_closeout as closer
        self.closer = closer
        self.s = Scenario()

    def execute(self, **overrides):
        args = dict(client=self.s.fake, plan=self.s.plan,
                    approval=self.s.approval, host=self.s.host,
                    receipt_reference=self.s.reference,
                    reservation_pin=self.s.reservation_pin,
                    evidence=fx.evidence(self.s.plan), now=NOW,
                    **attestation_kwargs(self.s))
        args.update(overrides)
        return self.closer.execute_pull(**args)

    def ledger_rows(self):
        raw = self.s.fake.keys[ledger.STORAGE_KEY][-1]["Body"].decode("utf-8")
        return ledger.parse(raw)

    def test_closeout_then_ledger_row_without_ssm_identity(self):
        summary = self.execute()
        self.assertEqual(summary["state"], "closed")
        self.assertEqual(summary["ledger_state"], "appended")
        self.assertFalse(set(summary) & SSM_FIELDS)
        row, = self.ledger_rows()
        self.assertTrue(row["verified"])
        self.assertEqual(row["state"], "succeeded")
        self.assertEqual(row["transport"], "host-pull")
        self.assertEqual(row["operation_id"], fx.OP)
        self.assertNotIn("command_id", row)
        self.assertEqual(row["generation"], GEN)
        stored = requests._json(
            self.s.fake.keys[self.s.closeout_key()][-1]["Body"])
        self.assertEqual(row["admission_sha256"], sha(stored))
        self.assertEqual(row["receipt_sha256"], stored["receipt_sha256"])

    def test_rerun_dedupes_the_ledger_and_the_closeout(self):
        self.execute()
        second = self.execute(now=NOW + dt.timedelta(minutes=3))
        self.assertEqual(second["ledger_state"], "deduplicated")
        self.assertEqual(len(self.ledger_rows()), 1)
        self.assertEqual(len([put for put in self.s.fake.puts
                              if put["Key"] == self.s.closeout_key()]), 1)

    def test_blocked_closeout_never_projects_a_row(self):
        with self.assertRaises(self.closer.Blocked):
            self.execute(evidence=fx.evidence(
                self.s.plan, runtime_observed_sha256="e" * 64))
        self.assertNotIn(ledger.STORAGE_KEY, self.s.fake.keys)
        self.assertEqual(self.s.fake.puts, [])

    def test_pull_rows_cannot_mix_with_the_ssm_shape(self):
        self.execute()
        row, = self.ledger_rows()
        with self.assertRaises(ValueError):
            ledger.validate(dict(row, command_id="11111111-2222-3333-4444-555555555555"))
        partial = {key: value for key, value in row.items()
                   if key != "operation_id"}
        with self.assertRaises(ValueError):
            ledger.validate(partial)
        with self.assertRaises(ValueError):
            ledger.validate(dict(row, transport="ssm"))
        with self.assertRaises(ValueError):
            ledger.validate(dict(row, operation_id="not-hex"))
        self.assertEqual(ledger.closeout_evidence_keys(row),
                         ledger.PULL_CLOSEOUT_EVIDENCE)
        self.assertEqual(ledger.closeout_evidence_keys({}),
                         ledger.CLOSEOUT_EVIDENCE)

    def test_ledger_write_failure_keeps_the_closeout_and_blocks(self):
        self.s.fake.fail_put = None
        original = self.s.fake.put_object

        def put(**kwargs):
            if kwargs["Key"] == ledger.STORAGE_KEY:
                raise TimeoutError("lost ledger response")
            return original(**kwargs)
        self.s.fake.put_object = put
        with self.assertRaises(self.closer.Blocked):
            self.execute()
        self.assertIn(self.s.closeout_key(), self.s.fake.keys)
        # A rerun re-verifies the stored closeout and completes the ledger.
        self.s.fake.put_object = original
        self.assertEqual(self.execute()["ledger_state"], "appended")

    def test_cli_rejects_a_malformed_bundle_before_any_aws_call(self):
        import tempfile
        try:
            import boto3  # noqa: F401
        except ImportError:
            self.skipTest("boto3 unavailable; bundle gate is behind the SDK import")
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "bundle.json"
            bundle.write_text('{"plan": {}}', encoding="utf-8")
            pins = Path(directory) / "pins.json"
            pins.write_text("{}", encoding="utf-8")
            out = Path(directory) / "out.json"
            self.assertEqual(self.closer.main(
                ["pull", "--bundle", str(bundle), "--pinned-keys", str(pins),
                 "--output", str(out)]), 2)
            self.assertFalse(out.exists())
            # The independent pins are mandatory; the bundle never carries them.
            with self.assertRaises(SystemExit):
                self.closer.main(["pull", "--bundle", str(bundle),
                                  "--output", str(out)])


def b64(raw):
    return base64.b64encode(raw).decode("ascii")


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography unavailable")
class RollbackReleaseTests(unittest.TestCase):
    OWNER_SUB = "aaaaaaaa-1111-2222-3333-444444444444"
    VERIFIER_SUB = "bbbbbbbb-1111-2222-3333-444444444444"

    def setUp(self):
        self.owner = Ed25519PrivateKey.generate()
        self.verifier = Ed25519PrivateKey.generate()
        self.other = Ed25519PrivateKey.generate()

    def public(self, private):
        return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def pinned(self, *, owner=None, verifier=None):
        def entry(private):
            raw = self.public(private)
            return {"public_key_b64": b64(raw),
                    "fingerprint": hashlib.sha256(raw).hexdigest(),
                    "revoked": False, "valid_from": "2026-01-01T00:00:00+00:00",
                    "valid_until": "2027-12-31T00:00:00+00:00"}
        return {"owner": {"owner-key-1": entry(owner or self.owner)},
                "verifier": {"verifier-key-1": entry(verifier or self.verifier)}}

    def approval(self, role, private, payload, *, signer=None, kid=None,
                 signed_at="2026-12-17T11:30:00+00:00"):
        purpose = (pull.PURPOSE_ROLLBACK_OWNER if role == "owner"
                   else pull.PURPOSE_ROLLBACK_VERIFIER)
        raw = self.public(private)
        message = dual.signing_message(role=role, purpose=purpose,
                                       payload_sha256=payload)
        return {"schema": dual.SCHEMA, "purpose": purpose, "role": role,
                "signer_id": signer or (self.OWNER_SUB if role == "owner"
                                        else self.VERIFIER_SUB),
                "key_id": kid or role + "-key-1",
                "fingerprint": hashlib.sha256(raw).hexdigest(),
                "payload_sha256": payload,
                "signature_b64": b64(private.sign(message)),
                "signed_at": signed_at, "execution_authorized": False}

    def recovery(self, scenario, **overrides):
        row = {"schema": pull.HOST_RECOVERY_SCHEMA,
               "correlation_id": scenario.cid, "operation_id": fx.OP,
               "host_id": fx.HOST, "journal_state": "rolled-back",
               "installation_marker": "absent",
               "current_release": "8" * 40 + "-" + "7" * 64,
               "observed_at": "2026-12-17T11:20:00+00:00",
               "observer": "operator-one"}
        row.update(overrides)
        return row

    def successor(self, scenario):
        plan, reservation, pin = ReleaseTests().second_request(scenario)
        return plan, {"correlation_id": plan["correlation_id"],
                      "request_sha256": pin["request_sha256"]}, pin

    def prepare(self, scenario, *, receipt_state=None, now=None, recovery=None):
        """Build a record and sign it with the two fixture identities."""
        plan2, successor, pin2 = self.successor(scenario)
        state = receipt_state or scenario.receipt_state
        recovery = recovery or self.recovery(scenario)
        current = latch.DispatchLatch(scenario.fake).inspect()
        record, payload = pull.build_rollback_release(
            plan=scenario.plan, operation_id=fx.OP, latch_claim=current,
            receipt_state=state,
            receipt_reference=None if state == "absent" else scenario.reference,
            host_recovery=recovery, successor=successor,
            now=now or dt.datetime(2026, 12, 17, 11, 25, tzinfo=dt.timezone.utc))
        record["owner_approval"] = self.approval("owner", self.owner, payload)
        record["verifier_approval"] = self.approval("verifier", self.verifier,
                                                    payload)
        return record, recovery, plan2, pin2

    def release(self, scenario, record, recovery, *, pinned=None, **overrides):
        args = dict(plan=scenario.plan, approval=scenario.approval,
                    host=scenario.host, reservation_pin=scenario.reservation_pin,
                    receipt_reference=(None if record["receipt_state"] == "absent"
                                       else scenario.reference),
                    record=record, host_recovery=recovery,
                    pinned_keys=self.pinned() if pinned is None else pinned,
                    now=NOW)
        args.update(overrides)
        return pull.release_rollback(scenario.fake, **args)

    def rejects(self, scenario, record, recovery, reason=None, **overrides):
        before = len(scenario.fake.puts)
        with self.assertRaises(pull.Blocked) as caught:
            self.release(scenario, record, recovery, **overrides)
        self.assertEqual(len(scenario.fake.puts), before, "blocked release wrote")
        if reason is not None:
            self.assertEqual(str(caught.exception), reason)

    def test_failed_install_is_released_for_exactly_one_rollback_request(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, plan2, pin2 = self.prepare(scenario)
        released = self.release(scenario, record, recovery)
        self.assertEqual(released["schema"], pull.ROLLBACK_SCHEMA)
        self.assertEqual(released["outcome"], "rollback-released")
        self.assertEqual(released["rollback_reason"], "install-failed")
        self.assertFalse(set(released) & SSM_FIELDS)
        self.assertIs(released["execution_authorized"], False)
        self.assertEqual(scenario.fake.puts[-1]["IfNoneMatch"], "*")
        # The released latch reserves the pinned rollback request...
        claim = pull.PullDispatchLatch(
            scenario.fake, pinned_keys=self.pinned()).reserve(
            plan2["correlation_id"], run_id=303, run_attempt=1, now=NOW, **pin2)
        self.assertEqual(claim["row"]["generation"], GEN + 1)
        self.assertEqual(claim["row"]["phase"], "reserved")

    def test_only_the_pinned_successor_may_reserve(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        self.release(scenario, record, recovery)
        # Another valid request is not the one the humans approved.
        other_plan, _, other_pin = ReleaseTests().second_request(
            scenario, sha="7" * 40)
        with self.assertRaises(latch.Blocked) as caught:
            pull.PullDispatchLatch(scenario.fake, pinned_keys=self.pinned()).reserve(
                other_plan["correlation_id"], run_id=404, run_attempt=1,
                now=NOW, **other_pin)
        self.assertEqual(str(caught.exception), "target-held")

    def test_degraded_succeeded_install_can_be_released_but_never_closed(self):
        scenario = Scenario()
        record, recovery, _, _ = self.prepare(scenario)
        self.assertEqual(record["rollback_reason"], "post-install-degraded")
        released = self.release(scenario, record, recovery)
        self.assertEqual(released["receipt_state"], "succeeded")
        # The same slot now refuses a success closeout: terminals never coexist.
        with self.assertRaises(pull.Blocked) as caught:
            scenario.close(pinned_keys=dict(observer_pins(), **self.pinned()))
        self.assertEqual(str(caught.exception), "closeout-conflict")

    def test_success_closeout_already_present_blocks_the_release(self):
        scenario = Scenario()
        scenario.close()
        record, recovery, _, _ = self.prepare(scenario)
        self.rejects(scenario, record, recovery, "closeout-conflict")

    def test_absent_receipt_requires_a_proven_absence(self):
        scenario = Scenario(receipt_state="failed", seed_receipt=False)
        record, recovery, _, _ = self.prepare(scenario, receipt_state="absent")
        released = self.release(scenario, record, recovery)
        self.assertEqual(released["rollback_reason"], "receipt-absent")
        self.assertIsNone(released["receipt_version"])

    def test_absent_claim_is_rejected_when_a_receipt_actually_exists(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario, receipt_state="absent")
        self.rejects(scenario, record, recovery, "receipt-present")

    def test_state_of_the_pinned_receipt_must_match_the_record(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario, receipt_state="failed")
        scenario_ok = Scenario()  # succeeded receipt, but the record says failed
        record2, recovery2, _, _ = self.prepare(scenario_ok, receipt_state="failed")
        self.rejects(scenario_ok, record2, recovery2, "receipt-state-mismatch")

    def test_reason_must_be_coherent_with_the_receipt_state(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        forged = dict(record, rollback_reason="post-install-degraded")
        self.rejects(scenario, forged, recovery, "closeout-invalid")

    def test_latch_must_be_the_current_reconciliation_successor(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        scenario.fake.seed(latch.KEY, requests._canonical(latch_row(
            scenario.reservation, "reconciliation-required",
            "2026-12-17T11:00:00+00:00")))
        self.rejects(scenario, record, recovery, "latch-not-current-successor")

    def test_unrecovered_host_evidence_is_rejected(self):
        scenario = Scenario(receipt_state="failed")
        for override in ({"installation_marker": "present"},
                         {"journal_state": "reconciliation-required"},
                         {"journal_state": "switching"},
                         {"journal_state": "verifying"},
                         {"journal_state": "restored"},
                         {"host_id": "other-host-id"},
                         {"observer": "BAD OBSERVER"}):
            with self.subTest(override=override):
                bad = self.recovery(scenario, **override)
                with self.assertRaises(pull.Blocked):
                    self.prepare(scenario, recovery=bad)

    def test_host_recovery_evidence_is_bound_by_digest(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        tampered = dict(recovery, current_release="1" * 40 + "-" + "2" * 64)
        self.rejects(scenario, record, tampered, "host-recovery-digest-mismatch")

    def test_two_distinct_independent_approvals_are_required(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        payload = dual.payload_sha256(pull.rollback_payload(record))
        # Same signer for both roles.
        same = dict(record, verifier_approval=self.approval(
            "verifier", self.verifier, payload, signer=self.OWNER_SUB))
        self.rejects(scenario, same, recovery, "approval-not-independent")
        # Same key material for both roles.
        pinned = self.pinned(verifier=self.owner)
        shared = dict(record, verifier_approval=self.approval(
            "verifier", self.owner, payload))
        self.rejects(scenario, shared, recovery, "approval-not-independent",
                     pinned=pinned)

    def test_forged_unpinned_or_wrong_purpose_approvals_are_rejected(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        payload = dual.payload_sha256(pull.rollback_payload(record))
        forged = dict(record, owner_approval=self.approval(
            "owner", self.other, payload))
        self.rejects(scenario, forged, recovery, "approval-key-mismatch")
        # Signature valid for another payload.
        other = dict(record, owner_approval=self.approval(
            "owner", self.owner, "5" * 64))
        self.rejects(scenario, other, recovery)
        # Opaque 64-hex attestations are not signatures.
        opaque = dict(record["owner_approval"], signature_b64="a" * 64)
        self.rejects(scenario, dict(record, owner_approval=opaque), recovery)
        # No pins at all.
        self.rejects(scenario, record, recovery, "approval-key-unpinned",
                     pinned={})

    def test_tampering_with_the_successor_invalidates_both_approvals(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        record = dict(record, successor_request_sha256="f" * 64)
        # Both approvals bind the original payload digest: the record no
        # longer matches it, so they are refused before any signature check.
        self.rejects(scenario, record, recovery, "approval-invalid")

    def test_approvals_must_follow_the_record_and_not_be_from_the_future(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        payload = dual.payload_sha256(pull.rollback_payload(record))
        early = dict(record, owner_approval=self.approval(
            "owner", self.owner, payload, signed_at="2026-12-17T11:00:00+00:00"))
        self.rejects(scenario, early, recovery, "approval-outside-record-window")
        late = dict(record, owner_approval=self.approval(
            "owner", self.owner, payload, signed_at="2026-12-17T13:00:00+00:00"))
        self.rejects(scenario, late, recovery, "approval-outside-record-window")

    def test_revoked_key_cannot_release(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        pinned = copy.deepcopy(self.pinned())
        pinned["owner"]["owner-key-1"]["revoked"] = True
        self.rejects(scenario, record, recovery, "approval-key-revoked",
                     pinned=pinned)

    def test_release_is_idempotent_and_conflicts_never_overwrite(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        first = self.release(scenario, record, recovery)
        again = self.release(scenario, record, recovery)
        self.assertEqual(first["version_id"], again["version_id"])
        self.assertEqual(len(scenario.fake.puts), 1)

    def test_lost_response_blocks_without_retry(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        scenario.fake.fail_put = TimeoutError("lost")
        before = len(scenario.fake.puts)
        with self.assertRaises(pull.Blocked) as caught:
            self.release(scenario, record, recovery)
        self.assertEqual(str(caught.exception), "closeout-reconciliation-required")
        self.assertEqual(len(scenario.fake.puts), before + 1)

    def test_successor_must_differ_from_the_generation_it_releases(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        loop = dict(record, successor_correlation_id=record["correlation_id"])
        self.rejects(scenario, loop, recovery, "closeout-invalid")

    def test_ssm_reader_rejects_the_rollback_record_by_schema(self):
        scenario = Scenario(receipt_state="failed")
        record, recovery, _, _ = self.prepare(scenario)
        self.release(scenario, record, recovery)
        with self.assertRaises(latch.Blocked):
            latch.DispatchLatch(scenario.fake).read_closeout(scenario.cid)


if __name__ == "__main__":
    unittest.main()
