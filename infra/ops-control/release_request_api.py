"""BCO-06: authenticated request API candidate; deliberately not routed.

The gateway must validate JWTs before invoking this handler. The read-only
GitHub client and request-only storage client must be separately provisioned
and injected by a trusted adapter, never supplied by an HTTP request.
No dispatch, runtime access or authority to release is implemented here.
"""
import base64
import datetime as dt
import hashlib
import json
import re

import release_center as center

ACCOUNT = "765761474007"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PREFIX = "observability/releases/production/requests/"
GROUP = "bakata-control-operators"
READER_GROUP = "bakata-control-readers"
WRITER_ROLE = "BakataControlReleaseRequestIntake"
SCOPE = "bakata-control/release-request"
PREPARE = "POST /api/releases/prepare"
CREATE = "POST /api/releases/requests"
READ = "GET /api/releases/requests/{correlation_id}"
MAX_BYTES = 8192
CID = re.compile(r"[a-f0-9]{64}")
SUB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PINS = ("sha", "target", "ci_run", "ci_attempt", "publisher_run",
        "publisher_attempt", "artifact_id", "github_digest")
SCHEMA = "bakata-control-request-reservation-v1"


class Conflict(ValueError):
    pass


class Unavailable(ValueError):
    pass


def _matches(value, regex):
    return isinstance(value, str) and regex.fullmatch(value) is not None


def _positive(value):
    return type(value) is int and 0 < value < 10**16


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate-key")
        value[key] = item
    return value


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _canonical(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("oversized-request")
    return raw


def _checksum(raw):
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")


def _key(cid):
    if not _matches(cid, CID):
        raise ValueError("invalid-correlation")
    return PREFIX + cid + ".json"


def groups_claim(value):
    """Accept only exact known groups and supported API Gateway encodings."""
    if isinstance(value, str):
        if value.startswith("[") and value.endswith("]"):
            try:
                value = json.loads(value)
            except ValueError:
                # HTTP API JWT authorizers can stringify arrays as a
                # bracketed, space-separated sequence (rather than JSON).
                # Split only recognized serialization forms; exact names,
                # uniqueness and the maximum group count are checked below.
                inner = value[1:-1]
                if "," in inner:
                    value = [part.strip() for part in inner.split(",")]
                else:
                    value = inner.split(" ")
        else:
            value = [value]
    if (type(value) is not list or not value or len(value) > 2
            or not all(isinstance(item, str) and item in (GROUP, READER_GROUP) for item in value)
            or len(set(value)) != len(value)):
        return frozenset()
    return frozenset(value)


def required_storage_guards():
    resource = "arn:aws:s3:::" + BUCKET + "/" + PREFIX + "*"
    role = "arn:aws:iam::" + ACCOUNT + ":role/" + WRITER_ROLE
    return [
        {"Sid": "DenyForeignReleaseRequestWriter", "Effect": "Deny", "Principal": "*",
         "Action": "s3:PutObject", "Resource": resource,
         "Condition": {"ArnNotEquals": {"aws:PrincipalArn": role}}},
        {"Sid": "DenyNonConditionalReleaseRequestWrite", "Effect": "Deny", "Principal": "*",
         "Action": "s3:PutObject", "Resource": resource,
         "Condition": {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}}},
        {"Sid": "DenyReleaseRequestDeletion", "Effect": "Deny", "Principal": "*",
         "Action": ["s3:DeleteObject", "s3:DeleteObjectVersion"], "Resource": resource},
    ]


def verify_storage_guards(client):
    """Require the reviewed explicit denies before permitting intake."""
    try:
        raw = client.get_bucket_policy(Bucket=BUCKET, ExpectedBucketOwner=ACCOUNT)["Policy"]
        if not isinstance(raw, str) or len(raw) > 20480:
            return False
        statements = _json(raw)["Statement"]
        if type(statements) is not list:
            return False
        return all([row for row in statements if type(row) is dict
                    and row.get("Sid") == expected["Sid"]] == [expected]
                   for expected in required_storage_guards())
    except Exception:
        return False


