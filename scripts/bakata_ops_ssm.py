#!/usr/bin/env python3
"""Bounded SSM follow-up and fixed post-swap observation for Bakata Control.

Two narrow operations, both fail-closed:

- ``follow`` polls one *known* command id on the registered production
  instance (``bakata_ops_targets``) until a terminal state or a bounded
  deadline. It never sends a command. Stdout/stderr are returned
  separately and verbatim (the receipt publisher reports on stderr,
  see #736); nothing raw is written to any journal here.
- ``observe`` runs ONE fixed, allowlisted read-only script (below) and
  parses its tagged lines: ``readlink`` of ``current``, SHA-256 of the
  installed ``runtime-manifest.json``, the host release journal
  (state/target/previous), SHA-256 of explicitly named plugin files and
  ``grep -c`` counts for explicitly named files/literals. Only direct
  paths are joined under the resolved release target; there is no
  traversal of the ``current`` symlink and no caller-supplied shell:
  paths/literals are validated against closed patterns and quoted.
"""
import argparse
import json
import re
import shlex
import time
from pathlib import Path

from bakata_ops_targets import REGION, destination

SCHEMA_FOLLOW = "bakata-ops-ssm-follow-v1"
SCHEMA_OBSERVATION = "bakata-ops-ssm-observation-v1"
COMMAND_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
HEX64 = re.compile(r"[a-f0-9]{64}")
SHA40 = re.compile(r"[a-f0-9]{40}")
CURRENT = "/srv/bakata/current"
JOURNAL = "/var/lib/bakata/production/release-journal.json"
OBSERVE_DOCUMENT = "AWS-RunShellScript"
OBSERVE_TIMEOUT_SECONDS = 120
MAX_TIMEOUT_SECONDS = 1800
MAX_INTERVAL_SECONDS = 60
DEFAULT_TIMEOUT_SECONDS = 900
DEFAULT_INTERVAL_SECONDS = 5
MAX_PLUGIN_FILES = 20
MAX_GREP_CHECKS = 20
MAX_CHANNEL_CHARS = 65536
NON_TERMINAL = frozenset(("Pending", "InProgress", "Delayed", "Cancelling"))
TERMINAL_FAILED = frozenset(("Failed", "TimedOut", "Cancelled"))
# Repo-relative plugin files only: fixed plugin roots, no traversal,
# no absolute paths, no backslashes. Direct paths under the release.
PLUGIN_FILE = re.compile(
    r"wp-content/plugins/(?:bakata-core|woocommerce)/[A-Za-z0-9][A-Za-z0-9._/-]*\.(?:php|json)")
# Explicit literals for grep -F: conservative charset, never shell text.
LITERAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/:]{0,79}")
RELEASE_TARGET = re.compile(r"/srv/bakata/releases/([0-9a-f]{40})-[A-Za-z0-9._-]+")
RELEASE_PATH = re.compile(r"/srv/bakata/releases/[A-Za-z0-9._-]+")
JOURNAL_STATE = re.compile(r"[a-z0-9-]{1,40}")


class Blocked(RuntimeError):
    """Fail closed with a sanitized code; never leak raw command output."""


def _node(target):
    return destination(target).managed_instance


def _bounded(name, value, cap):
    if type(value) is not int or not 0 < value <= cap:
        raise ValueError(name + "-out-of-range")
    return value


def _channel(value):
    if not isinstance(value, str):
        return ""
    return value[:MAX_CHANNEL_CHARS]


def _error_tag(exc):
    response = getattr(exc, "response", None)
    code = None
    if type(response) is dict and type(response.get("Error")) is dict:
        code = response["Error"].get("Code")
    tag = str(code or type(exc).__name__).lower()
    cleaned = "".join(ch for ch in tag if ch.isalnum() or ch == "-")[:48]
    return cleaned or "unknown"


def _invocation(response):
    if type(response) is not dict:
        return {}
    command = response.get("Command")
    return command if type(command) is dict else response


def _result(state, command_id, node, target, status, code, stdout, stderr, polls,
            error=None, invocation=None, identity_mismatch=False):
    row = {"schema": SCHEMA_FOLLOW, "state": state, "status": status,
           "response_code": code, "command_id": command_id,
           "instance_id": node, "target": target, "stdout": stdout,
           "stderr": stderr, "polls": polls, "deployment_verified": False,
           "execution_authorized": False}
    if identity_mismatch:
        row["identity_mismatch"] = True
    for key, source in (("document", "DocumentName"),
                        ("document_version", "DocumentVersion"),
                        ("plugin_name", "PluginName")):
        value = invocation.get(source) if type(invocation) is dict else None
        row[key] = value if isinstance(value, str) and 0 < len(value) <= 64 else None
    if error is not None:
        row["error"] = error
    return row


