"""Create-only Host Agent receipt with a closed, non-SSM schema.

The receipt states what this executor observed. It is not a deployment
verification: ``deployment_verified`` is always false and no SSM field
(``managed_node``, ``document``, ``command_id``) is ever fabricated. The
create-only transport mirrors the discipline of
``infra/ops-control/release_receipt_transport.py`` (single conditional write,
checksum, VersionId verified, no automatic retry), while the v1 release
receipt contract does not apply because it is bound to SSM.

``release.stage`` receipts carry the staging accreditation in ``observation``
and the accredited release name/digest; they still authorize no installation.
``release.install`` receipts carry the closed installation accreditation
(latch successor, consumed CID, verified backup/journal and installer outcome)
under the same v1 schema and never fabricate an SSM field.
"""
import datetime as dt

import host_agent_catalog as catalog
import host_agent_envelope as envelope
import host_agent_install as install
import host_agent_slot as slot
import host_agent_stage as stage

SCHEMA = "bakata-host-agent-receipt-v1"
OBSERVATION_SCHEMA = "bakata-host-agent-observation-v1"
MAX_OBSERVATION_BYTES = 4096
STATES = ("succeeded", "blocked", "failed")
BLOCKED_REASONS = frozenset((
    "entry-already-consumed", "execution-deadline-exceeded",
    "local-custody-failed", "observe-blocked", "observe-timeout",
    "observe-unavailable"))
FAILED_REASONS = frozenset(("observe-failed", "observe-invalid-output"))
FIELDS = frozenset((
    "schema", "operation_id", "nonce", "host_id", "host_epoch", "sequence",
    "type", "profile", "state", "reason", "slot_version_id", "slot_sha256",
    "claim_version_id", "claim_sha256", "approval_version_id",
    "approval_sha256", "started_at", "completed_at", "observation",
    "observation_sha256", "release_name", "release_digest",
    "deployment_verified", "execution_authorized"))


class ReceiptReconciliationRequired(ValueError):
    """Ambiguous publication; never retried automatically."""


class ReceiptConflict(ValueError):
    """A different receipt already exists for this operation id."""


class ReceiptUnavailable(ValueError):
    """Transport could not prove the receipt state (timeout/EOF/reset).

    Recoverable: the operation stays pending, never quarantined or
    consumed over a read that never completed.
    """


class ReceiptInvalid(ValueError):
    """A complete receipt object is definitively invalid.

    Carries the object ``version_id``/``sha256`` when determinable so
    the runtime can quarantine exactly that version/digest while
    preserving the effect diagnostic; another claim is never enabled.
    """

    def __init__(self, code, *, version_id=None, sha256=None):
        super().__init__(code)
        self.code = code
        self.version_id = version_id
        self.sha256 = sha256


def _stamp(value, name):
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            raise ValueError("invalid-clock")
        value = value.astimezone(dt.timezone.utc).isoformat()
    return envelope._stamp(value, name).isoformat()


def _reason(state, reason, kind):
    if state == "succeeded":
        if reason is not None:
            raise ValueError("invalid-receipt-reason")
        return None
    if kind == catalog.OBSERVE:
        allowed = BLOCKED_REASONS if state == "blocked" else FAILED_REASONS
    elif kind == catalog.RELEASE_INSTALL:
        # Same recovery reasons as stage (durable entry already present,
        # local custody failure, execution deadline) plus the install
        # executor's own closed reasons.
        allowed = ((install.BLOCKED_REASONS | BLOCKED_REASONS)
                   if state == "blocked"
                   else (install.FAILED_REASONS | FAILED_REASONS))
    else:
        # A release.stage run can be blocked before the effect (durable entry
        # mark already present, local custody failure, execution deadline)
        # with reasons owned by this module, not by the stage executor. The
        # union lets those honest recovery receipts seal instead of failing
        # validation and leaving the operation without any receipt.
        allowed = ((stage.BLOCKED_REASONS | BLOCKED_REASONS)
                   if state == "blocked"
                   else (stage.FAILED_REASONS | FAILED_REASONS))
    if reason not in allowed:
        raise ValueError("invalid-receipt-reason")
    return reason


