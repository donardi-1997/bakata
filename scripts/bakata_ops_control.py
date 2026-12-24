#!/usr/bin/env python3
"""Read-only Control CLI: make existing release/recovery pieces reachable.

Subcommands (all wrap existing functions; none adds authority):

- ``commits``: ``release_center.commits`` + ``full_ci`` + ``store_artifact`` +
  ``deployed`` + ``eligibility``, printed as a select-ready table.
- ``status``: latch, host slot, recovery claim, host receipt, ledger and the
  journal state attested in host-recovery evidence, through the existing
  readers, as one JSON summary.
- ``rollback-plan``: ``release_pull_closeout.build_rollback_release`` over
  host-recovery evidence and the successor pin. Prints the digest the two
  approvers must sign and writes the UNSIGNED record to a new file.

- ``deploy``: offline wrapper over ``a12_stage_prepare`` / ``a12_install_prepare``;
  prints the summary, the bundle and the pull-entry command (NOT EXECUTED).
- ``revert``: ``build_rollback_release`` + ``verify_rollback_release`` over a
  signed rollback release, then the rollback install bundle through
  ``a12_install_prepare``. Both use no S3 client at all.

It never signs, never calls an S3 write (the client is wrapped so only read
calls pass), never sends SSM and never overwrites a file. S3 access needs an
injected client or the explicit ``--ambient-session`` flag, which accepts only
the broker-issued Closeout session (``bakata_ops_closeout.closeout_session``).
"""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/ops-control"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import bakata_ops_closeout as closeout  # noqa: E402
import bakata_ops_recovery as recovery_cli  # noqa: E402
import release_center as center  # noqa: E402
import release_dispatch_latch as latch  # noqa: E402
import release_host_pull as host_pull  # noqa: E402
import release_ledger as ledger  # noqa: E402
import release_pull_closeout as pull  # noqa: E402
import release_receipt_transport as transport  # noqa: E402
import release_recovery as recovery  # noqa: E402

SCHEMA = "bakata-control-cli-status-v1"
PLAN_SCHEMA = "bakata-control-cli-rollback-plan-v1"
DEPLOY_SCHEMA = "bakata-control-cli-deploy-v1"
REVERT_SCHEMA = "bakata-control-cli-revert-v1"
READ_CALLS = frozenset(("get_object", "head_object", "list_object_versions",
                        "list_objects_v2"))
SECTION_ERRORS = (latch.Blocked, recovery.Blocked, pull.Blocked,
                  host_pull.Rejected, host_pull.Blocked, closeout.Blocked,
                  recovery_cli.Blocked, ValueError, KeyError, TypeError,
                  OSError)


class Blocked(RuntimeError):
    pass