def operator(event, *, issuer, client_id, owner_sub):
    """Defense in depth: only configured immutable owner, access token, scope."""
    if (not _matches(owner_sub, SUB) or not isinstance(issuer, str) or not issuer
            or not isinstance(client_id, str) or not client_id):
        return None
    try:
        claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
        groups = claims.get("cognito:groups")
        # Accept the exact group in known gateway serializations. Do not
        # substring-match or infer privileges from reader status.
        if GROUP in groups_claim(groups):
            if (claims.get("token_use") == "access" and claims.get("iss") == issuer
                    and claims.get("client_id") == client_id
                    and SCOPE in claims.get("scope", "").split()
                    and claims.get("sub") == owner_sub):
                return owner_sub
    except (KeyError, TypeError, AttributeError):
        pass
    return None


def _body(event, fields):
    raw = event.get("body")
    if (event.get("isBase64Encoded", False) is not False
            or not isinstance(raw, str) or len(raw) > MAX_BYTES
            or len(raw.encode()) > MAX_BYTES):
        raise ValueError("invalid-body")
    headers = event.get("headers") or {}
    if type(headers) is not dict or headers.get("content-type") != "application/json":
        raise ValueError("invalid-content-type")
    data = _json(raw)
    if type(data) is not dict or set(data) != set(fields):
        raise ValueError("invalid-body")
    if not _matches(data.get("sha"), center.SHA) or data.get("target") != "production":
        raise ValueError("unsupported-release-request")
    return data


def prepare(github, sha, now):
    """Fresh read-only selection, not artifact-byte proof or execution permit.

    Strict ancestry, Full CI and artifact listing remain hard gates. On top
    of them the pure eligibility gate is reported for consultation parity:
    a blocked production adapter (or an already-deployed SHA) makes the
    result ineligible, distinct from those hard failures, but never grants
    execution authority.
    """
    if not _matches(sha, center.SHA):
        raise ValueError("invalid-sha")
    ancestry = center.ancestry(github, sha)
    on_main = type(ancestry) is dict and ancestry.get("on_main") is True
    if not on_main:
        raise Conflict("not-on-main")
    ci = center.full_ci(github, sha)
    if type(ci) is not dict or ci.get("verified") is not True:
        raise Conflict("full-ci-not-verified")
    artifact = center.store_artifact(github, sha)
    if type(artifact) is not dict or artifact.get("state") != "listed":
        raise Conflict("artifact-not-listed")
    # Deployed read is consultation input only: a failed/unverified read
    # degrades to unknown and forces ineligibility below, never to a claim
    # that the SHA is not already deployed. Hard gates above are unchanged.
    try:
        deployed_row = center.deployed(github, "production")
    except Exception:
        deployed_row = None
    deployed_sha = deployed_row.get("sha") if type(deployed_row) is dict else None
    deployed_known = (type(deployed_row) is dict
                      and (deployed_sha is None or _matches(deployed_sha, center.SHA)))
    if not deployed_known:
        deployed_sha = None
    raw_eligibility = center.eligibility(
        sha, "production", on_main=on_main, ci=ci, artifact=artifact,
        deployed_sha=deployed_sha)
    if (type(raw_eligibility) is dict
            and type(raw_eligibility.get("eligible")) is bool
            and type(raw_eligibility.get("reasons")) is list
            and all(isinstance(reason, str) for reason in raw_eligibility["reasons"])):
        eligibility = {"eligible": raw_eligibility["eligible"],
                       "reasons": list(raw_eligibility["reasons"])}
    else:
        eligibility = {"eligible": False, "reasons": ["eligibility-unverified"]}
    if not deployed_known and "eligibility-unverified" not in eligibility["reasons"]:
        eligibility = {"eligible": False,
                       "reasons": eligibility["reasons"] + ["eligibility-unverified"]}
    # Inventory is only a pin; the execution workflow must verify bytes and
    # publisher/CI provenance. Never claim that inventory proves deployment.
    try:
        plan = center.plan(sha, "production", ci, artifact, now=now)
    except ValueError:
        raise Conflict("release-pin-unavailable") from None
    return dict({key: plan[key] for key in PINS}, eligibility=eligibility)