def _stage_pins_match(observation, operation):
    """Every accredited stage pin cotejado against the operation.

    For a successful ``release.stage`` receipt the observation is
    the staging accreditation: release name and digest, SHA,
    correlation, composite (digest/version/bytes), BPR pins,
    migration-policy digest and executor-package digest must ALL
    equal the pins in ``operation["parameters"]`` (the receipt row's
    release name/digest are checked against the observation by
    :func:`validate`, so this binds the row by transitivity). The
    policy *string* is not an operation pin -- only its digest is;
    shape validity is ``stage.validate_accreditation``.
    """
    if type(observation) is not dict or type(operation) is not dict:
        return False
    params = operation.get("parameters")
    if type(params) is not dict:
        return False
    try:
        stage.validate_accreditation(observation)
    except Exception:
        return False
    sha, manifest_digest = params.get("sha"), params.get("manifest_digest")
    if not isinstance(sha, str) or not isinstance(manifest_digest, str):
        return False
    composite = observation.get("composite") or {}
    bpr = observation.get("bpr") or {}
    policy = observation.get("migration_policy") or {}
    int_pins = ("ci_run_id", "ci_run_attempt", "bpr_run_id",
                "bpr_run_attempt", "bpr_artifact_id", "composite_bytes")
    if any(type(params.get(name)) is not int for name in int_pins):
        return False
    expected = (
        observation.get("operation_id") == operation.get("operation_id"),
        observation.get("operation_id") == params.get("operation_id"),
        observation.get("correlation_id") == params.get("correlation_id"),
        observation.get("sha") == sha,
        observation.get("release_digest") == manifest_digest,
        observation.get("release_name") == sha + "-" + manifest_digest,
        composite.get("digest") == params.get("composite_digest"),
        composite.get("version_id") == params.get("composite_version"),
        composite.get("bytes") == params.get("composite_bytes"),
        bpr.get("ci_run_id") == params.get("ci_run_id"),
        bpr.get("ci_run_attempt") == params.get("ci_run_attempt"),
        bpr.get("run_id") == params.get("bpr_run_id"),
        bpr.get("run_attempt") == params.get("bpr_run_attempt"),
        bpr.get("artifact_id") == params.get("bpr_artifact_id"),
        bpr.get("artifact_sha256") == params.get("bpr_artifact_digest"),
        policy.get("sha256") == params.get("migration_policy_digest"),
        observation.get("executor_package_sha256")
        == params.get("executor_package_digest"),
    )
    return all(expected)


def _install_pins_match(observation, operation):
    """Every accredited install pin cotejado against the operation.

    The installation accreditation proves the release name/digest, SHA and
    correlation it consumed; each must equal the operation pins. The
    remaining stage pins are bound by the claim/approval parameter hash and
    are deliberately not copied into the observation as if install had
    re-verified them.
    """
    if type(observation) is not dict or type(operation) is not dict:
        return False
    params = operation.get("parameters")
    if type(params) is not dict:
        return False
    try:
        install.validate_accreditation(observation)
    except Exception:
        return False
    sha, manifest_digest = params.get("sha"), params.get("manifest_digest")
    if not isinstance(sha, str) or not isinstance(manifest_digest, str):
        return False
    return all((
        observation.get("operation_id") == operation.get("operation_id"),
        observation.get("operation_id") == params.get("operation_id"),
        observation.get("correlation_id") == params.get("correlation_id"),
        observation.get("sha") == sha,
        observation.get("release_digest") == manifest_digest,
        observation.get("release_name") == sha + "-" + manifest_digest,
    ))


