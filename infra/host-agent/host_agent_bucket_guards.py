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
- duplicated JSON keys at any level abort (strict
  ``object_pairs_hook`` parser, used for the previous policy, the
  guards, the merged document and the readback alike): a repeated
  ``Statement`` field must never silently drop an earlier Deny; every
  statement carries exactly one valid ``Principal``/``NotPrincipal``,
  and the previous policy ``Id`` is preserved into the merged
  document and required back in the readback;
- the approved guards document must contain exactly the six required
  Deny statements, validated by full content (Sid, ``Effect: Deny``,
  principal, exact action, exact resource and exact condition for
  every guard) against the canonical reference embedded below and
  pinned by test to ``infra/iam/bakata-host-agent-bucket-guards.approved.json``,
  never by Sid alone; a weakened guard (changed action, resource moved
  to a foreign prefix, condition removed) aborts with zero puts;
- a required Sid already present with different content is a
  conflict: abort, never overwrite;
- the merged policy must preserve every previous statement intact
  (including valid statements without a ``Sid``) and add each
  approved guard exactly once (verified as a complete canonical
  multiset before the merged file is written, and again against
  the readback); the approved reference document itself must be
  exactly ``Version`` + ``Statement``.
- for the exclusive-writer window, ``compare`` proves a pre-put
  re-read is identical in full to the initial snapshot (drift
  aborts; ``PutBucketPolicy`` has no CAS).

On any failure the CLI exits non-zero and writes nothing, so the
chained ``put-bucket-policy`` in the procedure can never run. The
``merge-stdout`` variant emits the merged document on stdout for
the descriptor-custody procedure (stdout is written through an
already-opened evidence descriptor); failures there go to stderr.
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
    "Sid", "Effect", "Principal", "NotPrincipal", "Action", "NotAction",
    "Resource", "NotResource", "Condition"))
_GUARD_KEYS = frozenset((
    "Sid", "Effect", "Principal", "Action", "Resource", "Condition"))
ACCOUNT = "765761474007"
BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
BUCKET_ARN = "arn:aws:s3:::" + BUCKET
HOST_PREFIX = "observability/host-agent/bakata-prod-4gb/"
EXECUTOR_ROLE_ARN = "arn:aws:iam::" + ACCOUNT + ":role/BakataHostAgentExecutor"
DISPATCHER_ROLE_ARN = (
    "arn:aws:iam::" + ACCOUNT + ":role/BakataControlProductionDispatcher")


def _resource(suffix):
    return BUCKET_ARN + "/" + suffix


_CLAIM_RECEIPT_RESOURCES = [
    _resource(HOST_PREFIX + "claims/*"),
    _resource(HOST_PREFIX + "receipts/*"),
]
# Canonical approved guards, complete. This embedded reference is the
# authority the merge compares against; the identical document in
# ``infra/iam/bakata-host-agent-bucket-guards.approved.json`` is pinned
# to it by test, so neither an operator-supplied guards file nor a
# drifted copy can weaken a guard and still merge.
APPROVED_GUARDS = (
    {
        "Sid": "DenyForeignHostAgentWriter",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:PutObject",
        "Resource": list(_CLAIM_RECEIPT_RESOURCES),
        "Condition": {"ArnNotEquals": {"aws:PrincipalArn": EXECUTOR_ROLE_ARN}},
    },
    {
        "Sid": "DenyNonConditionalHostAgentWrite",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:PutObject",
        "Resource": list(_CLAIM_RECEIPT_RESOURCES),
        "Condition": {"StringNotEqualsIfExists": {"s3:if-none-match": "*"}},
    },
    {
        "Sid": "DenyUnencryptedHostAgentWrite",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:PutObject",
        "Resource": list(_CLAIM_RECEIPT_RESOURCES),
        "Condition": {"StringNotEqualsIfExists": {
            "s3:x-amz-server-side-encryption": "AES256"}},
    },
    {
        "Sid": "DenyHostAgentDeletion",
        "Effect": "Deny",
        "Principal": "*",
        "Action": ["s3:DeleteObject", "s3:DeleteObjectVersion"],
        "Resource": _resource(HOST_PREFIX + "*"),
    },
    {
        "Sid": "DenyHostAgentSlotOverwrite",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:PutObject",
        "Resource": _resource(HOST_PREFIX + "slot.json"),
        "Condition": {"ArnNotEquals": {
            "aws:PrincipalArn": DISPATCHER_ROLE_ARN}},
    },
    {
        "Sid": "DenyForeignHostAgentArtifactWriter",
        "Effect": "Deny",
        "Principal": "*",
        "Action": "s3:PutObject",
        "Resource": _resource(HOST_PREFIX + "artifacts/*"),
        "Condition": {"ArnNotEquals": {
            "aws:PrincipalArn": DISPATCHER_ROLE_ARN}},
    },
)
APPROVED_GUARDS_BY_SID = {row["Sid"]: row for row in APPROVED_GUARDS}