def _validate_pins(row):
    if (not _matches(row.get("sha"), center.SHA) or row.get("target") != "production"
            or not _matches(row.get("github_digest"), center.GITHUB_DIGEST)
            or not all(_positive(row.get(key)) for key in PINS[2:7])):
        raise ValueError("invalid-release-pins")


def reservation(pins, subject, now):
    _validate_pins(pins)
    cid = center.correlation_id(pins["sha"], "production", pins["ci_run"],
                                pins["ci_attempt"], pins["artifact_id"])
    return dict({key: pins[key] for key in PINS}, schema=SCHEMA,
                correlation_id=cid, operator_sub=subject,
                created=now.astimezone(dt.timezone.utc).isoformat(),
                state="blocked", reason="execution-not-enabled",
                deployment_authorized=False, deployment_performed=False)


def _validate_stored(row, cid):
    if type(row) is not dict or not _matches(row.get("operator_sub"), SUB):
        raise ValueError("invalid-stored-request")
    try:
        stamp = dt.datetime.fromisoformat(row["created"])
        if stamp.tzinfo is None:
            raise ValueError("invalid-time")
        rebuilt = reservation(row, row["operator_sub"], stamp)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("invalid-stored-request") from None
    if row != rebuilt or row["correlation_id"] != cid:
        raise ValueError("invalid-stored-request")
    return row


def _error_code(exc):
    response = getattr(exc, "response", None)
    if type(response) is not dict:
        return None
    error = response.get("Error")
    return error.get("Code") if type(error) is dict else None


class S3Requests:
    """Conditional create only; never mutate a reservation or retry a dispatch."""

    def __init__(self, client, *, bucket=BUCKET, owner=ACCOUNT):
        self.client = client
        self.bucket = bucket
        self.owner = owner

    def get(self, cid):
        key = _key(cid)
        body = None
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key,
                         ExpectedBucketOwner=self.owner, ChecksumMode="ENABLED")
            body = obj["Body"]
            size = obj.get("ContentLength")
            version = obj.get("VersionId")
            if (type(size) is not int or not 0 < size <= MAX_BYTES
                    or not isinstance(version, str) or not version or version == "null"
                    or obj.get("ContentType") != "application/json"
                    or obj.get("ServerSideEncryption") != "AES256"
                    or obj.get("DeleteMarker") is True):
                raise ValueError("invalid-object")
            raw = body.read(MAX_BYTES+1)
            if (type(raw) is not bytes or len(raw) != size
                    or obj.get("ChecksumSHA256") != _checksum(raw)):
                raise ValueError("invalid-object")
            row = _validate_stored(_json(raw), cid)
            if _canonical(row) != raw:
                raise ValueError("invalid-object")
            return row
        except Exception as exc:
            if _error_code(exc) == "NoSuchKey":
                return None
            raise Unavailable("request-storage-unverified") from None
        finally:
            if body is not None:
                body.close()

    def create(self, row):
        stored, created, _ = self._create(row, require_new=False)
        return stored, created

    def create_sandbox_intake(self, row):
        """Create a fresh intake and return its exact version, never latest."""
        if self.bucket == BUCKET:
            raise ValueError("sandbox-target-required")
        _, _, version = self._create(row, require_new=True)
        return version

    def _create(self, row, *, require_new):
        cid = row["correlation_id"]
        _validate_stored(row, cid)
        raw = _canonical(row)
        checksum = _checksum(raw)
        try:
            obj = self.client.put_object(Bucket=self.bucket, Key=_key(cid), Body=raw,
                        ExpectedBucketOwner=self.owner, ContentType="application/json",
                        ServerSideEncryption="AES256", ChecksumAlgorithm="SHA256",
                        ChecksumSHA256=checksum, IfNoneMatch="*")
        except Exception as exc:
            if require_new or _error_code(exc) != "PreconditionFailed":
                raise Unavailable("request-reconciliation-required") from None
            previous = self.get(cid)
            if previous is None:
                raise Unavailable("request-reconciliation-required")
            if (previous["operator_sub"] != row["operator_sub"]
                    or any(previous[k] != row[k] for k in PINS)):
                raise Conflict("request-conflict")
            return previous, False, None
        version = obj.get("VersionId") if type(obj) is dict else None
        if (not isinstance(version, str) or not version or version == "null"
                or obj.get("ChecksumSHA256") != checksum
                or obj.get("ServerSideEncryption") != "AES256"):
            raise Unavailable("request-reconciliation-required")
        return row, True, version