class ReadOnlyClient:
    """Structural guarantee: only S3 read calls reach the wrapped client."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        if name not in READ_CALLS:
            raise Blocked("write-forbidden")
        return getattr(self._inner, name)


def parse_now(value):
    try:
        stamp = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise Blocked("invalid-now") from None
    if stamp.tzinfo is None:
        raise Blocked("invalid-now")
    return stamp.astimezone(dt.timezone.utc)


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        raise Blocked("invalid-input-file") from None


def _public_github(path):
    """Unauthenticated read of the public repository (no token, GET only)."""
    request = urllib.request.Request(
        "https://api.github.com/repos/%s/%s" % (center.REPO, path),
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": "bakata-control-cli"})
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
        return json.loads(response.read(1 << 20).decode("utf-8"))


# -- commits ----------------------------------------------------------------

def _commit_rows(github, args):
    listing = center.commits(github, args.page, args.per_page)
    try:
        current = center.deployed(github, args.target)
    except SECTION_ERRORS:
        current = None
    rows = []
    for item in listing["commits"]:
        sha = item["sha"]
        try:
            ci = center.full_ci(github, sha)
        except SECTION_ERRORS:
            ci = {"state": "unknown", "verified": False}
        try:
            artifact = center.store_artifact(github, sha)
        except SECTION_ERRORS:
            artifact = {"state": "unknown"}
        deployed_sha = current["sha"] if current else None
        # Commits come from the main listing, so they are on main by source.
        eligibility = center.eligibility(
            sha, args.target, on_main=True, ci=ci, artifact=artifact,
            deployed_sha=deployed_sha)
        rows.append({
            "sha": sha, "message": item["message"], "date": item["date"],
            "ci": ci.get("state", "unknown"),
            "artifact": artifact.get("state", "unknown"),
            "deployed": ("unknown" if current is None
                         else "yes" if deployed_sha == sha else "no"),
            "eligibility": eligibility})
    return {"page": listing["page"], "per_page": listing["per_page"],
            "target": args.target, "commits": rows,
            "next_page_estimate": listing["next_page_estimate"]}


def _table(result):
    lines = ["%-40s %-10s %-9s %-8s %s" % (
        "SHA", "CI", "ARTIFACT", "DEPLOYED", "ELIGIBLE")]
    for row in result["commits"]:
        verdict = row["eligibility"]
        lines.append("%-40s %-10s %-9s %-8s %s" % (
            row["sha"], row["ci"], row["artifact"], row["deployed"],
            "yes" if verdict["eligible"] else ",".join(verdict["reasons"])))
    return "\n".join(lines)


# -- status -----------------------------------------------------------------

def _section(reader):
    try:
        return reader()
    except SECTION_ERRORS as exc:
        return {"state": "unavailable", "reason": str(exc)[:80]}


def _latch_summary(client):
    claim = latch.DispatchLatch(client).inspect()
    if claim is None:
        return {"state": "absent"}
    row = claim["row"]
    return {"state": "present", "phase": row["phase"],
            "generation": row["generation"],
            "correlation_id": row["correlation_id"],
            "command_id": row.get("command_id"),
            "updated_at": row["updated_at"],
            "version_id": claim["version_id"], "etag": claim["etag"]}


def _slot_summary(client):
    claim = host_pull.SlotProjection(
        client, role=host_pull.SlotProjection.ROLE).read()
    if claim is None:
        return {"state": "absent"}
    return host_pull.slot_summary(claim)


def _ledger_summary(client):
    text, pin = closeout._read_ledger(client)
    if text is None:
        return {"state": "absent"}
    summary = ledger.summary(ledger.parse(text))
    return dict(summary, state="observed", version_id=pin["version_id"])


def _claim_summary(client, correlation_id):
    if correlation_id is None:
        return {"state": "not-requested"}
    args = argparse.Namespace(correlation_id=correlation_id)
    try:
        result = recovery_cli._status(client, args)
    except recovery_cli.Blocked as exc:
        return {"state": "unavailable", "reason": str(exc)[:80]}
    return {key: result[key] for key in ("state", "pin") if key in result}


def _receipt_summary(client, args):
    if not (args.operation_id and args.receipt_version_id):
        return {"state": "not-requested"}
    key = transport.host_receipt_key(host_pull.HOST_ID, args.operation_id)
    row = pull._object(client, key, args.receipt_version_id,
                       args.receipt_sha256)
    parsed = pull._json_object(row["raw"]) if "raw" in row else {}
    return {"state": parsed.get("state", "unknown"),
            "version_id": args.receipt_version_id, "sha256": row["sha256"]}


def _journal_summary(args):
    if not args.host_recovery:
        return {"state": "not-supplied"}
    if not (args.correlation_id and args.operation_id):
        raise Blocked("journal-needs-correlation-and-operation")
    value = pull.validate_host_recovery(
        _load(args.host_recovery), correlation_id=args.correlation_id,
        operation_id=args.operation_id, host_id=host_pull.HOST_ID)
    return {"state": "attested", "journal_state": value["journal_state"],
            "installation_marker": value["installation_marker"],
            "observed_at": value["observed_at"],
            "source": "host-recovery-evidence"}


def _status(client, args):
    return {"schema": SCHEMA,
            "latch": _section(lambda: _latch_summary(client)),
            "slot": _section(lambda: _slot_summary(client)),
            "claim": _section(lambda: _claim_summary(client,
                                                    args.correlation_id)),
            "receipt": _section(lambda: _receipt_summary(client, args)),
            "ledger": _section(lambda: _ledger_summary(client)),
            "journal": _section(lambda: _journal_summary(args))}


# -- rollback-plan ----------------------------------------------------------

def _rollback_plan(client, args):
    now = parse_now(args.now)
    plan = _load(args.plan)
    host_recovery = _load(args.host_recovery)
    reference = None
    if args.receipt_state != "absent":
        reference = {"version_id": args.receipt_version_id,
                     "receipt_sha256": args.receipt_sha256}
    elif args.receipt_version_id or args.receipt_sha256:
        raise Blocked("receipt-pin-unexpected")
    out = Path(args.out)
    if out.exists():
        raise Blocked("output-exists")
    current = latch.DispatchLatch(client).inspect()
    if current is None:
        raise Blocked("latch-absent")
    record, digest = pull.build_rollback_release(
        plan=plan, operation_id=args.operation_id, latch_claim=current,
        receipt_state=args.receipt_state, receipt_reference=reference,
        host_recovery=host_recovery,
        successor={"correlation_id": args.successor_correlation_id,
                   "request_sha256": args.successor_request_sha256},
        now=now)
    with out.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(record, stream, sort_keys=True, indent=2)
        stream.write("\n")
    return {"schema": PLAN_SCHEMA, "payload_sha256": digest,
            "out": str(out), "signed": False,
            "next": "both approvers sign dual.signing_message over the digest"}


# -- deploy / revert (offline orchestration; no S3 client at all) ------------

NOT_EXECUTED = "NOT EXECUTED - run it yourself, after review"
STAGE_INPUTS = ("plan", "approval", "staging", "fixture", "auxiliary",
                "migration_policy", "executor_package", "identity")
INSTALL_INPUTS = ("plan", "approval", "grant", "staging", "request",
                  "registry", "owner_act", "latch")
REVERT_INPUTS = ("host_recovery", "successor_pin", "release", "grant",
                 "predecessor_plan", "predecessor_latch", "pinned_keys", "now",
                 "plan", "approval", "staging", "request", "registry",
                 "owner_act", "latch")


def _flag(name):
    return "--" + name.replace("_", "-")


def _require(args, names):
    for name in names:
        if getattr(args, name, None) is None:
            raise Blocked(name.replace("_", "-") + "-required")


def _prepare(module_name, argv):
    """Run an existing offline preparer into scratch; return its bytes."""
    import contextlib
    import importlib
    import io
    import tempfile
    module = importlib.import_module(module_name)
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "bundle.json"
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr):
            code = module.main(list(argv) + ["--output", str(target)])
        if code != 0:
            reason = stderr.getvalue().strip().replace("refused: ", "", 1)
            raise Blocked(reason[:80] or "preparer-refused")
        return target.read_bytes()


def _paths(args, names, **renames):
    argv = []
    for name in names:
        flag = renames.get(name, name)
        argv += [_flag(flag), str(getattr(args, name))]
    return argv


def _plan_sha(plan):
    return host_pull.plan_pins(_load(plan))[0]


def _owner_sub(bundle):
    try:
        return bundle["signed_approval"]["approval"]["owner_sub"]
    except (KeyError, TypeError):
        raise Blocked("owner-sub-unavailable") from None


def _assemble(args, *, operation, raw, summary):
    import base64
    import shlex
    bundle = json.loads(raw.decode("ascii"))
    encoded = base64.b64encode(raw).decode("ascii")
    out = Path(args.out) if args.out else None
    if out is not None:
        if (out / "bundle.json").exists() or (out / "bundle.b64").exists():
            raise Blocked("output-exists")
    bundle_path = str(out / "bundle.json") if out else "bundle.json"
    command = " ".join(["python", "scripts/bakata_ops_pull_entry.py",
                        "--plan", shlex.quote(str(args.plan)),
                        "--bundle", shlex.quote(bundle_path),
                        "--operation", operation,
                        "--owner-sub", shlex.quote(_owner_sub(bundle)),
                        "--dispatch true --dispatch-enabled true",
                        "--output receipt.json"])
    result = dict(summary, executed=False, next=command,
                  next_label=NOT_EXECUTED, bundle_sha256=_sha256(raw))
    if out is None:
        result.update(bundle=raw.decode("ascii").rstrip("\n"), bundle_b64=encoded)
        return result, None
    out.mkdir(parents=True, exist_ok=True)
    with (out / "bundle.json").open("xb") as stream:
        stream.write(raw)
    with (out / "bundle.b64").open("x", encoding="ascii") as stream:
        stream.write(encoded + "\n")
    result["out"] = str(out)
    return result, None


def _sha256(raw):
    import hashlib
    return hashlib.sha256(raw).hexdigest()


def _deploy(args):
    if args.operation == "stage":
        if args.grant is not None:
            raise Blocked("grant-not-applicable-to-stage")
        _require(args, STAGE_INPUTS)
        raw = _prepare("a12_stage_prepare", ["bundle"] + _paths(
            args, ("plan", "fixture", "auxiliary", "identity",
                   "migration_policy", "executor_package"))
            + ["--pins", str(args.staging), "--signed", str(args.approval)])
        bundle = json.loads(raw.decode("ascii"))
        pins = bundle["staging"]
    else:
        _require(args, INSTALL_INPUTS)
        raw = _prepare("a12_install_prepare", _paths(
            args, ("plan", "request", "registry", "owner_act", "staging",
                   "latch", "grant"))
            + ["--signed", str(args.approval)])
        bundle = json.loads(raw.decode("ascii"))
        pins = bundle["install_pins"]
    summary = {"schema": DEPLOY_SCHEMA, "operation": args.operation,
               "sha": _plan_sha(args.plan), "sequence": bundle["sequence"],
               "operation_id": bundle["operation_id"], "pins": pins}
    return _assemble(args, operation=args.operation, raw=raw,
                     summary=summary)[0]


def _successor(pin):
    parts = str(pin).split(":")
    if len(parts) != 2 or not all(pull._hex(part) for part in parts):
        raise Blocked("successor-pin-invalid")
    return {"correlation_id": parts[0], "request_sha256": parts[1]}


def _revert(args):
    _require(args, REVERT_INPUTS)
    evidence, release = _load(args.host_recovery), _load(args.release)
    if type(release) is not dict or not (
            release.get("owner_approval") and release.get("verifier_approval")):
        raise Blocked("release-not-signed")
    grant = _load(args.grant)
    if (type(grant) is not dict or set(grant) != {"rollback"}
            or type(grant["rollback"]) is not dict
            or set(grant["rollback"]) != {"predecessor_correlation_id",
                                          "intake_version_id"}
            or not all(grant["rollback"].values())):
        raise Blocked("rollback-grant-required")
    successor = _successor(args.successor_pin)
    now = parse_now(args.now)
    state = release.get("receipt_state")
    reference = None if state == "absent" else {
        "version_id": release.get("receipt_version"),
        "receipt_sha256": release.get("receipt_sha256")}
    unsigned, _ = pull.build_rollback_release(
        plan=_load(args.predecessor_plan), operation_id=release.get(
            "operation_id"), latch_claim=_load(args.predecessor_latch),
        receipt_state=state, receipt_reference=reference,
        host_recovery=evidence, successor=successor,
        now=parse_now(release.get("closed_at")))
    stripped = {key: value for key, value in release.items()
                if key not in ("owner_approval", "verifier_approval")}
    if unsigned != stripped:
        raise Blocked("release-mismatch")
    payload = pull.verify_rollback_release(
        release, pinned_keys=_load(args.pinned_keys), now=now)
    if grant["rollback"]["predecessor_correlation_id"] != release[
            "correlation_id"]:
        raise Blocked("grant-release-mismatch")
    raw = _prepare("a12_install_prepare", _paths(
        args, ("plan", "request", "registry", "owner_act", "staging",
               "latch", "grant")) + ["--signed", str(args.approval)])
    bundle = json.loads(raw.decode("ascii"))
    summary = {"schema": REVERT_SCHEMA, "operation": "install-rollback",
               "sha": _plan_sha(args.plan), "sequence": bundle["sequence"],
               "operation_id": bundle["operation_id"],
               "pins": bundle["install_pins"],
               "release_payload_sha256": payload,
               "predecessor_correlation_id": release["correlation_id"],
               "successor_correlation_id": successor["correlation_id"]}
    return _assemble(args, operation="install", raw=raw, summary=summary)[0]


def _render(result):
    lines = ["%s: %s" % (key, result[key]) for key in (
        "operation", "sha", "sequence", "operation_id")]
    lines.append("pins: " + json.dumps(result["pins"], sort_keys=True))
    lines += ["bundle_sha256: " + result["bundle_sha256"],
              "NEXT (%s):" % result["next_label"], "  " + result["next"]]
    if "out" in result:
        lines.append("written: %s/bundle.json, bundle.b64" % result["out"])
    else:
        lines += ["bundle:", result["bundle"], "bundle_b64:",
                  result["bundle_b64"]]
    return "\n".join(lines)


# -- entry ------------------------------------------------------------------

def _client(injected, args):
    if injected is None:
        if not getattr(args, "ambient_session", False):
            raise Blocked("authenticated-closeout-adapter-required")
        injected = closeout.closeout_session()
    return ReadOnlyClient(injected)


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    commits = sub.add_parser("commits", help="select-ready commit table")
    commits.add_argument("--page", type=int, default=1)
    commits.add_argument("--per-page", type=int, default=10)
    commits.add_argument("--target", default="production")
    commits.add_argument("--json", action="store_true")

    status = sub.add_parser("status", help="read-only one-shot summary")
    status.add_argument("--correlation-id")
    status.add_argument("--operation-id")
    status.add_argument("--receipt-version-id")
    status.add_argument("--receipt-sha256")
    status.add_argument("--host-recovery",
                        help="host-recovery evidence JSON (journal state)")
    status.add_argument("--ambient-session", action="store_true")

    plan = sub.add_parser("rollback-plan",
                          help="unsigned rollback record + digest to sign")
    plan.add_argument("--plan", required=True)
    plan.add_argument("--operation-id", required=True)
    plan.add_argument("--receipt-state", required=True)
    plan.add_argument("--receipt-version-id")
    plan.add_argument("--receipt-sha256")
    plan.add_argument("--host-recovery", required=True)
    plan.add_argument("--successor-correlation-id", required=True)
    plan.add_argument("--successor-request-sha256", required=True)
    plan.add_argument("--now", required=True,
                      help="ISO-8601 with offset; part of the signed record")
    plan.add_argument("--out", required=True,
                      help="new file for the unsigned record")
    plan.add_argument("--ambient-session", action="store_true")

    deploy = sub.add_parser("deploy", help="offline stage/install bundle + "
                            "the dispatch command (never executed)")
    deploy.add_argument("--operation", choices=("stage", "install"),
                        default="stage")
    for name in ("plan", "approval", "grant", "staging", "fixture",
                 "auxiliary", "migration-policy", "executor-package",
                 "identity", "request", "registry", "owner-act", "latch"):
        deploy.add_argument("--" + name)
    deploy.add_argument("--out")
    deploy.add_argument("--json", action="store_true")

    revert = sub.add_parser("revert", help="verify a signed rollback release "
                            "and assemble the rollback install bundle")
    for name in ("host-recovery", "successor-pin", "release", "grant",
                 "predecessor-plan", "predecessor-latch", "pinned-keys", "now",
                 "plan", "approval", "staging", "request", "registry",
                 "owner-act", "latch", "out"):
        revert.add_argument("--" + name)
    revert.add_argument("--json", action="store_true")
    return parser


def main(argv=None, *, github=None, closeout_client=None):
    args = _parser().parse_args(argv)
    try:
        if args.command == "commits":
            result = _commit_rows(github or _public_github, args)
            print(json.dumps(result, sort_keys=True) if args.json
                  else _table(result))
            return 0
        if args.command in ("deploy", "revert"):
            result = _deploy(args) if args.command == "deploy" else _revert(
                args)
            print(json.dumps(result, sort_keys=True) if args.json
                  else _render(result))
            return 0
        client = _client(closeout_client, args)
        result = (_status(client, args) if args.command == "status"
                  else _rollback_plan(client, args))
        print(json.dumps(result, sort_keys=True))
        return 0
    except (Blocked,) + SECTION_ERRORS as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]},
                         sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
