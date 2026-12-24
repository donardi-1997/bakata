"""Host Agent ``observer-attestation`` one-shot signer.

Signs the observation of the post-install closeout: ``correlation_id``,
``operation_id``, ``receipt_sha256``, ``evidence_sha256``, ``observed_at``,
``observer_identity`` and ``execution_authorized=false``. One OS user and one
Ed25519 key of its own, read only from its own custody directory; never the
owner's, the verifier's, the host-identity's or the executor's key.

Refuses (fail closed, precise reason): an ``observed_at`` earlier than the
install (the floor is the receipt's own ``installed_at``), an identity reused
from the owner/verifier/host-identity roster, a key shared with any other
purpose, mismatching receipt/evidence hashes and any replay of the same
closeout facts. Custody, signer and output core live in
``host_agent_verifier``; this module only adds the observer's own rules.
"""
import sys

import host_agent_ed25519 as ed
import host_agent_verifier as core
from host_agent_verifier import Rejected

SERVICE = "observer"
PURPOSE = "observer-attestation"
REQUEST_SCHEMA = "bakata-host-agent-observer-request-v1"


def parse_request(raw):
    row = core.closed_object(raw, frozenset((
        "schema", "correlation_id", "operation_id", "receipt_sha256",
        "evidence_sha256", "observed_at")), REQUEST_SCHEMA, "request")
    core.token(row["correlation_id"], "request-invalid")
    for name in ("operation_id", "receipt_sha256", "evidence_sha256"):
        core.hex64(row[name], "request-invalid")
    core.epoch(row["observed_at"], "request-invalid")
    return row


def attest(*, fs, custody_dir, registry_raw, pin_sha256, identity, roster_raw,
           receipt_raw, evidence_raw, request_raw, now):
    core.epoch(now, "clock-invalid")
    core.token(identity, "identity-invalid")
    custody = core.Custody(fs, custody_dir, SERVICE).open()
    signer = core.load_signer(custody, purpose=PURPOSE, pin_sha256=pin_sha256,
                              registry_raw=registry_raw, now=now)
    roster = core.parse_roster(roster_raw)
    receipt_row, receipt_sha = core.parse_receipt(receipt_raw)
    evidence, evidence_sha = core.parse_evidence(evidence_raw)
    claim = parse_request(request_raw)

    # Independence of identity and key (BC-7), recomputed at signing time.
    if identity in (roster["owner_identity"], roster["verifier_identity"],
                    roster["host_identity"], receipt_row["host_id"]):
        raise Rejected("observer-not-independent")
    try:
        ed.check_observer_independence(
            registry_raw, signer.entry.key_id, observer_identity=identity,
            owner_identity=roster["owner_identity"],
            verifier_identity=roster["verifier_identity"])
    except ed.Invalid as exc:
        raise Rejected(str(exc)) from None

    # Facts: the observation must be about THIS successful install.
    if receipt_row["state"] != "succeeded":
        raise Rejected("receipt-not-succeeded")
    if claim["receipt_sha256"] != receipt_sha:
        raise Rejected("receipt-sha256-mismatch")
    if claim["evidence_sha256"] != evidence_sha:
        raise Rejected("evidence-sha256-mismatch")
    if claim["operation_id"] != receipt_row["operation_id"]:
        raise Rejected("operation-id-mismatch")
    accreditation = receipt_row["observation"]
    if claim["correlation_id"] != accreditation["correlation_id"]:
        raise Rejected("correlation-id-mismatch")
    if (evidence["correlation_id"] != claim["correlation_id"]
            or evidence["operation_id"] != claim["operation_id"]
            or evidence["receipt_sha256"] != receipt_sha
            or evidence["release_name"] != receipt_row["release_name"]
            or evidence["release_digest"] != receipt_row["release_digest"]):
        raise Rejected("evidence-not-bound")

    # Time: never before the install, never before the evidence existed.
    installed_at = core.stamp_epoch(accreditation["installed_at"])
    if claim["observed_at"] < installed_at:
        raise Rejected("observed-before-install")
    if claim["observed_at"] < evidence["collected_at"]:
        raise Rejected("observed-before-evidence")
    if claim["observed_at"] > now + core.FUTURE_SKEW:
        raise Rejected("observed-in-future")

    payload = {"correlation_id": claim["correlation_id"],
               "operation_id": claim["operation_id"],
               "receipt_sha256": receipt_sha, "evidence_sha256": evidence_sha,
               "observed_at": claim["observed_at"],
               "observer_identity": identity, "execution_authorized": False}
    # One observation per closeout facts: observed_at is NOT part of the
    # replay key, so re-asking with a fresher timestamp is still a replay.
    return core.sign_once(
        custody, signer, registry_raw=registry_raw, now=now, payload=payload,
        replay_key=core.seen_key(PURPOSE, claim["correlation_id"],
                                 claim["operation_id"], receipt_sha,
                                 evidence_sha))


def main(argv=None, **kwargs):
    return core.cli(SERVICE, attest, "observer-identity",
                    sys.argv[1:] if argv is None else argv, **kwargs)


if __name__ == "__main__":
    raise SystemExit(main())
