"""Durable production dispatch latch candidate, not connected to execution.

S3 conditional writes serialize control-plane claims across processes. The
existing host lock remains mandatory. No TTL, deletion, SSM or dispatch here.
Clients and stored reservations must originate from trusted backend adapters.
"""
import datetime as dt
import hashlib
import re
import secrets

import release_dual_approval as dual
import release_ledger as ledger
import release_receipt_transport as transport
import release_request_api as requests

KEY = "observability/releases/production/dispatch-latch.json"
HISTORY_PREFIX = "observability/releases/production/dispatch-history/"
CLOSEOUT_PREFIX = "observability/releases/production/dispatch-closeout/"
RECOVERY_PREFIX = CLOSEOUT_PREFIX + "recovery/"
HISTORY_SCHEMA = "bakata-control-dispatch-admission-v1"
HISTORY_SCHEMA_V2 = "bakata-control-dispatch-admission-v2"
HISTORY_FIELDS = frozenset(("schema", "claim", "request_version"))
HISTORY_FIELDS_V2 = HISTORY_FIELDS | {"preflight"}
# The pre-send baseline admitted with the history record. The schema name is
# the runner contract from scripts/bakata_ops_preflight.py; this module
# validates the observation with that same closed-schema parser (imported
# lazily so a runtime without scripts/ fails closed) plus size and self-digest.
PREFLIGHT_SCHEMA = "bakata-prod-staging-observation-v1"
PREFLIGHT_FIELDS = frozenset(("schema", "observation", "preflight_sha256"))
# The runner's compare() emits the observation under ``evidence``. Both
# closed envelopes carry the same canonical observation and digest; the latch
# accepts the producer shape instead of requiring a lossy re-wrap.
PREFLIGHT_EVIDENCE_FIELDS = frozenset(("evidence", "preflight_sha256"))
# Must equal scripts/bakata_ops_preflight.MAX_BYTES; a test enforces it.
PREFLIGHT_MAX_BYTES = 8192
CLOSEOUT_SCHEMA = "bakata-control-dispatch-closeout-v1"
FAILURE_CLOSEOUT_SCHEMA = "bakata-control-dispatch-closeout-failed-no-effect-v1"
FAILURE_OUTCOME = "failed-verified-no-effect"
# Third terminal outcome in the same create-only slot, for the one case
# where the pre-send baseline is irreconstructible. It proves failure of the
# attempt and insufficiency of the historical evidence only; it carries no
# receipt/success fields and no proven historical interval, never enters
# the success ledger and never by itself grants a successor.
EXTRA_CLOSEOUT_SCHEMA = (
    "bakata-control-dispatch-closeout-failed-insufficient-evidence-v1")
EXTRA_OUTCOME = "failed-insufficient-evidence"
EXTRA_ATTEMPT_STATUS = "FAILED"
EXTRA_EVIDENCE_STATUS = "INSUFFICIENT"
EXTRA_HISTORICAL_NO_EFFECT = "not-established"
SCHEMA = "bakata-control-prod-dispatch-latch-v1"
COMMAND = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ETAG = re.compile(r'"[0-9a-f]{32}"')
FIELDS = frozenset(("schema", "target", "correlation_id", "request_sha256",
                    "generation", "nonce", "run_id", "run_attempt", "phase",
                    "command_id", "updated_at", "execution_authorized"))
NEXT = {"reserved": {"send-intent", "cancelled-before-send"},
        "send-intent": {"command-recorded", "reconciliation-required"},
        "command-recorded": {"reconciliation-required"},
        "reconciliation-required": set(), "cancelled-before-send": set()}
CLOSEOUT_FIELDS = frozenset(("schema", "correlation_id", "generation", "command_id",
                             "receipt_version", "receipt_sha256", "admission_sha256",
                             "outcome", "closed_at", "execution_authorized"))
# Second terminal post-send outcome in the same create-only closeout slot.
# It never carries receipt or success fields, never unlocks by itself and is
# never projected into the success ledger. It preserves the failed generation
# as a historical version; only an exact pinned successor may pass reserve().
FAILURE_CLOSEOUT_FIELDS = frozenset((
    "schema", "outcome", "correlation_id", "generation", "command_id",
    "latch_version_id", "latch_etag", "latch_sha256",
    "manifest_key", "manifest_version_id", "manifest_sha256",
    "decision_sha256", "evidence_sha256", "ssm_status", "ssm_response_code",
    "verifier_id", "verifier_attestation", "owner_id", "owner_attestation",
    "exclusion_epoch", "interval_start", "interval_end", "failure_reason",
    "closed_at", "execution_authorized"))
EXTRA_CLOSEOUT_FIELDS = frozenset((
    "schema", "outcome", "attempt_status", "evidence_status",
    "historical_no_effect", "correlation_id", "generation", "command_id",
    "latch_version_id", "latch_etag", "latch_sha256",
    "manifest_key", "manifest_version_id", "manifest_sha256",
    "baseline_decision_sha256", "current_evidence_sha256",
    "current_decision_sha256", "ssm_status", "ssm_response_code",
    "verifier_id", "verifier_key_id", "verifier_fingerprint",
    "verifier_signature_b64", "owner_id", "owner_key_id",
    "owner_fingerprint", "owner_signature_b64",
    "exclusion_epoch", "t_corte", "failure_reason", "closed_at",
    "execution_authorized"))
EXTRA_SIGNATURE_FIELDS = ("verifier_signature_b64", "owner_signature_b64")
FAILURE_REASON = re.compile(r"[a-z0-9-]{1,40}")
# An attestation is a 64-hex binding to an external signature check. This
# module cannot verify a cryptographic signature (no keys are pinned here):
# the operator IAM/authentication adapter must do that before invoking it.
# Naming it an attestation avoids claiming more than the bytes prove.
ATTESTATION = re.compile(r"[0-9a-f]{64}")
RELEASE_SHA = re.compile(r"[0-9a-f]{40}")
MAX_RECOVERY_KEY = 512


class Blocked(RuntimeError):
    """Do not retry automatically or proceed to SSM on any latch error."""


def _hex(value):
    return requests._matches(value, requests.CID)


def generate_successor_nonce():
    """Mint a successor nonce with a CSPRNG on the dispatcher side.

    The extraordinary reservation is dual-signed over its canonical payload,
    so the nonce must be minted *before* signing and bound into that payload;
    minting a fresh nonce at CAS time (as the ordinary path does) would
    invalidate both signatures. The coordinator's
    ``prepare_extraordinary_reservation`` calls this generator, records a
    content-addressed mint blob in the dossier, and only then may the
    approvers sign. Approvers therefore sign the nonce but never choose it.
    """
    nonce = secrets.token_hex(32)
    if not _hex(nonce):
        raise Blocked("latch-invalid")
    return nonce


def _stamp(now):
    if not isinstance(now, dt.datetime) or now.tzinfo is None:
        raise Blocked("latch-invalid-clock")
    return now.astimezone(dt.timezone.utc).isoformat()


def _time_text(value):
    if isinstance(value, dt.datetime):
        return _stamp(value)
    if not isinstance(value, str):
        raise Blocked("latch-invalid-clock")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise Blocked("latch-invalid-clock") from None
    return _stamp(parsed)


def _validate(row):
    if (type(row) is not dict or set(row) != FIELDS
            or row.get("schema") != SCHEMA or row.get("target") != "production"
            or row.get("execution_authorized") is not False
            or not all(_hex(row.get(k)) for k in ("correlation_id", "request_sha256", "nonce"))
            or not all(requests._positive(row.get(k)) for k in ("generation", "run_id", "run_attempt"))
            or not isinstance(row.get("phase"), str) or row["phase"] not in NEXT):
        raise Blocked("latch-invalid")
    phase, command = row["phase"], row["command_id"]
    if ((phase == "command-recorded" and not requests._matches(command, COMMAND))
            or (phase in ("reserved", "send-intent", "cancelled-before-send") and command is not None)
            or (phase == "reconciliation-required" and command is not None
                and not requests._matches(command, COMMAND))):
        raise Blocked("latch-invalid")
    try:
        stamp = dt.datetime.fromisoformat(row["updated_at"])
        if _stamp(stamp) != row["updated_at"]:
            raise ValueError("noncanonical")
    except (TypeError, ValueError, OverflowError):
        raise Blocked("latch-invalid") from None
    return row


