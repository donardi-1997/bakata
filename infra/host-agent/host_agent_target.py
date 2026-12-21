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

The broker identity is derived from the target, never hard-coded. By default
the broker role is ``BakataHostAgentBroker`` plus the role suffix, and both the
Roles Anywhere certificate CN and the profile name are
``bakata-host-agent-broker-<host_id>`` (production: unchanged). A sandbox whose
broker was provisioned under other names declares them in the same selection
file with the optional fields ``broker_role_name``, ``broker_cn`` and
``broker_profile``; each must start with ``bakata-sbx-`` so it can never name a
production role, certificate or profile. The destination roles accept the same
kind of override (``poller_role_name``, ``executor_role_name`` and
``closeout_role_name``) with the same validation; an undeclared one keeps the
derived ``Base + suffix`` name, so production is unaffected. The Control-side
``slot_writer_role_name``/``approval_publisher_role_name`` are accepted and
ignored: Control may declare them in the same document.

The module performs no network access and no AWS call.
"""
import json
import os
import re
import stat
from dataclasses import dataclass

ENV_VAR = "BAKATA_HOST_AGENT_SANDBOX_TARGET"
SCHEMA = "bakata-host-agent-sandbox-target-v1"
REQUIRED_FIELDS = frozenset(
    ("schema", "account", "bucket", "host_id", "role_suffix"))
OPTIONAL_FIELDS = frozenset((
    "broker_role_name", "broker_cn", "broker_profile",
    "poller_role_name", "executor_role_name", "closeout_role_name",
    # Control-side writer identities (infra/ops-control/release_host_pull.py)
    # may share the same selection document; the Host validates their names
    # like every other sandbox literal but never uses them.
    "slot_writer_role_name", "approval_publisher_role_name"))
FIELDS = REQUIRED_FIELDS | OPTIONAL_FIELDS
BROKER_BASE = "BakataHostAgentBroker"
POLLER_BASE = "BakataHostAgentPoller"
EXECUTOR_BASE = "BakataHostAgentExecutor"
BROKER_IDENTITY_PREFIX = "bakata-host-agent-broker-"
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
_BROKER_NAME = re.compile(r"bakata-sbx-[a-z0-9][a-z0-9-]{1,48}[a-z0-9]")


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
    # Optional broker identity overrides; empty means "derive from the target".
    broker_role_name: str = ""
    broker_cn_override: str = ""
    broker_profile_override: str = ""
    # Optional destination role overrides; empty means "derive base + suffix".
    # The closeout role has no production base: it is addressable only when the
    # selection declares it.
    poller_role_name: str = ""
    executor_role_name: str = ""
    closeout_role_name: str = ""

    @property
    def sandbox(self):
        return self.mode == "sandbox"

    def role_name(self, base):
        if base not in ROLE_BASES:
            raise TargetError("unknown-role")
        if base == BROKER_BASE and self.broker_role_name:
            return self.broker_role_name
        if base == POLLER_BASE and self.poller_role_name:
            return self.poller_role_name
        if base == EXECUTOR_BASE and self.executor_role_name:
            return self.executor_role_name
        return base + self.role_suffix

    def closeout_role_arn(self):
        """ARN of the declared closeout destination role, or ``""``."""
        if not self.closeout_role_name:
            return ""
        return "arn:aws:iam::" + self.account + ":role/" + self.closeout_role_name

    def broker_cn(self):
        """Certificate subject CN the broker trust is bound to."""
        return self.broker_cn_override or BROKER_IDENTITY_PREFIX + self.host_id

    def broker_profile(self):
        """Roles Anywhere profile name; by default the same string as the CN."""
        return self.broker_profile_override or self.broker_cn()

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
    if (type(row) is not dict or not REQUIRED_FIELDS <= set(row) <= FIELDS
            or row["schema"] != SCHEMA):
        raise TargetError("schema-invalid")
    for name in set(row):
        if type(row[name]) is not str:
            raise TargetError("field-invalid")
    for name in OPTIONAL_FIELDS & set(row):
        if _BROKER_NAME.fullmatch(row[name]) is None:
            raise TargetError("field-invalid")
    if (_ACCOUNT.fullmatch(row["account"]) is None
            or _BUCKET.fullmatch(row["bucket"]) is None
            or _HOST.fullmatch(row["host_id"]) is None
            or _SUFFIX.fullmatch(row["role_suffix"]) is None):
        raise TargetError("field-invalid")
    if row["bucket"] == PROD_BUCKET or row["host_id"] == PROD_HOST_ID:
        raise TargetError("collides-with-prod")
    return Target("sandbox", row["account"], PROD_REGION, row["bucket"],
                  row["host_id"], row["role_suffix"],
                  row.get("broker_role_name", ""), row.get("broker_cn", ""),
                  row.get("broker_profile", ""),
                  row.get("poller_role_name", ""),
                  row.get("executor_role_name", ""),
                  row.get("closeout_role_name", ""))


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
    prod_cn = BROKER_IDENTITY_PREFIX + PROD_HOST_ID
    out = text
    # The profile name shares the CN literal in production; rewrite it first,
    # only where it is the profile ``name``, so each gets its own value.
    out = re.sub(r"(\"name\":\s*\")" + re.escape(prod_cn) + r"(\")",
                 lambda m: m.group(1) + chosen.broker_profile() + m.group(2), out)
    pairs = [(prod_cn, chosen.broker_cn()), (PROD_BUCKET, chosen.bucket),
             (PROD_HOST_ID, chosen.host_id), (PROD_ACCOUNT, chosen.account)]
    for base in ROLE_BASES:
        pairs.append((base, chosen.role_name(base)))
    for old, new in pairs:
        out = re.sub(r"(?<![A-Za-z0-9])" + re.escape(old) + r"(?![A-Za-z0-9_])",
                     lambda _m, new=new: new, out)
    return out
