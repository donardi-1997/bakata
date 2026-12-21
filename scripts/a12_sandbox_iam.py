#!/usr/bin/env python3
"""Align the A12 *sandbox* IAM and bucket policy with the code's S3 prefix.

SANDBOX ONLY (account 765761474007, bucket ``bakata-sbx-c8-storage``, host
``bakata-sbx-c8-sandbox``). The code addresses
``observability/host-agent/<host_id>/{slot.json,approvals,claims,receipts,
artifacts}``; the sandbox roles and bucket policy still grant the old
top-level prefixes. The reviewed documents live in ``infra/iam/sandbox-c8/``.

Subcommands
  plan      offline; validates the documents and, given ``--current-dir`` (a
            snapshot), summarises what each one changes.
  snapshot  read-only aws calls; writes the current bucket policy, role inline
            policies (including both executor policies when present) and trusts
            into a NEW directory outside Git (``--out``).
  apply     needs ``--snapshot-dir`` and ``--confirm <bucket>``; dry-run (prints
            every aws command) unless ``--execute``. The snapshot must contain
            the executor base policy and either
            ``sandbox-executor-latch-addendum`` or an explicit record that it was
            absent (then apply creates it). With ``--execute`` the live state is
            read first and must equal the snapshot, else nothing is written.
  revert    restores exactly the snapshot; same dry-run / ``--execute`` rule.
            Deletes only a policy recorded as absent, and only while the live
            document equals the reviewed one in ``--docs-dir``.

Apply order (and why): (1) bucket policy first, so the new-prefix guards exist
before any identity can touch the new prefix, and the policy is a single atomic
replacement that keeps the four generic guards (nothing is ever unguarded, and
no read is denied: the guards only deny writes/deletes/insecure transport);
(2) role inline policies (each ``put-role-policy`` overwrite is atomic and keeps
the existing policy name; executor base first, then its latch addendum);
(3) trusts last, because they are additive (the broker
statement is preserved) and nothing depends on them. Revert runs the exact
reverse: trusts, role policies, bucket policy last.

Trust choice for the operator: STS assumed-role session ARNs cannot appear in a
``Principal``; the narrowest valid construct is the SSO *role* ARN as principal
plus ``StringEquals sts:RoleSessionName`` limited to the exact session names
``scripts/bakata_ops_pull_entry.py`` uses (the slot writer: ``bco-pull-slot`` only; the install-only sessions
``bco-pull-grant-reader``/``bco-pull-intent`` are out of scope here; the approval role:
``bco-pull-approval``), action ``sts:AssumeRole`` only, no wildcards.
Any session of that SSO role that picks one of those names qualifies; the
condition limits names, not individual humans.
"""
import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS_DIR = ROOT / "infra" / "iam" / "sandbox-c8"
ACCOUNT = "765761474007"
REGION = "us-east-1"
BUCKET = "bakata-sbx-c8-storage"
ROLE_PREFIX = "bakata-sbx-c8-"
ROLES = {"poller": "bakata-sbx-c8-poller", "executor": "bakata-sbx-c8-executor",
         "slot-writer": "bakata-sbx-c8-slot-writer", "approval": "bakata-sbx-c8-approval"}
APPLY_ROLE_ORDER = ("poller", "executor", "approval", "slot-writer")
TRUST_ROLES = ("approval", "slot-writer")
KNOWN_POLICY_NAMES = {"poller": "sandbox-slot-read", "slot-writer": "sandbox-slot-writer"}
EXECUTOR_ADDENDUM_KEY = "executor-latch-addendum"
EXECUTOR_ADDENDUM_NAME = "sandbox-executor-latch-addendum"
POLICY_FILES = {key: key + ".json" for key in (*ROLES, EXECUTOR_ADDENDUM_KEY)}
TRUST_FILES = {role: role + "-trust.json" for role in TRUST_ROLES}
BUCKET_FILE = "bucket-policy.json"
GENERIC_SIDS = ("DenyForeignAccountWriters", "DenyInsecureTransport",
                "DenyDeletionAndVersioningSuspension", "DenyNonAES256Write")
SSO_ROLE_ARN = ("arn:aws:iam::765761474007:role/aws-reserved/sso.amazonaws.com/us-east-2/"
                "AWSReservedSSO_CodexAdmin_417a2623f73c16e0")
FORBIDDEN = ("bakata-prod", "bakatahostagent", "bakatacontrol", "bakata-control",
             "e2v3ayi3y7c3", "packagebucket")
