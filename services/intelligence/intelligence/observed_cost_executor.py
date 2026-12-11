"""Explicit one-revision local economic calculation; no scheduler or commercial action.

Run only from a trusted, reviewed checkout on the authorized Compose host.
The Docker operator is privileged. This is not a sandbox or remote service.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback

from .observed_cost_handoff import MAX_PACKET, consume, _constant
from .observed_market import unique
from .observed_cost_return import sign as sign_unit
from .observed_campaign_return import sign as sign_campaign
from .observed_cost_key import open_key

COMPOSE_PROJECT = re.compile(r"(?:bakata|bci-[1-9][0-9]{0,19}-catalog-panel)")
KEY_ENV = "BAKATA_COST_RETURN_KEY_HEX"
HEX = re.compile(r"[a-f0-9]{64}")
MAX_ASSUMPTIONS = 8192
TIMEOUT = 40
LEDGER = r"\Bakata\Core\Intelligence\ObservedCostReview"


class ExecutionRefused(RuntimeError):
    pass

# Exact static validator messages only; no arbitrary exception text crosses
# the CLI boundary. Preserve ValueError for callers of the offline API.
VALIDATION_CATEGORIES = {
    "Explicit identity, revision, operator and mode required": "selection",
    "Dedicated key unavailable": "key",
    "Dedicated key required": "key",
    "Unsupported Compose project": "compose-project",
    "Checkout missing": "checkout",
    "Explicit campaign assumptions required": "assumptions",
    "Unexpected campaign assumptions": "assumptions",
    "Bounded input required": "input-size",
    "Handoff size": "handoff-size",
    "Clock": "clock",
    "Handoff contract": "handoff-contract",
    "Scope": "handoff-scope",
    "Handoff age": "handoff-age",
    "Handoff digest": "handoff-digest",
    "Review bytes": "review-digest",
    "Review identity": "review-identity",
    "Future relative to export": "review-future",
    "snapshot": "snapshot-contract",
    "scope": "snapshot-scope",
    "digest": "snapshot-digest",
    "timestamp": "snapshot-timestamp",
    "stale or future": "snapshot-age",
    "payload digest": "snapshot-payload-digest",
    "request binding": "request-binding",
    "candidate identity": "candidate-identity",
    "fields": "snapshot-fields",
    "text": "snapshot-text",
    "identity": "snapshot-identity",
    "amount": "snapshot-amount",
    "held": "snapshot-held",
    "Cost review contract": "review-contract",
    "Cost review belongs to a different observation": "review-binding",
    "Expired, future or unbounded review": "review-age",
    "Explicit COP minor units required": "review-currency",
    "Explicit bounded review reference required": "review-reference",
    "Explicit economic inputs required": "review-inputs",
    "Input evidence shape": "review-evidence",
    "Unknown input cannot claim reviewed evidence": "review-evidence",
    "Invalid economic input": "review-inputs",
    "Unexpected selected revision": "revision-selection",
    "Return size": "return-size",
    "duplicate key": "duplicate-key",
    "Nonfinite number": "nonfinite",
}


def validation_category(exc):
    if isinstance(exc, OSError):
        return "local-io"
    if isinstance(exc, json.JSONDecodeError):
        return "json"
    if isinstance(exc, UnicodeError):
        return "encoding"
    return VALIDATION_CATEGORIES.get(str(exc), "unclassified")



DIAGNOSTIC_FILES = frozenset({
    "observed_cost_executor.py", "observed_cost_handoff.py",
    "observed_economics.py", "observed_market.py", "observed_cost_return.py",
    "observed_campaign.py", "observed_campaign_return.py", "scoring.py",
    "subprocess.py", "pathlib.py", "tempfile.py",
})
DIAGNOSTIC_TYPES = frozenset({
    "ValueError", "TypeError", "KeyError", "OSError", "OverflowError",
    "RecursionError", "JSONDecodeError", "UnicodeDecodeError",
    "FileNotFoundError", "PermissionError", "ExecutionRefused",
})


def safe_error_location(exc):
    """Only fixed source basenames, line numbers and built-in type names."""
    kind = type(exc).__name__
    if kind not in DIAGNOSTIC_TYPES:
        kind = "Other"
    frames = traceback.extract_tb(exc.__traceback__)
    for frame in reversed(frames):
        name = Path(frame.filename).name
        if name in DIAGNOSTIC_FILES:
            return f"{kind}@{name}:{frame.lineno}"
    return kind + "@unknown:0"


def cli_failure_category(raw):
    """Return a fixed diagnostic only; never expose raw CLI output."""
    diagnostic = raw.lower()
    patterns = (
        ("unknown flag", "compose-option"),
        ("no such image", "image-unavailable"),
        ("pull access denied", "image-unavailable"),
        ("network not found", "network-unavailable"),
        ("error establishing a database connection", "database-unavailable"),
        ("operator required", "operator-refused"),
        ("invalid user", "operator-refused"),
        ("review not current", "review-not-current"),
        ("review changed", "review-changed"),
        ("review unavailable", "review-unavailable"),
        ("current research intent required", "intent-refused"),
        ("result authentication", "authentication-refused"),
        ("parse error", "php-parse-error"),
        ("fatal error", "php-fatal-error"),
    )
    return next((category for marker, category in patterns if marker.encode() in diagnostic), "unclassified")


def validate_selection(identity, revision, actor, mode):
    if (type(identity) is not str or not HEX.fullmatch(identity)
            or type(revision) is not str or not HEX.fullmatch(revision)
            or type(actor) is not int or not 1 <= actor <= 2**63-1
            or mode not in ("unit", "campaign")):
        raise ValueError("Explicit identity, revision, operator and mode required")


def read_json(raw, limit):
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        raise ValueError("Bounded input required")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=_constant)


class ComposeTransport:
    """Fixed CLI operations. No shell, caller-provided PHP or arbitrary paths."""

    def __init__(self, root=None, *, project="bakata"):
        if type(project) is not str or not COMPOSE_PROJECT.fullmatch(project):
            raise ValueError("Unsupported Compose project")
        if root is None:
            # Resolve the host checkout only when constructing the transport.
            # Offline calculation imports must also work in the runtime image.
            parents = Path(__file__).resolve().parents
            if len(parents) < 4:
                raise ValueError("Checkout missing")
            root = parents[3]
        self.root = Path(root).resolve(strict=True)
        if not (self.root / "compose.yaml").is_file():
            raise ValueError("Checkout missing")
        # Do not shadow the public project() operation with the Compose name.
        self.project_name = project

    def _wp(self, actor, code, *, data=b"", key=None, limit=MAX_PACKET):
        env = os.environ.copy()
        env.pop(KEY_ENV, None)
        # Do not permit ambient Compose file or project redirection.
        for name in ("COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_ENV_FILES",
                     "COMPOSE_PROFILES", "COMPOSE_PATH_SEPARATOR"):
            env.pop(name, None)
        command = ["docker", "compose", "--project-directory", str(self.root),
                   "-f", str(self.root / "compose.yaml"), "-p", self.project_name, "run", "--rm",
                   "--no-deps", "--pull", "never", "-T"]
        if key is not None:
            env[KEY_ENV] = key.hex()
            command += ["-e", KEY_ENV]
        command += ["cli", "wp", "--user="+str(actor), "eval", code]
        # Fixed trusted CLI, no payload in argv or logs. Output is kept in an
        # anonymous private temporary file and only a bounded prefix is read.
        # A misbehaving local process can still consume disk until timeout.
        if type(data) is not bytes or len(data) > 32768:
            raise ValueError("Bounded input required")
        with tempfile.TemporaryFile(mode="w+b") as stdin_file, \
                tempfile.TemporaryFile(mode="w+b") as output, \
                tempfile.TemporaryFile(mode="w+b") as errors:
            stdin_file.write(data)
            stdin_file.seek(0)
            try:
                p = subprocess.run(command, cwd=str(self.root), env=env, stdin=stdin_file,
                                   stdout=output, stderr=errors,
                                   timeout=TIMEOUT, check=False)
            except (OSError, subprocess.TimeoutExpired):
                raise ExecutionRefused("Local CLI unavailable or timed out") from None
            if p.returncode != 0:
                errors.seek(0)
                category = cli_failure_category(errors.read(16384))
                raise ExecutionRefused("Local CLI refused [" + category + "]")
            output.seek(0)
            raw = output.read(limit+1)
        if not 0 < len(raw) <= limit:
            raise ExecutionRefused("Unexpected CLI output")
        return raw

    def project(self, identity, revision, actor, mode):
        validate_selection(identity, revision, actor, mode)
        reader = "currentCampaign" if mode == "campaign" else "currentResult"
        # All substituted values are exact hex or a fixed method name.
        code = (
            f"$p={LEDGER}::project('{identity}','{revision}',time());"
            "$s=$p['snapshot'];"
            f"$r={LEDGER}::{reader}('{identity}',"
            "['observed_at'=>$s['observed_at'],'digest'=>$s['observation_digest']],"
            f"'{revision}',time());"
            "echo json_encode($r===null?$p:['status'=>'existing-result-no-write'],JSON_THROW_ON_ERROR);"
        )
        return self._wp(actor, code)

    def accept(self, identity, revision, actor, mode, signed, key):
        validate_selection(identity, revision, actor, mode)
        method = "acceptCampaign" if mode == "campaign" else "acceptResult"
        code = (
            "$raw=stream_get_contents(STDIN,32769);"
            f"echo json_encode(['status'=>{LEDGER}::{method}($raw,time())],JSON_THROW_ON_ERROR);"
        )
        return self._wp(actor, code, data=signed, key=key, limit=1024)


def execute(identity, revision, actor, mode, *, assumptions, key, transport, clock=time.time):
    validate_selection(identity, revision, actor, mode)
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("Dedicated key required")
    if mode == "unit" and assumptions is not None:
        raise ValueError("Unexpected campaign assumptions")
    if mode == "campaign" and type(assumptions) is not dict:
        raise ValueError("Explicit campaign assumptions required")
    try:
        raw = transport.project(identity, revision, actor, mode)
    except ExecutionRefused as exc:
        # Transport messages are fixed categories, never raw process output.
        raise ExecutionRefused("Projection failed") from exc
    try:
        packet = read_json(raw, MAX_PACKET)
    except (ValueError, TypeError, RecursionError):
        raise ExecutionRefused("Projection JSON refused") from None
    if packet == {"status": "existing-result-no-write"}:
        # Not an assertion that new assumptions equal those already stored.
        return "existing-result-no-write"
    now = int(clock())
    try:
        result = consume(raw, now=now)
        if result["revision_id"] != revision or result["unit"]["identity"] != identity:
            raise ValueError("Unexpected selected revision")
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise ValueError("Projection binding or calculation refused") from exc
    try:
        signed = (sign_unit(raw, now=now, key=key) if mode == "unit"
                  else sign_campaign(raw, assumptions, now=now, key=key))
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise ExecutionRefused("Signing refused") from None
    payload = json.dumps(signed, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > (16384 if mode == "unit" else 32768):
        raise ValueError("Return size")
    # No retries: a timeout after commit is an uncertain result. Operator must
    # re-read current state before another explicit invocation.
    try:
        receipt = read_json(transport.accept(identity, revision, actor, mode, payload, key), 1024)
        if type(receipt) is not dict or set(receipt) != {"status"} or receipt["status"] not in ("saved", "replay"):
            raise ValueError("Receipt")
    except ExecutionRefused as exc:
        raise ExecutionRefused("Import unconfirmed; inspect dossier before retry") from exc
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ExecutionRefused("Import unconfirmed; inspect dossier before retry") from None
    return receipt["status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--wp-user", required=True, type=int)
    parser.add_argument("--mode", required=True, choices=("unit", "campaign"))
    parser.add_argument("--compose-project", default="bakata",
                        help="Fixed bakata project or explicit disposable catalog CI project")
    parser.add_argument("--key-file", help="Absolute private host key file; mutually exclusive with key environment")
    parser.add_argument("--apply", action="store_true", required=True,
                        help="Explicitly allow one private derived-result import")
    args = parser.parse_args()
    try:
        secret = os.environ.get(KEY_ENV)
        def run(key):
            assumptions = (read_json(sys.stdin.buffer.read(MAX_ASSUMPTIONS+1), MAX_ASSUMPTIONS)
                           if args.mode == "campaign" else None)
            return execute(args.identity, args.revision, args.wp_user, args.mode,
                           assumptions=assumptions, key=key,
                           transport=ComposeTransport(project=args.compose_project))
        if args.key_file is not None:
            if secret is not None:
                raise ValueError("Dedicated key unavailable")
            with open_key(args.key_file) as key:
                status = run(key)
        else:
            # Preserve the existing disposable CI interface.
            if secret is None or not HEX.fullmatch(secret):
                raise ValueError("Dedicated key unavailable")
            status = run(bytes.fromhex(secret))
    except ExecutionRefused as exc:
        # Only fixed transport diagnostics may cross the process boundary.
        cause = exc.__cause__
        detail = str(cause) if isinstance(cause, ExecutionRefused) else ""
        if not re.fullmatch(r"Local CLI refused \[(?:compose-option|image-unavailable|network-unavailable|database-unavailable|operator-refused|review-not-current|review-changed|review-unavailable|intent-refused|authentication-refused|php-parse-error|php-fatal-error|unclassified)\]|Local CLI unavailable or timed out|Unexpected CLI output", detail):
            detail = ""
        parser.exit(1, str(exc)+(" / "+detail if detail else "")+"\n")
    except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError) as exc:
        cause = exc.__cause__ if str(exc) == "Projection binding or calculation refused" else exc
        parser.exit(1, "Economic execution refused ["+validation_category(cause)+"]; inspect the private dossier. / "+safe_error_location(cause)+"\n")
    print(json.dumps({"status": status, "commercial_authorized": False,
                      "dispatch_authorized": False, "spend_authorized": False}))


if __name__ == "__main__":
    main()