def _validate_closeout(row):
    if (type(row) is not dict or set(row) != CLOSEOUT_FIELDS
            or row.get("schema") != CLOSEOUT_SCHEMA
            or row.get("outcome") != "succeeded-verified"
            or row.get("execution_authorized") is not False
            or not _hex(row.get("correlation_id"))
            or not _hex(row.get("receipt_sha256"))
            or not _hex(row.get("admission_sha256"))
            or not requests._positive(row.get("generation"))
            or not requests._matches(row.get("command_id"), COMMAND)):
        raise Blocked("closeout-invalid")
    _version(row.get("receipt_version"))
    try:
        stamp = dt.datetime.fromisoformat(row["closed_at"])
        if _stamp(stamp) != row["closed_at"]:
            raise ValueError("noncanonical")
    except (TypeError, ValueError, OverflowError):
        raise Blocked("closeout-invalid") from None
    return row


def _version(value):
    if (not isinstance(value, str) or not 0 < len(value) <= 1024 or value == "null"
            or any(not 33 <= ord(c) <= 126 for c in value)):
        raise Blocked("latch-version-unverified")
    return value


def _observed_stamp(observation):
    if type(observation) is not dict:
        raise Blocked("preflight-invalid")
    try:
        return dt.datetime.fromisoformat(_time_text(observation.get("observed_at")))
    except Exception:
        raise Blocked("preflight-invalid") from None