def build(operation, claim, *, state, reason, started_at, completed_at,
          observation=None, release_name=None, release_digest=None):
    if (type(operation) is not dict or type(claim) is not dict
            or operation.get("operation_id") != claim.get("operation_id")
            or operation.get("nonce") != claim.get("nonce")
            or operation.get("sequence") != claim.get("sequence")
            or operation.get("host_epoch") != claim.get("host_epoch")
            or any(not isinstance(claim.get(key), str) for key in (
                "slot_version_id", "slot_sha256", "claim_version_id",
                "claim_sha256", "approval_version_id", "approval_sha256"))):
        raise ValueError("invalid-receipt-context")
    if state not in STATES:
        raise ValueError("invalid-receipt-state")
    kind = operation.get("type")
    if kind == catalog.OBSERVE:
        profile = operation["parameters"]["profile"]
        release_name = release_digest = None
    elif kind in (catalog.RELEASE_STAGE, catalog.RELEASE_INSTALL):
        profile = None
    else:
        raise ValueError("invalid-receipt-context")
    reason = _reason(state, reason, kind)
    started = _stamp(started_at, "started-at")
    completed = _stamp(completed_at, "completed-at")
    if envelope._stamp(started, "started-at") > envelope._stamp(completed, "completed-at"):
        raise ValueError("invalid-receipt-window")
    if state == "succeeded":
        if kind == catalog.OBSERVE:
            if type(observation) is not dict or observation.get("schema") != OBSERVATION_SCHEMA \
                    or observation.get("profile") != profile:
                raise ValueError("invalid-observation")
        else:
            if type(observation) is not dict:
                raise ValueError("invalid-observation")
            if kind == catalog.RELEASE_INSTALL:
                install.validate_accreditation(observation)
            else:
                stage.validate_accreditation(observation)
            if (observation.get("operation_id") != operation["operation_id"]
                    or observation.get("release_name") != release_name
                    or observation.get("release_digest") != release_digest):
                raise ValueError("invalid-observation")
            # Construction coteja EVERY accredited pin against the
            # operation parameters: a discrepant correlation (or any
            # other pin) never builds a successful stage/install receipt.
            matched = (_install_pins_match(observation, operation)
                       if kind == catalog.RELEASE_INSTALL
                       else _stage_pins_match(observation, operation))
            if not matched:
                raise ValueError("invalid-observation")
        raw = envelope.canonical(observation)
        if len(raw) > MAX_OBSERVATION_BYTES:
            raise ValueError("oversized-observation")
        observation_sha256 = envelope.digest(raw)
    else:
        if observation is not None or release_name is not None \
                or release_digest is not None:
            raise ValueError("unexpected-observation")
        observation_sha256 = None
    row = {
        "schema": SCHEMA,
        "operation_id": operation["operation_id"],
        "nonce": operation["nonce"],
        "host_id": operation["host_id"],
        "host_epoch": operation["host_epoch"],
        "sequence": operation["sequence"],
        "type": operation["type"],
        "profile": profile,
        "state": state,
        "reason": reason,
        "slot_version_id": claim["slot_version_id"],
        "slot_sha256": claim["slot_sha256"],
        "claim_version_id": claim["claim_version_id"],
        "claim_sha256": claim["claim_sha256"],
        "approval_version_id": claim["approval_version_id"],
        "approval_sha256": claim["approval_sha256"],
        "started_at": started,
        "completed_at": completed,
        "observation": observation,
        "observation_sha256": observation_sha256,
        "release_name": release_name,
        "release_digest": release_digest,
        "deployment_verified": False,
        "execution_authorized": False,
    }
    return validate(row)


def validate(row):
    if type(row) is not dict or set(row) != FIELDS or row.get("schema") != SCHEMA:
        raise ValueError("invalid-receipt")
    for key in ("operation_id", "nonce", "slot_sha256", "claim_sha256",
                "approval_sha256"):
        if not envelope._matches(row[key], envelope.HEX64):
            raise ValueError("invalid-receipt")
    if (not envelope._matches(row["host_id"], envelope.HOST_ID)
            or row["deployment_verified"] is not False
            or row["execution_authorized"] is not False):
        raise ValueError("invalid-receipt")
    envelope.positive(row["host_epoch"], "host-epoch")
    envelope.positive(row["sequence"], "sequence")
    envelope.opaque_version(row["slot_version_id"])
    envelope.opaque_version(row["claim_version_id"])
    envelope.opaque_version(row["approval_version_id"])
    if row["state"] not in STATES:
        raise ValueError("invalid-receipt")
    kind = row["type"]
    if kind == catalog.OBSERVE:
        if (row["profile"] not in catalog.IMPLEMENTED_OBSERVE_PROFILES
                or row["release_name"] is not None
                or row["release_digest"] is not None):
            raise ValueError("invalid-receipt")
    elif kind in (catalog.RELEASE_STAGE, catalog.RELEASE_INSTALL):
        if row["profile"] is not None:
            raise ValueError("invalid-receipt")
        if row["state"] == "succeeded":
            if (not isinstance(row["release_name"], str)
                    or not stage.RELEASE_NAME.fullmatch(row["release_name"])
                    or not envelope._matches(row["release_digest"], envelope.HEX64)
                    or not row["release_name"].endswith("-" + row["release_digest"])):
                raise ValueError("invalid-receipt")
        elif row["release_name"] is not None or row["release_digest"] is not None:
            raise ValueError("invalid-receipt")
    else:
        raise ValueError("invalid-receipt")
    _reason(row["state"], row["reason"], kind)
    _stamp(row["started_at"], "started-at")
    _stamp(row["completed_at"], "completed-at")
    if row["state"] == "succeeded":
        observation = row["observation"]
        if kind == catalog.OBSERVE:
            if type(observation) is not dict or observation.get("schema") != OBSERVATION_SCHEMA \
                    or observation.get("profile") != row["profile"]:
                raise ValueError("invalid-observation")
        else:
            if type(observation) is not dict:
                raise ValueError("invalid-observation")
            if kind == catalog.RELEASE_INSTALL:
                install.validate_accreditation(observation)
            else:
                stage.validate_accreditation(observation)
            if (observation.get("operation_id") != row["operation_id"]
                    or observation.get("release_name") != row["release_name"]
                    or observation.get("release_digest") != row["release_digest"]):
                raise ValueError("invalid-observation")
        raw = envelope.canonical(observation)
        if len(raw) > MAX_OBSERVATION_BYTES or envelope.digest(raw) != row["observation_sha256"]:
            raise ValueError("invalid-observation")
    elif row["observation"] is not None or row["observation_sha256"] is not None:
        raise ValueError("invalid-observation")
    return row