class BucketGuardError(ValueError):
    """Fail closed; ``code`` is a stable, secret-free reason string."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _valid_string_or_list(value):
    """A non-empty string, or a non-empty list of non-empty strings."""
    if isinstance(value, str):
        return bool(value) and not any(ch.isspace() for ch in value)
    return (type(value) is list and bool(value) and all(
        isinstance(item, str) and bool(item)
        and not any(ch.isspace() for ch in item) for item in value))


def _valid_principal(value):
    if isinstance(value, str):
        return _valid_string_or_list(value)
    if type(value) is not dict or not value:
        return False
    return all(isinstance(key, str) and key
               and not any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F
                           for ch in key)
               and _valid_string_or_list(item) for key, item in value.items())


def _valid_condition(value):
    if type(value) is not dict or not value:
        return False
    for operator, terms in value.items():
        if not isinstance(operator, str) or not operator:
            return False
        if type(terms) is not dict or not terms:
            return False
        for key, term in terms.items():
            if not isinstance(key, str) or not key:
                return False
            if not _valid_string_or_list(term):
                return False
    return True


def _valid_statement(row):
    if type(row) is not dict or not set(row) <= _STATEMENT_KEYS:
        return False
    # ``Effect`` is required; ``Sid`` is optional in a *previous*
    # statement (AWS allows Sid-less statements). A Sid that is
    # present must be a clean non-empty token. Guards themselves
    # always carry a Sid (exact comparison in ``validate_guards``).
    if "Effect" not in row:
        return False
    if "Sid" in row and (not isinstance(row["Sid"], str)
                         or not row["Sid"]
                         or any(ch.isspace() or ord(ch) < 0x20
                                or ord(ch) == 0x7F for ch in row["Sid"])):
        return False
    if ("Action" in row) == ("NotAction" in row):
        return False
    if ("Resource" in row) == ("NotResource" in row):
        return False
    for name in ("Action", "NotAction", "Resource", "NotResource"):
        if name in row and not _valid_string_or_list(row[name]):
            return False
    # Exactly one of Principal/NotPrincipal, with a valid form: both
    # present or neither present aborts before any write.
    if ("Principal" in row) == ("NotPrincipal" in row):
        return False
    for name in ("Principal", "NotPrincipal"):
        if name in row and not _valid_principal(row[name]):
            return False
    if "Condition" in row and not _valid_condition(row["Condition"]):
        return False
    return True


def _statements(doc, *, what):
    if type(doc) is not dict or not set(doc) <= {"Version", "Statement", "Id"}:
        raise BucketGuardError("invalid-" + what + "-policy")
    if doc.get("Version") != POLICY_VERSION:
        raise BucketGuardError("invalid-" + what + "-policy")
    if "Id" in doc and (not isinstance(doc["Id"], str) or not doc["Id"]
                        or any(ord(ch) < 0x20 or ord(ch) == 0x7F
                               for ch in doc["Id"])):
        raise BucketGuardError("invalid-" + what + "-policy")
    statements = doc.get("Statement")
    if type(statements) is not list or not statements:
        raise BucketGuardError("invalid-" + what + "-policy")
    seen = set()
    for row in statements:
        if (not _valid_statement(row)
                or row.get("Effect") not in ("Allow", "Deny")):
            raise BucketGuardError("invalid-" + what + "-statement")
        # Sid uniqueness applies only to statements that carry one;
        # Sid-less previous statements are preserved as-is.
        sid = row.get("Sid")
        if sid is not None:
            if sid in seen:
                raise BucketGuardError("invalid-" + what + "-statement")
            seen.add(sid)
    return statements


def validate_guards(guards_doc):
    """Return the six canonical guards, or raise.

    The supplied document is compared *in full* against the canonical
    reference above: Sid, ``Effect``, principal, exact action, exact
    resource(s) and exact condition per guard. Any deviation -- a
    changed action, a resource moved to a foreign prefix, a removed
    or weakened condition, an extra/missing statement -- is invalid,
    however plausible the Sid looks. The returned rows are the
    canonical ones, never the caller's copies.
    """
    # Strict in direct calls exactly as through the CLI loader: only
    # the complete document ``{"Version", "Statement"}`` is accepted.
    # A bare statement list, a document with ``Id`` (or any other
    # top-level key), or one without ``Version`` is invalid here too,
    # never silently normalised -- the reference must coincide with
    # the canonical document in full.
    if type(guards_doc) is not dict \
            or set(guards_doc) != {"Version", "Statement"}:
        raise BucketGuardError("invalid-approved-guards")
    if guards_doc.get("Version") != POLICY_VERSION:
        raise BucketGuardError("invalid-approved-guards")
    statements = guards_doc.get("Statement")
    if type(statements) is not list or len(statements) != len(REQUIRED_SIDS):
        raise BucketGuardError("invalid-approved-guards")
    by_sid = {}
    for row in statements:
        if type(row) is not dict or row.get("Sid") not in REQUIRED_SIDS \
                or row["Sid"] in by_sid:
            raise BucketGuardError("invalid-approved-guards")
        by_sid[row["Sid"]] = row
    if set(by_sid) != set(REQUIRED_SIDS):
        raise BucketGuardError("invalid-approved-guards")
    for sid in REQUIRED_SIDS:
        if by_sid[sid] != APPROVED_GUARDS_BY_SID[sid]:
            raise BucketGuardError("invalid-approved-guards")
    return [copy.deepcopy(APPROVED_GUARDS_BY_SID[sid]) for sid in REQUIRED_SIDS]


def merge_guards(before_doc, guards_doc):
    """Return the merged policy or raise; never drops a statement."""
    before = _statements(before_doc, what="previous")
    guards = validate_guards(guards_doc)
    # Only statements carrying a Sid participate in Sid conflicts;
    # Sid-less previous statements are preserved untouched.
    by_sid = {row["Sid"]: row for row in before if "Sid" in row}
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
    # Preserve the previous policy's Id exactly: it is part of the
    # document being replaced, and dropping it would silently change
    # the policy identity. (_statements above already validated its
    # type; an Id that cannot be preserved aborts before any put.)
    if "Id" in before_doc:
        merged["Id"] = before_doc["Id"]
    _statements(merged, what="merged")
    validate_merged(before_doc, guards_doc, merged)
    return merged


def _canonical(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"))


def _canonical_counts(rows):
    counts = {}
    for row in rows:
        key = _canonical(row)
        counts[key] = counts.get(key, 0) + 1
    return counts


def validate_merged(before_doc, guards_doc, merged_doc):
    """Previous statements intact; each guard present exactly once.

    Comparison is the complete canonical multiset: Sid-less previous
    statements count exactly like Sid statements, present Sids are
    used only to detect guard conflicts, and order alone is not a
    semantic change.
    """
    before = _statements(before_doc, what="previous")
    guards = validate_guards(guards_doc)
    merged = _statements(merged_doc, what="merged")
    expected = _canonical_counts(before)
    for guard in guards:
        guard_key = _canonical(guard)
        if expected.get(guard_key, 0) == 0:
            expected[guard_key] = 1
    if _canonical_counts(merged) != expected:
        raise BucketGuardError("merged-policy-invalid")
    by_sid = {row["Sid"]: row for row in merged if "Sid" in row}
    for guard in guards:
        if by_sid.get(guard["Sid"]) != guard:
            raise BucketGuardError("merged-policy-invalid")
    # The previous policy Id (presence and value) must survive intact.
    if ("Id" in before_doc) != ("Id" in merged_doc) or (
            "Id" in before_doc and before_doc["Id"] != merged_doc["Id"]):
        raise BucketGuardError("merged-policy-invalid")
    return True


def verify_readback(merged_doc, readback_doc):
    """Readback must carry exactly the merged statements (any order).

    The complete canonical multiset must coincide -- including
    Sid-less statements, which a Sid-set comparison would miss.
    """
    merged = _statements(merged_doc, what="merged")
    readback = _statements(readback_doc, what="readback")
    if _canonical_counts(merged) != _canonical_counts(readback):
        raise BucketGuardError("readback-mismatch")
    # The policy Id preserved into the merged document must come
    # back in the readback exactly (presence and value).
    if ("Id" in merged_doc) != ("Id" in readback_doc) or (
            "Id" in merged_doc and merged_doc["Id"] != readback_doc["Id"]):
        raise BucketGuardError("readback-mismatch")
    return True


def documents_identical(first_doc, second_doc):
    """True only when both policy documents coincide in full.

    Used for the just-before-put drift re-read inside the exclusive
    writer window (``PutBucketPolicy`` has no CAS): Version, Id
    presence/value and the ordered statement list must all match
    canonically. Any drift -- including statement reordering, which
    is safe to abort on -- is a mismatch. Both documents must first
    pass strict statement validation.
    """
    _statements(first_doc, what="before")
    _statements(second_doc, what="reread")
    return _canonical(first_doc) == _canonical(second_doc)


def _object_no_duplicates(pairs):
    """``object_pairs_hook`` rejecting any duplicated JSON key.

    ``json.loads`` silently keeps only the last value of a repeated
    key, so a document with two ``Statement`` fields would drop the
    first list (and any Deny in it) without a trace. Raising here --
    at every nesting level, before the merge and again on the
    readback -- makes such a document invalid instead of truncated.
    """
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError("duplicate-json-key")
        row[key] = value
    return row


def strict_json_loads(text):
    return json.loads(text, object_pairs_hook=_object_no_duplicates)


def load_policy_file(path, *, what):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise BucketGuardError("missing-" + what + "-policy") from None
    if not raw.strip():
        raise BucketGuardError("empty-" + what + "-policy")
    try:
        doc = strict_json_loads(raw.decode("utf-8"))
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
    # Descriptor-custody variant for the §1.3 procedure: the merged
    # document goes to stdout (the caller writes it through an
    # already-opened, identity-checked descriptor), never through a
    # by-name reopen/replace. Errors go to stderr here so stdout can
    # never carry an error payload into the evidence file.
    merge_stdout = commands.add_parser("merge-stdout")
    merge_stdout.add_argument("--before", required=True)
    merge_stdout.add_argument("--guards", required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--merged", required=True)
    verify.add_argument("--readback", required=True)
    compare = commands.add_parser("compare")
    compare.add_argument("--before", required=True)
    compare.add_argument("--reread", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "merge-stdout":
            before = load_policy_file(args.before, what="previous")
            guards = load_policy_file(args.guards, what="approved")
            merged = merge_guards(before, guards)
            # SINGLE byte definition of the merged object: the
            # document plus exactly one trailing newline. The §1.3
            # procedure fixes THIS byte stream (hash included) once,
            # captures it without trimming, and hands those exact
            # bytes to the put -- never a re-serialisation.
            sys.stdout.write(json.dumps(merged, sort_keys=True, indent=2) + "\n")
            return 0
        if args.command == "merge":
            before = load_policy_file(args.before, what="previous")
            guards = load_policy_file(args.guards, what="approved")
            merged = merge_guards(before, guards)
            _write_atomic(args.merged, merged)
            row = {"state": "merged",
                   "statements": len(merged["Statement"])}
        elif args.command == "compare":
            before = load_policy_file(args.before, what="previous")
            reread = load_policy_file(args.reread, what="reread")
            if not documents_identical(before, reread):
                raise BucketGuardError("reread-drift")
            row = {"state": "unchanged"}
        else:
            merged = load_policy_file(args.merged, what="merged")
            _statements(merged, what="merged")
            readback = load_policy_file(args.readback, what="readback")
            verify_readback(merged, readback)
            row = {"state": "verified"}
    except BucketGuardError as exc:
        if args.command == "merge-stdout":
            print(json.dumps({"error": exc.code}, sort_keys=True),
                  file=sys.stderr)
        else:
            print(json.dumps({"error": exc.code}, sort_keys=True))
        return 1
    print(json.dumps(row, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