def _canonical_time(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
        if _stamp(stamp) != value:
            raise ValueError("noncanonical")
        return stamp
    except (TypeError, ValueError, OverflowError):
        raise Blocked("closeout-invalid") from None


def _recovery_key(value, correlation_id):
    if (not isinstance(value, str) or not 0 < len(value) <= MAX_RECOVERY_KEY
            or not value.startswith(RECOVERY_PREFIX + correlation_id + "/")
            or ".." in value.split("/") or any(not 33 <= ord(c) <= 126 for c in value)):
        raise Blocked("closeout-invalid")
    return value


def _validate_failure_closeout(row):
    """Second terminal outcome: verified absence of effect, never a success.

    Closed schema with no receipt/success fields. It binds the exact failed
    latch version by VersionId, ETag and row digest, the append-only dossier
    manifest by version and digest, the release-verified-no-effect decision
    and its evidence digest, the terminal SSM state and two distinct human
    identities with attestations. A reader that only knows the success
    schema rejects it by schema.
    """
    if (type(row) is not dict or set(row) != FAILURE_CLOSEOUT_FIELDS
            or row.get("schema") != FAILURE_CLOSEOUT_SCHEMA
            or row.get("outcome") != FAILURE_OUTCOME
            or row.get("execution_authorized") is not False
            or not _hex(row.get("correlation_id"))
            or not _hex(row.get("latch_sha256"))
            or not _hex(row.get("manifest_sha256"))
            or not _hex(row.get("decision_sha256"))
            or not _hex(row.get("evidence_sha256"))
            or row.get("ssm_status") != "failed"
            or type(row.get("ssm_response_code")) is not int
            or row.get("ssm_response_code") != 2
            or not requests._positive(row.get("generation"))
            or not requests._positive(row.get("exclusion_epoch"))
            or not requests._matches(row.get("command_id"), COMMAND)
            or not requests._matches(row.get("latch_etag"), ETAG)
            or not requests._matches(row.get("verifier_id"), requests.SUB)
            or not requests._matches(row.get("owner_id"), requests.SUB)
            or row.get("verifier_id") == row.get("owner_id")
            or not requests._matches(row.get("verifier_attestation"), ATTESTATION)
            or not requests._matches(row.get("owner_attestation"), ATTESTATION)
            or not requests._matches(row.get("failure_reason"), FAILURE_REASON)):
        raise Blocked("closeout-invalid")
    _version(row.get("latch_version_id"))
    _version(row.get("manifest_version_id"))
    _recovery_key(row.get("manifest_key"), row["correlation_id"])
    started = _canonical_time(row.get("interval_start"))
    ended = _canonical_time(row.get("interval_end"))
    closed = _canonical_time(row.get("closed_at"))
    if not started <= ended <= closed:
        raise Blocked("closeout-invalid")
    return row


def _signature_shape(value):
    import base64
    if (not isinstance(value, str) or requests._matches(value, ATTESTATION)):
        raise Blocked("closeout-invalid")
    try:
        decoded = base64.b64decode(value, validate=True)
    except Exception:
        raise Blocked("closeout-invalid") from None
    if len(decoded) != 64 or base64.b64encode(decoded).decode() != value:
        raise Blocked("closeout-invalid")
    return value


def _validate_extraordinary_closeout(row):
    """Third outcome: failed attempt, insufficient historical evidence.

    Closed schema with no receipt/success fields and no proven interval.
    Signatures are shape-checked here; cryptographic verification against
    keys pinned outside the dossier happens in
    ``closeout_failed_insufficient_evidence`` and in the coordinator, never
    through an opaque 64-hex attestation.
    """
    if (type(row) is not dict or set(row) != EXTRA_CLOSEOUT_FIELDS
            or row.get("schema") != EXTRA_CLOSEOUT_SCHEMA
            or row.get("outcome") != EXTRA_OUTCOME
            or row.get("attempt_status") != EXTRA_ATTEMPT_STATUS
            or row.get("evidence_status") != EXTRA_EVIDENCE_STATUS
            or row.get("historical_no_effect") != EXTRA_HISTORICAL_NO_EFFECT
            or row.get("execution_authorized") is not False
            or not _hex(row.get("correlation_id"))
            or not _hex(row.get("latch_sha256"))
            or not _hex(row.get("manifest_sha256"))
            or not _hex(row.get("baseline_decision_sha256"))
            or not _hex(row.get("current_evidence_sha256"))
            or not _hex(row.get("current_decision_sha256"))
            or row.get("ssm_status") != "failed"
            or type(row.get("ssm_response_code")) is not int
            or row.get("ssm_response_code") != 2
            or row.get("generation") != 15
            or not requests._positive(row.get("exclusion_epoch"))
            or not requests._matches(row.get("command_id"), COMMAND)
            or not requests._matches(row.get("latch_etag"), ETAG)
            or not requests._matches(row.get("verifier_id"), requests.SUB)
            or not requests._matches(row.get("owner_id"), requests.SUB)
            or row.get("verifier_id") == row.get("owner_id")
            or not requests._matches(row.get("verifier_key_id"), dual.KEY_ID)
            or not requests._matches(row.get("owner_key_id"), dual.KEY_ID)
            or not _hex(row.get("verifier_fingerprint"))
            or not _hex(row.get("owner_fingerprint"))
            or row.get("verifier_fingerprint") == row.get("owner_fingerprint")
            or not requests._matches(row.get("failure_reason"), FAILURE_REASON)):
        raise Blocked("closeout-invalid")
    _signature_shape(row.get("verifier_signature_b64"))
    _signature_shape(row.get("owner_signature_b64"))
    _version(row.get("latch_version_id"))
    _version(row.get("manifest_version_id"))
    _recovery_key(row.get("manifest_key"), row["correlation_id"])
    expected_key = (RECOVERY_PREFIX + row["correlation_id"] + "/manifests/"
                    + row["manifest_sha256"] + ".json")
    if row["manifest_key"] != expected_key:
        raise Blocked("closeout-invalid")
    corte = _canonical_time(row.get("t_corte"))
    closed = _canonical_time(row.get("closed_at"))
    if corte > closed:
        raise Blocked("closeout-invalid")
    return row


def extraordinary_closeout_payload(row):
    """Canonical payload both signers sign: the row minus its signatures."""
    if type(row) is not dict:
        raise Blocked("closeout-invalid")
    return {key: value for key, value in row.items()
            if key not in EXTRA_SIGNATURE_FIELDS}


def _validate_preflight(preflight, *, sha=None, now=None, updated_at=None):
    """Baseline admission through the runner's own closed observation schema.

    Both closed envelopes are admitted: the legacy ``{"schema",
    "observation", "preflight_sha256"}`` (whose schema pin is enforced) and
    the producer's ``{"evidence", "preflight_sha256"}`` from
    ``bakata_ops_preflight.compare()``. Either way the observation itself is
    re-validated below with the runner's closed-schema parser, plus the
    size bound and the self-digest.
    """
    if type(preflight) is not dict:
        raise Blocked("preflight-invalid")
    if set(preflight) == PREFLIGHT_FIELDS:
        if preflight.get("schema") != PREFLIGHT_SCHEMA:
            raise Blocked("preflight-invalid")
        observation = preflight.get("observation")
    elif set(preflight) == PREFLIGHT_EVIDENCE_FIELDS:
        observation = preflight.get("evidence")
    else:
        raise Blocked("preflight-invalid")
    if not _hex(preflight.get("preflight_sha256")):
        raise Blocked("preflight-invalid")
    if (type(observation) is not dict
            or observation.get("schema") != PREFLIGHT_SCHEMA
            or observation.get("state") != "observed"
            or not requests._matches(observation.get("sha"), RELEASE_SHA)
            or (sha is not None and observation.get("sha") != sha)):
        raise Blocked("preflight-invalid")
    try:
        import bakata_ops_preflight as staging
        if staging.SCHEMA != PREFLIGHT_SCHEMA:
            raise ValueError("schema")
        staging._validate_observed(observation)
    except Exception:
        # Missing runtime, incompatible schema or any malformed field: the
        # minimal observation a caller could hand-write is never enough.
        raise Blocked("preflight-invalid") from None
    raw = requests._canonical(observation)
    if (len(raw) > PREFLIGHT_MAX_BYTES
            or hashlib.sha256(raw).hexdigest() != preflight["preflight_sha256"]):
        raise Blocked("preflight-invalid")
    if now is not None or updated_at is not None:
        # Admission-time freshness only (historical reads pass neither):
        # the capture must be 0..600 s before ``now`` and must precede the
        # latch row being admitted. Both bounds fail closed together.
        if now is None or updated_at is None:
            raise Blocked("preflight-invalid")
        observed = _observed_stamp(observation)
        try:
            current = dt.datetime.fromisoformat(_time_text(now))
            updated = dt.datetime.fromisoformat(_time_text(updated_at))
        except Exception:
            raise Blocked("preflight-invalid") from None
        if not 0 <= (current - observed).total_seconds() <= 600 or observed > updated:
            raise Blocked("preflight-invalid")
    return preflight


def _validate_history(record):
    """Accept v1 and the baseline-bearing v2; reject anything else."""
    if type(record) is not dict:
        raise Blocked("history-invalid")
    schema = record.get("schema")
    if schema == HISTORY_SCHEMA:
        if set(record) != HISTORY_FIELDS:
            raise Blocked("history-invalid")
    elif schema == HISTORY_SCHEMA_V2:
        if set(record) != HISTORY_FIELDS_V2:
            raise Blocked("history-invalid")
        _validate_preflight(record.get("preflight"))
    else:
        raise Blocked("history-invalid")
    _validate(record.get("claim"))
    _version(record.get("request_version"))
    return record


PULL_INTENT_SCHEMA = "bakata-sandbox-pull-install-intent-v1"
PULL_INTENT_FIELDS = frozenset(("schema", "reserved", "stage", "advance_at",
                                "grant", "signed_approval"))


def _pull_intent_key(correlation_id):
    if not _hex(correlation_id):
        raise Blocked("invalid-correlation-id")
    return "dispatch/pull-install-intents/" + correlation_id + ".json"


def _validate_pull_intent(row):
    if type(row) is not dict or set(row) != PULL_INTENT_FIELDS \
            or row["schema"] != PULL_INTENT_SCHEMA:
        raise Blocked("sandbox-install-intent-invalid")
    reserved, stage = row["reserved"], row["stage"]
    if (type(reserved) is not dict or set(reserved) != {"version_id", "etag"}
            or not requests._matches(reserved["etag"], ETAG)
            or type(stage) is not dict or set(stage) != {"version_id", "sha256"}
            or not _hex(stage["sha256"])
            or type(row["grant"]) is not dict or type(row["signed_approval"]) is not dict):
        raise Blocked("sandbox-install-intent-invalid")
    _version(reserved["version_id"])
    _version(stage["version_id"])
    _canonical_time(row["advance_at"])
    return row


def require_current_version_pair(client, *, bucket, owner, key, current, prior,
                                 first_generation=False):
    """Verify an adjacent current/prior pair for an exact, versioned key."""
    found = client.list_object_versions(
        Bucket=bucket, Prefix=key, MaxKeys=2, ExpectedBucketOwner=owner)
    versions = found.get("Versions")
    truncated = found.get("IsTruncated")
    if (type(truncated) is not bool or (first_generation and truncated)
            or found.get("Prefix") != key or type(versions) is not list or len(versions) != 2
            or any(found.get(name, []) != [] for name in ("DeleteMarkers", "CommonPrefixes"))
            or (not truncated and (found.get("NextKeyMarker") or found.get("NextVersionIdMarker")))):
        raise ValueError("version-history-unverified")
    for listed, pin, latest in zip(versions, (current, prior), (True, False)):
        if (listed.get("Key") != key or listed.get("VersionId") != pin["version_id"]
                or listed.get("IsLatest") is not latest
                or ("etag" in pin and listed.get("ETag") != pin["etag"])):
            raise ValueError("version-history-unverified")


class DispatchLatch:
    def __init__(self, client, *, bucket=requests.BUCKET, owner=requests.ACCOUNT):
        self.client = client
        self.bucket = bucket
        self.owner = owner

    def _production_storage(self):
        return (self.bucket, self.owner) == (requests.BUCKET, requests.ACCOUNT)

    def _require_production_closeout(self):
        if not self._production_storage():
            raise Blocked("sandbox-closeout-forbidden")

    def _prove_absence(self):
        # No broad ListBucket permission. The trusted dispatcher may list
        # versions only under the exact latch-key prefix. A tombstone, any
        # object (including a suffix key), truncation or uncertainty blocks.
        return self._prove_key_absence(KEY, "latch-absence-unverified")

    def _prove_key_absence(self, key, reason):
        try:
            result = self.client.list_object_versions(
                Bucket=self.bucket, Prefix=key, MaxKeys=1,
                ExpectedBucketOwner=self.owner)
            if (type(result) is not dict or result.get("IsTruncated") is not False
                    or result.get("Prefix") != key
                    or any(type(result.get(k, [])) is not list or result.get(k)
                           for k in ("Versions", "DeleteMarkers", "CommonPrefixes"))
                    or result.get("NextKeyMarker") or result.get("NextVersionIdMarker")):
                raise ValueError("absence-unverified")
        except Exception:
            raise Blocked(reason) from None
        return None

    def _require_sandbox_intent_storage(self):
        if self.bucket == requests.BUCKET:
            raise Blocked("resume-requires-sandbox-install")

    def prove_sandbox_install_unclaimed(self, key):
        """A claim (even unreadable or tombstoned) is not ours to reconcile."""
        self._require_sandbox_intent_storage()
        try:
            result = self.client.get_object(
                Bucket=self.bucket, Key=key, ExpectedBucketOwner=self.owner)
        except Exception as exc:
            if requests._error_code(exc) in ("NoSuchKey", "AccessDenied"):
                return self._prove_key_absence(key, "sandbox-install-claim-unverified")
            raise Blocked("sandbox-install-claim-unverified") from None
        body = result.get("Body") if type(result) is dict else None
        if body is not None:
            body.close()
        raise Blocked("sandbox-install-already-claimed")

    def read_sandbox_pull_intent(self, correlation_id):
        self._require_sandbox_intent_storage()
        key = _pull_intent_key(correlation_id)
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key,
                      ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            version = _version(obj.get("VersionId"))
            if (type(size) is not int or not 0 < size <= requests.MAX_BYTES
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True):
                raise ValueError
            raw = body.read(requests.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise ValueError
            row = _validate_pull_intent(requests._json(raw))
            if requests._canonical(row) != raw:
                raise ValueError
            return {"row": row, "version_id": version}
        except Exception as exc:
            if body is None and requests._error_code(exc) in ("NoSuchKey", "AccessDenied"):
                return self._prove_key_absence(key, "sandbox-install-intent-read-unverified")
            raise Blocked("sandbox-install-intent-read-unverified") from None
        finally:
            if body is not None:
                body.close()

    def create_sandbox_pull_intent(self, correlation_id, row):
        """One create-only write; any uncertain result stops this invocation."""
        self._require_sandbox_intent_storage()
        key = _pull_intent_key(correlation_id)
        raw = requests._canonical(_validate_pull_intent(row))
        checksum = requests._checksum(raw)
        try:
            obj = self.client.put_object(Bucket=self.bucket, Key=key, Body=raw,
                      ExpectedBucketOwner=self.owner, ContentType="application/json",
                      ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
                      ChecksumSHA256=checksum, IfNoneMatch="*")
            version = _version(obj.get("VersionId"))
            if (obj.get("ChecksumSHA256") != checksum
                    or obj.get("ServerSideEncryption") != "AES256"):
                raise ValueError
        except Exception:
            raise Blocked("sandbox-install-intent-write-unverified") from None
        return {"row": row, "version_id": version}

    def verify_sandbox_pull_successor(self, current, intent):
        """Verify the exact direct successor of the frozen first reservation."""
        self._require_sandbox_intent_storage()
        try:
            pin = intent["reserved"]
            prior = self.inspect_version(pin["version_id"])
            expected = dict(prior["row"], phase="send-intent",
                            updated_at=intent["advance_at"], command_id=None)
            if (prior["etag"] != pin["etag"] or prior["row"]["phase"] != "reserved"
                    or prior["row"]["generation"] != 1 or expected != current["row"]
                    or _canonical_time(intent["advance_at"])
                    < _canonical_time(prior["row"]["updated_at"])):
                raise ValueError
            # A re-created send-intent with identical bytes is not the original
            # successor. The first-generation key must contain only these two
            # versions, in order, without a deletion or any ambiguous history.
            require_current_version_pair(
                self.client, bucket=self.bucket, owner=self.owner, key=KEY,
                current=current, prior=prior, first_generation=True)
        except Exception:
            raise Blocked("sandbox-install-latch-lineage-unverified") from None

    def _prove_closeout_absence(self, correlation_id):
        self._require_production_closeout()
        # Mirror _prove_absence for the exact closeout key. The closeout
        # role has no broad ListBucket permission and S3 may answer GetObject
        # on a missing key with 403, so absence requires this scoped listing.
        key = self._closeout_key(correlation_id)
        try:
            result = self.client.list_object_versions(
                Bucket=self.bucket, Prefix=key, MaxKeys=1,
                ExpectedBucketOwner=self.owner)
            if (type(result) is not dict or result.get("IsTruncated") is not False
                    or result.get("Prefix") != key
                    or any(type(result.get(k, [])) is not list or result.get(k)
                           for k in ("Versions", "DeleteMarkers", "CommonPrefixes"))
                    or result.get("NextKeyMarker") or result.get("NextVersionIdMarker")):
                raise ValueError("closeout-absence-unverified")
        except Exception:
            raise Blocked("closeout-unverified") from None
        return None

    def _read_latch(self, version_id=None):
        body = None
        try:
            request = {"Bucket": self.bucket, "Key": KEY,
                       "ExpectedBucketOwner": self.owner,
                       "ChecksumMode": "ENABLED"}
            if version_id is not None:
                request["VersionId"] = _version(version_id)
            obj = self.client.get_object(**request)
            body = obj["Body"]
            size = obj.get("ContentLength")
            etag = obj.get("ETag")
            version = _version(obj.get("VersionId"))
            if version_id is not None and version != _version(version_id):
                raise Blocked("latch-invalid")
            if (type(size) is not int or not 0 < size <= requests.MAX_BYTES
                    or not requests._matches(etag, ETAG)
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True):
                raise Blocked("latch-invalid")
            raw = body.read(requests.MAX_BYTES+1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise Blocked("latch-invalid")
            row = _validate(requests._json(raw))
            if requests._canonical(row) != raw:
                raise Blocked("latch-invalid")
            return {"row": row, "etag": etag, "version_id": version}
        except Exception as exc:
            # NoSuchKey or AccessDenied alone never establishes absence.
            # An explicit complete empty version listing is also required.
            # A pinned-version read never falls back to absence.
            if (version_id is None and body is None
                    and requests._error_code(exc) in ("NoSuchKey", "AccessDenied")):
                return self._prove_absence()
            raise Blocked("latch-read-unverified") from None
        finally:
            if body is not None:
                body.close()

    def inspect(self):
        """Current latch claim; ``version_id`` is whatever S3 serves now."""
        return self._read_latch()

    def inspect_version(self, version_id):
        """Pinned latch claim read by exact ``VersionId`` (no fallback)."""
        return self._read_latch(version_id=_version(version_id))

    def current_matches_version(self, version_id):
        """True iff the current read and the pinned-version read agree.

        Callers must compare row, ETag and VersionId themselves; this helper
        only proves both reads succeeded and returned identical claims.
        """
        pinned = self.inspect_version(version_id)
        current = self.inspect()
        if current != pinned or current.get("version_id") != _version(version_id):
            raise Blocked("latch-version-mismatch")
        return current

    def _write(self, row, previous):
        raw = requests._canonical(_validate(row))
        checksum = requests._checksum(raw)
        condition = {"IfNoneMatch": "*"} if previous is None else {"IfMatch": previous["etag"]}
        try:
            obj = self.client.put_object(Bucket=self.bucket, Key=KEY, Body=raw,
                      ExpectedBucketOwner=self.owner, ContentType="application/json",
                      ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
                      ChecksumSHA256=checksum, **condition)
            version = _version(obj.get("VersionId"))
            etag = obj.get("ETag")
            if (obj.get("ChecksumSHA256") != checksum
                    or obj.get("ServerSideEncryption") != "AES256"
                    or not requests._matches(etag, ETAG)
                    or (previous is not None and (etag == previous["etag"]
                        or version == previous["version_id"]))):
                raise Blocked("latch-write-unverified")
        except Exception:
            # Conflict, timeout and lost response all block this caller. Never
            # infer that it owns the claim, even if a later read matches.
            raise Blocked("latch-reconciliation-required") from None
        return {"row": row, "etag": etag, "version_id": version}

    def read_reservation(self, correlation_id, *, version_id, request_sha256):
        """Read only an independently pinned immutable intake object."""
        if not _hex(correlation_id) or not _hex(request_sha256):
            raise Blocked("invalid-reservation-pin")
        version = _version(version_id)
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket,
                        Key=requests.PREFIX+correlation_id+".json", VersionId=version,
                        ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= requests.MAX_BYTES):
                raise ValueError("invalid-object")
            raw = body.read(requests.MAX_BYTES+1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)
                    or hashlib.sha256(raw).hexdigest() != request_sha256):
                raise ValueError("invalid-object")
            row = requests._validate_stored(requests._json(raw), correlation_id)
            if requests._canonical(row) != raw:
                raise ValueError("invalid-object")
            return row
        except Exception:
            raise Blocked("reservation-pin-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _admit_once(self, row, request_version, preflight=None, sha=None, now=None):
        """Consume this correlation permanently before attempting target CAS.

        A crash after admission but before the target write burns the request.
        Reconciliation is required; neither an exact replay nor a newer run
        may acquire the target on the basis of an ambiguous admission.

        When a live preflight was performed, its canonical observation is
        admitted in the same create-only object (schema v2) before the latch
        CAS. Readers accept v1 and v2; a reader that only knows v1 rejects v2
        by schema, never by interpreting its fields.
        """
        record = {"schema": HISTORY_SCHEMA, "claim": _validate(row),
                  "request_version": _version(request_version)}
        if preflight is not None:
            record = {"schema": HISTORY_SCHEMA_V2, "claim": record["claim"],
                      "request_version": record["request_version"],
                      "preflight": _validate_preflight(
                          preflight, sha=sha, now=now,
                          updated_at=record["claim"]["updated_at"])}
        raw = requests._canonical(record)
        checksum = requests._checksum(raw)
        try:
            result = self.client.put_object(Bucket=self.bucket,
                         Key=HISTORY_PREFIX+row["correlation_id"]+".json",
                         Body=raw, ExpectedBucketOwner=self.owner,
                         ContentType="application/json", ServerSideEncryption="AES256",
                         ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum,
                         IfNoneMatch="*")
            _version(result.get("VersionId"))
            if (result.get("ChecksumSHA256") != checksum
                    or result.get("ServerSideEncryption") != "AES256"):
                raise ValueError("invalid-admission")
        except Exception as exc:
            if requests._error_code(exc) == "PreconditionFailed":
                raise Blocked("request-already-seen") from None
            raise Blocked("admission-reconciliation-required") from None
        return {"version_id": result["VersionId"], "sha256": hashlib.sha256(raw).hexdigest()}

    def read_history(self, correlation_id, *, version_id, sha256):
        """Read one pinned admission (v1 or v2); never the current version."""
        if not _hex(correlation_id) or not _hex(sha256):
            raise Blocked("invalid-reservation-pin")
        version = _version(version_id)
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket,
                        Key=HISTORY_PREFIX+correlation_id+".json", VersionId=version,
                         ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= requests.MAX_BYTES):
                raise ValueError("invalid-object")
            raw = body.read(requests.MAX_BYTES+1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)
                    or hashlib.sha256(raw).hexdigest() != sha256):
                raise ValueError("invalid-object")
            record = _validate_history(requests._json(raw))
            if requests._canonical(record) != raw:
                raise ValueError("invalid-object")
            return record
        except Exception:
            raise Blocked("history-pin-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _closeout_key(self, correlation_id):
        return CLOSEOUT_PREFIX + correlation_id + ".json"

    def read_closeout(self, correlation_id):
        self._require_production_closeout()
        """Read the evidence-backed closeout for one consumed generation."""
        if not _hex(correlation_id):
            raise Blocked("closeout-invalid")
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket,
                        Key=self._closeout_key(correlation_id),
                         ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= requests.MAX_BYTES):
                raise Blocked("closeout-invalid")
            raw = body.read(requests.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)):
                raise Blocked("closeout-invalid")
            parsed = requests._json(raw)
            # Discriminate only by schema. The success reader stays exactly
            # v1; a legacy reader rejects both failure schemas as invalid.
            if type(parsed) is dict and parsed.get("schema") == FAILURE_CLOSEOUT_SCHEMA:
                row = _validate_failure_closeout(parsed)
            elif type(parsed) is dict and parsed.get("schema") == EXTRA_CLOSEOUT_SCHEMA:
                row = _validate_extraordinary_closeout(parsed)
            else:
                row = _validate_closeout(parsed)
            if requests._canonical(row) != raw:
                raise Blocked("closeout-invalid")
            return dict(row, version_id=_version(obj.get("VersionId")))
        except Exception as exc:
            if body is None:
                return self._prove_closeout_absence(correlation_id)
            raise Blocked("closeout-unverified") from None
        finally:
            if body is not None:
                body.close()

    def closeout(self, claim, *, expected, receipt_version, receipt_sha256,
                 started_at, now):
        """Admit the exact pinned receipt, then record its closeout.

        ``expected`` is the independently authenticated PROD_BINDING. The
        receipt pins are verified against the stored object; both persisted
        digests are derived here. No deployment is authorized by this method.
        """
        self._require_production_closeout()
        if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
            raise Blocked("invalid-claim")
        row = _validate(claim["row"])
        current = self.inspect()
        if current != claim:
            raise Blocked("stale-claim")
        if (row["phase"] not in ("command-recorded", "reconciliation-required")
                or not requests._matches(row["command_id"], COMMAND)):
            raise Blocked("invalid-closeout-phase")
        if (type(expected) is not dict or set(expected) != ledger.PROD_BINDING
                or expected.get("target") != "production"
                or expected.get("correlation_id") != row["correlation_id"]
                or expected.get("command_id") != row["command_id"]
                or expected.get("run_id") != row["run_id"]
                or expected.get("run_attempt") != row["run_attempt"]):
            raise Blocked("expected-binding-mismatch")
        now_text = _stamp(now)
        started_text = _time_text(started_at)
        try:
            matched = transport.read(self.client, expected, version_id=receipt_version,
                                     receipt_sha256=receipt_sha256,
                                     started_at=started_text, now=now_text)
        except Exception:
            raise Blocked("receipt-unverified") from None
        if (matched.get("contract_matched") is not True
                or matched.get("deployment_verified") is not False):
            raise Blocked("receipt-unverified")
        result = {"schema": CLOSEOUT_SCHEMA, "correlation_id": row["correlation_id"],
                  "generation": row["generation"], "command_id": row["command_id"],
                  "receipt_version": matched["version_id"],
                  "receipt_sha256": matched["raw_sha256"],
                  "admission_sha256": matched["receipt_sha256"],
                  "outcome": "succeeded-verified", "closed_at": now_text,
                  "execution_authorized": False}
        _validate_closeout(result)
        existing = self.read_closeout(row["correlation_id"])
        if existing is not None:
            if existing.get("schema") != CLOSEOUT_SCHEMA:
                # The one create-only closeout slot already holds the other
                # terminal outcome; success and failure never coexist.
                raise Blocked("closeout-conflict")
            if any(existing[key] != result[key] for key in CLOSEOUT_FIELDS - {"closed_at"}):
                raise Blocked("closeout-conflict")
            return existing
        raw = requests._canonical(result)
        checksum = requests._checksum(raw)
        try:
            written = self.client.put_object(
                Bucket=self.bucket, Key=self._closeout_key(row["correlation_id"]),
                Body=raw, ExpectedBucketOwner=self.owner,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum, IfNoneMatch="*")
            version = _version(written.get("VersionId"))
            if (written.get("ChecksumSHA256") != checksum
                    or written.get("ServerSideEncryption") != "AES256"):
                raise ValueError("invalid-closeout")
        except Exception:
            raise Blocked("closeout-reconciliation-required") from None
        return dict(result, version_id=version)

    def _baseline_observed_at(self, correlation_id, host):
        """Capture instant of the pinned baseline admission; fail closed."""
        try:
            record = self.read_history(
                correlation_id,
                version_id=host["baseline_admission_version_id"],
                sha256=host["baseline_admission_sha256"])
            preflight = record.get("preflight") if type(record) is dict else None
            observation = None
            if type(preflight) is dict:
                observation = preflight.get("observation")
                if observation is None:
                    observation = preflight.get("evidence")
            return _observed_stamp(observation)
        except Exception:
            raise Blocked("closeout-invalid") from None

    def _read_manifest_pin(self, manifest_key, manifest_version_id, manifest_sha256,
                           *, correlation_id, epoch):
        """Verify the exact pinned dossier manifest content before closing."""
        import release_recovery as recovery
        version = _version(manifest_version_id)
        if not _hex(manifest_sha256):
            raise Blocked("closeout-invalid")
        manifest = _recovery_key(manifest_key, correlation_id)
        # Any other key under the dossier prefix (claim, event, evidence)
        # is not the manifest slot this closeout binds.
        if manifest != recovery.manifest_key(correlation_id):
            raise Blocked("closeout-invalid")
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=manifest,
                        VersionId=version, ExpectedBucketOwner=self.owner,
                        ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= requests.MAX_BYTES):
                raise ValueError("invalid-manifest")
            raw = body.read(requests.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)
                    or hashlib.sha256(raw).hexdigest() != manifest_sha256):
                raise ValueError("invalid-manifest")
            parsed = recovery.validate_manifest(requests._json(raw))
            if (recovery._raw(parsed) != raw
                    or parsed["correlation_id"] != correlation_id
                    or parsed["epoch"] != epoch):
                raise ValueError("invalid-manifest")
            return parsed
        except Blocked:
            raise
        except Exception:
            raise Blocked("recovery-manifest-unverified") from None
        finally:
            if body is not None:
                body.close()

    def closeout_failed_no_effect(self, claim, *, manifest_key, manifest_version_id,
                                  manifest_sha256, decision, evidence,
                                  verifier_id, verifier_attestation,
                                  owner_id, owner_attestation, exclusion_epoch,
                                  interval_start, interval_end, failure_reason, now):
        """Record the second terminal outcome in the shared create-only slot.

        This never rewrites the latch row, never carries a success receipt and
        never authorizes execution. The exact claim must still be current, so
        the row digest/VersionId/ETag bound here are the ones a successor CAS
        must later match. The decision must be the exact
        ``release-verified-no-effect`` evaluation of the supplied evidence,
        the SSM invocation must be terminal (never active/success), and the
        dossier manifest is parsed and bound to this correlation and epoch.
        The proven interval must also start at or before the pinned baseline
        admission's capture instant, so the window cannot begin after the
        baseline it claims to compare against. An identical rerun returns
        the stored closeout; any divergence or a success closeout in the
        slot is a conflict.
        """
        self._require_production_closeout()
        import release_recovery as recovery
        if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
            raise Blocked("invalid-claim")
        row = _validate(claim["row"])
        current = self.inspect()
        if current != claim:
            raise Blocked("stale-claim")
        if (row["phase"] not in ("command-recorded", "reconciliation-required")
                or not requests._matches(row["command_id"], COMMAND)):
            raise Blocked("invalid-closeout-phase")
        if (not requests._matches(verifier_id, requests.SUB)
                or not requests._matches(owner_id, requests.SUB)
                or verifier_id == owner_id
                or not requests._matches(verifier_attestation, ATTESTATION)
                or not requests._matches(owner_attestation, ATTESTATION)
                or not requests._positive(exclusion_epoch)
                or not requests._matches(failure_reason, FAILURE_REASON)):
            raise Blocked("closeout-invalid")
        try:
            evidence = recovery._validate_evidence(evidence)
            decision = recovery.validate_decision(decision)
        except (ValueError, TypeError, KeyError):
            raise Blocked("closeout-invalid") from None
        evaluated = recovery.evaluate(evidence)
        if (decision != evaluated
                or decision["decision"] != "release-verified-no-effect"):
            raise Blocked("closeout-invalid")
        if decision["evidence_sha256"] != hashlib.sha256(
                requests._canonical(evidence)).hexdigest():
            raise Blocked("closeout-invalid")
        latch_evidence = evidence["latch"]
        if (latch_evidence["generation"] != row["generation"]
                or latch_evidence["correlation_id"] != row["correlation_id"]
                or latch_evidence["command_id"] != row["command_id"]
                or latch_evidence["phase"] != row["phase"]
                or latch_evidence["etag_pinned"] is not True
                or latch_evidence["generation_current"] is not True
                or latch_evidence["clock_regressed"] is not False):
            raise Blocked("closeout-invalid")
        if (evidence["host"]["receipt_present"] is not False
                or evidence["host"]["closeout_present"] is not False
                or evidence["authorization"] != "approved"):
            raise Blocked("closeout-invalid")
        ssm_state = evidence["ssm"]
        if ssm_state["status"] != "failed" or ssm_state["response_code"] != 2:
            raise Blocked("closeout-invalid")
        raw_reason = str(failure_reason)
        manifest = _recovery_key(manifest_key, row["correlation_id"])
        now_text = _stamp(now)
        started_text = _time_text(interval_start)
        ended_text = _time_text(interval_end)
        started_stamp = dt.datetime.fromisoformat(started_text)
        observed_stamp = self._baseline_observed_at(
            row["correlation_id"], evidence["host"])
        if not (started_stamp <= observed_stamp
                and started_stamp
                <= dt.datetime.fromisoformat(row["updated_at"])
                <= dt.datetime.fromisoformat(ended_text)
                <= dt.datetime.fromisoformat(now_text)):
            raise Blocked("closeout-invalid")
        existing = self.read_closeout(row["correlation_id"])
        result = {"schema": FAILURE_CLOSEOUT_SCHEMA, "outcome": FAILURE_OUTCOME,
                  "correlation_id": row["correlation_id"],
                  "generation": row["generation"], "command_id": row["command_id"],
                  "latch_version_id": claim["version_id"], "latch_etag": claim["etag"],
                  "latch_sha256": hashlib.sha256(
                      requests._canonical(row)).hexdigest(),
                  "manifest_key": manifest, "manifest_version_id":
                      _version(manifest_version_id),
                  "manifest_sha256": manifest_sha256,
                  "decision_sha256": hashlib.sha256(
                      requests._canonical(decision)).hexdigest(),
                  "evidence_sha256": decision["evidence_sha256"],
                  "ssm_status": ssm_state["status"],
                  "ssm_response_code": ssm_state["response_code"],
                  "verifier_id": verifier_id,
                  "verifier_attestation": verifier_attestation,
                  "owner_id": owner_id, "owner_attestation": owner_attestation,
                  "exclusion_epoch": exclusion_epoch,
                  "interval_start": started_text, "interval_end": ended_text,
                  "failure_reason": raw_reason, "closed_at": now_text,
                  "execution_authorized": False}
        _validate_failure_closeout(result)
        # Validate the pinned manifest on every call, including an identical
        # rerun, before trusting an existing closeout.
        self._read_manifest_pin(manifest, manifest_version_id, manifest_sha256,
                                correlation_id=row["correlation_id"],
                                epoch=exclusion_epoch)
        if existing is not None:
            if existing.get("schema") != FAILURE_CLOSEOUT_SCHEMA:
                raise Blocked("closeout-conflict")
            if any(existing[key] != result[key]
                   for key in FAILURE_CLOSEOUT_FIELDS - {"closed_at"}):
                raise Blocked("closeout-conflict")
            return existing
        raw = requests._canonical(result)
        checksum = requests._checksum(raw)
        try:
            written = self.client.put_object(
                Bucket=self.bucket, Key=self._closeout_key(row["correlation_id"]),
                Body=raw, ExpectedBucketOwner=self.owner,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum, IfNoneMatch="*")
            version = _version(written.get("VersionId"))
            if (written.get("ChecksumSHA256") != checksum
                    or written.get("ServerSideEncryption") != "AES256"):
                raise ValueError("invalid-closeout")
        except Exception:
            raise Blocked("closeout-reconciliation-required") from None
        return dict(result, version_id=version)

    def _read_extraordinary_manifest_pin(self, manifest_key, manifest_version,
                                         manifest_sha256, *,
                                         correlation_id, epoch):
        """Verify a pinned content-addressed cut manifest (never manifest.json)."""
        import release_recovery as recovery
        version = _version(manifest_version)
        if not _hex(manifest_sha256):
            raise Blocked("closeout-invalid")
        manifest = _recovery_key(manifest_key, correlation_id)
        if manifest != recovery.extra_manifest_key(correlation_id,
                                                   manifest_sha256):
            raise Blocked("closeout-invalid")
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=manifest,
                        VersionId=version, ExpectedBucketOwner=self.owner,
                        ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            if (obj.get("VersionId") != version or obj.get("DeleteMarker") is True
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or type(size) is not int or not 0 < size <= requests.MAX_BYTES):
                raise ValueError("invalid-manifest")
            raw = body.read(requests.MAX_BYTES + 1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != requests._checksum(raw)
                    or hashlib.sha256(raw).hexdigest() != manifest_sha256):
                raise ValueError("invalid-manifest")
            parsed = recovery.validate_extraordinary_manifest(requests._json(raw))
            if (recovery._raw(parsed) != raw or parsed["kind"] != "cut"
                    or parsed["correlation_id"] != correlation_id
                    or parsed["epoch"] != epoch):
                raise ValueError("invalid-manifest")
            return parsed
        except Blocked:
            raise
        except Exception:
            raise Blocked("recovery-manifest-unverified") from None
        finally:
            if body is not None:
                body.close()

    def closeout_failed_insufficient_evidence(
            self, claim, *, manifest_key, manifest_version_id, manifest_sha256,
            baseline_decision, current_evidence, current_decision,
            verifier_approval, owner_approval, approval_verifier=None,
            pinned_keys=None, expected_owner_id=None, exclusion_epoch,
            t_corte, failure_reason, now):
        """Record the third terminal outcome in the shared create-only slot.

        Only for the exact Gen15 ``command-recorded`` claim. The baseline
        decision must pin this latch and conclude irreconstructible; the
        current evidence must evaluate to ``current-state-verified`` over
        the same digest and share ``t_corte``; the cut manifest is read
        pinned by version/digest. Owner and verifier approvals are real
        Ed25519 records verified against keys pinned outside the dossier
        (``pinned_keys`` / injectable ``approval_verifier``); opaque hex
        attestations, one signer, or two signatures of one person/key all
        block. This never rewrites the latch, never enters the success
        ledger and never by itself grants a successor.

        BAJO-3 (chosen branch, documented): the coordinator path requires
        both ``c15_ref`` pins null at verify time (C15 does not exist yet).
        If a direct call arrives with non-null pins anyway, this method
        requires the exact closeout key and the SHA-256 of the canonical
        closeout result being written (or already stored, sans
        ``version_id``) to match ``c15_ref.sha256`` before any PUT; the
        ``version_id`` pin is deliberately not checked before the PUT
        because S3 assigns it at write time.
        """
        self._require_production_closeout()
        import release_recovery as recovery
        if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
            raise Blocked("invalid-claim")
        row = _validate(claim["row"])
        current = self.inspect()
        if current != claim:
            raise Blocked("stale-claim")
        if (row["generation"] != 15 or row["phase"] != "command-recorded"
                or not requests._matches(row["command_id"], COMMAND)):
            raise Blocked("invalid-closeout-phase")
        if (not requests._positive(exclusion_epoch)
                or not requests._matches(failure_reason, FAILURE_REASON)
                or pinned_keys is None
                or (expected_owner_id is not None
                    and not requests._matches(expected_owner_id,
                                              requests.SUB))):
            raise Blocked("closeout-invalid")
        try:
            baseline = recovery.validate_baseline_decision_v2(baseline_decision)
            evidence = recovery._validate_current_evidence(current_evidence)
            decision = recovery.validate_current_decision(current_decision)
        except (ValueError, TypeError, KeyError):
            raise Blocked("closeout-invalid") from None
        if decision != recovery.evaluate_current_state(evidence) \
                or decision["decision"] != "current-state-verified":
            raise Blocked("closeout-invalid")
        if (baseline["correlation_id"] != row["correlation_id"]
                or baseline["generation"] != row["generation"]
                or baseline["latch_version_id"] != claim["version_id"]
                or baseline["latch_etag"] != claim["etag"]
                or baseline["latch_sha256"] != hashlib.sha256(
                    requests._canonical(row)).hexdigest()
                or evidence["latch"]["generation"] != row["generation"]
                or evidence["latch"]["correlation_id"] != row["correlation_id"]
                or evidence["latch"]["command_id"] != row["command_id"]
                or evidence["latch"]["phase"] != row["phase"]
                or evidence["latch"]["etag_pinned"] is not True
                or evidence["latch"]["generation_current"] is not True
                or evidence["latch"]["clock_regressed"] is not False
                or evidence["receipt_absence"]["present"] is not False
                or evidence["closeout_absence"]["present"] is not False
                or evidence["time_anchors"]["latch_updated_at"]
                != row["updated_at"]
                or evidence["time_anchors"]["send_command_at"]
                != baseline["send_command_at"]):
            raise Blocked("closeout-invalid")
        now_text = _stamp(now)
        corte_text = _time_text(t_corte)
        if evidence["t_corte"] != corte_text:
            raise Blocked("closeout-invalid")
        if not (dt.datetime.fromisoformat(row["updated_at"])
                <= dt.datetime.fromisoformat(corte_text)
                <= dt.datetime.fromisoformat(now_text)):
            raise Blocked("closeout-invalid")
        manifest = _recovery_key(manifest_key, row["correlation_id"])
        result = {"schema": EXTRA_CLOSEOUT_SCHEMA, "outcome": EXTRA_OUTCOME,
                  "attempt_status": EXTRA_ATTEMPT_STATUS,
                  "evidence_status": EXTRA_EVIDENCE_STATUS,
                  "historical_no_effect": EXTRA_HISTORICAL_NO_EFFECT,
                  "correlation_id": row["correlation_id"],
                  "generation": row["generation"],
                  "command_id": row["command_id"],
                  "latch_version_id": claim["version_id"],
                  "latch_etag": claim["etag"],
                  "latch_sha256": hashlib.sha256(
                      requests._canonical(row)).hexdigest(),
                  "manifest_key": manifest,
                  "manifest_version_id": _version(manifest_version_id),
                  "manifest_sha256": manifest_sha256,
                  "baseline_decision_sha256": hashlib.sha256(
                      requests._canonical(baseline)).hexdigest(),
                  "current_evidence_sha256": decision["evidence_sha256"],
                  "current_decision_sha256": hashlib.sha256(
                      requests._canonical(decision)).hexdigest(),
                  "ssm_status": evidence["ssm"]["status"],
                  "ssm_response_code": evidence["ssm"]["response_code"],
                  # Identity/key fields are bound into the signed payload;
                  # they are copied from the approval records themselves.
                  "verifier_id": verifier_approval.get("signer_id")
                  if type(verifier_approval) is dict else None,
                  "verifier_key_id": verifier_approval.get("key_id")
                  if type(verifier_approval) is dict else None,
                  "verifier_fingerprint": verifier_approval.get("fingerprint")
                  if type(verifier_approval) is dict else None,
                  "verifier_signature_b64": "",
                  "owner_id": owner_approval.get("signer_id")
                  if type(owner_approval) is dict else None,
                  "owner_key_id": owner_approval.get("key_id")
                  if type(owner_approval) is dict else None,
                  "owner_fingerprint": owner_approval.get("fingerprint")
                  if type(owner_approval) is dict else None,
                  "owner_signature_b64": "",
                  "exclusion_epoch": exclusion_epoch,
                  "t_corte": corte_text, "failure_reason": failure_reason,
                  "closed_at": now_text, "execution_authorized": False}
        try:
            owner_checked, verifier_checked = dual.verify_dual(
                owner_approval, verifier_approval,
                expected_payload_sha256=dual.payload_sha256(
                    extraordinary_closeout_payload(result)),
                owner_purpose=dual.PURPOSE_CLOSEOUT_OWNER,
                verifier_purpose=dual.PURPOSE_CLOSEOUT_VERIFIER,
                pinned_keys=pinned_keys, verifier=approval_verifier,
                now=now_text)
        except dual.ApprovalBlocked:
            raise Blocked("closeout-invalid") from None
        if verifier_checked["signer_id"] != baseline["verifier"]["subject"]:
            raise Blocked("closeout-invalid")
        if baseline["owner_decision"]["subject"] != owner_checked["signer_id"]:
            raise Blocked("closeout-invalid")
        try:
            recovery.verify_baseline_decision_signature(
                baseline, pinned_keys=pinned_keys,
                verifier=approval_verifier, now=now_text)
        except Exception:
            raise Blocked("closeout-invalid") from None
        # The signing owner must be the owner identity bound into the
        # recovery claim authorization, never an arbitrary pinned owner key.
        if (expected_owner_id is not None
                and owner_checked["signer_id"] != expected_owner_id):
            raise Blocked("closeout-invalid")
        for checked in (owner_checked, verifier_checked):
            if not (dt.datetime.fromisoformat(corte_text)
                    <= dt.datetime.fromisoformat(checked["signed_at"])
                    <= dt.datetime.fromisoformat(now_text)):
                raise Blocked("closeout-invalid")
        result.update({
            "verifier_id": verifier_checked["signer_id"],
            "verifier_key_id": verifier_checked["key_id"],
            "verifier_fingerprint": verifier_checked["fingerprint"],
            "verifier_signature_b64": verifier_checked["signature_b64"],
            "owner_id": owner_checked["signer_id"],
            "owner_key_id": owner_checked["key_id"],
            "owner_fingerprint": owner_checked["fingerprint"],
            "owner_signature_b64": owner_checked["signature_b64"]})
        _validate_extraordinary_closeout(result)
        self._read_extraordinary_manifest_pin(
            manifest, manifest_version_id, manifest_sha256,
            correlation_id=row["correlation_id"], epoch=exclusion_epoch)
        existing = self.read_closeout(row["correlation_id"])
        # BAJO-3: non-null c15_ref pins (direct calls only; the coordinator
        # path pins both null at verify) must name this exact closeout slot
        # and the canonical result digest -- checked before any write, and
        # against the stored row on the idempotent path. version_id is not
        # checked here: S3 assigns it at PUT time.
        c15_ref = baseline["owner_decision"]["c15_ref"]
        if existing is not None:
            if existing.get("schema") != EXTRA_CLOSEOUT_SCHEMA:
                raise Blocked("closeout-conflict")
            if any(existing[key] != result[key]
                   for key in EXTRA_CLOSEOUT_FIELDS - {"closed_at"}):
                raise Blocked("closeout-conflict")
            if c15_ref.get("sha256") is not None and (
                    c15_ref.get("key") != self._closeout_key(
                        row["correlation_id"])
                    or c15_ref.get("sha256") != hashlib.sha256(
                        requests._canonical(
                            {key: value for key, value in existing.items()
                             if key != "version_id"})).hexdigest()):
                raise Blocked("closeout-invalid")
            return existing
        if c15_ref.get("sha256") is not None and (
                c15_ref.get("key") != self._closeout_key(row["correlation_id"])
                or c15_ref.get("sha256") != hashlib.sha256(
                    requests._canonical(result)).hexdigest()):
            raise Blocked("closeout-invalid")
        raw = requests._canonical(result)
        checksum = requests._checksum(raw)
        try:
            written = self.client.put_object(
                Bucket=self.bucket, Key=self._closeout_key(row["correlation_id"]),
                Body=raw, ExpectedBucketOwner=self.owner,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum,
                IfNoneMatch="*")
            version = _version(written.get("VersionId"))
            if (written.get("ChecksumSHA256") != checksum
                    or written.get("ServerSideEncryption") != "AES256"):
                raise ValueError("invalid-closeout")
        except Exception:
            raise Blocked("closeout-reconciliation-required") from None
        return dict(result, version_id=version)

    def reserve(self, correlation_id, *, version_id, request_sha256,
                run_id, run_attempt, now, preflight=None,
                recovery_pin=None, recovery_dossier=None,
                extraordinary_reservation=None, extraordinary_dossier=None,
                extraordinary_approval_verifier=None,
                extraordinary_pinned_keys=None):
        # No caller-supplied reservation bytes or latest-version substitution.
        if not all(requests._positive(x) for x in (run_id, run_attempt)):
            raise Blocked("invalid-run")
        extraordinary = (extraordinary_reservation is not None
                         or extraordinary_dossier is not None
                         or extraordinary_approval_verifier is not None
                         or extraordinary_pinned_keys is not None)
        if not self._production_storage() and (
                extraordinary or recovery_pin is not None or recovery_dossier is not None):
            raise Blocked("sandbox-recovery-forbidden")
        if extraordinary and (recovery_pin is not None
                              or recovery_dossier is not None):
            raise Blocked("target-held")
        if extraordinary and (extraordinary_reservation is None
                              or extraordinary_dossier is None
                              or extraordinary_pinned_keys is None):
            raise Blocked("target-held")
        reservation = self.read_reservation(correlation_id, version_id=version_id,
                                            request_sha256=request_sha256)
        previous = self.inspect()
        if not self._production_storage() and previous is not None:
            raise Blocked("target-held")
        recovering = recovery_pin is not None or recovery_dossier is not None
        if recovering and (previous is None or previous["row"]["phase"] not in (
                "command-recorded", "reconciliation-required")):
            raise Blocked("target-held")
        if extraordinary and (previous is None
                              or previous["row"]["phase"] != "command-recorded"
                              or previous["row"]["generation"] != 15):
            raise Blocked("target-held")
        extra_contract = None
        extra_coordinator = None
        if previous is not None:
            old = previous["row"]
            if old["phase"] != "cancelled-before-send":
                closed = self.read_closeout(old["correlation_id"])
                if (closed is None or closed["generation"] != old["generation"]
                        or closed["command_id"] != old["command_id"]):
                    raise Blocked("target-held")
                if closed.get("schema") == FAILURE_CLOSEOUT_SCHEMA:
                    if extraordinary:
                        raise Blocked("target-held")
                    # The failed attempt stays preserved as a historical
                    # version. Succession is allowed only from the exact
                    # predecessor that the committed recovery decision binds.
                    if old["phase"] not in ("command-recorded",
                                            "reconciliation-required"):
                        raise Blocked("target-held")
                    if (closed["latch_version_id"] != previous["version_id"]
                            or closed["latch_etag"] != previous["etag"]
                            or closed["latch_sha256"] != hashlib.sha256(
                                requests._canonical(old)).hexdigest()):
                        raise Blocked("target-held")
                    if recovery_pin is None or recovery_dossier is None:
                        raise Blocked("target-held")
                    if preflight is None:
                        raise Blocked("preflight-required")
                    from release_recovery_coordinator import RecoveryCoordinator
                    coordinator = RecoveryCoordinator(store=self, dossier=recovery_dossier)
                    coordinator.require_successor(recovery_pin, predecessor=previous, closeout=closed)
                elif closed.get("schema") == EXTRA_CLOSEOUT_SCHEMA:
                    # Third rule, only for this exact L15: terminal failure,
                    # a decided irreconstructible baseline, complete current
                    # reconciliation (verified by the coordinator chain) and
                    # dual Ed25519 approval of this one successor. The
                    # ordinary recovery pin is never an alternative here.
                    if not extraordinary:
                        raise Blocked("target-held")
                    if (old["generation"] != 15
                            or old["phase"] != "command-recorded"
                            or run_attempt != 1
                            or closed["latch_version_id"] != previous["version_id"]
                            or closed["latch_etag"] != previous["etag"]
                            or closed["latch_sha256"] != hashlib.sha256(
                                requests._canonical(old)).hexdigest()):
                        raise Blocked("target-held")
                    if preflight is None:
                        raise Blocked("preflight-required")
                    if (type(extraordinary_reservation) is not dict
                            or set(extraordinary_reservation) != {
                                "case_pin", "reservation_pin"}):
                        raise Blocked("target-held")
                    from release_recovery_coordinator import RecoveryCoordinator
                    extra_coordinator = RecoveryCoordinator(
                        store=self, dossier=extraordinary_dossier,
                        approval_verifier=extraordinary_approval_verifier,
                        pinned_keys=extraordinary_pinned_keys)
                    extra_contract = extra_coordinator.require_extraordinary_successor(
                        extraordinary_reservation["case_pin"],
                        predecessor=previous, closeout=closed,
                        reservation_pin=extraordinary_reservation["reservation_pin"],
                        successor_correlation_id=correlation_id,
                        run_id=run_id, run_attempt=run_attempt,
                        intake_version_id=version_id,
                        intake_request_sha256=request_sha256,
                        preflight=preflight, now=now)
                elif recovering or extraordinary:
                    raise Blocked("target-held")
            if (old["correlation_id"] == reservation["correlation_id"]
                    or old["run_id"] == run_id):
                raise Blocked("request-already-seen")
        if extraordinary and extra_contract is None:
            raise Blocked("target-held")
        # Extraordinary nonce: minted dispatcher-side by
        # ``generate_successor_nonce`` *before* dual signing and recorded in
        # the dossier mint blob (see the coordinator), so the signed
        # reservation payload already binds it. It is deliberately not
        # re-minted here: that would break both signatures. Non-reuse
        # against the predecessor row is enforced below.
        row = {"schema": SCHEMA, "target": "production",
               "correlation_id": reservation["correlation_id"],
               "request_sha256": hashlib.sha256(requests._canonical(reservation)).hexdigest(),
               "generation": 1 if previous is None else previous["row"]["generation"]+1,
               "nonce": (extra_contract["successor_nonce"] if extraordinary
                         else secrets.token_hex(32)),
               "run_id": run_id, "run_attempt": run_attempt,
               "phase": "reserved", "command_id": None, "updated_at": _stamp(now),
               "execution_authorized": False}
        _validate(row)
        if extraordinary and (row["generation"] != 16
                              or row["nonce"] == previous["row"]["nonce"]):
            raise Blocked("target-held")
        # Persist the one-time admission (v2 with preflight) before any
        # target CAS, then consume the extraordinary grant in the dossier
        # chain, and only then perform the single If-Match CAS on the exact
        # current L15 ETag. No If-None-Match is ever used on the latch here,
        # no stale ETag is refreshed and a lost CAS response never retries.
        admission = self._admit_once(row, version_id, preflight=preflight,
                                     sha=reservation["sha"], now=now)
        if extraordinary:
            extra_coordinator.consume_extraordinary_reservation(
                extraordinary_reservation["case_pin"],
                reservation_pin=extraordinary_reservation["reservation_pin"],
                admission_version_id=admission["version_id"],
                admission_sha256=admission["sha256"],
                successor_correlation_id=correlation_id, now=now)
        return self._write(row, previous)

    def advance(self, claim, phase, *, now, command_id=None):
        """Rehearsal transitions only. Record intent before future external send.

        Cancellation is legal only before intent, by the current claim holder.
        After intent there is intentionally no unlock path in this increment.
        """
        if not self._production_storage() and phase == "reconciliation-required":
            raise Blocked("sandbox-recovery-forbidden")
        if type(claim) is not dict or set(claim) != {"row", "etag", "version_id"}:
            raise Blocked("invalid-claim")
        row = _validate(claim["row"])
        current = self.inspect()
        if current != claim:
            raise Blocked("stale-claim")
        if not isinstance(phase, str) or phase not in NEXT[row["phase"]]:
            raise Blocked("invalid-latch-transition")
        if phase == "command-recorded":
            if not requests._matches(command_id, COMMAND):
                raise Blocked("invalid-command")
        elif command_id is not None:
            raise Blocked("unexpected-command")
        stamp = _stamp(now)
        if dt.datetime.fromisoformat(stamp) < dt.datetime.fromisoformat(row["updated_at"]):
            raise Blocked("latch-clock-regressed")
        return self._write(dict(row, phase=phase, updated_at=stamp,
                          command_id=command_id if phase == "command-recorded"
                          else row["command_id"]), current)