def follow(client, command_id, *, target="production",
           timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
           interval_seconds=DEFAULT_INTERVAL_SECONDS,
           sleeper=time.sleep, monotonic=time.monotonic):
    """Poll one known command to a terminal state, deadline-bounded.

    Returns a sanitized result separating stdout/stderr verbatim.
    States: ``succeeded`` (Success with response code 0), ``failed``
    (terminal non-success), ``timeout`` (deadline while non-terminal,
    resumable by polling the same command again) and ``blocked``
    (identity mismatch, unknown status or client error).
    """
    if not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id):
        raise ValueError("invalid-command-id")
    _bounded("timeout-seconds", timeout_seconds, MAX_TIMEOUT_SECONDS)
    _bounded("interval-seconds", interval_seconds, MAX_INTERVAL_SECONDS)
    node = _node(target)
    if client is None or not callable(getattr(client, "get_command_invocation", None)):
        raise ValueError("ssm-client-required")
    deadline = monotonic() + timeout_seconds
    max_polls = int(timeout_seconds // interval_seconds) + 2
    polls = 0
    while True:
        polls += 1
        try:
            response = client.get_command_invocation(
                CommandId=command_id, InstanceId=node)
        except Exception as exc:
            return _result("blocked", command_id, node, target, None, None,
                           "", "", polls, error=_error_tag(exc))
        invocation = _invocation(response)
        status = invocation.get("Status")
        if not isinstance(status, str):
            status = None
        if (invocation.get("CommandId") != command_id
                or invocation.get("InstanceId") != node):
            return _result("blocked", command_id, node, target, status, None,
                           "", "", polls, invocation=invocation,
                           identity_mismatch=True)
        code = invocation.get("ResponseCode")
        code = code if type(code) is int else None
        stdout = _channel(invocation.get("StandardOutputContent"))
        stderr = _channel(invocation.get("StandardErrorContent"))
        if status == "Success" and code == 0:
            return _result("succeeded", command_id, node, target, status, code,
                           stdout, stderr, polls, invocation=invocation)
        if status in TERMINAL_FAILED or status == "Success":
            return _result("failed", command_id, node, target, status, code,
                           stdout, stderr, polls, invocation=invocation)
        if status not in NON_TERMINAL:
            return _result("blocked", command_id, node, target, status, code,
                           stdout, stderr, polls, invocation=invocation)
        remaining = deadline - monotonic()
        if polls >= max_polls or remaining <= 0:
            return _result("timeout", command_id, node, target, status, code,
                           stdout, stderr, polls, invocation=invocation)
        sleeper(min(interval_seconds, remaining))


def _validate_plugin_files(plugin_files):
    if plugin_files is None:
        return ()
    if isinstance(plugin_files, (str, bytes)) or not isinstance(
            plugin_files, (list, tuple)):
        raise ValueError("invalid-plugin-files")
    if len(plugin_files) > MAX_PLUGIN_FILES:
        raise ValueError("too-many-plugin-files")
    seen = set()
    for path in plugin_files:
        if (not isinstance(path, str) or len(path) > 255
                or not PLUGIN_FILE.fullmatch(path)
                or "//" in path or "\\" in path
                or any(part in ("", ".", "..") for part in path.split("/"))
                or path in seen):
            raise ValueError("plugin-file-not-allowlisted")
        seen.add(path)
    return tuple(plugin_files)


def _validate_grep_checks(grep_checks):
    if grep_checks is None:
        return ()
    if isinstance(grep_checks, (str, bytes)) or not isinstance(
            grep_checks, (list, tuple)):
        raise ValueError("invalid-grep-checks")
    if len(grep_checks) > MAX_GREP_CHECKS:
        raise ValueError("too-many-grep-checks")
    seen = set()
    rows = []
    for check in grep_checks:
        if type(check) is dict:
            path, literal = check.get("path"), check.get("literal")
        elif isinstance(check, (list, tuple)) and len(check) == 2:
            path, literal = check
        else:
            raise ValueError("invalid-grep-check")
        if (not isinstance(path, str) or len(path) > 255
                or not PLUGIN_FILE.fullmatch(path)
                or "//" in path or "\\" in path
                or any(part in ("", ".", "..") for part in path.split("/"))
                or not isinstance(literal, str) or not LITERAL.fullmatch(literal)
                or (path, literal) in seen):
            raise ValueError("grep-check-not-allowlisted")
        seen.add((path, literal))
        rows.append((path, literal))
    return tuple(rows)


def build_observe_script(plugin_files=(), grep_checks=()):
    """The single fixed observation script; inputs are allowlisted only."""
    files = _validate_plugin_files(plugin_files)
    checks = _validate_grep_checks(grep_checks)
    journal_code = (
        "import json;"
        "d=json.load(open(\"" + JOURNAL + "\"));"
        "print(\"journal_state=\"+str(d.get(\"state\") or \"\"));"
        "print(\"journal_target=\"+str(d.get(\"target\") or \"\"));"
        "print(\"journal_previous=\"+str(d.get(\"previous\") or \"\"))")
    lines = [
        "set -eu",
        "target=$(readlink -f " + shlex.quote(CURRENT) + ")",
        "printf 'current_target=%s\\n' \"$target\"",
        "digest=$(sha256sum -- \"$target/runtime-manifest.json\" | cut -d' ' -f1)",
        "printf 'runtime_manifest_sha256=%s\\n' \"$digest\"",
        "python3 -c " + shlex.quote(journal_code),
    ]
    for index, rel in enumerate(files):
        lines.append(
            "digest_" + str(index) + "=$(sha256sum -- \"$target\"/"
            + shlex.quote(rel) + " | cut -d' ' -f1)")
        lines.append("printf 'plugin_" + str(index) + "=%s\\n' \"$digest_"
                     + str(index) + "\"")
    for index, (rel, literal) in enumerate(checks):
        lines.append(
            "count_" + str(index) + "=$(grep -F -c -- " + shlex.quote(literal)
            + " \"$target\"/" + shlex.quote(rel) + " || true)")
        lines.append("printf 'grep_" + str(index) + "=%s\\n' \"$count_"
                     + str(index) + "\"")
    return "\n".join(lines) + "\n"


def _parse_observe_output(stdout, plugin_files, grep_checks, command_id, node, target):
    allowed = {"current_target", "runtime_manifest_sha256", "journal_state",
               "journal_target", "journal_previous"}
    allowed.update("plugin_" + str(i) for i in range(len(plugin_files)))
    allowed.update("grep_" + str(i) for i in range(len(grep_checks)))
    rows = {}
    for line in str(stdout).splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in allowed:
            continue
        if key in rows:
            raise Blocked("observe-ambiguous-output")
        rows[key] = value
    required = {"current_target", "runtime_manifest_sha256", "journal_state",
                "journal_target", "journal_previous"}
    required.update("plugin_" + str(i) for i in range(len(plugin_files)))
    required.update("grep_" + str(i) for i in range(len(grep_checks)))
    if set(rows) != required:
        raise Blocked("observe-incomplete-output")
    match = RELEASE_TARGET.fullmatch(rows["current_target"])
    if match is None or not HEX64.fullmatch(rows["runtime_manifest_sha256"]):
        raise Blocked("observe-invalid-target-or-digest")
    if not JOURNAL_STATE.fullmatch(rows["journal_state"]):
        raise Blocked("observe-invalid-journal")
    if not RELEASE_PATH.fullmatch(rows["journal_target"]):
        raise Blocked("observe-invalid-journal")
    previous = rows["journal_previous"]
    if previous in ("", "None"):
        previous = None
    elif not RELEASE_PATH.fullmatch(previous):
        raise Blocked("observe-invalid-journal")
    plugins = {}
    for index, rel in enumerate(plugin_files):
        digest = rows["plugin_" + str(index)]
        if not HEX64.fullmatch(digest):
            raise Blocked("observe-invalid-plugin-digest")
        plugins[rel] = digest
    greps = []
    for index, (rel, literal) in enumerate(grep_checks):
        text = rows["grep_" + str(index)]
        if not re.fullmatch(r"[0-9]{1,10}", text):
            raise Blocked("observe-invalid-grep-count")
        greps.append({"path": rel, "literal": literal, "count": int(text)})
    return {"schema": SCHEMA_OBSERVATION, "state": "observed",
            "command_id": command_id, "instance_id": node, "target": target,
            "current_target": rows["current_target"],
            "current_sha": match.group(1),
            "runtime_manifest_sha256": rows["runtime_manifest_sha256"],
            "runtime_digest": rows["runtime_manifest_sha256"],
            "journal": {"state": rows["journal_state"],
                        "target": rows["journal_target"], "previous": previous},
            "plugin_sha256": plugins, "grep_counts": greps,
            "deployment_verified": False, "execution_authorized": False}


def observe(client, *, target="production", plugin_files=(), grep_checks=(),
            timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
            interval_seconds=DEFAULT_INTERVAL_SECONDS,
            sleeper=time.sleep, monotonic=time.monotonic):
    """ONE fixed post-swap observation via SSM; never arbitrary shell."""
    files = _validate_plugin_files(plugin_files)
    checks = _validate_grep_checks(grep_checks)
    _bounded("timeout-seconds", timeout_seconds, MAX_TIMEOUT_SECONDS)
    _bounded("interval-seconds", interval_seconds, MAX_INTERVAL_SECONDS)
    node = _node(target)
    if client is None or not callable(getattr(client, "send_command", None)):
        raise ValueError("ssm-client-required")
    script = build_observe_script(files, checks)
    try:
        response = client.send_command(
            DocumentName=OBSERVE_DOCUMENT, InstanceIds=[node],
            Parameters={"commands": [script]},
            TimeoutSeconds=OBSERVE_TIMEOUT_SECONDS,
            MaxConcurrency="1", MaxErrors="0")
    except Exception:
        raise Blocked("observe-send-failed") from None
    command = _invocation(response)
    command_id = command.get("CommandId")
    if not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id):
        raise Blocked("observe-send-unverified")
    result = follow(client, command_id, target=target,
                    timeout_seconds=timeout_seconds,
                    interval_seconds=interval_seconds,
                    sleeper=sleeper, monotonic=monotonic)
    if result["state"] != "succeeded":
        raise Blocked("observe-" + result["state"])
    return _parse_observe_output(result["stdout"], files, checks,
                                 command_id, node, target)


