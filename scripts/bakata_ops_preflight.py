#!/usr/bin/env python3
"""Live pre-send staging preflight for the one PROD dispatch.

The dispatch job must observe the target host read-only and prove exactly one
accredited staged release for the planned SHA before it writes intake,
reserves the latch or sends SSM. ``prepare`` never receives AWS: this module
only validates pins offline there.

Evidence transport today is one fixed SSM document, ``Bakata-Prod-Staging-
Observe`` (never ``AWS-RunShellScript``), executed through a separate observer
role. The host emits one canonical JSON line; this module owns the closed
schema, the canonical parser and the comparison against the prepared plan.
No function here sends a deploy command, grants authority or retries.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re

from bakata_ops_targets import ACCOUNT, REGION, destination

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "bakata-prod-staging-observation-v1"
DOCUMENT = "Bakata-Prod-Staging-Observe"
DOCUMENT_PATH = ROOT / "infra/ssm/Bakata-Prod-Staging-Observe.json"
BINDING_PATH = ROOT / "infra/ops-control/prod-staging-observe-binding.json"
BINDING_SCHEMA = "bakata-prod-staging-observe-binding-v2"
# Single shared byte limit for the canonical observation: the latch admission
# (infra/ops-control/release_dispatch_latch.PREFLIGHT_MAX_BYTES) validates the
# same evidence and a test enforces both sides agree.
MAX_BYTES = 8192
MAX_ENTRIES = 64
MAX_PATH = 300
FRESH_SECONDS = 600
FUTURE_SKEW_SECONDS = 60
BACKUP_MAX_AGE_SECONDS = 7 * 24 * 3600
SHA40 = re.compile(r"[a-f0-9]{40}")
HEX64 = re.compile(r"[a-f0-9]{64}")
ENTRY = re.compile(r"[A-Za-z0-9._-]{1,200}")
REASON = re.compile(r"[a-z0-9-]{1,48}")
POLICIES = ("no-data-change", "backward-compatible")
TRANSPORTS = ("ssm",)
COMPOSITE_SCHEMA = "bakata-composite-runtime-v1"
JOURNAL_BLOCKING = frozenset(("switching", "verifying", "reconciliation-required"))
JOURNAL_TERMINAL = frozenset(("succeeded", "rolled-back"))
REASONS = frozenset((
    "releases-root-unverified", "staging-selection-zero",
    "staging-selection-multiple", "staging-selection-obstructed",
    "staging-in-progress", "pointer-staging-present", "staging-verify-failed",
    "staging-identity-mismatch", "staging-source-mismatch",
    "staging-artifact-mismatch", "staging-not-composite", "current-unverified",
    "current-not-symlink", "current-equals-candidate",
    "migration-policy-unverified", "backup-missing", "backup-stale",
    "journal-blocking", "journal-current-divergence",
    "installation-marker-present", "operations-lock-busy",
    "operations-lock-unverified", "host-identity-mismatch",
    "observation-invalid", "observation-unavailable"))


class Blocked(RuntimeError):
    """Fail closed with one fixed reason; never a free-text host message."""


def _unique(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-key")
        row[key] = value
    return row


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _exact(row, fields):
    if type(row) is not dict or set(row) != set(fields):
        raise ValueError("fields")
    return row


def _text(value, pattern=None, *, maximum=MAX_PATH):
    if not isinstance(value, str) or not 0 < len(value) <= maximum:
        raise ValueError("text")
    if pattern is not None and pattern.fullmatch(value) is None:
        raise ValueError("text")
    return value


def _int(value, low=0, high=10**16):
    if type(value) is not int or not low <= value < high:
        raise ValueError("int")
    return value


def _bool(value):
    if type(value) is not bool:
        raise ValueError("bool")
    return value


def _names(value):
    if (type(value) is not list or len(value) > MAX_ENTRIES
            or not all(ENTRY.fullmatch(item) for item in value if isinstance(item, str))
            or len(value) != len([item for item in value if isinstance(item, str)])
            or len(set(value)) != len(value) or value != sorted(value)):
        raise ValueError("names")
    return value


def _time(value, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("time")
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("time") from None
    if stamp.tzinfo is None:
        raise ValueError("time")
    stamp = stamp.astimezone(dt.timezone.utc)
    if stamp.isoformat() != value:
        raise ValueError("time")
    return stamp


def _absolute_release_path(value):
    _text(value)
    if not value.startswith("/srv/bakata/releases/"):
        raise ValueError("path")
    return value


def _host(row, fields):
    _exact(row, fields)
    expected = destination("production")
    if (row.get("managed_node") != expected.managed_instance
            or row.get("hostname") != expected.hostname):
        raise Blocked("host-identity-mismatch")
    if "private_ipv4" in fields and row.get("private_ipv4") != expected.private_ip:
        raise Blocked("host-identity-mismatch")
    if "account" in fields and row.get("account") != ACCOUNT:
        raise Blocked("host-identity-mismatch")
    if "region" in fields and row.get("region") != REGION:
        raise Blocked("host-identity-mismatch")
    return row


def _validate_observed(row):
    _exact(row, ("schema", "state", "transport", "sha", "host", "releases_root",
                 "selection", "release", "current", "journal",
                 "marker_present", "pointer_staging_present",
                 "journal_staging_present", "incoming_present", "lock",
                 "migration_policy", "backup", "observe_command", "observed_at"))
    if (row["schema"] != SCHEMA or row["state"] != "observed"
            or row["transport"] not in TRANSPORTS):
        raise ValueError("state")
    _text(row["sha"], SHA40, maximum=40)
    _host(row["host"], ("managed_node", "hostname", "private_ipv4", "euid",
                        "account", "region"))
    if row["host"]["euid"] != 0:
        raise Blocked("host-identity-mismatch")
    if row["releases_root"] != "/srv/bakata/releases":
        raise ValueError("root")
    selection = _exact(row["selection"], ("match_count", "matching_entries",
                                          "obstructions"))
    _int(selection["match_count"], 0, MAX_ENTRIES)
    _names(selection["matching_entries"])
    _names(selection["obstructions"])
    release = _exact(row["release"], ("name", "manifest_schema", "manifest_sha256",
                                      "source_commit", "bpr_artifact_sha256",
                                      "auxiliary_manifest_sha256", "file_count"))
    _text(release["name"], ENTRY)
    _text(release["manifest_schema"], maximum=80)
    _text(release["manifest_sha256"], HEX64, maximum=64)
    _text(release["source_commit"], SHA40, maximum=40)
    _text(release["bpr_artifact_sha256"], HEX64, maximum=64)
    _text(release["auxiliary_manifest_sha256"], HEX64, maximum=64)
    _int(release["file_count"], 1, 200001)
    current = _exact(row["current"], ("is_symlink", "target", "manifest_sha256",
                                      "source_commit", "verified",
                                      "distinct_from_release"))
    _bool(current["is_symlink"])
    _absolute_release_path(current["target"])
    _text(current["manifest_sha256"], HEX64, maximum=64)
    _text(current["source_commit"], SHA40, maximum=40)
    _bool(current["verified"])
    _bool(current["distinct_from_release"])
    journal = _exact(row["journal"], ("present", "state", "target", "previous", "sha256"))
    _bool(journal["present"])
    if journal["present"]:
        _text(journal["state"], REASON, maximum=48)
        _absolute_release_path(journal["target"])
        _text(journal["sha256"], HEX64, maximum=64)
        if journal["previous"] is not None:
            _absolute_release_path(journal["previous"])
    elif any(journal[key] is not None for key in ("state", "target", "previous", "sha256")):
        raise ValueError("journal")
    for key in ("marker_present", "pointer_staging_present",
                "journal_staging_present", "incoming_present"):
        _bool(row[key])
    lock = _exact(row["lock"], ("present", "mode", "uid", "device", "inode",
                                "shared_lock_acquired"))
    _bool(lock["present"])
    _text(lock["mode"], maximum=8)
    _int(lock["uid"], 0, 10**9)
    _int(lock["device"], 0, 10**18)
    _int(lock["inode"], 0, 10**18)
    _bool(lock["shared_lock_acquired"])
    policy = _exact(row["migration_policy"], ("custody", "release_digest",
                                             "policy", "sha256"))
    if policy["custody"] not in ("pass", "fail") or policy["policy"] not in POLICIES:
        raise ValueError("policy")
    _text(policy["release_digest"], HEX64, maximum=64)
    _text(policy["sha256"], HEX64, maximum=64)
    backup = _exact(row["backup"], ("candidates", "latest", "latest_manifest_present",
                                    "latest_captured"))
    _int(backup["candidates"], 0, 1000)
    if backup["candidates"]:
        _text(backup["latest"], ENTRY)
        _bool(backup["latest_manifest_present"])
        # A present directory with unverifiable contents reports no capture
        # time; compare() then blocks as backup-missing, never a crash.
        _time(backup["latest_captured"], optional=True)
    elif (backup["latest"] is not None or backup["latest_captured"] is not None
          or backup["latest_manifest_present"] is not False):
        raise ValueError("backup")
    command = _exact(row["observe_command"], ("document_name",
                                              "document_version"))
    if command["document_name"] != DOCUMENT:
        raise ValueError("document")
    _text(command["document_version"], re.compile(r"[1-9][0-9]{0,3}"), maximum=4)
    _time(row["observed_at"])
    return row


def latch_command():
    # Same SSM command id shape used by the latch and deploy contracts.
    return re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _validate_blocked(row):
    _exact(row, ("schema", "state", "reason", "sha", "host", "observed_at"))
    if row["schema"] != SCHEMA or row["state"] != "blocked":
        raise ValueError("state")
    if row["reason"] not in REASONS:
        raise ValueError("reason")
    _text(row["sha"], SHA40, maximum=40)
    _host(row["host"], ("managed_node", "hostname"))
    _time(row["observed_at"])
    return row


def parse_observation(text):
    """Strict canonical one-line parser; anything else blocks."""
    try:
        if isinstance(text, str):
            raw = text.encode("utf-8")
        elif isinstance(text, bytes):
            raw = text
        else:
            raise ValueError("type")
        if not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("size")
        decoded = raw.decode("utf-8", "strict")
        lines = decoded.splitlines()
        if len(lines) != 1 or not lines[0]:
            raise ValueError("lines")
        line = lines[0]
        row = json.loads(line, object_pairs_hook=_unique)
        if _canonical(row).decode() != line:
            raise ValueError("canonical")
        if type(row) is not dict or row.get("schema") != SCHEMA:
            raise ValueError("schema")
        if row.get("state") == "observed":
            return _validate_observed(row)
        if row.get("state") == "blocked":
            return _validate_blocked(row)
        raise ValueError("state")
    except Blocked:
        raise
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise Blocked("observation-invalid") from None


def _plan_pins(plan):
    """Re-check the plan facts this decision depends on; never trust shape."""
    if type(plan) is not dict or plan.get("target") != "production":
        raise Blocked("observation-invalid")
    sha = plan.get("candidate_sha")
    ci = plan.get("ci")
    binding = plan.get("preparation_binding")
    receipt = plan.get("artifact_receipt")
    pin = plan.get("selected_artifact_pin")
    if not isinstance(sha, str) or SHA40.fullmatch(sha) is None:
        raise Blocked("observation-invalid")
    if (type(ci) is not dict or ci.get("source_commit") != sha
            or type(binding) is not dict or binding.get("source_commit") != sha
            or binding.get("target") != "production"):
        raise Blocked("observation-invalid")
    if (type(receipt) is not dict
            or receipt.get("deployment_authorized") is not False
            or receipt.get("deployment_performed") is not False
            or not isinstance(receipt.get("artifact_sha256"), str)
            or HEX64.fullmatch(receipt["artifact_sha256"]) is None):
        raise Blocked("observation-invalid")
    external = binding.get("github_artifact_sha256")
    if (not isinstance(external, str) or HEX64.fullmatch(external) is None
            or type(pin) is not dict
            or pin.get("github_artifact_id") != binding.get("github_artifact_id")
            or pin.get("github_artifact_sha256") != "sha256:" + external):
        raise Blocked("observation-invalid")
    return {"sha": sha, "internal_artifact_sha256": receipt["artifact_sha256"],
            "external_artifact_sha256": external,
            "artifact_id": binding["github_artifact_id"],
            "ci_run": ci.get("run_id"), "ci_attempt": ci.get("run_attempt")}


def _validate_binding(binding):
    _exact(binding, ("schema", "account", "region", "document", "document_version",
                     "document_sha256", "staging_observe_role", "follow_role",
                     "managed_node", "hostname",
                     "activation", "execution_authority"))
    if (binding["schema"] != BINDING_SCHEMA or binding["account"] != ACCOUNT
            or binding["region"] != REGION or binding["document"] != DOCUMENT
            or binding["activation"] is not False
            or binding["execution_authority"] is not False):
        raise ValueError("binding")
    _text(binding["document_version"], re.compile(r"[1-9][0-9]{0,3}"), maximum=4)
    _text(binding["document_sha256"], HEX64, maximum=64)
    _text(binding["staging_observe_role"],
          re.compile(r"BakataReleaseProductionStagingObserve"), maximum=64)
    _text(binding["follow_role"],
          re.compile(r"BakataReleaseProductionObserverFollow"), maximum=64)
    expected = destination("production")
    if binding["managed_node"] != expected.managed_instance \
            or binding["hostname"] != expected.hostname:
        raise ValueError("binding")
    return binding


def validate_offline_binding(root=ROOT, *, plan=None):
    """`prepare`-side, AWS-free validation of document, binding and plan pins."""
    root = Path(root)
    try:
        binding = _validate_binding(json.loads(
            (root / "infra/ops-control/prod-staging-observe-binding.json").read_text(
                encoding="utf-8")))
    except (OSError, ValueError, TypeError, KeyError):
        raise Blocked("observation-invalid") from None
    raw = (root / "infra/ssm/Bakata-Prod-Staging-Observe.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != binding["document_sha256"]:
        raise Blocked("observation-invalid")
    try:
        document = json.loads(raw)
        steps = document["mainSteps"]
        parameters = document["parameters"]
        if (type(document) is not dict
                or document.get("schemaVersion") != "2.2" or type(steps) is not list
                or len(steps) != 1 or type(steps[0]) is not dict
                or steps[0].get("action") != "aws:runShellScript"
                or steps[0].get("name") != "observeStaging"
                or type(parameters) is not dict or set(parameters) != {"Sha"}
                or type(parameters["Sha"]) is not dict
                or parameters["Sha"].get("allowedPattern") != "^[0-9a-f]{40}$"
                or parameters["Sha"].get("interpolationType") != "ENV_VAR"):
            raise ValueError("document")
        inputs = steps[0].get("inputs")
        commands = inputs.get("runCommand") if type(inputs) is dict else None
        if (type(commands) is not list or not commands
                or not all(isinstance(command, str) for command in commands)):
            raise ValueError("document")
        text = "\n".join(commands)
        if ("{{" in text or "}}" in text
                or any(token in text for token in (
                    "AWS-RunShellScript", "curl", "wget", "git ", "docker", "rm ",
                    "eval", "bash -c", "sh -c"))
                or commands[-1] != ("exec /usr/bin/python3 "
                                    "/usr/local/lib/bakata/scripts/"
                                    "prod_staging_observe.py \"$SSM_Sha\"")):
            raise ValueError("document")
    except (ValueError, TypeError, KeyError):
        raise Blocked("observation-invalid") from None
    if plan is not None:
        _plan_pins(plan)
    return binding


def compare(observation, *, plan, binding, auxiliary_manifest_sha256, now,
            backup_max_age_seconds=BACKUP_MAX_AGE_SECONDS):
    """Compare one closed observation with the prepared plan and live pins."""
    pins = _plan_pins(plan)
    binding = _validate_binding(binding)
    if not isinstance(auxiliary_manifest_sha256, str) \
            or HEX64.fullmatch(auxiliary_manifest_sha256) is None:
        raise Blocked("observation-invalid")
    now = _time(now if isinstance(now, str) else now.astimezone(dt.timezone.utc).isoformat())
    if isinstance(observation, dict) and observation.get("state") == "blocked":
        try:
            row = _validate_blocked(observation)
        except Blocked:
            raise
        except (ValueError, TypeError, KeyError):
            raise Blocked("observation-invalid") from None
    elif isinstance(observation, dict):
        try:
            row = _validate_observed(observation)
        except Blocked:
            raise
        except (ValueError, TypeError, KeyError):
            raise Blocked("observation-invalid") from None
    else:
        row = parse_observation(observation)
    if row["state"] == "blocked":
        raise Blocked(row["reason"])
    if row["sha"] != pins["sha"]:
        raise Blocked("staging-source-mismatch")
    selection, release, current = row["selection"], row["release"], row["current"]
    if selection["obstructions"]:
        raise Blocked("staging-selection-obstructed")
    if selection["match_count"] == 0:
        raise Blocked("staging-selection-zero")
    if selection["match_count"] > 1:
        raise Blocked("staging-selection-multiple")
    if len(selection["matching_entries"]) != 1:
        raise Blocked("staging-selection-multiple")
    if not selection["matching_entries"][0].startswith(pins["sha"] + "-"):
        raise Blocked("staging-identity-mismatch")
    if release["name"] != pins["sha"] + "-" + release["manifest_sha256"]:
        raise Blocked("staging-identity-mismatch")
    if release["source_commit"] != pins["sha"]:
        raise Blocked("staging-source-mismatch")
    if release["manifest_schema"] != COMPOSITE_SCHEMA:
        raise Blocked("staging-not-composite")
    if release["bpr_artifact_sha256"] != pins["internal_artifact_sha256"]:
        raise Blocked("staging-artifact-mismatch")
    if release["auxiliary_manifest_sha256"] != auxiliary_manifest_sha256:
        raise Blocked("staging-identity-mismatch")
    if not current["is_symlink"]:
        raise Blocked("current-not-symlink")
    if not current["verified"]:
        raise Blocked("current-unverified")
    if not current["distinct_from_release"] or current["target"] == \
            row["releases_root"] + "/" + release["name"]:
        raise Blocked("current-equals-candidate")
    if (current["manifest_sha256"] == release["manifest_sha256"]
            or current["source_commit"] == pins["sha"]):
        raise Blocked("current-equals-candidate")
    journal = row["journal"]
    if journal["present"] and journal["state"] in JOURNAL_BLOCKING:
        raise Blocked("journal-blocking")
    if journal["present"] and journal["state"] == "rolled-back":
        # The observation carries the restored pointer but not the recovery scope: a
        # pointer-only recovery may still serve the failed release. Reconcile first.
        raise Blocked("journal-rollback-unverified")
    if journal["present"] and journal["state"] in JOURNAL_TERMINAL \
            and journal["target"] != current["target"]:
        raise Blocked("journal-current-divergence")
    if row["marker_present"]:
        raise Blocked("installation-marker-present")
    if row["pointer_staging_present"] or row["journal_staging_present"]:
        raise Blocked("pointer-staging-present")
    if row["incoming_present"]:
        raise Blocked("staging-in-progress")
    lock = row["lock"]
    if lock["present"] and not lock["shared_lock_acquired"]:
        raise Blocked("operations-lock-busy")
    if (not lock["present"] or lock["mode"] != "0600" or lock["uid"] != 0):
        raise Blocked("operations-lock-unverified")
    policy = row["migration_policy"]
    if (policy["custody"] != "pass" or policy["release_digest"] != release["manifest_sha256"]
            or policy["policy"] not in POLICIES):
        raise Blocked("migration-policy-unverified")
    if row["backup"]["candidates"] < 1 or row["backup"]["latest_manifest_present"] is not True:
        raise Blocked("backup-missing")
    if now - _time(row["backup"]["latest_captured"]) > dt.timedelta(
            seconds=backup_max_age_seconds):
        raise Blocked("backup-stale")
    observed = _time(row["observed_at"])
    if observed > now + dt.timedelta(seconds=FUTURE_SKEW_SECONDS):
        raise Blocked("observation-invalid")
    if now - observed > dt.timedelta(seconds=FRESH_SECONDS):
        raise Blocked("observation-invalid")
    command = row["observe_command"]
    if (command["document_name"] != binding["document"]
            or command["document_version"] != binding["document_version"]):
        raise Blocked("observation-invalid")
    return {"evidence": row, "preflight_sha256": hashlib.sha256(_canonical(row)).hexdigest()}


def validate_result(result, *, plan):
    """Re-check a preflight result before it is admitted or persisted."""
    _exact(result, ("evidence", "preflight_sha256"))
    pins = _plan_pins(plan)
    row = _validate_observed(result["evidence"])
    if (row["sha"] != pins["sha"]
            or result["preflight_sha256"]
            != hashlib.sha256(_canonical(row)).hexdigest()):
        raise Blocked("observation-invalid")
    return result


def observe(client, *, sha, document_version, document_hash,
            timeout_seconds=300, follow_timeout_seconds=360,
            interval_seconds=5, sleeper=None, monotonic=None):
    """ONE fixed read-only SSM observation; never a deploy document."""
    import bakata_ops_ssm as ssm
    if not isinstance(sha, str) or SHA40.fullmatch(sha) is None:
        raise Blocked("observation-invalid")
    if not isinstance(document_hash, str) or HEX64.fullmatch(document_hash) is None:
        raise Blocked("observation-invalid")
    if type(timeout_seconds) is not int or not 0 < timeout_seconds <= 300:
        raise Blocked("observation-invalid")
    if type(follow_timeout_seconds) is not int or not 0 < follow_timeout_seconds <= 360:
        raise Blocked("observation-invalid")
    node = destination("production").managed_instance
    options = {}
    if sleeper is not None:
        options["sleeper"] = sleeper
    if monotonic is not None:
        options["monotonic"] = monotonic
    try:
        response = client.send_command(
            DocumentName=DOCUMENT, DocumentVersion=document_version,
            DocumentHash=document_hash, DocumentHashType="Sha256",
            InstanceIds=[node], Parameters={"Sha": [sha]},
            TimeoutSeconds=timeout_seconds, MaxConcurrency="1", MaxErrors="0")
    except Exception:
        raise Blocked("observation-unavailable") from None
    command = response.get("Command") if type(response) is dict else None
    command_id = command.get("CommandId") if type(command) is dict else None
    if not isinstance(command_id, str) or latch_command().fullmatch(command_id) is None:
        raise Blocked("observation-unavailable")
    result = ssm.follow(client, command_id, target="production",
                        timeout_seconds=follow_timeout_seconds,
                        interval_seconds=interval_seconds, **options)
    if result["state"] in ("timeout", "blocked"):
        raise Blocked("observation-unavailable")
    # The invocation must be the fixed observation document, not merely a
    # host line that claims transport "ssm".
    if result.get("document") != DOCUMENT:
        raise Blocked("observation-invalid")
    try:
        row = parse_observation(result["stdout"])
    except Blocked:
        raise Blocked("observation-invalid") from None
    if row["state"] == "blocked":
        raise Blocked(row["reason"])
    return row


def preflight(client, *, plan, binding, auxiliary_manifest_sha256, now,
              timeout_seconds=300, follow_timeout_seconds=360,
              interval_seconds=5, sleeper=None, monotonic=None):
    """Live read-only observation followed by the exact plan comparison."""
    row = observe(client, sha=plan.get("candidate_sha"),
                  document_version=binding.get("document_version"),
                  document_hash=binding.get("document_sha256"),
                  timeout_seconds=timeout_seconds,
                  follow_timeout_seconds=follow_timeout_seconds,
                  interval_seconds=interval_seconds, sleeper=sleeper,
                  monotonic=monotonic)
    return compare(row, plan=plan, binding=binding,
                   auxiliary_manifest_sha256=auxiliary_manifest_sha256, now=now)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--auxiliary-manifest-sha256", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        binding = validate_offline_binding(plan=plan)
        import boto3
        result = preflight(boto3.client("ssm", region_name=REGION), plan=plan,
                           binding=binding,
                           auxiliary_manifest_sha256=args.auxiliary_manifest_sha256,
                           now=dt.datetime.now(dt.timezone.utc))
        if args.output is not None:
            args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n",
                                   encoding="utf-8")
        print(json.dumps({"state": "observed",
                          "preflight_sha256": result["preflight_sha256"]},
                         sort_keys=True))
        return 0
    except (Blocked, ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
