"""Durable production dispatch latch candidate, not connected to execution.

S3 conditional writes serialize control-plane claims across processes. The
existing host lock remains mandatory. No TTL, deletion, SSM or dispatch here.
Clients and stored reservations must originate from trusted backend adapters.
"""
import datetime as dt
import hashlib
import re
import secrets

import release_ledger as ledger
import release_receipt_transport as transport
import release_request_api as requests

KEY = "observability/releases/production/dispatch-latch.json"
HISTORY_PREFIX = "observability/releases/production/dispatch-history/"
CLOSEOUT_PREFIX = "observability/releases/production/dispatch-closeout/"
HISTORY_SCHEMA = "bakata-control-dispatch-admission-v1"
CLOSEOUT_SCHEMA = "bakata-control-dispatch-closeout-v1"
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


class Blocked(RuntimeError):
    """Do not retry automatically or proceed to SSM on any latch error."""


def _hex(value):
    return requests._matches(value, requests.CID)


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


class DispatchLatch:
    def __init__(self, client):
        self.client = client

    def _prove_absence(self):
        # No broad ListBucket permission. The trusted dispatcher may list
        # versions only under the exact latch-key prefix. A tombstone, any
        # object (including a suffix key), truncation or uncertainty blocks.
        try:
            result = self.client.list_object_versions(
                Bucket=requests.BUCKET, Prefix=KEY, MaxKeys=1,
                ExpectedBucketOwner=requests.ACCOUNT)
            if (type(result) is not dict or result.get("IsTruncated") is not False
                    or result.get("Prefix") != KEY
                    or any(type(result.get(k, [])) is not list or result.get(k)
                           for k in ("Versions", "DeleteMarkers", "CommonPrefixes"))
                    or result.get("NextKeyMarker") or result.get("NextVersionIdMarker")):
                raise ValueError("absence-unverified")
        except Exception:
            raise Blocked("latch-absence-unverified") from None
        return None

    def _prove_closeout_absence(self, correlation_id):
        # Mirror _prove_absence for the exact closeout key. The closeout
        # role has no broad ListBucket permission and S3 may answer GetObject
        # on a missing key with 403, so absence requires this scoped listing.
        key = self._closeout_key(correlation_id)
        try:
            result = self.client.list_object_versions(
                Bucket=requests.BUCKET, Prefix=key, MaxKeys=1,
                ExpectedBucketOwner=requests.ACCOUNT)
            if (type(result) is not dict or result.get("IsTruncated") is not False
                    or result.get("Prefix") != key
                    or any(type(result.get(k, [])) is not list or result.get(k)
                           for k in ("Versions", "DeleteMarkers", "CommonPrefixes"))
                    or result.get("NextKeyMarker") or result.get("NextVersionIdMarker")):
                raise ValueError("closeout-absence-unverified")
        except Exception:
            raise Blocked("closeout-unverified") from None
        return None

    def inspect(self):
        body = None
        try:
            obj = self.client.get_object(Bucket=requests.BUCKET, Key=KEY,
                         ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            etag = obj.get("ETag")
            version = _version(obj.get("VersionId"))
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
            if body is None and requests._error_code(exc) in ("NoSuchKey", "AccessDenied"):
                return self._prove_absence()
            raise Blocked("latch-read-unverified") from None
        finally:
            if body is not None:
                body.close()

    def _write(self, row, previous):
        raw = requests._canonical(_validate(row))
        checksum = requests._checksum(raw)
        condition = {"IfNoneMatch": "*"} if previous is None else {"IfMatch": previous["etag"]}
        try:
            obj = self.client.put_object(Bucket=requests.BUCKET, Key=KEY, Body=raw,
                      ExpectedBucketOwner=requests.ACCOUNT, ContentType="application/json",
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
            obj = self.client.get_object(Bucket=requests.BUCKET,
                        Key=requests.PREFIX+correlation_id+".json", VersionId=version,
                        ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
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

    def _admit_once(self, row, request_version):
        """Consume this correlation permanently before attempting target CAS.

        A crash after admission but before the target write burns the request.
        Reconciliation is required; neither an exact replay nor a newer run
        may acquire the target on the basis of an ambiguous admission.
        """
        record = {"schema": HISTORY_SCHEMA, "claim": _validate(row),
                  "request_version": _version(request_version)}
        raw = requests._canonical(record)
        checksum = requests._checksum(raw)
        try:
            result = self.client.put_object(Bucket=requests.BUCKET,
                         Key=HISTORY_PREFIX+row["correlation_id"]+".json",
                         Body=raw, ExpectedBucketOwner=requests.ACCOUNT,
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

    def _closeout_key(self, correlation_id):
        return CLOSEOUT_PREFIX + correlation_id + ".json"

    def read_closeout(self, correlation_id):
        """Read the evidence-backed closeout for one consumed generation."""
        if not _hex(correlation_id):
            raise Blocked("closeout-invalid")
        body = None
        try:
            obj = self.client.get_object(Bucket=requests.BUCKET,
                        Key=self._closeout_key(correlation_id),
                        ExpectedBucketOwner=requests.ACCOUNT, ChecksumMode="ENABLED")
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
            row = _validate_closeout(requests._json(raw))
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
            if any(existing[key] != result[key] for key in CLOSEOUT_FIELDS - {"closed_at"}):
                raise Blocked("closeout-conflict")
            return existing
        raw = requests._canonical(result)
        checksum = requests._checksum(raw)
        try:
            written = self.client.put_object(
                Bucket=requests.BUCKET, Key=self._closeout_key(row["correlation_id"]),
                Body=raw, ExpectedBucketOwner=requests.ACCOUNT,
                ContentType="application/json", ServerSideEncryption="AES256",
                ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum, IfNoneMatch="*")
            version = _version(written.get("VersionId"))
            if (written.get("ChecksumSHA256") != checksum
                    or written.get("ServerSideEncryption") != "AES256"):
                raise ValueError("invalid-closeout")
        except Exception:
            raise Blocked("closeout-reconciliation-required") from None
        return dict(result, version_id=version)

    def reserve(self, correlation_id, *, version_id, request_sha256,
                run_id, run_attempt, now):
        # No caller-supplied reservation bytes or latest-version substitution.
        if not all(requests._positive(x) for x in (run_id, run_attempt)):
            raise Blocked("invalid-run")
        reservation = self.read_reservation(correlation_id, version_id=version_id,
                                            request_sha256=request_sha256)
        previous = self.inspect()
        if previous is not None:
            old = previous["row"]
            if old["phase"] != "cancelled-before-send":
                closed = self.read_closeout(old["correlation_id"])
                if (closed is None or closed["generation"] != old["generation"]
                        or closed["command_id"] != old["command_id"]):
                    raise Blocked("target-held")
            if (old["correlation_id"] == reservation["correlation_id"]
                    or old["run_id"] == run_id):
                raise Blocked("request-already-seen")
        row = {"schema": SCHEMA, "target": "production",
               "correlation_id": reservation["correlation_id"],
               "request_sha256": hashlib.sha256(requests._canonical(reservation)).hexdigest(),
               "generation": 1 if previous is None else previous["row"]["generation"]+1,
               "nonce": secrets.token_hex(32), "run_id": run_id, "run_attempt": run_attempt,
               "phase": "reserved", "command_id": None, "updated_at": _stamp(now),
               "execution_authorized": False}
        # Persist the one-time admission before the target CAS. Both writes
        # are independently conditional; a loser cannot claim the target.
        self._admit_once(row, version_id)
        return self._write(row, previous)

    def advance(self, claim, phase, *, now, command_id=None):
        """Rehearsal transitions only. Record intent before future external send.

        Cancellation is legal only before intent, by the current claim holder.
        After intent there is intentionally no unlock path in this increment.
        """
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
