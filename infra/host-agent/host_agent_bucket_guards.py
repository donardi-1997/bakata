"""Merge the six approved Host Agent bucket Deny guards, fail closed.

Operator-workstation tool used by ``docs/host-agent-signer-accreditation.md``
§1.3. It performs no AWS call itself: the shell procedure reads the
current bucket policy with ``get-bucket-policy`` into an exclusive
temporary directory and chains, with ``&&``, read -> this merge ->
``put-bucket-policy`` -> readback verification. This module is the
validation/merge step, and it is deliberately unforgiving:

- the previous policy must be present, non-empty, valid JSON with a
  ``Statement`` list (any read failure, empty output or malformed
  document aborts; there is no ``Statement: []`` substitute);
- the approved guards document must contain exactly the six required
  Deny statements, validated by full content (Sid, ``Effect: Deny``,
  principal/action/resource shape), never by Sid alone;
- a required Sid already present with different content is a
  conflict: abort, never overwrite;
- the merged policy must preserve every previous statement intact
  and add each approved guard exactly once (verified before the
  merged file is written, and again against the readback).

On any failure the CLI exits non-zero and writes nothing, so the
chained ``put-bucket-policy`` in the procedure can never run.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import sys
import tempfile

REQUIRED_SIDS = (
    "DenyForeignHostAgentWriter",
    "DenyNonConditionalHostAgentWrite",
    "DenyUnencryptedHostAgentWrite",
    "DenyHostAgentDeletion",
    "DenyHostAgentSlotOverwrite",
    "DenyForeignHostAgentArtifactWriter",
)
POLICY_VERSION = "2012-10-17"
_STATEMENT_KEYS = frozenset((
    "Sid", "Effect", "Principal", "Action", "Resource", "Condition"))
_GUARD_KEYS = frozenset((
    "Sid", "Effect", "Principal", "Action", "Resource", "Condition"))


class BucketGuardError(ValueError):
    """Fail closed; ``code`` is a stable, secret-free reason string."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _statements(doc, *, what):
    if type(doc) is not dict:
        raise BucketGuardError("invalid-" + what + "-policy")
    if doc.get("Version") != POLICY_VERSION:
        raise BucketGuardError("invalid-" + what + "-policy")
    statements = doc.get("Statement")
    if type(statements) is not list or not statements:
        raise BucketGuardError("invalid-" + what + "-policy")
    seen = set()
    for row in statements:
        if (type(row) is not dict
                or not isinstance(row.get("Sid"), str) or not row["Sid"]
                or row["Sid"] in seen
                or row.get("Effect") not in ("Allow", "Deny")
                or "Action" not in row or "Resource" not in row):
            raise BucketGuardError("invalid-" + what + "-statement")
        seen.add(row["Sid"])
    return statements


def validate_guards(guards_doc):
    """Return the six approved guard statements, validated by content."""
    if type(guards_doc) is dict and "Statement" in guards_doc:
        if set(guards_doc) - {"Version", "Statement", "Id"}:
            raise BucketGuardError("invalid-approved-guards")
        if "Version" in guards_doc and (
                guards_doc.get("Version") != POLICY_VERSION):
            raise BucketGuardError("invalid-approved-guards")
        statements = guards_doc.get("Statement")
    elif type(guards_doc) is list:
        statements = guards_doc
    else:
        raise BucketGuardError("invalid-approved-guards")
    if type(statements) is not list or len(statements) != len(REQUIRED_SIDS):
        raise BucketGuardError("invalid-approved-guards")
    by_sid = {}
    for row in statements:
        if (type(row) is not dict or not set(row) <= _GUARD_KEYS
                or not {"Sid", "Effect", "Principal", "Action",
                        "Resource"} <= set(row)
                or row.get("Effect") != "Deny"
                or row.get("Sid") not in REQUIRED_SIDS
                or row["Sid"] in by_sid
                or not isinstance(row.get("Principal"), dict)
                or not row["Principal"]):
            raise BucketGuardError("invalid-approved-guards")
        by_sid[row["Sid"]] = row
    if set(by_sid) != set(REQUIRED_SIDS):
        raise BucketGuardError("invalid-approved-guards")
    return [by_sid[sid] for sid in REQUIRED_SIDS]


