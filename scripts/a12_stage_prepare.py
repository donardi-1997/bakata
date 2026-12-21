#!/usr/bin/env python3
"""Prepare release.stage offline, only for an explicitly selected sandbox.

Set BAKATA_HOST_AGENT_SANDBOX_TARGET to the sandbox target document. The
existing preparation-only plan retains its wire label "production"; it
does not choose the transport destination.

The reviewed fixture JSON contains repository, builder_run, ci_runs,
ci_jobs (indexed by "run_id:attempt"), source (exact-ref Contents API
responses indexed by endpoint), source_is_main_ancestor, and artifacts.
Each artifact entry has path (a ZIP filename beside the fixture JSON) and
remote_artifact (the reviewed GitHub record). There must be exactly one.
Supply the separately pinned auxiliary font files with --auxiliary.

render writes composite.zip and runtime-manifest.json to a new directory
and prints their pins. It does not publish them or generate a VersionId.
For request and bundle, --pins supplies the six reviewed staging fields
including the actual sandbox VersionId obtained outside this tool. Supply
the reviewed migration-policy JSON (named <manifest_digest>.json) and
executor-package JSON as well. The policy and package copies must pass the
Host's custody-file checks (owned by the invoking user for offline use).
--identity supplies operation_id, nonce, host_epoch, sequence, owner_sub,
authorization, not_before, approved_at and claim_before for one exact act.
Sign the request separately with owner_sign_host_approval.py --target sandbox,
then pass its signed output to bundle. No custody material is needed here.
"""
import argparse
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
for _folder in ("infra/ops-control", "infra/host-agent", "services/intelligence"):
    sys.path.insert(0, str(ROOT / _folder))

from intelligence import composite_runtime as composite
import bakata_candidate_runtime_layer as auxiliary
import bakata_prod_upstream as upstream_pins
import bpr_provenance as bpr
import bpr_qa_artifact as first_party
import host_agent_envelope as envelope

OPERATION_FIELDS = ("operation_id", "nonce", "host_epoch", "sequence",
                    "not_before", "claim_before")
IDENTITY_FIELDS = set(OPERATION_FIELDS) | {"owner_sub", "authorization", "approved_at"}
FIXTURE_FIELDS = {"repository", "builder_run", "ci_runs", "ci_jobs", "source",
                  "source_is_main_ancestor", "artifacts"}


class Refused(ValueError):
    """An input is not suitable for stage preparation."""


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path, limit):
    if path.is_symlink() or not path.is_file():
        raise Refused("local-regular-file-required")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise Refused("input-size-invalid")
    return raw


def _document(path, limit=bpr.MAX_API_BYTES):
    return envelope.json_object(_read(path, limit))


def _closed(row, fields, error):
    if type(row) is not dict or set(row) != fields:
        raise Refused(error)
    return row


def _sandbox_control():
    # Import lazily: Control resolves the configured target during import.
    try:
        import release_host_pull as hp
        selected = hp.resolve_target()
    except ValueError:
        raise Refused("sandbox-target-required") from None
    if not selected.sandbox or selected != hp.TARGET:
        raise Refused("sandbox-target-required")
    return hp


def _render(hp, plan, fixture_path, font_dir):
    sha, ci, binding, _, _ = hp.plan_pins(plan)
    fixture = _closed(_document(fixture_path), FIXTURE_FIELDS, "invalid-fixture")
    artifacts = fixture["artifacts"]
    if type(artifacts) is not list or len(artifacts) != 1:
        raise Refused("exactly-one-candidate-required")
    artifact = _closed(artifacts[0], {"path", "remote_artifact"}, "invalid-candidate")
    name = artifact["path"]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.zip", name):
        raise Refused("invalid-candidate-path")
    jobs, source = fixture["ci_jobs"], fixture["source"]
    if type(jobs) is not dict or type(source) is not dict:
        raise Refused("invalid-fixture")
    remote = artifact["remote_artifact"]
    if type(remote) is not dict or not isinstance(remote.get("name"), str):
        raise Refused("invalid-candidate")
    handoff = _read(fixture_path.parent / name, bpr.MAX_BUNDLE_BYTES)
    if remote.get("size_in_bytes") != len(handoff):
        raise Refused("candidate-size-mismatch")
    receipt, bundle = bpr.verify_bundle(
        handoff,
        repository=fixture["repository"], builder_run=fixture["builder_run"],
        remote_artifact=remote,
        run_id=binding["publisher_run_id"], run_attempt=binding["publisher_run_attempt"],
        ci_runs=fixture["ci_runs"],
        jobs_by_run=lambda run, attempt: jobs.get(f"{run}:{attempt}"),
        source_is_main_ancestor=fixture["source_is_main_ancestor"] is True,
        fetch_source=source.get,
    )
    if (receipt["source_commit"], receipt["ci_run_id"], receipt["ci_run_attempt"],
            receipt["github_artifact_id"], receipt["github_artifact_sha256"]) != (
            sha, ci["run_id"], ci["run_attempt"], binding["github_artifact_id"],
            binding["github_artifact_sha256"]):
        raise Refused("verified-artifact-plan-mismatch")

    # verify_bundle already verified the inner ZIP and its first-party manifest.
    with zipfile.ZipFile(io.BytesIO(bundle["bakata-release.zip"])) as archive:
        files = {name: archive.read(name) for name in archive.namelist()
                 if name != first_party.MANIFEST}
    occupied = {name.lower() for name in files}
    for name, expected in auxiliary.FONTS.items():
        data = _read(font_dir / name, composite.MAX_BYTES)
        if _sha(data) != expected:
            raise Refused("auxiliary-font-pin-mismatch")
        relative = "wp-content/themes/bakata/assets/fonts/" + name
        if relative.lower() in occupied:
            raise Refused("bpr-auxiliary-path-conflict")
        files[relative] = data

    manifest = composite.canonical(composite._valid({
        "schema": composite.SCHEMA, "source_commit": sha,
        "bpr_artifact_sha256": receipt["github_artifact_sha256"],
        "auxiliary_manifest_sha256": upstream_pins.AUXILIARY_MANIFEST_SHA256,
        "files": [{"path": name, "bytes": len(data), "sha256": _sha(data)}
                  for name, data in sorted(files.items())],
    }))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_STORED) as archive:
        for name, data in sorted({**files, "runtime-manifest.json": manifest}.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o444) << 16
            archive.writestr(info, data)
    raw = stream.getvalue()
    measurements = {"composite_digest": _sha(raw), "composite_bytes": len(raw),
                    "manifest_digest": _sha(manifest)}
    return raw, manifest, measurements


