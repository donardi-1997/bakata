"""Serialized PROD recovery coordinator over the append-only Gen15 dossier.

Offline candidate, not connected to execution. It owns the durable,
create-only decision chain of one recovery case:

    retained -> recovery-claimed -> recovery-fenced
             -> recovery-evidence-verified -> released-after-verified-no-effect

and the separate delivery of the successor reservation (``generation+1``,
``phase=reserved``) through ``DispatchLatch.reserve``. The coordinator never
writes the latch row itself: the only latch write is the successor CAS.

Fail-closed rules implemented here:

- every transition requires a verified claim pin and the last confirmed
  event of the chain; a restart starts closed (no in-memory grant);
- one create-only ordinal per event, chained to the previous version/digest;
- an exclusion epoch is fixed by the claim; a reassignment needs revocation
  and drain evidence before a greater epoch is committed;
- no TTL, no automatic takeover, no retry of a lost write or send;
- an active command, lost communication, contradictory evidence, a losing
  CAS, a replayed old correlation or a competing closeout all block;
- the released state grants only a successor reservation attempt, never a
  dispatch, send or deployment.

The injected ``store`` is the latch store of the caller's session and
``dossier`` is ``release_recovery.RecoveryDossier`` over the restricted
closeout session. IAM and the real operator authentication provider are
external adapters (another lane); this module only validates their closed
evidence rows.
"""
import datetime as dt
import hashlib

import release_dispatch_latch as latch
import release_recovery as recovery
import release_request_api as requests

GRANT_NONE = "none"
GRANT_SUCCESSOR = "successor-reservation"
COMMAND_STATES = frozenset(("failed", "timedout", "cancelled"))
FENCE_DOMAINS = frozenset(("control", "host"))
REQUIRED_SOURCES = frozenset((
    "ssm-invocation", "host-observation", "receipt-absence", "closeout-absence"))
MAX_CHAIN = recovery.MAX_EVENTS

CASE_FIELDS = frozenset(("correlation_id", "claim_version_id", "claim_sha256"))

AUTHORIZATION_SCHEMA = "bakata-control-recovery-authorization-v1"
AUTHORIZATION_FIELDS = frozenset((
    "schema", "purpose", "owner_id", "owner_attestation", "epoch", "created_at",
    "execution_authorized"))
AUTHORIZATION_PURPOSES = frozenset(("recovery-claim", "epoch-reassignment"))

FENCE_SCHEMA = "bakata-control-recovery-fence-v1"
FENCE_FIELDS = frozenset((
    "schema", "domain", "epoch", "closed", "drained", "evidence_sha256",
    "captured_at", "execution_authorized"))

REASSIGNMENT_SCHEMA = "bakata-control-recovery-reassignment-v1"
REASSIGNMENT_FIELDS = frozenset((
    "schema", "correlation_id", "previous_epoch", "new_epoch", "revoked",
    "drained", "revocation_sha256", "drain_sha256", "owner_id",
    "owner_attestation", "created_at", "execution_authorized"))

VERIFIER_SCHEMA = "bakata-control-recovery-verifier-v2"
VERIFIER_FIELDS = frozenset((
    "schema", "correlation_id", "epoch", "manifest_sha256", "evidence_sha256", "verifier_id",
    "verifier_attestation", "challenge", "created_at", "execution_authorized"))

APPROVAL_SCHEMA = "bakata-control-recovery-approval-v1"
APPROVAL_FIELDS = frozenset((
    "schema", "purpose", "correlation_id", "generation", "latch_etag", "epoch",
    "manifest_sha256", "owner_id", "owner_attestation", "approved_at",
    "execution_authorized"))

REVALIDATION_SCHEMA = "bakata-control-recovery-revalidation-v1"
REVALIDATION_FIELDS = frozenset((
    "schema", "correlation_id", "generation", "latch_etag", "epoch",
    "manifest_sha256", "receipt_absence_proven", "closeout_absence_proven",
    "host_identity_sha256", "host_state_sha256", "captured_at",
    "execution_authorized"))


class RecoveryBlocked(latch.Blocked):
    """Fail closed with a closed reason/detail pair."""

    def __init__(self, reason, detail=None):
        super().__init__(reason if detail is None else reason + ":" + detail)
        self.reason = reason
        self.detail = detail


def _raw(row):
    return requests._canonical(row)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _hex(value):
    return requests._matches(value, requests.CID)


def _sub(value):
    return requests._matches(value, requests.SUB)


def _attestation(value):
    return requests._matches(value, latch.ATTESTATION)


def _time(value):
    return recovery._time(value)


def _stamp(value):
    return dt.datetime.fromisoformat(_time(value))


def _closed(value, fields, name):
    if type(value) is not dict or set(value) != fields:
        raise ValueError(name)
    return value


def case_pin(*, correlation_id, claim_version_id, claim_sha256):
    return validate_case({"correlation_id": correlation_id,
                          "claim_version_id": claim_version_id,
                          "claim_sha256": claim_sha256})