def merge_guards(before_doc, guards_doc):
    """Return the merged policy or raise; never drops a statement."""
    before = _statements(before_doc, what="previous")
    guards = validate_guards(guards_doc)
    by_sid = {row["Sid"]: row for row in before}
    merged_statements = [copy.deepcopy(row) for row in before]
    for guard in guards:
        sid = guard["Sid"]
        if sid in by_sid:
            if by_sid[sid] != guard:
                raise BucketGuardError("guard-content-conflict")
            continue
        merged_statements.append(copy.deepcopy(guard))
        by_sid[sid] = guard
    merged = {"Version": POLICY_VERSION, "Statement": merged_statements}
    _statements(merged, what="merged")
    validate_merged(before_doc, guards_doc, merged)
    return merged


def _canonical(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"))


def validate_merged(before_doc, guards_doc, merged_doc):
    """Previous statements intact; each guard present exactly once."""
    before = _statements(before_doc, what="previous")
    guards = validate_guards(guards_doc)
    merged = _statements(merged_doc, what="merged")
    if len(merged) != len(before) + sum(
            1 for guard in guards
            if all(row["Sid"] != guard["Sid"] for row in before)):
        raise BucketGuardError("merged-policy-invalid")
    if [_canonical(row) for row in merged[:len(before)]] != [
            _canonical(row) for row in before]:
        raise BucketGuardError("merged-policy-invalid")
    by_sid = {row["Sid"]: row for row in merged}
    for guard in guards:
        if by_sid.get(guard["Sid"]) != guard:
            raise BucketGuardError("merged-policy-invalid")
    return True


def verify_readback(merged_doc, readback_doc):
    """Readback must name exactly the merged statements (any order)."""
    merged = _statements(merged_doc, what="merged")
    readback = _statements(readback_doc, what="readback")
    if {row["Sid"] for row in merged} != {row["Sid"] for row in readback}:
        raise BucketGuardError("readback-mismatch")
    if sorted(_canonical(row) for row in merged) != sorted(
            _canonical(row) for row in readback):
        raise BucketGuardError("readback-mismatch")
    return True


def load_policy_file(path, *, what):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise BucketGuardError("missing-" + what + "-policy") from None
    if not raw.strip():
        raise BucketGuardError("empty-" + what + "-policy")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise BucketGuardError("invalid-" + what + "-policy") from None
    if type(doc) is not dict:
        raise BucketGuardError("invalid-" + what + "-policy")
    return doc


def _write_atomic(path, doc):
    path = Path(path)
    raw = (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode()
    fd, temp = tempfile.mkstemp(
        dir=str(path.parent), prefix="." + path.name + ".", suffix=".new")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise BucketGuardError("merged-write-failed") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    merge = commands.add_parser("merge")
    merge.add_argument("--before", required=True)
    merge.add_argument("--guards", required=True)
    merge.add_argument("--merged", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--merged", required=True)
    verify.add_argument("--readback", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "merge":
            before = load_policy_file(args.before, what="previous")
            guards = load_policy_file(args.guards, what="approved")
            merged = merge_guards(before, guards)
            _write_atomic(args.merged, merged)
            row = {"state": "merged",
                   "statements": len(merged["Statement"])}
        else:
            merged = load_policy_file(args.merged, what="merged")
            _statements(merged, what="merged")
            readback = load_policy_file(args.readback, what="readback")
            verify_readback(merged, readback)
            row = {"state": "verified"}
    except BucketGuardError as exc:
        print(json.dumps({"error": exc.code}, sort_keys=True))
        return 1
    print(json.dumps(row, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