def matches_delivery(row, operation, *, slot_version_id=None,
                     slot_sha256=None, claim_version_id=None,
                     claim_sha256=None):
    """True only when ``row`` binds *this* delivery in full.

    A well-formed receipt for another slot version (or another
    nonce/epoch/sequence/type/profile/approval/claim under the same
    operation id) must never close this delivery as ``done``: every
    identity field the receipt carries is compared against the
    operation read from the slot, the delivery's slot version/digest
    and the durable claim version/digest when one is verifiable
    (``claim_*`` ``None`` means no claim evidence was available to
    cotejar -- the caller treats that as unverifiable, not a match).
    """
    if type(row) is not dict or type(operation) is not dict:
        return False
    try:
        if row.get("schema") != SCHEMA:
            return False
        expected = {
            "operation_id": operation.get("operation_id"),
            "nonce": operation.get("nonce"),
            "host_id": operation.get("host_id"),
            "host_epoch": operation.get("host_epoch"),
            "sequence": operation.get("sequence"),
            "type": operation.get("type"),
            "slot_version_id": slot_version_id,
            "slot_sha256": slot_sha256,
            "approval_version_id": operation["approval"]["version_id"],
            "approval_sha256": operation["approval"]["sha256"],
        }
    except (KeyError, TypeError):
        return False
    if any(row.get(key) != value for key, value in expected.items()):
        return False
    if row.get("type") == catalog.OBSERVE:
        profile = operation.get("parameters", {}).get("profile") \
            if type(operation.get("parameters")) is dict else None
        if row.get("profile") != profile:
            return False
    elif row.get("profile") is not None:
        return False
    elif row.get("type") == catalog.RELEASE_STAGE \
            and row.get("state") == "succeeded":
        # Reconciliation coteja the full accredited pin set (release
        # name/digest, SHA, correlation, composite, BPR, migration
        # policy digest, executor package) against this operation's
        # parameters -- a null profile alone never closes a stage
        # delivery. Discrepancy is a ReceiptInvalid outcome in the
        # runtime: quarantined by receipt identity, never done.
        observation = row.get("observation")
        if not _stage_pins_match(observation, operation):
            return False
        if type(observation) is dict and (
                row.get("release_name") != observation.get("release_name")
                or row.get("release_digest")
                != observation.get("release_digest")):
            return False
    elif row.get("type") == catalog.RELEASE_INSTALL \
            and row.get("state") == "succeeded":
        observation = row.get("observation")
        if not _install_pins_match(observation, operation):
            return False
        if type(observation) is dict and (
                row.get("release_name") != observation.get("release_name")
                or row.get("release_digest")
                != observation.get("release_digest")):
            return False
    if claim_version_id is not None or claim_sha256 is not None:
        if (row.get("claim_version_id") != claim_version_id
                or row.get("claim_sha256") != claim_sha256):
            return False
    return True


class _VerifiedReceipt(dict):
    """A receipt read or publish whose wire bytes were accredited by the store."""
    def __init__(self, record, raw, digest_field):
        super().__init__(record)
        self._evidence = (raw, record["version_id"], digest_field, frozenset(record),
                          record.get("state"))


def accredited(record, row):
    try:
        if type(record) is not _VerifiedReceipt:
            return False
        raw, version, digest_field, fields, state = record._evidence
        return (set(record) == fields and record.get("state") == state
                and envelope.opaque_version(record["version_id"]) == version
                and envelope.canonical(validate(row)) == raw
                and record[digest_field] == envelope.digest(raw)
                and ("row" not in record or envelope.canonical(record["row"]) == raw))
    except (AttributeError, KeyError, ValueError, TypeError):
        return False


