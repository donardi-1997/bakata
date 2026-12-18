"""Single source of the Host Agent's account, bucket and host identity.

Default behaviour is the production target, byte for byte what the modules
hard-coded before: account ``765761474007``, bucket
``bakata-control-storage-packagebucket-e2v3ayi3y7c3``, host ``bakata-prod-4gb``
and the unsuffixed ``BakataHostAgent*`` role names. Nothing here reads the
environment unless ``BAKATA_HOST_AGENT_SANDBOX_TARGET`` is set, and no
production unit or document sets it.

An isolated sandbox is selected only by pointing that variable at a regular
JSON file with the exact schema below. The sandbox must be distinguishable from
production in every name that could collide with it: host id and bucket start
with ``bakata-sbx-`` and the role names carry a mandatory suffix, so a sandbox
can never address the production slot, bucket or roles. An invalid selection
fails closed (import error); it never falls back silently to production.

The module performs no network access and no AWS call.
"""
import json
import os
import re
import stat
from dataclasses import dataclass

ENV_VAR = "BAKATA_HOST_AGENT_SANDBOX_TARGET"
SCHEMA = "bakata-host-agent-sandbox-target-v1"
FIELDS = frozenset(("schema", "account", "bucket", "host_id", "role_suffix"))
MAX_BYTES = 4096

PROD_ACCOUNT = "765761474007"
PROD_REGION = "us-east-1"
PROD_BUCKET = "bakata-control-storage-packagebucket-e2v3ayi3y7c3"
PROD_HOST_ID = "bakata-prod-4gb"

ROLE_BASES = ("BakataHostAgentBroker", "BakataHostAgentPoller",
              "BakataHostAgentExecutor")

_ACCOUNT = re.compile(r"[0-9]{12}")
_BUCKET = re.compile(r"bakata-sbx-[a-z0-9][a-z0-9-]{1,48}[a-z0-9]")
_HOST = re.compile(r"bakata-sbx-[a-z0-9][a-z0-9-]{1,48}[a-z0-9]")
_SUFFIX = re.compile(r"Sbx[A-Za-z0-9]{1,24}")


class TargetError(ValueError):
    """The sandbox selection is malformed or unsafe; never fall back to PROD."""


@dataclass(frozen=True)
class Target:
    mode: str
    account: str
    region: str
    bucket: str
    host_id: str
    role_suffix: str

    @property
    def sandbox(self):
        return self.mode == "sandbox"

    def role_name(self, base):
        if base not in ROLE_BASES:
            raise TargetError("unknown-role")
        return base + self.role_suffix

    def role_arn(self, base):
        return "arn:aws:iam::" + self.account + ":role/" + self.role_name(base)


PROD = Target("prod", PROD_ACCOUNT, PROD_REGION, PROD_BUCKET, PROD_HOST_ID, "")


def _no_duplicates(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise TargetError("duplicate-key")
        row[key] = value
    return row


def _read_regular(path):
    if not isinstance(path, str) or not os.path.isabs(path):
        raise TargetError("path-not-absolute")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(
        os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        raise TargetError("file-unavailable") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise TargetError("file-invalid")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_BYTES:
        raise TargetError("file-invalid")
    return raw


def parse_sandbox(raw):
    """Validate raw JSON bytes and return the sandbox ``Target``."""
    try:
        row = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise TargetError("json-invalid") from None
    if type(row) is not dict or set(row) != FIELDS or row["schema"] != SCHEMA:
        raise TargetError("schema-invalid")
    for name in ("account", "bucket", "host_id", "role_suffix"):
        if type(row[name]) is not str:
            raise TargetError("field-invalid")
    if (_ACCOUNT.fullmatch(row["account"]) is None
            or _BUCKET.fullmatch(row["bucket"]) is None
            or _HOST.fullmatch(row["host_id"]) is None
            or _SUFFIX.fullmatch(row["role_suffix"]) is None):
        raise TargetError("field-invalid")
    if row["bucket"] == PROD_BUCKET or row["host_id"] == PROD_HOST_ID:
        raise TargetError("collides-with-prod")
    return Target("sandbox", row["account"], PROD_REGION, row["bucket"],
                  row["host_id"], row["role_suffix"])


def resolve(environ=None):
    """The production target unless the sandbox variable is explicitly set."""
    env = os.environ if environ is None else environ
    selected = env.get(ENV_VAR)
    if selected is None:
        return PROD
    if selected == "":
        raise TargetError("selection-empty")
    return parse_sandbox(_read_regular(selected))


TARGET = resolve()


def render_text(text, target=None):
    """Rewrite production literals in a proposal document for ``target``.

    Used only to derive a sandbox proposal from a reviewed production one so
    both stay in lockstep; for the production target it is the identity.
    """
    chosen = TARGET if target is None else target
    if not chosen.sandbox:
        return text
    pairs = [(PROD_BUCKET, chosen.bucket), (PROD_HOST_ID, chosen.host_id),
             (PROD_ACCOUNT, chosen.account)]
    for base in ROLE_BASES:
        pairs.append((base, chosen.role_name(base)))
    out = text
    for old, new in pairs:
        out = re.sub(r"(?<![A-Za-z0-9])" + re.escape(old) + r"(?![A-Za-z0-9_])",
                     new, out)
    return out