def _request(hp, plan, args, measurements):
    import host_agent_stage as stage
    import owner_sign_host_approval as signer

    pins = _closed(_document(args.pins), hp.STAGING_FIELDS, "invalid-staging-pins")
    policy_raw = _read(args.migration_policy, stage.MAX_POLICY_BYTES)
    package_raw = _read(args.executor_package, stage.MAX_PACKAGE_BYTES)
    for name, expected in dict(measurements, migration_policy_digest=_sha(policy_raw),
                               executor_package_digest=_sha(package_raw)).items():
        if type(pins[name]) is not type(expected) or pins[name] != expected:
            raise Refused("staging-pin-mismatch:" + name)
    identity = _closed(_document(args.identity), IDENTITY_FIELDS, "invalid-operation-identity")
    operation_fields = {field: identity[field] for field in OPERATION_FIELDS}
    parameters = hp.stage_parameters(plan, operation_id=identity["operation_id"], staging=pins)
    operation = hp.build_operation(hp.RELEASE_STAGE, parameters, **operation_fields)
    if args.migration_policy.name != measurements["manifest_digest"] + ".json":
        raise Refused("migration-policy-filename-mismatch")
    validator = stage.StageExecutor(
        None, hp.HOST_ID, policy_root=args.migration_policy.parent,
        executor_package=args.executor_package, custody_uid=getattr(os, "geteuid", lambda: 0)(),
        bucket=hp.BUCKET, owner=hp.ACCOUNT)
    try:
        validator._policy(parameters)
        validator._executor_package(parameters)
    except stage.StageBlocked as exc:
        raise Refused(exc.reason) from None
    owner_act = hp.build_owner_act(
        plan, operation, owner_sub=identity["owner_sub"], approved_at=identity["approved_at"],
        authorization=identity["authorization"])
    approval = hp.build_approval(operation, owner_act)
    # The signer's pre-custody validation uses these same Control validators.
    # Validate its window against the planned approval time, not the local clock.
    signer.check_window(operation, approval, dt.datetime.fromisoformat(approval["approved_at"]))
    return operation, approval, owner_act, pins


def _write(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)


def _run(args):
    hp = _sandbox_control()
    if args.command != "render":
        if not all((args.pins, args.migration_policy, args.executor_package)):
            raise Refused("reviewed-staging-pins-required")
        if args.identity is None:
            raise Refused("operation-identity-required")
        if args.command == "bundle" and args.signed is None:
            raise Refused("signed-approval-required")
    plan = _document(args.plan)
    raw, manifest, measurements = _render(hp, plan, args.fixture, args.auxiliary)
    if args.command == "render":
        args.output.mkdir()
        _write(args.output / "composite.zip", raw)
        _write(args.output / "runtime-manifest.json", manifest)
        print(json.dumps(measurements, sort_keys=True))
    else:
        operation, approval, act, pins = _request(hp, plan, args, measurements)
        result = {"operation": operation, "approval": approval}
        if args.command == "bundle":
            signed = _document(args.signed)
            if hp._approval_document(signed, operation) != approval:
                raise Refused("signed-approval-mismatch")
            result = {"owner_act": act, "signed_approval": signed, "staging": pins,
                      **{name: operation[name] for name in OPERATION_FIELDS}}
        _write(args.output, envelope.canonical(result) + b"\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "request", "bundle"):
        command = commands.add_parser(name)
        command.add_argument("--plan", type=Path, required=True)
        command.add_argument("--fixture", type=Path, required=True)
        command.add_argument("--auxiliary", type=Path, required=True, help="reviewed font directory")
        command.add_argument("--output", type=Path, required=True,
                             help="new directory for render; new file otherwise")
        if name != "render":
            command.add_argument("--pins", type=Path, help="required reviewed staging pins JSON")
            command.add_argument("--identity", type=Path, help="required exact operation identity JSON")
            command.add_argument("--migration-policy", type=Path, help="required reviewed policy JSON")
            command.add_argument("--executor-package", type=Path, help="required reviewed package JSON")
        if name == "bundle":
            command.add_argument("--signed", type=Path, help="required output from the separate signer")
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print("refused: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