class ReceiptStore:
    def __init__(self, client, host_id, *, bucket=slot.BUCKET, owner=slot.ACCOUNT):
        self.client = client
        self.host_id = host_id
        self.bucket = bucket
        self.owner = owner

    def publish(self, receipt):
        row = validate(receipt)
        raw = envelope.canonical(row)
        checksum = envelope.checksum(raw)
        try:
            result = self.client.put_object(
                Bucket=self.bucket, Key=slot.receipt_key(self.host_id, row["operation_id"]),
                Body=raw, ExpectedBucketOwner=self.owner,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum,
                IfNoneMatch="*")
        except Exception:
            existing = None
            try:
                existing = self.read(row["operation_id"])
            except ValueError:
                pass
            if existing is not None and existing["row"] == row:
                return _VerifiedReceipt(
                    {"state": "duplicate", "version_id": existing["version_id"],
                     "receipt_sha256": existing["sha256"]}, raw, "receipt_sha256")
            raise ReceiptReconciliationRequired("receipt-reconciliation-required") from None
        if (type(result) is not dict or result.get("ChecksumSHA256") != checksum
                or result.get("ServerSideEncryption") != "AES256"):
            raise ReceiptReconciliationRequired("receipt-reconciliation-required")
        try:
            version = envelope.opaque_version(result.get("VersionId"))
        except envelope.Invalid:
            raise ReceiptReconciliationRequired("receipt-reconciliation-required") from None
        return _VerifiedReceipt(
            {"state": "published", "version_id": version,
             "receipt_sha256": envelope.digest(raw)}, raw, "receipt_sha256")

    def read(self, operation_id):
        try:
            obj = self.client.get_object(
                Bucket=self.bucket, Key=slot.receipt_key(self.host_id, operation_id),
                ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
        except Exception as exc:
            # A definite not-found means "no receipt yet". A 403
            # AccessDenied on a client without ListBucket is the S3
            # shape of that same absence (no list permission to prove
            # the negative): it is returned as an explicit
            # absent-access-denied sentinel, distinct from both the
            # definite 404/None and from transport unavailability.
            # The runtime may only act on the sentinel after the
            # slot and pinned approval validate and the create-only
            # claim is confirmed (every receipt that will ever exist
            # is preceded by that indeleble claim); a timeout or any
            # other error here stays recoverable unavailability and
            # the caller must not proceed as if no receipt existed.
            response = getattr(exc, "response", None)
            code = None
            if type(response) is dict and type(response.get("Error")) is dict:
                code = response["Error"].get("Code")
            if code in ("NoSuchKey", "404"):
                return None
            if code in ("AccessDenied", "403"):
                return {"row": None, "version_id": None, "sha256": None,
                        "absent_access_denied": True}
            raise ReceiptUnavailable("receipt-read-unavailable") from None
        body = obj.get("Body")
        # Version/digest carried by a definitive-invalid error, so the
        # runtime quarantines exactly that receipt version.
        raw_version = obj.get("VersionId")
        version_id = raw_version if (
            isinstance(raw_version, str) and raw_version
            and raw_version != "null") else None
        try:
            size = obj.get("ContentLength")
            if (obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True
                    or type(size) is not int or not 0 < size <= envelope.MAX_BYTES):
                raise ReceiptInvalid("invalid-receipt-object",
                                     version_id=version_id)
            try:
                raw = slot._read_exact(obj)
            except slot._BodyTransportError:
                # Transport failure inside Body.read() itself
                # (timeout/reset): the object was never shown invalid.
                raise ReceiptUnavailable(
                    "receipt-read-unavailable") from None
            digest = envelope.digest(raw)
            if obj.get("ChecksumSHA256") != envelope.checksum(raw):
                raise ReceiptInvalid("invalid-receipt-object",
                                     version_id=version_id, sha256=digest)
            try:
                row = envelope.json_object(raw)
                row = validate(row)
                if envelope.canonical(row) != raw:
                    raise ValueError("noncanonical-receipt")
                version_id = envelope.opaque_version(obj.get("VersionId"))
            except ReceiptInvalid:
                raise
            except Exception:
                raise ReceiptInvalid(
                    "invalid-receipt-object", version_id=version_id,
                    sha256=digest) from None
            return _VerifiedReceipt({"row": row, "version_id": version_id,
                                     "sha256": digest}, raw, "sha256")
        finally:
            if body is not None:
                # A close() timeout must never mask the read result
                # above (valid row or pending outcome alike).
                try:
                    body.close()
                except Exception:
                    pass