def validate_case(row):
    if (type(row) is not dict or set(row) != CASE_FIELDS
            or not _hex(row.get("correlation_id"))
            or not _hex(row.get("claim_sha256"))):
        raise ValueError("invalid-case-pin")
    latch._version(row.get("claim_version_id"))
    return row


# --- closed evidence rows ---------------------------------------------------

def build_authorization(*, owner_id, owner_attestation, epoch, now,
                        purpose="recovery-claim"):
    return validate_authorization({
        "schema": AUTHORIZATION_SCHEMA, "purpose": purpose, "owner_id": owner_id,
        "owner_attestation": owner_attestation, "epoch": epoch,
        "created_at": _time(now), "execution_authorized": False})


def validate_authorization(row):
    if (type(row) is not dict or set(row) != AUTHORIZATION_FIELDS
            or row.get("schema") != AUTHORIZATION_SCHEMA
            or row.get("purpose") not in AUTHORIZATION_PURPOSES
            or not _sub(row.get("owner_id"))
            or not _attestation(row.get("owner_attestation"))
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-authorization")
    return row


def build_fence(*, domain, epoch, evidence_sha256, now):
    return validate_fence({
        "schema": FENCE_SCHEMA, "domain": domain, "epoch": epoch,
        "closed": True, "drained": True, "evidence_sha256": evidence_sha256,
        "captured_at": _time(now), "execution_authorized": False})


def validate_fence(row):
    if (type(row) is not dict or set(row) != FENCE_FIELDS
            or row.get("schema") != FENCE_SCHEMA
            or row.get("domain") not in FENCE_DOMAINS
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or row.get("closed") is not True or row.get("drained") is not True
            or not _hex(row.get("evidence_sha256"))
            or row.get("execution_authorized") is not False
            or _time(row.get("captured_at")) != row.get("captured_at")):
        raise ValueError("invalid-fence")
    return row


def validate_reassignment(row):
    if (type(row) is not dict or set(row) != REASSIGNMENT_FIELDS
            or row.get("schema") != REASSIGNMENT_SCHEMA
            or not _hex(row.get("correlation_id"))
            or type(row.get("previous_epoch")) is not int
            or type(row.get("new_epoch")) is not int
            or row.get("new_epoch") != row.get("previous_epoch") + 1
            or not 0 < row.get("previous_epoch", 0) < 10**16
            or row.get("revoked") is not True or row.get("drained") is not True
            or not _hex(row.get("revocation_sha256"))
            or not _hex(row.get("drain_sha256"))
            or not _sub(row.get("owner_id"))
            or not _attestation(row.get("owner_attestation"))
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-reassignment")
    return row


def build_verifier(*, correlation_id, epoch, manifest_sha256, evidence_sha256, verifier_id,
                   verifier_attestation, now):
    return validate_verifier({
        "schema": VERIFIER_SCHEMA, "correlation_id": correlation_id,
        "epoch": epoch, "manifest_sha256": manifest_sha256, "evidence_sha256": evidence_sha256,
        "verifier_id": verifier_id, "verifier_attestation": verifier_attestation,
        "challenge": correlation_id, "created_at": _time(now),
        "execution_authorized": False})


def validate_verifier(row):
    if (type(row) is not dict or set(row) != VERIFIER_FIELDS
            or row.get("schema") != VERIFIER_SCHEMA
            or not _hex(row.get("correlation_id"))
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("manifest_sha256"))
            or not _hex(row.get("evidence_sha256"))
            or not _sub(row.get("verifier_id"))
            or not _attestation(row.get("verifier_attestation"))
            or row.get("challenge") != row.get("correlation_id")
            or row.get("execution_authorized") is not False
            or _time(row.get("created_at")) != row.get("created_at")):
        raise ValueError("invalid-verifier")
    return row


def validate_approval(row):
    if (type(row) is not dict or set(row) != APPROVAL_FIELDS
            or row.get("schema") != APPROVAL_SCHEMA
            or row.get("purpose") != "release-closeout"
            or not _hex(row.get("correlation_id"))
            or not requests._positive(row.get("generation"))
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("manifest_sha256"))
            or not _sub(row.get("owner_id"))
            or not _attestation(row.get("owner_attestation"))
            or row.get("execution_authorized") is not False
            or _time(row.get("approved_at")) != row.get("approved_at")):
        raise ValueError("invalid-approval")
    return row


