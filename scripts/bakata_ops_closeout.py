#!/usr/bin/env python3
"""Admit one verified closeout for a consumed dispatch latch generation.

Operator-run only. Uses exactly the broker-issued closeout session, inspects the latch
fresh, builds the expected binding from the authenticated preparation plan
and the latch row, and admits the pinned host receipt through
``DispatchLatch.closeout``. The runtime digest is an explicit operator
attestation from an independent host observation; it is never derived from
the receipt. Only after that admission succeeds does this script project
the closeout evidence as one succeeded-verified row into the durable
release ledger (``release_ledger.STORAGE_KEY``); it is the ledger's single
producer. No retries, no SSM: a closeout alone is not deployment proof
beyond the receipt match the latch admission already verified.
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_ops_deploy as deploy  # noqa: E402
import bakata_ops_dispatch as dispatch  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_pull_closeout as pull  # noqa: E402
import release_receipt_transport as transport  # noqa: E402

CLOSEOUT_ROLE = f"arn:aws:iam::{dispatch.ACCOUNT}:role/BakataControlProductionCloseout"
SCHEMA = "bakata-control-dispatch-closeout-receipt-v1"
PULL_SCHEMA = "bakata-control-pull-dispatch-closeout-receipt-v1"
PULL_BUNDLE = frozenset(("plan", "approval", "host", "receipt_reference",
                         "reservation_pin", "evidence", "evidence_attestation"))
PUBLICATION_SCHEMA = "bakata-control-receipt-publication-v1"
LEDGER_KEY = ledger.STORAGE_KEY
LEDGER_CONTENT_TYPE = "application/json"
# The ledger reader already caps rows/lines (MAX_ENTRIES/MAX_LINE); this cap
# only bounds the read-modify-write before parsing. Exceeding it blocks.
LEDGER_MAX_BYTES = 8 * 1024 * 1024
_ETAG = re.compile(r'"[0-9a-f]{32}"')


class Blocked(RuntimeError):
    """Fail closed; never widen the binding or reuse an older generation."""


def build_expected(pins, row, *, runtime_digest, document_version):
    """Assemble the closed PROD_BINDING from plan pins and the latch row."""
    if not ledger._hex(runtime_digest, ledger.CID):
        raise Blocked("invalid-runtime-digest")
    if document_version not in ("1", "2"):
        raise Blocked("invalid-document-version")
    correlation = deploy.correlation_id(pins["sha"], "production", pins["ci_run"],
                                        pins["ci_attempt"], pins["artifact_id"])
    expected = {"sha": pins["sha"], "correlation_id": correlation,
                "target": "production", "ci_run": pins["ci_run"],
                "ci_attempt": pins["ci_attempt"], "artifact_id": pins["artifact_id"],
                "github_digest": pins["github_digest"],
                "runtime_digest": runtime_digest,
                "run_id": row["run_id"], "run_attempt": row["run_attempt"],
                "command_id": row["command_id"],
                "managed_node": ledger.PROD_NODE, "document": ledger.PROD_DOCUMENT,
                "document_version": document_version}
    if set(expected) != ledger.PROD_BINDING:
        raise Blocked("invalid-expected-binding")
    return expected


def _publication_rows(text):
    rows = []
    for line in str(text).splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if type(value) is dict and value.get("schema") == PUBLICATION_SCHEMA:
            rows.append(value)
    return rows


def receipt_pins(*, version=None, sha256=None, ssm_output=None):
    """Resolve pinned receipt version/digest from flags or SSM output text."""
    parsed = None
    if ssm_output is not None:
        text = Path(ssm_output).read_text(encoding="utf-8")
        rows = _publication_rows(text)
        if not rows:
            try:
                document = json.loads(text)
            except ValueError:
                document = None
            if type(document) is dict:
                # Publisher evidence may arrive on stderr (wrapper keeps stdout
                # reserved for the executor receipt); scan both SSM channels.
                rows = _publication_rows("\n".join(
                    str(document.get(k, ""))
                    for k in ("StandardOutputContent", "StandardErrorContent")))
        if not rows:
            raise Blocked("ssm-output-without-publication")
        parsed = rows[-1]
    resolved_version = version or (parsed or {}).get("version_id")
    resolved_sha = sha256 or (parsed or {}).get("receipt_sha256")
    if parsed is not None:
        if version and version != parsed.get("version_id"):
            raise Blocked("receipt-pin-mismatch")
        if sha256 and sha256 != parsed.get("receipt_sha256"):
            raise Blocked("receipt-pin-mismatch")
    if not resolved_version or not resolved_sha:
        raise Blocked("receipt-pins-required")
    correlation = (parsed or {}).get("correlation_id")
    return resolved_version, resolved_sha, correlation


def _error_code(exc):
    response = getattr(exc, "response", None)
    if type(response) is not dict:
        return None
    error = response.get("Error")
    return error.get("Code") if type(error) is dict else None


def _ledger_checksum(raw):
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")


def _ledger_version(value):
    # S3 version IDs are opaque; mirror the latch/receipt version rule.
    if (not isinstance(value, str) or not 0 < len(value) <= 1024
            or value == "null" or any(not 33 <= ord(c) <= 126 for c in value)):
        raise Blocked("ledger-unverified")
    return value


def _read_ledger(client):
    """Return (text, etag/version pin), or (None, None) when not yet created.

    A NoSuchKey/AccessDenied on the get proves nothing by itself; the
    create path is still safe because it uses IfNoneMatch="*", so an
    existing object makes the put fail instead of being overwritten.
    """
    body = None
    try:
        obj = client.get_object(Bucket=transport.BUCKET, Key=LEDGER_KEY,
                                ExpectedBucketOwner=transport.ACCOUNT,
                                ChecksumMode="ENABLED")
        body = obj["Body"]
        size = obj.get("ContentLength")
        etag = obj.get("ETag")
        version = _ledger_version(obj.get("VersionId"))
        if (type(size) is not int or not 0 <= size <= LEDGER_MAX_BYTES
                or not isinstance(etag, str) or not _ETAG.fullmatch(etag)
                or obj.get("ContentType") != LEDGER_CONTENT_TYPE
                or obj.get("ServerSideEncryption") != "AES256"
                or obj.get("DeleteMarker") is True):
            raise Blocked("ledger-unverified")
        raw = body.read(LEDGER_MAX_BYTES + 1)
        if (type(raw) is not bytes or len(raw) != size
                or obj.get("ChecksumSHA256") != _ledger_checksum(raw)):
            raise Blocked("ledger-unverified")
        return raw.decode("utf-8"), {"etag": etag, "version_id": version}
    except Blocked:
        raise
    except Exception as exc:
        if body is None and _error_code(exc) in ("NoSuchKey", "AccessDenied"):
            return None, None
        raise Blocked("ledger-unverified") from None
    finally:
        if body is not None:
            body.close()


def append_ledger(client, entry):
    """Append one verified closeout row to the ledger object, exactly once.

    Single conditional write per invocation, following the latch pattern:
    IfMatch on the verified ETag for an existing object, IfNoneMatch="*"
    for creation. Any conflict, lost response or unverified write response
    blocks without retry; an operator rerun re-reads the object and the
    (correlation_id, admission_sha256) dedupe makes that rerun safe.
    """
    try:
        entry = ledger.validate(entry)
    except ValueError:
        raise Blocked("ledger-invalid-entry") from None
    if set(ledger.closeout_evidence_keys(entry)) - set(entry):
        raise Blocked("ledger-evidence-required")
    text, previous = _read_ledger(client)
    try:
        new_text = ledger.append_closeout(text or "", entry)
    except ValueError as exc:
        reason = str(exc)
        if reason.startswith("conflicting"):
            raise Blocked("ledger-conflict") from None
        raise Blocked("ledger-unverified") from None
    if new_text == (text or ""):
        return {"state": "deduplicated", "version_id": previous["version_id"],
                "etag": previous["etag"]}
    raw = new_text.encode("utf-8")
    if len(raw) > LEDGER_MAX_BYTES:
        raise Blocked("ledger-unverified")
    checksum = _ledger_checksum(raw)
    condition = {"IfNoneMatch": "*"} if previous is None else {"IfMatch": previous["etag"]}
    try:
        written = client.put_object(
            Bucket=transport.BUCKET, Key=LEDGER_KEY, Body=raw,
            ExpectedBucketOwner=transport.ACCOUNT,
            ContentType=LEDGER_CONTENT_TYPE, ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256", ChecksumSHA256=checksum, **condition)
    except Exception:
        raise Blocked("ledger-reconciliation-required") from None
    if type(written) is not dict:
        raise Blocked("ledger-reconciliation-required")
    try:
        version = _ledger_version(written.get("VersionId"))
    except Blocked:
        raise Blocked("ledger-reconciliation-required") from None
    etag = written.get("ETag")
    if (written.get("ChecksumSHA256") != checksum
            or written.get("ServerSideEncryption") != "AES256"
            or not isinstance(etag, str) or not _ETAG.fullmatch(etag)
            or (previous is not None and (etag == previous["etag"]
                                          or version == previous["version_id"]))):
        raise Blocked("ledger-reconciliation-required")
    return {"state": "appended", "version_id": version, "etag": etag}


def execute(*, store, pins, dispatch_receipt, receipt_version, receipt_sha256,
            runtime_digest, started_at, now, ledger_client=None):
    """Close the live latch generation only for this exact dispatch.

    After latch admission succeeds, append the verified closeout evidence
    to the release ledger through ``ledger_client`` (default: the latch
    store's own closeout-role client).
    """
    if (type(dispatch_receipt) is not dict
            or dispatch_receipt.get("schema") not in dispatch.SCHEMAS
            or dispatch_receipt.get("state") != "dispatched"
            or dispatch_receipt.get("deployment_verified") is not False):
        raise Blocked("invalid-dispatch-receipt")
    correlation = deploy.correlation_id(pins["sha"], "production", pins["ci_run"],
                                        pins["ci_attempt"], pins["artifact_id"])
    if (dispatch_receipt.get("correlation_id") != correlation
            or dispatch_receipt.get("sha") != pins["sha"]):
        raise Blocked("dispatch-receipt-mismatch")
    claim = store.inspect()
    if claim is None:
        raise Blocked("latch-absent")
    row = claim["row"]
    if row.get("correlation_id") != correlation:
        raise Blocked("latch-correlation-mismatch")
    if dispatch_receipt.get("command_id") != row.get("command_id"):
        raise Blocked("latch-command-mismatch")
    expected = build_expected(
        pins, row, runtime_digest=runtime_digest,
        document_version=str(dispatch_receipt.get("document_version", "")))
    result = store.closeout(claim, expected=expected,
                            receipt_version=receipt_version,
                            receipt_sha256=receipt_sha256,
                            started_at=started_at or dispatch_receipt.get("created"),
                            now=now)
    # Sole ledger producer: project only an admitted closeout. A blocked
    # admission above raises before this point, so no row is ever written
    # from unverified state. Rerunning after a ledger block re-admits the
    # same closeout (the latch returns the stored row) and dedupes here.
    try:
        projection = ledger.closeout_entry(
            sha=pins["sha"], correlation_id=result["correlation_id"],
            generation=result["generation"], command_id=result["command_id"],
            receipt_version=result["receipt_version"],
            receipt_sha256=result["receipt_sha256"],
            admission_sha256=result["admission_sha256"],
            closed_at=result["closed_at"], outcome=result.get("outcome"))
    except (KeyError, TypeError, ValueError):
        raise Blocked("ledger-invalid-entry") from None
    client = ledger_client if ledger_client is not None else getattr(store, "client", None)
    if client is None:
        raise Blocked("ledger-client-required")
    projected = append_ledger(client, projection)
    return {"schema": SCHEMA, "state": "closed",
            "deployment_verified": False, "execution_authorized": False,
            "correlation_id": result["correlation_id"],
            "generation": result["generation"], "command_id": result["command_id"],
            "receipt_version": result["receipt_version"],
            "receipt_sha256": result["receipt_sha256"],
            "admission_sha256": result["admission_sha256"],
            "closed_at": result["closed_at"], "version_id": result.get("version_id"),
            "ledger_state": projected["state"],
            "ledger_version_id": projected["version_id"]}


def execute_pull(*, client, plan, approval, host, receipt_reference,
                 reservation_pin, evidence, evidence_attestation, pinned_keys,
                 now, verifier=None, ledger_client=None):
    """Close one host-pull generation and project it into the ledger.

    The terminal record is created by ``release_pull_closeout.close`` (every
    pin independently verified, ``If-None-Match: *``). Only after it exists is
    the verified-success row appended; no SSM identity is read or invented.
    A rerun re-verifies, returns the stored record and dedupes the ledger.
    """
    try:
        record = pull.close(client, plan=plan, approval=approval, host=host,
                            receipt_reference=receipt_reference,
                            reservation_pin=reservation_pin, evidence=evidence,
                            evidence_attestation=evidence_attestation,
                            pinned_keys=pinned_keys, now=now, verifier=verifier)
    except pull.Blocked as exc:
        raise Blocked(str(exc)) from None
    stored = {name: record[name] for name in pull.FIELDS}
    try:
        projection = ledger.pull_closeout_entry(
            sha=plan["sha"], correlation_id=record["correlation_id"],
            generation=record["generation"], operation_id=record["operation_id"],
            receipt_version=record["receipt_version"],
            receipt_sha256=record["receipt_sha256"],
            admission_sha256=hashlib.sha256(
                pull.requests._canonical(stored)).hexdigest(),
            evidence_sha256=pull.evidence_sha256(evidence),
            closed_at=record["closed_at"], outcome=record["outcome"])
    except (KeyError, TypeError, ValueError):
        raise Blocked("ledger-invalid-entry") from None
    projected = append_ledger(ledger_client if ledger_client is not None
                              else client, projection)
    return {"schema": PULL_SCHEMA, "state": "closed", "transport": "host-pull",
            "deployment_verified": False, "execution_authorized": False,
            "correlation_id": record["correlation_id"],
            "generation": record["generation"],
            "operation_id": record["operation_id"],
            "receipt_version": record["receipt_version"],
            "receipt_sha256": record["receipt_sha256"],
            "closed_at": record["closed_at"],
            "version_id": record.get("version_id"),
            "ledger_state": projected["state"],
            "ledger_version_id": projected["version_id"]}


def _assume(sts, role, session):
    return sts.assume_role(RoleArn=role, RoleSessionName=session,
                           DurationSeconds=900)["Credentials"]


CLOSEOUT_ROLE_NAME = "BakataControlProductionCloseout"


def _boto3_session():
    import boto3
    return boto3.Session()


def closeout_session():
    """S3 client under the broker-issued Closeout session.

    The Closeout role trusts only the pull session broker, so an operator
    session can never assume it directly: use the ambient (broker-issued)
    session only when it already is exactly the Closeout role, and fail
    closed otherwise.
    """
    session = _boto3_session()
    sts = session.client("sts")
    try:
        identity = sts.get_caller_identity()
    except Exception:
        raise Blocked("closeout-session-unavailable") from None
    arn = identity.get("Arn") if type(identity) is dict else None
    prefix = "arn:aws:sts::%s:assumed-role/%s/" % (
        dispatch.ACCOUNT, CLOSEOUT_ROLE_NAME)
    if type(arn) is not str or not arn.startswith(prefix):
        raise Blocked("closeout-session-unavailable")
    return session.client("s3")


def main_pull(argv):
    parser = argparse.ArgumentParser(prog="bakata_ops_closeout.py pull",
                                     description=execute_pull.__doc__)
    parser.add_argument("--bundle", type=Path, required=True,
                        help="JSON with plan, approval, host, receipt_reference, "
                             "reservation_pin and evidence (independent pins)")
    parser.add_argument("--pinned-keys", type=Path, required=True,
                        help="JSON of owner/verifier/observer Ed25519 pins held "
                             "outside the dossier and outside the bundle")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
        if type(bundle) is not dict or set(bundle) != PULL_BUNDLE:
            raise Blocked("invalid-bundle")
        pinned = json.loads(args.pinned_keys.read_text(encoding="utf-8"))
        if type(pinned) is not dict:
            raise Blocked("invalid-pinned-keys")
        client = closeout_session()
        summary = execute_pull(client=client, pinned_keys=pinned,
                               now=dt.datetime.now(dt.timezone.utc), **bundle)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, sort_keys=True, indent=2)
            stream.write("\n")
        print(json.dumps({key: summary[key] for key in
                          ("state", "correlation_id", "generation",
                           "operation_id", "ledger_state")}, sort_keys=True))
        return 0
    except (Blocked, pull.Blocked, latch.Blocked, ValueError, KeyError,
            TypeError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]},
                         sort_keys=True))
        return 2


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["pull"]:
        return main_pull(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--dispatch-receipt", type=Path, required=True)
    parser.add_argument("--receipt-version")
    parser.add_argument("--receipt-sha256")
    parser.add_argument("--ssm-output", type=Path,
                        help="Saved get-command-invocation output carrying the "
                             "publisher summary line")
    parser.add_argument("--runtime-digest", required=True,
                        help="SHA-256 of the installed release "
                             "runtime-manifest.json from an independent "
                             "read-only host observation; never copy it from "
                             "the receipt object")
    parser.add_argument("--started-at")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        import boto3
        plan = dispatch.load_plan(args.plan)
        pins = dispatch.pins(plan)
        dispatch_receipt = json.loads(args.dispatch_receipt.read_text(encoding="utf-8"))
        version, sha256, publication_correlation = receipt_pins(
            version=args.receipt_version, sha256=args.receipt_sha256,
            ssm_output=args.ssm_output)
        correlation = deploy.correlation_id(pins["sha"], "production", pins["ci_run"],
                                            pins["ci_attempt"], pins["artifact_id"])
        if publication_correlation is not None and publication_correlation != correlation:
            raise Blocked("publication-correlation-mismatch")
        sts = boto3.Session().client("sts")
        credentials = _assume(sts, CLOSEOUT_ROLE, "bco-closeout")
        client = boto3.Session(
            aws_access_key_id=credentials["AccessKeyId"],
            aws_secret_access_key=credentials["SecretAccessKey"],
            aws_session_token=credentials["SessionToken"]).client("s3")
        summary = execute(store=latch.DispatchLatch(client), pins=pins,
                          dispatch_receipt=dispatch_receipt,
                          receipt_version=version, receipt_sha256=sha256,
                          runtime_digest=args.runtime_digest,
                          started_at=args.started_at,
                          now=dt.datetime.now(dt.timezone.utc))
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, sort_keys=True, indent=2)
            stream.write("\n")
        print(json.dumps({key: summary[key] for key in
                          ("state", "correlation_id", "generation", "command_id",
                           "ledger_state")},
                         sort_keys=True))
        return 0
    except (Blocked, latch.Blocked, ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