def _response(status, data):
    return {"statusCode": status, "headers": {"Content-Type": "application/json",
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            "body": json.dumps(data, sort_keys=True)}


def _public(row):
    return {key: val for key, val in row.items() if key != "operator_sub"}


def handle(event, *, github, storage, issuer, client_id, owner_sub, now=None):
    """Trusted adapter entrypoint. No route or AWS role is created by this file."""
    subject = operator(event, issuer=issuer, client_id=client_id, owner_sub=owner_sub)
    if subject is None:
        return _response(403, {"error": "forbidden"})
    now = now or dt.datetime.now(dt.timezone.utc)
    route = event.get("routeKey")
    try:
        if route == PREPARE:
            data = _body(event, ("sha", "target"))
            pins = prepare(github, data["sha"], now)
            raw_eligibility = pins.get("eligibility") if type(pins) is dict else None
            if (type(raw_eligibility) is dict
                    and type(raw_eligibility.get("eligible")) is bool
                    and type(raw_eligibility.get("reasons")) is list
                    and all(isinstance(reason, str) for reason in raw_eligibility["reasons"])):
                eligibility = {"eligible": raw_eligibility["eligible"],
                               "reasons": list(raw_eligibility["reasons"])}
            else:
                eligibility = {"eligible": False, "reasons": ["eligibility-unverified"]}
            return _response(200, dict(pins, eligibility=eligibility,
                deployment_authorized=False,
                artifact_bytes_verified=False, execution_enabled=False))
        if route == CREATE:
            data = _body(event, (*PINS, "authorization"))
            _validate_pins(data)
            if data["authorization"] != center.PROD_AUTHORIZATION:
                return _response(400, {"error": "confirmation_required"})
            # Revalidate pins rather than silently choosing a newer CI/artifact.
            pins = prepare(github, data["sha"], now)
            if any(data[k] != pins[k] for k in PINS):
                raise Conflict("release-pin-changed")
            saved, created = storage.create(reservation(pins, subject, now))
            return _response(201 if created else 200, _public(saved))
        if route == READ:
            params = event.get("pathParameters")
            cid = params.get("correlation_id") if type(params) is dict else None
            if not _matches(cid, CID):
                raise ValueError("invalid-correlation")
            row = storage.get(cid)
            if row is None or row["operator_sub"] != subject:
                return _response(404, {"error": "not_found"})
            return _response(200, _public(row))
        return _response(404, {"error": "not_found"})
    except Conflict as exc:
        return _response(409, {"error": str(exc)})
    except Unavailable:
        return _response(503, {"error": "request_reconciliation_required"})
    except (ValueError, TypeError, KeyError, RecursionError):
        return _response(400, {"error": "invalid_request"})
    except Exception:
        return _response(503, {"error": "request_unavailable"})