def validate_revalidation(row):
    if (type(row) is not dict or set(row) != REVALIDATION_FIELDS
            or row.get("schema") != REVALIDATION_SCHEMA
            or not _hex(row.get("correlation_id"))
            or not requests._positive(row.get("generation"))
            or not requests._matches(row.get("latch_etag"), latch.ETAG)
            or type(row.get("epoch")) is not int or not 0 < row["epoch"] < 10**16
            or not _hex(row.get("manifest_sha256"))
            or row.get("receipt_absence_proven") is not True
            or row.get("closeout_absence_proven") is not True
            or not _hex(row.get("host_identity_sha256"))
            or not _hex(row.get("host_state_sha256"))
            or row.get("execution_authorized") is not False
            or _time(row.get("captured_at")) != row.get("captured_at")):
        raise ValueError("invalid-revalidation")
    return row


# --- coordinator -----------------------------------------------------------

class RecoveryCoordinator:
    """One serialized recovery case; state comes only from the durable chain."""

    def __init__(self, *, store, dossier):
        self.store = store
        self.dossier = dossier
        self._case = None

    # -- durable state -----------------------------------------------------

    def state(self):
        """Closed summary; a fresh or unreadable coordinator grants nothing."""
        if self._case is None:
            return {"closed": True, "state": None, "grant": GRANT_NONE,
                    "epoch": None, "ordinal": 0, "correlation_id": None}
        return {"closed": self._case["grant"] == GRANT_NONE,
                "state": self._case["state"],
                "grant": self._case["grant"],
                "epoch": self._case["epoch"],
                "ordinal": self._case["ordinal"],
                "correlation_id": self._case["claim"]["correlation_id"]}

    def open_case(self, pin):
        """Rebuild and verify the case from the pinned claim plus the chain.

        A missing pin, a gap, an unreadable slot or any link mismatch blocks.
        Nothing is granted by this read; the only grant is the verified
        released closeout.
        """
        self._case = None
        pin = validate_case(pin)
        cid = pin["correlation_id"]
        claim_slot = self.dossier.read_pinned(
            recovery.claim_key(cid), version_id=pin["claim_version_id"],
            sha256=pin["claim_sha256"])
        claim = recovery.validate_claim(requests._json(claim_slot["raw"]))
        if (claim["correlation_id"] != cid
                or recovery._raw(claim) != claim_slot["raw"]):
            raise latch.Blocked("recovery-claim-mismatch")
        self._case = self._walk(claim, claim_slot)
        return self.state()

    def _walk(self, claim, claim_slot):
        cid = claim["correlation_id"]
        epoch = claim["exclusion_epoch"]
        previous = {"ordinal": 0, "version_id": claim_slot["version_id"],
                    "sha256": claim_slot["sha256"], "state": None}
        events = []
        closeout = None
        for ordinal in range(1, MAX_CHAIN + 1):
            slot = self.dossier.read_slot(recovery.event_key(cid, ordinal))
            if slot is None:
                # A gap would allow a fork: an event beyond the first absent
                # ordinal can only exist after deletion, which is denied.
                if self.dossier.read_slot(recovery.event_key(cid, ordinal + 1)):
                    raise latch.Blocked("recovery-chain-gap")
                break
            try:
                row = recovery.validate_event(requests._json(slot["raw"]))
            except ValueError:
                raise latch.Blocked("recovery-chain-unverified") from None
            if (recovery._raw(row) != slot["raw"]
                    or row["correlation_id"] != cid
                    or row["ordinal"] != ordinal
                    or row["previous_ordinal"] != previous["ordinal"]
                    or row["previous_version_id"] != previous["version_id"]
                    or row["previous_sha256"] != previous["sha256"]):
                raise latch.Blocked("recovery-chain-unverified")
            allowed = (recovery.TRANSITIONS[previous["state"]] if events
                       else ("recovery-claimed", "recovery-blocked"))
            if (row["state"] not in allowed
                    or (closeout is not None and previous["state"] == "recovery-blocked")):
                raise latch.Blocked("recovery-chain-unverified")
            row_epoch = row.get("epoch", epoch)
            if row_epoch == epoch:
                pass
            elif (row_epoch == epoch + 1
                  and row["state"] in ("recovery-fenced", "recovery-blocked")):
                # Resume must re-derive the bump from durable evidence: an
                # epoch+1 event without a validating reassignment blob
                # (this case, previous -> new) never advances the epoch.
                if not self._has_reassignment(cid, row, epoch, row_epoch):
                    raise latch.Blocked("recovery-epoch-invalid")
                epoch = row_epoch
            else:
                raise latch.Blocked("recovery-epoch-invalid")
            if row["state"] == "released-after-verified-no-effect":
                if row.get("manifest_sha256") != events[-1].get("manifest_sha256"):
                    raise latch.Blocked("recovery-chain-unverified")
                closeout = self._verify_closeout(claim, row)
            previous = {"ordinal": ordinal, "version_id": slot["version_id"],
                        "sha256": slot["sha256"], "state": row["state"]}
            events.append(row)
        else:
            raise latch.Blocked("recovery-chain-too-long")
        grant = (GRANT_SUCCESSOR if previous["state"] == "released-after-verified-no-effect"
                 else GRANT_NONE)
        return {"claim": claim, "claim_slot": claim_slot, "epoch": epoch,
                "state": previous["state"], "ordinal": previous["ordinal"],
                "last": previous, "grant": grant, "events": events, "closeout": closeout}

    def _has_reassignment(self, cid, row, previous_epoch, new_epoch):
        """True iff an evidence blob proves exactly this epoch transition."""
        for digest in row.get("evidence") or []:
            try:
                slot = self.dossier.read_evidence(cid, digest)
                candidate = validate_reassignment(requests._json(_content(slot)))
            except Exception:
                continue
            if (candidate["correlation_id"] == cid
                    and candidate["previous_epoch"] == previous_epoch
                    and candidate["new_epoch"] == new_epoch):
                return True
        return False

    def _require_latch(self, case):
        current = self.store.inspect()
        self._check_latch(case, current)
        return current

    def _check_latch(self, case, current):
        claim = case["claim"]
        if (current is None or type(current.get("row")) is not dict
                or current["row"].get("generation") != claim["old_generation"]
                or current["row"].get("correlation_id") != claim["correlation_id"]
                or current["row"].get("command_id") != claim["old_command_id"]
                or current["row"].get("phase") != claim["old_phase"]
                or current.get("etag") != claim["latch_etag"]
                or current.get("version_id") != claim["latch_version_id"]
                or _sha(_raw(current["row"])) != claim["latch_sha256"]):
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")

    def _require_clock(self, case, now):
        text = _time(now)
        floor = case["events"][-1]["created_at"] if case["events"] else \
            case["claim"]["created_at"]
        if dt.datetime.fromisoformat(text) < dt.datetime.fromisoformat(floor):
            raise RecoveryBlocked("recovery-stale", "clock-regressed")
        return text

    def _require_state(self, case, state):
        if case["state"] != state:
            raise RecoveryBlocked("recovery-invalid", "record-invalid")

    def _append(self, case, *, state, reason, detail, evidence, now, epoch,
                manifest_sha256=None, approval_sha256=None,
                closeout_sha256=None):
        text = self._require_clock(case, now)
        if state == "recovery-blocked" and case["state"] == "recovery-blocked":
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        event = recovery.build_coordinator_event(
            claim=case["claim"], previous=case["last"], state=state,
            reason=reason, detail=detail, evidence=evidence, now=text,
            epoch=epoch, manifest_sha256=manifest_sha256,
            approval_sha256=approval_sha256, closeout_sha256=closeout_sha256)
        written = self.dossier.append_event(
            case["claim"], event,
            claim_version_id=case["claim_slot"]["version_id"])
        key = recovery.event_key(case["claim"]["correlation_id"], event["ordinal"])
        checked = self.dossier.read_pinned(key, version_id=written["version_id"],
                                           sha256=written["sha256"])
        if checked["raw"] != recovery._raw(event):
            raise latch.Blocked("recovery-event-unverified")
        pin = case_pin(correlation_id=case["claim"]["correlation_id"],
                       claim_version_id=case["claim_slot"]["version_id"],
                       claim_sha256=case["claim_slot"]["sha256"])
        self.open_case(pin)
        result = {"ordinal": event["ordinal"], "version_id": written["version_id"],
                  "sha256": written["sha256"], "state": state, "epoch": epoch,
                  "pin": pin}
        if manifest_sha256 is not None:
            result["manifest_sha256"] = manifest_sha256
        return result

    # -- transitions -------------------------------------------------------

    def claim(self, latch_claim, *, exclusion_epoch, reason, authorization, now):
        """Retained -> recovery-claimed with one create-only claim slot."""
        if type(latch_claim) is not dict or set(latch_claim) != {
                "row", "etag", "version_id"}:
            raise latch.Blocked("invalid-claim")
        current = self.store.inspect()
        if current != latch_claim:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        auth = validate_authorization(authorization)
        if auth["epoch"] != exclusion_epoch:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        cid = latch_claim["row"]["correlation_id"]
        if self.store.read_closeout(cid) is not None:
            raise RecoveryBlocked("recovery-conflict", "closeout-present")
        blob = self.dossier.put_evidence(cid, _raw(auth))
        claim = recovery.build_claim(latch_claim, exclusion_epoch=exclusion_epoch,
                                     reason=reason, now=now)
        slot = self.dossier.create_claim(claim)
        # Revalidate the live latch after the claim slot was committed: a
        # changed row or ETag can never be carried into a recovery event.
        if self.store.inspect() != latch_claim:
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        pin = case_pin(correlation_id=cid, claim_version_id=slot["version_id"],
                       claim_sha256=slot["sha256"])
        case = self._case_after(pin)
        if case["ordinal"] == 0:
            self._append(case, state="recovery-claimed", reason=claim["reason"],
                         detail=None, evidence=[blob["sha256"]], now=now,
                         epoch=exclusion_epoch)
        return pin

    def _case_after(self, pin):
        self.open_case(pin)
        return self._case

    def fence(self, pin, *, command, control, host, now, reassignment=None):
        """recovery-claimed -> recovery-fenced with both barriers closed."""
        case = self._case_after(pin)
        if case["state"] == "recovery-fenced":
            return {"state": "recovery-fenced", "ordinal": case["ordinal"],
                    "epoch": case["epoch"], "idempotent": True}
        self._require_state(case, "recovery-claimed")
        self._require_latch(case)
        claim = case["claim"]
        if (type(command) is not dict
                or set(command) != {"command_id", "status"}
                or command.get("command_id") != claim["old_command_id"]):
            raise RecoveryBlocked("recovery-conflict", "ssm-identity-mismatch")
        status = command.get("status")
        if status in recovery.SSM_ACTIVE:
            raise RecoveryBlocked("recovery-active", recovery.SSM_ACTIVE[status])
        if status == "success":
            raise RecoveryBlocked("recovery-conflict", "ssm-success")
        if status not in COMMAND_STATES:
            raise RecoveryBlocked("recovery-unavailable", "ssm-read-failed")
        epoch = case["epoch"]
        evidence = []
        reassignment_row = None
        if reassignment is not None:
            reassignment_row = validate_reassignment(reassignment)
            if (reassignment_row["correlation_id"] != claim["correlation_id"]
                    or reassignment_row["previous_epoch"] != epoch):
                raise RecoveryBlocked("recovery-invalid", "record-invalid")
            epoch = reassignment_row["new_epoch"]
        for name, row in (("control", control), ("host", host)):
            checked = validate_fence(row)
            if checked["domain"] != name or checked["epoch"] != epoch:
                raise RecoveryBlocked("recovery-invalid", "record-invalid")
            blob = self.dossier.put_evidence(claim["correlation_id"], _raw(checked))
            evidence.append(blob["sha256"])
        if reassignment_row is not None:
            blob = self.dossier.put_evidence(claim["correlation_id"],
                                             _raw(reassignment_row))
            evidence.append(blob["sha256"])
        return self._append(case, state="recovery-fenced",
                            reason="exclusion-proven", detail=None,
                            evidence=sorted(evidence), now=now, epoch=epoch)

    def block(self, pin, *, reason, detail, evidence, now):
        case = self._case_after(pin)
        if not requests._matches(reason, recovery.REASON):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        if detail is not None and not requests._matches(detail, recovery.REASON):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        return self._append(case, state="recovery-blocked", reason=reason,
                            detail=detail, evidence=sorted(set(evidence)),
                            now=now, epoch=case["epoch"])

    def _read_claim_authorization(self, case):
        first = case["events"][0] if case["events"] else None
        if (first is None or first["state"] != "recovery-claimed"
                or len(first["evidence"]) != 1):
            raise latch.Blocked("recovery-authorization-missing")
        slot = self.dossier.read_evidence(case["claim"]["correlation_id"],
                                          first["evidence"][0])
        return validate_authorization(requests._json(_content(slot)))

    def _require_baseline(self, case, current, host):
        """The baseline must be the pre-send admission of this exact release."""
        # The observed candidate set is not free evidence: the sole admitted
        # candidate must be the pinned baseline admission itself.
        if host.get("baseline_candidates") != [host.get("baseline_admission_sha256")]:
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing")
        claim = case["claim"]
        try:
            record = self.store.read_history(
                claim["correlation_id"],
                version_id=host["baseline_admission_version_id"],
                sha256=host["baseline_admission_sha256"])
        except Exception:
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing") from None
        stored = record.get("claim") if type(record) is dict else None
        preflight = record.get("preflight") if type(record) is dict else None
        if (type(record) is not dict or record.get("schema") != latch.HISTORY_SCHEMA_V2
                or type(stored) is not dict or type(preflight) is not dict
                or stored.get("correlation_id") != claim["correlation_id"]
                or stored.get("generation") != claim["old_generation"]
                or any(stored.get(key) != current["row"][key] for key in
                       ("nonce", "run_id", "run_attempt", "request_sha256"))
                or stored.get("phase") != "reserved"
                or stored.get("command_id") is not None):
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing")
        observation = preflight.get("observation")
        if observation is None:
            observation = preflight.get("evidence")
        host_row = observation.get("host") if type(observation) is dict else None
        if (type(observation) is not dict
                or observation.get("schema") != latch.PREFLIGHT_SCHEMA
                or observation.get("state") != "observed"
                or observation.get("sha") != host["baseline_sha"]
                or observation["release"]["source_commit"] != host["baseline_sha"]
                or type(host_row) is not dict
                or host_row.get("managed_node") != host["baseline_node"]
                or observation["current"]["target"] != host["baseline_current_target"]
                or (observation["journal"]["state"] or "absent") != host["baseline_journal_state"]
                or observation["journal"]["target"] != host["baseline_journal_target"]
                or observation["migration_policy"]["sha256"] != host["baseline_policy_sha256"]):
            raise RecoveryBlocked("recovery-uncertain", "baseline-missing")
        return record

    def verify(self, pin, *, evidence, expected_ssm, verifier, entries, now):
        """recovery-fenced -> recovery-evidence-verified, all PASS only."""
        case = self._case_after(pin)
        if case["state"] == "recovery-evidence-verified":
            return {"state": "recovery-evidence-verified",
                    "ordinal": case["ordinal"], "epoch": case["epoch"],
                    "idempotent": True,
                    "manifest_sha256": case["events"][-1].get("manifest_sha256")}
        self._require_state(case, "recovery-fenced")
        current = self._require_latch(case)
        if (type(verifier) is not dict
                or set(verifier) != {"id", "attestation", "epoch"}
                or verifier.get("epoch") != case["epoch"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        owner = self._read_claim_authorization(case)
        if verifier.get("id") == owner["owner_id"]:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        ssm = evidence.get("ssm") if type(evidence) is dict else None
        if type(ssm) is not dict or type(expected_ssm) is not dict or set(
                expected_ssm) != {"document", "document_version", "plugin"}:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        if any(ssm.get(key) != expected_ssm[key] for key in sorted(expected_ssm)):
            raise RecoveryBlocked("recovery-conflict", "ssm-identity-mismatch")
        decision = recovery.evaluate(evidence)
        if decision["decision"] != "release-verified-no-effect":
            raise RecoveryBlocked(decision["reason"], decision["detail"])
        self._require_baseline(case, current, evidence["host"])
        claim = case["claim"]
        latch_row = evidence.get("latch") or {}
        if (latch_row.get("generation") != claim["old_generation"]
                or latch_row.get("correlation_id") != claim["correlation_id"]
                or latch_row.get("command_id") != claim["old_command_id"]):
            raise RecoveryBlocked("recovery-stale", "latch-etag-changed")
        if (type(entries) not in (list, tuple) or not entries
                or len(entries) > recovery.MAX_MANIFEST_ENTRIES):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        for entry in entries:
            if (type(entry) is not dict
                    or entry.get("evaluation") != "pass"
                    or entry.get("challenge") != claim["correlation_id"]):
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        if not REQUIRED_SOURCES <= {entry.get("source") for entry in entries}:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        epoch = case["epoch"]
        manifest = recovery.build_manifest(claim["correlation_id"], epoch=epoch,
                                           entries=entries, now=now)
        for entry in manifest["entries"]:
            pinned = self.dossier.read_pinned(entry["key"], version_id=entry["version_id"],
                                              sha256=entry["sha256"])
            if len(pinned["raw"]) != entry["size"]:
                raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
            recovery.parse_evidence(pinned["raw"])
        written = self.dossier.put_manifest(manifest)
        checked = self.dossier.read_pinned(
            recovery.manifest_key(claim["correlation_id"]),
            version_id=written["version_id"], sha256=written["sha256"])
        if checked["raw"] != _raw(manifest):
            raise latch.Blocked("recovery-manifest-unverified")
        verifier_row = build_verifier(
            correlation_id=claim["correlation_id"], epoch=epoch,
            manifest_sha256=written["sha256"], evidence_sha256=decision["evidence_sha256"],
            verifier_id=verifier.get("id"),
            verifier_attestation=verifier.get("attestation"), now=now)
        blob = self.dossier.put_evidence(claim["correlation_id"], _raw(verifier_row))
        return self._append(case, state="recovery-evidence-verified",
                            reason="evidence-verified", detail=None,
                            evidence=[blob["sha256"]], now=now, epoch=epoch,
                            manifest_sha256=written["sha256"])

    def _read_manifest(self, case):
        last = case["events"][-1]
        key = recovery.manifest_key(case["claim"]["correlation_id"])
        slot = self.dossier.read_slot(key)
        if slot is None or slot["sha256"] != last.get("manifest_sha256"):
            raise latch.Blocked("recovery-manifest-unverified")
        try:
            manifest = recovery.validate_manifest(requests._json(slot["raw"]))
        except ValueError:
            raise latch.Blocked("recovery-manifest-unverified") from None
        if (manifest["correlation_id"] != case["claim"]["correlation_id"]
                or manifest["epoch"] != last["epoch"]
                or manifest["epoch"] != case["epoch"]):
            raise latch.Blocked("recovery-manifest-unverified")
        return manifest, slot

    def _read_verifier(self, correlation_id, last):
        if len(last["evidence"]) != 1:
            raise latch.Blocked("recovery-verifier-missing")
        slot = self.dossier.read_evidence(correlation_id, last["evidence"][0])
        row = validate_verifier(requests._json(_content(slot)))
        if (row["correlation_id"] != correlation_id
                or row["manifest_sha256"] != last["manifest_sha256"]
                or row["epoch"] != last["epoch"]):
            raise latch.Blocked("recovery-verifier-missing")
        return row

    def _verify_closeout(self, claim, event):
        closed = self.store.read_closeout(claim["correlation_id"])
        if closed is None:
            raise latch.Blocked("recovery-closeout-missing")
        if closed.get("schema") != latch.FAILURE_CLOSEOUT_SCHEMA:
            raise latch.Blocked("recovery-closeout-conflict")
        row = {key: value for key, value in closed.items() if key != "version_id"}
        if (_sha(_raw(row)) != event.get("closeout_sha256")
                or row.get("correlation_id") != claim["correlation_id"]
                or row.get("generation") != claim["old_generation"]
                or row.get("command_id") != claim["old_command_id"]
                or row.get("latch_version_id") != claim["latch_version_id"]
                or row.get("latch_etag") != claim["latch_etag"]
                or row.get("latch_sha256") != claim["latch_sha256"]
                or row.get("manifest_sha256") != event.get("manifest_sha256")
                or row.get("exclusion_epoch") != event.get("epoch")):
            raise latch.Blocked("recovery-closeout-mismatch")
        return closed

    def release(self, pin, *, approval, revalidation, decision, evidence,
                interval_start, interval_end, failure_reason, now):
        """evidence-verified -> released after the create-only closeout CAS.

        The closeout slot is the commitment: a manifest or an approval alone
        never releases. The decision must be the exact evaluation of the
        supplied evidence, and the evidence must still agree with the pinned
        latch and the dossier. An identical rerun after a lost response
        returns the already released state instead of writing again.
        """
        case = self._case_after(pin)
        if case["state"] == "released-after-verified-no-effect":
            approval = validate_approval(approval)
            slot = self.dossier.read_evidence(
                case["claim"]["correlation_id"],
                case["events"][-1]["approval_sha256"])
            if requests._json(_content(slot)) != approval:
                raise RecoveryBlocked("recovery-conflict", "closeout-present")
            return {"state": "released", "ordinal": case["ordinal"],
                    "epoch": case["epoch"], "idempotent": True}
        self._require_state(case, "recovery-evidence-verified")
        self._require_clock(case, now)
        claim = case["claim"]
        manifest, manifest_slot = self._read_manifest(case)
        verifier = self._read_verifier(claim["correlation_id"], case["events"][-1])
        approval = validate_approval(approval)
        if (approval["correlation_id"] != claim["correlation_id"]
                or approval["generation"] != claim["old_generation"]
                or approval["latch_etag"] != claim["latch_etag"]
                or approval["epoch"] != case["epoch"]
                or approval["manifest_sha256"] != case["events"][-1]["manifest_sha256"]
                or approval["owner_id"] == verifier["verifier_id"]):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        revalidation = validate_revalidation(revalidation)
        host_digests = {entry["sha256"] for entry in manifest["entries"]
                        if entry["source"] == "host-observation"}
        if (revalidation["correlation_id"] != claim["correlation_id"]
                or revalidation["generation"] != claim["old_generation"]
                or revalidation["latch_etag"] != claim["latch_etag"]
                or revalidation["epoch"] != case["epoch"]
                or revalidation["manifest_sha256"] != approval["manifest_sha256"]
                or revalidation["host_identity_sha256"] not in host_digests
                or revalidation["host_state_sha256"] not in host_digests):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        try:
            evidence = recovery._validate_evidence(evidence)
            decision = recovery.validate_decision(decision)
        except (ValueError, TypeError, KeyError):
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid") from None
        evaluated = recovery.evaluate(evidence)
        if decision != evaluated:
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        if evaluated["decision"] != "release-verified-no-effect":
            raise RecoveryBlocked(evaluated["reason"], evaluated["detail"])
        if evaluated["evidence_sha256"] != verifier["evidence_sha256"]:
            raise RecoveryBlocked("recovery-invalid", "evidence-invalid")
        latch_evidence = evidence["latch"]
        if (latch_evidence["generation"] != claim["old_generation"]
                or latch_evidence["correlation_id"] != claim["correlation_id"]
                or latch_evidence["command_id"] != claim["old_command_id"]
                or latch_evidence["etag_pinned"] is not True
                or latch_evidence["generation_current"] is not True
                or latch_evidence["clock_regressed"] is not False
                or evidence["host"]["closeout_present"] is not False
                or evidence["host"]["receipt_present"] is not False
                or evidence["authorization"] != "approved"):
            raise RecoveryBlocked("recovery-uncertain", "receipt-present")
        approval_blob = self.dossier.put_evidence(claim["correlation_id"],
                                                  _raw(approval))
        revalidation_blob = self.dossier.put_evidence(claim["correlation_id"],
                                                      _raw(revalidation))
        current = self._require_latch(case)
        try:
            closed = self.store.closeout_failed_no_effect(
                current,
                manifest_key=recovery.manifest_key(claim["correlation_id"]),
                manifest_version_id=manifest_slot["version_id"],
                manifest_sha256=manifest_slot["sha256"],
                decision=decision, evidence=evidence,
                verifier_id=verifier["verifier_id"],
                verifier_attestation=verifier["verifier_attestation"],
                owner_id=approval["owner_id"],
                owner_attestation=approval["owner_attestation"],
                exclusion_epoch=case["epoch"], interval_start=interval_start,
                interval_end=interval_end, failure_reason=failure_reason, now=now)
        except latch.Blocked as exc:
            if str(exc) == "closeout-conflict":
                raise RecoveryBlocked("recovery-conflict", "closeout-present") from None
            raise latch.Blocked("recovery-closeout-unverified") from None
        row = {key: value for key, value in closed.items() if key != "version_id"}
        return self._append(case, state="released-after-verified-no-effect",
                            reason="owner-approved", detail=None,
                            evidence=[revalidation_blob["sha256"]], now=now,
                            epoch=case["epoch"],
                            manifest_sha256=approval["manifest_sha256"],
                            approval_sha256=approval_blob["sha256"],
                            closeout_sha256=_sha(_raw(row)))

    def require_successor(self, pin, *, predecessor, closeout):
        """Require the durable grant for the exact row that reserve will CAS."""
        case = self._case_after(pin)
        if case["grant"] != GRANT_SUCCESSOR or case["closeout"] != closeout:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        self._check_latch(case, predecessor)
        cid = closeout["correlation_id"]
        last = case["events"][-1]
        if len(last["evidence"]) != 1 or closeout["manifest_key"] != recovery.manifest_key(cid):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        verifier = self._read_verifier(cid, case["events"][-2])
        approval = validate_approval(requests._json(_content(
            self.dossier.read_evidence(cid, last["approval_sha256"]))))
        revalidation = validate_revalidation(requests._json(_content(
            self.dossier.read_evidence(cid, last["evidence"][0]))))
        binding = {"correlation_id": cid, "generation": closeout["generation"],
                   "latch_etag": closeout["latch_etag"], "epoch": case["epoch"],
                   "manifest_sha256": closeout["manifest_sha256"]}
        if (any(proof[key] != value for proof in (approval, revalidation)
                for key, value in binding.items())
                or any(approval[key] != closeout[key] for key in ("owner_id", "owner_attestation"))
                or any(verifier[key] != closeout[key] for key in
                       ("verifier_id", "verifier_attestation", "evidence_sha256"))):
            raise RecoveryBlocked("recovery-unauthorized", "authorization-mismatch")
        self.dossier.read_pinned(closeout["manifest_key"],
                               version_id=closeout["manifest_version_id"],
                               sha256=closeout["manifest_sha256"])

    def deliver_successor(self, pin, *, dispatcher, correlation_id, version_id,
                          request_sha256, run_id, run_attempt, now, alert, preflight):
        """Deliver reserved(g+1) through the one successor latch CAS.

        This is the only latch write in the recovery path. It never sends,
        never retries a lost CAS and never reuses the failed correlation.
        """
        case = self._case_after(pin)
        if case["grant"] != GRANT_SUCCESSOR:
            raise RecoveryBlocked("recovery-unauthorized", "authorization-missing")
        closed = case["closeout"]
        current_latch = self._require_latch(case)
        if alert != "none":
            raise RecoveryBlocked("recovery-conflict", "alert-active")
        claim = case["claim"]
        if (not _hex(correlation_id) or correlation_id == claim["correlation_id"]
                or run_id == current_latch["row"]["run_id"]):
            raise RecoveryBlocked("recovery-invalid", "record-invalid")
        try:
            successor = dispatcher.reserve(
                correlation_id, version_id=version_id,
                request_sha256=request_sha256, run_id=run_id,
                run_attempt=run_attempt, now=now, recovery_pin=pin,
                recovery_dossier=self.dossier, preflight=preflight)
        except Exception:
            raise latch.Blocked("successor-reservation-blocked") from None
        try:
            current = dispatcher.inspect()
        except Exception:
            raise latch.Blocked("successor-reservation-unverified") from None
        if current != successor:
            raise latch.Blocked("successor-reservation-unverified")
        row = successor["row"]
        if (row["generation"] != closed["generation"] + 1
                or row["phase"] != "reserved" or row["command_id"] is not None
                or row["correlation_id"] != correlation_id
                or row["run_id"] != run_id
                or row["nonce"] == current_latch["row"]["nonce"]):
            raise latch.Blocked("successor-reservation-unverified")
        return {"state": "successor-reserved", "generation": row["generation"],
                "correlation_id": row["correlation_id"], "nonce": row["nonce"],
                "etag": successor["etag"], "version_id": successor["version_id"],
                "deployment_verified": False, "execution_authorized": False}


def _content(slot):
    import base64
    return base64.b64decode(slot["row"]["content_b64"], validate=True)
