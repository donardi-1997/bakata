#!/usr/bin/env python3
"""Admit one verified closeout for a consumed dispatch latch generation.

Operator-run only. Assumes exactly the closeout role, inspects the latch
fresh, builds the expected binding from the authenticated preparation plan
and the latch row, and admits the pinned host receipt through
``DispatchLatch.closeout``. The runtime digest is an explicit operator
attestation from an independent host observation; it is never derived from
the receipt. No retries, no SSM, no ledger append: a closeout alone is not
deployment proof.
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))

import bakata_ops_deploy as deploy  # noqa: E402
import bakata_ops_dispatch as dispatch  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_ledger as ledger  # noqa: E402

CLOSEOUT_ROLE = f"arn:aws:iam::{dispatch.ACCOUNT}:role/BakataControlProductionCloseout"
SCHEMA = "bakata-control-dispatch-closeout-receipt-v1"
PUBLICATION_SCHEMA = "bakata-control-receipt-publication-v1"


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
                rows = _publication_rows(document.get("StandardOutputContent", ""))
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


def execute(*, store, pins, dispatch_receipt, receipt_version, receipt_sha256,
            runtime_digest, started_at, now):
    """Close the live latch generation only for this exact dispatch."""
    if (type(dispatch_receipt) is not dict
            or dispatch_receipt.get("schema") != dispatch.SCHEMA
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
    return {"schema": SCHEMA, "state": "closed",
            "deployment_verified": False, "execution_authorized": False,
            "correlation_id": result["correlation_id"],
            "generation": result["generation"], "command_id": result["command_id"],
            "receipt_version": result["receipt_version"],
            "receipt_sha256": result["receipt_sha256"],
            "admission_sha256": result["admission_sha256"],
            "closed_at": result["closed_at"], "version_id": result.get("version_id")}


def _assume(sts, role, session):
    return sts.assume_role(RoleArn=role, RoleSessionName=session,
                           DurationSeconds=900)["Credentials"]


def main(argv=None):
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
                          ("state", "correlation_id", "generation", "command_id")},
                         sort_keys=True))
        return 0
    except (Blocked, latch.Blocked, ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