def ssm_client(session=None):
    """SSM client pinned to one transport attempt (no implicit retries)."""
    from botocore.config import Config
    if session is None:
        import boto3
        session = boto3.Session(region_name=REGION)
    return session.client("ssm", region_name=REGION,
                          config=Config(retries={"total_max_attempts": 1,
                                                 "mode": "standard"}))


def _parse_grep_check(text):
    path, sep, literal = str(text).partition("=")
    if not sep:
        raise ValueError("invalid-grep-check")
    return (path, literal)


def _write_output(path, row):
    import os
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(row, stream, sort_keys=True, indent=2)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    follow_parser = subparsers.add_parser(
        "follow", help="poll one known SSM command id to a terminal state")
    follow_parser.add_argument("--command-id", required=True)
    follow_parser.add_argument("--target", default="production")
    follow_parser.add_argument("--timeout-seconds", type=int,
                               default=DEFAULT_TIMEOUT_SECONDS)
    follow_parser.add_argument("--interval-seconds", type=int,
                               default=DEFAULT_INTERVAL_SECONDS)
    follow_parser.add_argument("--output", type=Path)
    observe_parser = subparsers.add_parser(
        "observe", help="run the single fixed post-swap observation")
    observe_parser.add_argument("--target", default="production")
    observe_parser.add_argument("--plugin-file", action="append", default=[],
                                dest="plugin_files")
    observe_parser.add_argument("--grep-check", action="append", default=[],
                                dest="grep_checks",
                                help="repo-relative plugin path=literal")
    observe_parser.add_argument("--timeout-seconds", type=int,
                                default=DEFAULT_TIMEOUT_SECONDS)
    observe_parser.add_argument("--interval-seconds", type=int,
                                default=DEFAULT_INTERVAL_SECONDS)
    observe_parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        client = ssm_client()
        if args.command == "follow":
            result = follow(client, args.command_id, target=args.target,
                            timeout_seconds=args.timeout_seconds,
                            interval_seconds=args.interval_seconds)
            if args.output is not None:
                _write_output(args.output, result)
            print(json.dumps({"state": result["state"],
                              "command_id": result["command_id"],
                              "status": result["status"],
                              "polls": result["polls"]}, sort_keys=True))
            return 0 if result["state"] == "succeeded" else 2
        result = observe(
            client, target=args.target, plugin_files=args.plugin_files,
            grep_checks=[_parse_grep_check(row) for row in args.grep_checks],
            timeout_seconds=args.timeout_seconds,
            interval_seconds=args.interval_seconds)
        if args.output is not None:
            _write_output(args.output, result)
        print(json.dumps({"state": result["state"],
                          "runtime_manifest_sha256":
                              result["runtime_manifest_sha256"],
                          "current_sha": result["current_sha"]}, sort_keys=True))
        return 0
    except (Blocked, ValueError, TypeError, OSError) as exc:
        print(json.dumps({"state": "blocked", "reason": str(exc)[:80]},
                         sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