MANIFEST = "manifest.json"
SCHEMA = "bakata-a12-sandbox-iam-snapshot-v1"


class ToolError(Exception):
    pass


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _no_dupes(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ToolError("duplicate JSON key: " + key)
        row[key] = value
    return row


def parse_json(text, what):
    try:
        return json.loads(text, object_pairs_hook=_no_dupes)
    except ValueError as exc:
        raise ToolError("invalid JSON in " + what + ": " + str(exc)[:80]) from None


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def check_sandbox_only(label, doc):
    """Refuse any reference to production or to a non-sandbox identity."""
    for text in _strings(doc):
        lowered = text.lower()
        for bad in FORBIDDEN:
            if bad in lowered:
                raise ToolError("%s references production (%r)" % (label, bad))
        if text.startswith("arn:aws:s3:::"):
            if text[len("arn:aws:s3:::"):].split("/", 1)[0] != BUCKET:
                raise ToolError("%s references a non-sandbox bucket: %s" % (label, text))
        elif text.startswith("arn:"):
            match = re.fullmatch(r"arn:aws:iam::(\d{12}):role/(.+)", text)
            if (match is None or match.group(1) != ACCOUNT or not (
                    match.group(2).startswith(ROLE_PREFIX) or text == SSO_ROLE_ARN)):
                raise ToolError("%s references a non-sandbox ARN: %s" % (label, text))


def _check_confirm(value):
    if value != BUCKET:
        raise ToolError("--confirm must be exactly " + BUCKET)


def load_docs(docs_dir):
    docs_dir = Path(docs_dir)
    docs = {"bucket": None, "policies": {}, "trusts": {}}
    plan = [("bucket", None, BUCKET_FILE)]
    plan += [("policies", key, name) for key, name in POLICY_FILES.items()]
    plan += [("trusts", role, TRUST_FILES[role]) for role in TRUST_ROLES]
    for kind, role, name in plan:
        try:
            text = (docs_dir / name).read_text(encoding="utf-8")
        except OSError:
            raise ToolError("missing document " + name) from None
        doc = parse_json(text, name)
        check_sandbox_only(name, doc)
        sids = [row.get("Sid") for row in doc.get("Statement", [])]
        if doc.get("Version") != "2012-10-17" or not sids or len(set(sids)) != len(sids):
            raise ToolError(name + " is not a valid policy document")
        if kind == "bucket":
            docs["bucket"] = doc
        else:
            docs[kind][role] = doc
    return docs


# --- aws plumbing ------------------------------------------------------------

def subprocess_runner(argv):
    done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8")
    return done.returncode, done.stdout, done.stderr


class Aws:
    def __init__(self, runner, profile=None):
        self.runner = runner
        self.profile = profile

    def argv(self, *args):
        base = ["aws", "--no-cli-pager", "--region", REGION]
        if self.profile:
            base += ["--profile", self.profile]
        return base + list(args)

    def read(self, *args):
        return self.read_argv(self.argv(*args))

    def read_argv(self, argv):
        code, out, err = self.runner(argv)
        if code != 0:
            raise ToolError("aws failed: %s" % err.strip()[:160])
        return out

    # command builders (argv only, nothing runs here)
    def get_bucket_policy(self):
        return self.argv("s3api", "get-bucket-policy", "--bucket", BUCKET,
                         "--expected-bucket-owner", ACCOUNT, "--query", "Policy",
                         "--output", "text")

    def put_bucket_policy(self, path):
        return self.argv("s3api", "put-bucket-policy", "--bucket", BUCKET,
                         "--expected-bucket-owner", ACCOUNT, "--policy", _url(path))

    def put_role_policy(self, role, name, path):
        return self.argv("iam", "put-role-policy", "--role-name", role,
                         "--policy-name", name, "--policy-document", _url(path))

    def delete_role_policy(self, role, name):
        return self.argv("iam", "delete-role-policy", "--role-name", role,
                         "--policy-name", name)

    def update_trust(self, role, path):
        return self.argv("iam", "update-assume-role-policy", "--role-name", role,
                         "--policy-document", _url(path))


def _url(path):
    return "file://" + Path(path).resolve().as_posix()


def _read_json(aws, *args):
    return parse_json(aws.read(*args), " ".join(args[:2]))


# --- snapshot ----------------------------------------------------------------

def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def cmd_snapshot(args, aws, out):
    target = Path(args.out).resolve()
    if target.exists():
        raise ToolError("--out already exists: " + str(target))
    try:
        target.relative_to(ROOT)
        raise ToolError("--out must be outside the Git worktree")
    except ValueError:
        pass
    target.mkdir(parents=True)
    files = {}

    def save(rel, raw):
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        files[rel] = _sha(raw)

    policy = aws.read_argv(aws.get_bucket_policy()).rstrip("\n")
    save(BUCKET_FILE, policy.encode("utf-8"))
    roles = {}
    for key, role in ROLES.items():
        names = _read_json(aws, "iam", "list-role-policies", "--role-name", role,
                           "--query", "PolicyNames", "--output", "json")
        entry = {"trust": "roles/%s/trust.json" % key, "policies": {}}
        trust = aws.read("iam", "get-role", "--role-name", role, "--query",
                         "Role.AssumeRolePolicyDocument", "--output", "json")
        save(entry["trust"], trust.rstrip("\n").encode("utf-8"))
        for index, name in enumerate(names):
            rel = "roles/%s/policy-%d.json" % (key, index)
            body = aws.read("iam", "get-role-policy", "--role-name", role, "--policy-name",
                            name, "--query", "PolicyDocument", "--output", "json")
            save(rel, body.rstrip("\n").encode("utf-8"))
            entry["policies"][name] = rel
        entry["attached"] = _read_json(aws, "iam", "list-attached-role-policies",
                                       "--role-name", role, "--query", "AttachedPolicies",
                                       "--output", "json")
        roles[key] = entry
    absent = ([] if EXECUTOR_ADDENDUM_NAME in roles["executor"]["policies"]
              else [EXECUTOR_ADDENDUM_NAME])
    manifest = {"schema": SCHEMA, "account": ACCOUNT, "bucket": BUCKET, "absent": absent,
                "bucket_policy": BUCKET_FILE, "roles": roles, "sha256": files}
    (target / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                                   encoding="utf-8")
    print("snapshot written to %s (%d files); keep it outside Git" % (target, len(files)),
          file=out)
    return 0


def load_snapshot(directory):
    root = Path(directory)
    try:
        manifest = parse_json((root / MANIFEST).read_text(encoding="utf-8"), MANIFEST)
    except OSError:
        raise ToolError("no snapshot manifest in " + str(root)) from None
    if (manifest.get("schema") != SCHEMA or manifest.get("bucket") != BUCKET
            or manifest.get("account") != ACCOUNT):
        raise ToolError("snapshot is not for the sandbox bucket/account")
    for rel, digest in manifest["sha256"].items():
        try:
            if _sha((root / rel).read_bytes()) != digest:
                raise ToolError("snapshot file changed since it was taken: " + rel)
        except OSError:
            raise ToolError("snapshot file missing: " + rel) from None
    referenced = [manifest["bucket_policy"]]
    for entry in manifest["roles"].values():
        referenced += [entry["trust"], *entry["policies"].values()]
    for rel in referenced:
        if rel not in manifest["sha256"]:
            raise ToolError("snapshot file not indexed: " + rel)
    for rel in manifest["sha256"]:
        if rel not in referenced:
            raise ToolError("snapshot file indexed but not referenced: " + rel)
    # Only the latch addendum may be recorded absent: revert deletes what is listed.
    absent = manifest.get("absent", [])
    if absent not in ([], [EXECUTOR_ADDENDUM_NAME]):
        raise ToolError("snapshot records an unsupported absent list")
    if absent and EXECUTOR_ADDENDUM_NAME in manifest["roles"].get(
            "executor", {}).get("policies", {}):
        raise ToolError("snapshot records %s as both present and absent" % EXECUTOR_ADDENDUM_NAME)
    snap = {"root": root, "manifest": manifest, "roles": {},
            "absent": absent}
    snap["bucket_path"] = root / manifest["bucket_policy"]
    snap["bucket"] = parse_json(snap["bucket_path"].read_text(encoding="utf-8"), "bucket policy")
    for key in ROLES:
        entry = manifest["roles"].get(key)
        if entry is None:
            raise ToolError("snapshot lacks role " + key)
        snap["roles"][key] = {
            "trust_path": root / entry["trust"],
            "trust": parse_json((root / entry["trust"]).read_text(encoding="utf-8"), "trust"),
            "policies": {name: (root / rel) for name, rel in entry["policies"].items()},
            "attached": entry.get("attached", []),
            "absent": absent if key == "executor" else []}
    return snap


# --- comparison --------------------------------------------------------------

def _by_sid(doc):
    return {row.get("Sid") or "(no-sid:%s)" % _sha(canon(row).encode())[:8]: row
            for row in doc["Statement"]}


def diff(old, new):
    old, new = _by_sid(old), _by_sid(new)
    return (sorted(set(new) - set(old)), sorted(set(old) - set(new)),
            sorted(k for k in set(old) & set(new) if canon(old[k]) != canon(new[k])))


def base_policy_names(role, snap_role):
    names = sorted(snap_role["policies"])
    if role == "executor" and EXECUTOR_ADDENDUM_NAME in names:
        names.remove(EXECUTOR_ADDENDUM_NAME)
    return names


def policy_name(role, snap_role):
    if (role == "executor" and EXECUTOR_ADDENDUM_NAME not in snap_role["policies"]
            and EXECUTOR_ADDENDUM_NAME not in snap_role["absent"]):
        raise ToolError("executor snapshot lacks inline policy " + EXECUTOR_ADDENDUM_NAME)
    names = base_policy_names(role, snap_role)
    if len(names) != 1:
        if role == "executor":
            raise ToolError("executor must have exactly one base inline policy, found %s" % names)
        raise ToolError("%s must have exactly one inline policy, found %s" % (role, names))
    if role in KNOWN_POLICY_NAMES and names[0] != KNOWN_POLICY_NAMES[role]:
        raise ToolError("%s inline policy is %r, expected %r"
                        % (role, names[0], KNOWN_POLICY_NAMES[role]))
    return names[0]


def policy_overwrites(snap):
    for role in APPLY_ROLE_ORDER:
        yield role, role, policy_name(role, snap["roles"][role])
        if role == "executor":
            yield role, EXECUTOR_ADDENDUM_KEY, EXECUTOR_ADDENDUM_NAME


def invariants(docs, snap):
    """Problems that must be fixed (sync the reviewed docs) before apply."""
    problems = []
    current = _by_sid(snap["bucket"])
    wanted = _by_sid(docs["bucket"])
    for sid in GENERIC_SIDS:
        if sid in current and canon(current[sid]) != canon(wanted[sid]):
            problems.append("generic bucket guard %s differs from the live statement" % sid)
    for role in TRUST_ROLES:
        have = {canon(row) for row in docs["trusts"][role]["Statement"]}
        for row in snap["roles"][role]["trust"]["Statement"]:
            if canon(row) not in have:
                problems.append("%s trust statement %s is not preserved by %s"
                                % (role, row.get("Sid", "(no Sid)"), TRUST_FILES[role]))
    for role in ROLES:
        try:
            policy_name(role, snap["roles"][role])
        except ToolError as exc:
            problems.append(str(exc))
    return problems


def cmd_plan(args, out):
    docs = load_docs(args.docs_dir)
    print("PLAN (offline; sandbox only: %s / %s)" % (ACCOUNT, BUCKET), file=out)
    snap = load_snapshot(args.current_dir) if args.current_dir else None
    if snap is None:
        print("(no --current-dir: the diff against live state is skipped)", file=out)

    def show(title, old, new):
        print("== " + title, file=out)
        if old is None:
            print("  statements: " + ", ".join(sorted(_by_sid(new))), file=out)
            return
        added, removed, changed = diff(old, new)
        for label, rows in (("added", added), ("removed", removed), ("changed", changed)):
            print("  %-8s %s" % (label + ":", ", ".join(rows) or "-"), file=out)

    def show_policy(role, key, name, path):
        old = parse_json(path.read_text(encoding="utf-8"), "policy") if path else None
        verb = "create" if snap and name in snap["roles"][role]["absent"] else "overwrite"
        show("role %s inline policy %s (put-role-policy %s)" % (ROLES[role], name, verb),
             old, docs["policies"][key])

    show("bucket policy %s" % BUCKET, snap and snap["bucket"], docs["bucket"])
    for role in APPLY_ROLE_ORDER:
        name = KNOWN_POLICY_NAMES.get(role, "<the role's single existing inline policy>")
        if role == "executor":
            name = "<the executor's existing base inline policy>"
        path = None
        if snap:
            names = base_policy_names(role, snap["roles"][role])
            if len(names) == 1:
                name = names[0]
                path = snap["roles"][role]["policies"][name]
        show_policy(role, role, name, path)
        if role == "executor":
            path = snap and snap["roles"][role]["policies"].get(EXECUTOR_ADDENDUM_NAME)
            show_policy(role, EXECUTOR_ADDENDUM_KEY, EXECUTOR_ADDENDUM_NAME, path)
    for role in TRUST_ROLES:
        show("role %s trust" % ROLES[role], snap and snap["roles"][role]["trust"],
             docs["trusts"][role])
    print("== trust construct", file=out)
    print("  Principal %s" % SSO_ROLE_ARN, file=out)
    print("  Condition StringEquals sts:RoleSessionName limited to the exact names the"
          " pull entry uses; sts:AssumeRole only. STS session ARNs cannot be principals,"
          " so the role is trusted and the session NAME is the narrowing key.", file=out)
    if snap:
        print("== apply invariants", file=out)
        problems = invariants(docs, snap)
        for problem in problems:
            print("  PROBLEM: " + problem, file=out)
        if not problems:
            print("  ok (generic guards and existing trust statements preserved)", file=out)
        for role in ROLES:
            if snap["roles"][role]["attached"]:
                print("  note: %s has attached managed policies (untouched)" % ROLES[role],
                      file=out)
    print("== apply order: bucket policy, role policies (poller, executor base, executor latch"
          " addendum, approval, slot-writer), trusts (approval, slot-writer)", file=out)
    return 0


# --- apply / revert ------------------------------------------------------------

def _inline_names(aws, role):
    return _read_json(aws, "iam", "list-role-policies", "--role-name", ROLES[role],
                      "--query", "PolicyNames", "--output", "json")


def _inline_policy(aws, role, name):
    return _read_json(aws, "iam", "get-role-policy", "--role-name", ROLES[role],
                      "--policy-name", name, "--query", "PolicyDocument", "--output", "json")


def live_drift(snap, aws):
    """Read-only: everything apply is about to write must still match the snapshot."""
    bad = []
    live = parse_json(aws.read_argv(aws.get_bucket_policy()), "live bucket policy")
    if canon(live) != canon(snap["bucket"]):
        bad.append("bucket policy differs from the snapshot")
    for role in ROLES:
        policies = snap["roles"][role]["policies"]
        names = _inline_names(aws, role)
        if sorted(names) != sorted(policies):
            bad.append("%s inline policies are %s, snapshot has %s"
                       % (role, sorted(names), sorted(policies)))
            continue
        for name, path in policies.items():
            if canon(_inline_policy(aws, role, name)) != canon(
                    parse_json(path.read_text(encoding="utf-8"), "policy")):
                bad.append("%s policy %s differs from the snapshot" % (role, name))
    for role in TRUST_ROLES:
        got = _read_json(aws, "iam", "get-role", "--role-name", ROLES[role], "--query",
                         "Role.AssumeRolePolicyDocument", "--output", "json")
        if canon(got) != canon(snap["roles"][role]["trust"]):
            bad.append(role + " trust differs from the snapshot")
    return bad

def run_steps(steps, execute, runner, out):
    for label, argv in steps:
        print("+ [%s] %s" % (label, shlex.join(argv)), file=out)
    if not execute:
        print("dry-run: nothing was executed (pass --execute to mutate)", file=out)
        return 0
    for label, argv in steps:
        code, _, err = runner(argv)
        if code != 0:
            print("FAILED [%s]: %s" % (label, err.strip()[:200]), file=out)
            print("state is partial: run revert --snapshot-dir <dir> --execute", file=out)
            return 1
    return 0


def cmd_apply(args, aws, out):
    _check_confirm(args.confirm)
    if not args.snapshot_dir:
        raise ToolError("--snapshot-dir is required")
    docs = load_docs(args.docs_dir)
    snap = load_snapshot(args.snapshot_dir)
    problems = invariants(docs, snap)
    if problems:
        for problem in problems:
            print("REFUSED: " + problem, file=out)
        raise ToolError("sync infra/iam/sandbox-c8 with the snapshot, re-review, retry")
    base = Path(args.docs_dir)
    steps = [("bucket policy", aws.put_bucket_policy(base / BUCKET_FILE))]
    for role, key, name in policy_overwrites(snap):
        steps.append(("%s policy" % key, aws.put_role_policy(
            ROLES[role], name, base / POLICY_FILES[key])))
    for role in TRUST_ROLES:
        steps.append(("%s trust" % role, aws.update_trust(ROLES[role], base / TRUST_FILES[role])))
    if args.execute:
        drift = live_drift(snap, aws)
        for line in drift:
            print("REFUSED: live " + line, file=out)
        if drift:
            raise ToolError("live state changed since the snapshot; nothing was written")
    code = run_steps(steps, args.execute, aws.runner, out)
    if code != 0 or not args.execute:
        return code
    bad = verify_applied(docs, snap, aws)
    for line in bad:
        print("MISMATCH: " + line, file=out)
    if bad:
        print("verification failed: run revert", file=out)
        return 1
    print("verified: live documents equal the reviewed documents", file=out)
    return 0


def verify_applied(docs, snap, aws):
    bad = []
    live = parse_json(aws.read_argv(aws.get_bucket_policy()), "live bucket policy")
    if canon(live) != canon(docs["bucket"]):
        bad.append("bucket policy")
    for role, key, name in policy_overwrites(snap):
        got = _read_json(aws, "iam", "get-role-policy", "--role-name", ROLES[role],
                         "--policy-name", name, "--query", "PolicyDocument", "--output", "json")
        if canon(got) != canon(docs["policies"][key]):
            bad.append(key + " policy")
    for role in TRUST_ROLES:
        got = _read_json(aws, "iam", "get-role", "--role-name", ROLES[role], "--query",
                         "Role.AssumeRolePolicyDocument", "--output", "json")
        if canon(got) != canon(docs["trusts"][role]):
            bad.append(role + " trust")
    return bad


def cmd_revert(args, aws, out):
    _check_confirm(args.confirm)
    snap = load_snapshot(args.snapshot_dir)
    delete = list(snap["absent"])
    if delete:
        reviewed = load_docs(args.docs_dir)["policies"][EXECUTOR_ADDENDUM_KEY]
        if args.execute:
            if EXECUTOR_ADDENDUM_NAME not in _inline_names(aws, "executor"):
                delete = []  # never created, or already removed
            elif canon(_inline_policy(aws, "executor", EXECUTOR_ADDENDUM_NAME)) != canon(reviewed):
                raise ToolError("live %s is not the document apply creates; not deleting it,"
                                " nothing was written" % EXECUTOR_ADDENDUM_NAME)
    steps = []
    for role in TRUST_ROLES:
        steps.append(("%s trust" % role, aws.update_trust(ROLES[role],
                                                           snap["roles"][role]["trust_path"])))
    for role in reversed(APPLY_ROLE_ORDER):
        snap_role = snap["roles"][role]
        policies = snap_role["policies"]
        if role == "executor" and EXECUTOR_ADDENDUM_NAME in policies:
            steps.append((EXECUTOR_ADDENDUM_KEY + " policy", aws.put_role_policy(
                ROLES[role], EXECUTOR_ADDENDUM_NAME, policies[EXECUTOR_ADDENDUM_NAME])))
        if role == "executor" and delete:
            steps.append((EXECUTOR_ADDENDUM_KEY + " policy", aws.delete_role_policy(
                ROLES[role], EXECUTOR_ADDENDUM_NAME)))
        for name in base_policy_names(role, snap_role):
            steps.append(("%s policy" % role, aws.put_role_policy(ROLES[role], name, policies[name])))
    steps.append(("bucket policy", aws.put_bucket_policy(snap["bucket_path"])))
    code = run_steps(steps, args.execute, aws.runner, out)
    if code == 0 and args.execute and delete:
        if EXECUTOR_ADDENDUM_NAME in _inline_names(aws, "executor"):
            print("MISMATCH: %s is still present" % EXECUTOR_ADDENDUM_NAME, file=out)
            return 1
    return code


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--current-dir")
    snap = sub.add_parser("snapshot")
    snap.add_argument("--out", required=True)
    snap.add_argument("--profile")
    for name in ("apply", "revert"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--snapshot-dir")
        cmd.add_argument("--confirm")
        cmd.add_argument("--execute", action="store_true")
        cmd.add_argument("--profile")
    for name in ("plan", "apply", "revert"):
        sub.choices[name].add_argument("--docs-dir", default=str(DOCS_DIR))
    return parser


def main(argv=None, runner=None):
    args = build_parser().parse_args(argv)
    out = sys.stdout
    aws = Aws(runner or subprocess_runner, getattr(args, "profile", None))
    try:
        if args.command == "plan":
            return cmd_plan(args, out)
        if args.command == "snapshot":
            return cmd_snapshot(args, aws, out)
        if not args.snapshot_dir or not args.confirm:
            raise ToolError("--snapshot-dir and --confirm %s are required" % BUCKET)
        return (cmd_apply if args.command == "apply" else cmd_revert)(args, aws, out)
    except ToolError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
