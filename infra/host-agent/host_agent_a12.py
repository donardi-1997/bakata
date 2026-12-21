"""Collect and compare two fresh, attributable CloudTrail exports for A12-6.

A zero count is only evidence if the instrument could have seen an event.
The collector therefore fails closed unless audit coverage is demonstrated
(``Collector.prove_instrument``): the dedicated trail logs the SSM data-event
resource types, and the same collector sees, with the agent alive, at least
two ``UpdateInstanceInformation`` heartbeats before ``T_MASK`` and one after
``T_RESTORE`` plus one control-channel and one role-token data event on each
side. Management events come from ``lookup-events`` (event history); data events
(``ssmmessages`` channels, ``RequestManagedInstanceRoleToken``) are never in
event history and are read from the trail's S3 log files.
"""
import argparse
from dataclasses import asdict, dataclass, replace
import datetime as dt
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import zlib

import host_agent_ssm_meter as meter


SOURCES = meter.CLOUDTRAIL_SOURCES
MAX_PAGE_BYTES = 8 * 1024 * 1024
MANAGED_NODE = re.compile(r"mi-[a-z0-9]{1,64}")
NODE_IN_VALUE = re.compile(r"(?<![a-zA-Z0-9_-])mi-[a-z0-9]+(?![a-zA-Z0-9_-])")
SHA_LINE = re.compile(rb"[0-9a-f]{64}\n")
HEARTBEAT = "UpdateInstanceInformation"
MIN_PRE_HEARTBEATS = 2
MIN_POST_HEARTBEATS = 1
# Events the agent itself emits as its own node identity; only these may be
# excluded through the actor session name (never a human-chosen session).
AGENT_NODE_EVENTS = frozenset((HEARTBEAT, "ListInstanceAssociations"))
DATA_RESOURCE_TYPES = ("AWS::SSMMessages::ControlChannel", "AWS::SSM::ManagedNode")
DATA_FAMILIES = (
    ("control-channel", frozenset(("CreateControlChannel", "OpenControlChannel"))),
    ("role-token", frozenset(("RequestManagedInstanceRoleToken",))))
DATA_SOURCES = frozenset(("ssm.amazonaws.com", "ssmmessages.amazonaws.com"))
REQUIRED_SELECTOR_NAMES = {
    "AWS::SSMMessages::ControlChannel": frozenset(("CreateControlChannel", "OpenControlChannel")),
    "AWS::SSM::ManagedNode": frozenset(("RequestManagedInstanceRoleToken",))}
SELECTOR_FIELDS = frozenset((
    "eventCategory", "resources.type", "resources.ARN", "userIdentity.arn", "eventName"))
ADMITTING_OPERATORS = frozenset(("Equals", "StartsWith", "EndsWith"))
TRAIL_SOURCE = "cloudtrail.amazonaws.com"
# CloudTrail delivers in ~5 min blocks and may lag up to ~15 min: a count taken
# sooner than this after T_CLOSE can miss events still in flight.
MIN_COUNT_MARGIN_S = 900
# Unobserved gap tolerated between the stop command and T_MASK (M-3 .. M-5).
MAX_TRANSITION_S = 300
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# Read-only operations of the collector/sampler itself, closed list. When they
# are made by the collector's own assumed identity (``Caller``) they are not
# activity of the node under measurement (``Scope.classify``, category
# ``exempt``). Anything else, from any identity, is still classified.
COLLECTOR_READS = frozenset((
    ("ssm.amazonaws.com", "DescribeInstanceInformation"),
    ("cloudtrail.amazonaws.com", "LookupEvents"),
    ("cloudtrail.amazonaws.com", "GetTrail"),
    ("cloudtrail.amazonaws.com", "GetEventSelectors"),
    ("cloudtrail.amazonaws.com", "GetTrailStatus"),
    ("s3.amazonaws.com", "ListObjectsV2"),
    ("s3.amazonaws.com", "GetObject")))
# The agent asks for its role token with the registration key pair, before it
# has role credentials: CloudTrail records ``userIdentity.type = Unknown``.
UNKNOWN_IDENTITY_EVENTS = frozenset(("RequestManagedInstanceRoleToken",))
# Selector changes take time to be effective (observed 2026-12-19: events of a
# restart 80 s after ``put-event-selectors`` were not recorded). A trail whose
# last start/selector change is closer than this to ``t_open`` proves nothing.
SELECTOR_ACTIVATION_S = 600
# The first restart (M-1) is made right after ``t_open``: its channel events
# must appear inside this window.
FIRST_RESTART_WINDOW_S = 300
TRAIL_MUTATIONS_LOOKBACK_S = 7200
MAX_TRAIL_OBJECTS = 2000
MAX_OBJECT_BYTES = 8 * 1024 * 1024
MAX_INFLATED_BYTES = 32 * 1024 * 1024
MAX_LISTING_BYTES = 4 * 1024 * 1024
MAX_LISTING_PAGES = 50
_MICRO = dt.timedelta(microseconds=1)
TRAIL_NAME = re.compile(r"[A-Za-z0-9._-]{3,128}")
TRAIL_BUCKET = re.compile(r"bakata-sbx-[a-z0-9][a-z0-9-]{1,48}[a-z0-9]")
TRAIL_PREFIX = re.compile(r"(?:[A-Za-z0-9._-]{1,64}(?:/[A-Za-z0-9._-]{1,64}){0,3})?")
TRAIL_KEY = re.compile(
    r"(?:.*/)?AWSLogs/([0-9]{12})/CloudTrail/([a-z0-9-]+)/[0-9]{4}/[0-9]{2}/[0-9]{2}/"
    r"[0-9]{12}_CloudTrail_([a-z0-9-]+)_([0-9]{8}T[0-9]{4}Z)_[A-Za-z0-9]+\.json\.gz")


def _require(condition, reason):
    if not condition:
        raise meter.MeterError(reason)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(raw):
    """Exactly one lowercase SHA-256 row, including its final LF."""
    return (_sha(raw) + "\n").encode("ascii")


@dataclass(frozen=True)
class Query:
    account: str
    region: str
    start: str
    end: str
    page_size: int

    def __post_init__(self):
        _require(type(self.account) is str and meter._ACCOUNT12.fullmatch(self.account)
                 and type(self.region) is str and meter._REGION.fullmatch(self.region)
                 and type(self.page_size) is int and 1 <= self.page_size <= 50,
                 "invalid-query")
        _require(meter.exact_stamp(self.start) <= meter.exact_stamp(self.end),
                 "invalid-query-window")

    def parameters(self, source, token):
        _require(source in SOURCES, "invalid-source")
        result = {"StartTime": self.start, "EndTime": self.end,
                  "MaxResults": self.page_size,
                  "LookupAttributes": [{"AttributeKey": "EventSource",
                                        "AttributeValue": source}]}
        if token is not None:
            result["NextToken"] = token
        return result

    def named_parameters(self, name, token):
        """Same window, selected by ``EventName`` (positive-control reads)."""
        _require(name == HEARTBEAT, "invalid-event-name")
        result = self.parameters(SOURCES[0], token)
        result["LookupAttributes"] = [{"AttributeKey": "EventName",
                                       "AttributeValue": name}]
        return result

    def trail_parameters(self, token):
        """Management events of CloudTrail itself (changes to the trail)."""
        result = self.parameters(SOURCES[0], token)
        result["LookupAttributes"] = [{"AttributeKey": "EventSource",
                                       "AttributeValue": TRAIL_SOURCE}]
        return result


def _iso(value):
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


@dataclass(frozen=True)
class Caller:
    account: str
    arn: str
    user_id: str


def _direct_json(response, maximum):
    # Do not parse stdout when a process failed, even if stdout is valid.
    _require(type(response.returncode) is int and response.returncode == 0
             and type(response.stdout) is bytes and 0 < len(response.stdout) <= maximum,
             "transport-command-failed")
    return response.stdout


def _caller(response, query):
    row = meter._strict_loads(_direct_json(response, 16384).decode("utf-8"))
    _require(type(row) is dict and set(row) == {"Account", "Arn", "UserId"},
             "invalid-caller-identity")
    arn = meter._parse_arn(row["Arn"])
    _require(row["Account"] == query.account and arn is not None
             and arn["account"] == query.account
             and arn["partition"] == meter.partition_for(query.region)
             and meter._clean_token(row["UserId"]), "unverified-caller-identity")
    principal = row["UserId"]
    role = meter._arn_resource_parts(arn, "sts", "assumed-role/")
    user = meter._arn_resource_parts(arn, "iam", "user/")
    federated = meter._arn_resource_parts(arn, "sts", "federated-user/")
    if role:
        session = meter._ROLE_SESSION_PRINCIPAL.fullmatch(principal)
        valid = (len(role) == 2 and meter._iam_name(role[0]) and session
                 and role[1] == session.group(2))
    elif user:
        valid = meter._iam_path(user) and meter._USER_UID.fullmatch(principal)
    elif federated:
        valid = (len(federated) == 1 and meter._SESSION_NAME.fullmatch(federated[0])
                 and principal == query.account + ":" + federated[0])
    else:
        valid = (arn["service"] == "iam" and not arn["region"]
                 and arn["resource"] == "root" and principal == query.account)
    _require(valid, "unverified-caller-principal")
    return Caller(row["Account"], row["Arn"], principal)


class CliTransport:
    """Run the AWS CLI without a shell, with one frozen STS/Lookup identity."""
    def __init__(self, executable, home, credentials, *, runner=subprocess.run):
        self.executable = executable
        self.runner = runner
        self.env = {key: value for key, value in os.environ.items()
                    if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
        self.env.update(
            HOME=home, USERPROFILE=home, AWS_CONFIG_FILE=os.devnull,
            AWS_SHARED_CREDENTIALS_FILE=os.devnull, AWS_EC2_METADATA_DISABLED="true",
            AWS_ACCESS_KEY_ID=credentials.access_key,
            AWS_SECRET_ACCESS_KEY=credentials.secret_key,
            AWS_MAX_ATTEMPTS="1", AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off",
            PYTHONIOENCODING="utf-8")
        if credentials.token:
            self.env["AWS_SESSION_TOKEN"] = credentials.token

    def _call(self, query, service, operation, *args):
        domain = "amazonaws.com.cn" if meter.partition_for(query.region) == "aws-cn" else "amazonaws.com"
        host = "s3" if service == "s3api" else service
        return self.runner(
            [self.executable, service, operation, "--region", query.region,
             "--endpoint-url", f"https://{host}.{query.region}.{domain}",
             "--output", "json", "--no-cli-pager", *args],
            env=self.env, capture_output=True, stdin=subprocess.DEVNULL, timeout=45)

    def get_caller_identity(self, query):
        return self._call(query, "sts", "get-caller-identity")

    def fetch(self, query, source, token):
        return self._call(query, "cloudtrail", "lookup-events", "--no-paginate",
                          "--cli-input-json", json.dumps(query.parameters(source, token)))

    # Read-only audit-coverage proof (no mutation anywhere in this class).
    def fetch_named(self, query, name, token):
        return self._call(query, "cloudtrail", "lookup-events", "--no-paginate",
                          "--cli-input-json", json.dumps(query.named_parameters(name, token)))

    def fetch_trail_events(self, query, token):
        return self._call(query, "cloudtrail", "lookup-events", "--no-paginate",
                          "--cli-input-json", json.dumps(query.trail_parameters(token)))

    def describe_node(self, query, node):
        """Service-side view of the node (read-only, independent of the host)."""
        return self._call(query, "ssm", "describe-instance-information",
                          "--filters", f"Key=InstanceIds,Values={node}")

    def get_trail(self, query, name):
        return self._call(query, "cloudtrail", "get-trail", "--name", name)

    def get_event_selectors(self, query, name):
        return self._call(query, "cloudtrail", "get-event-selectors", "--trail-name", name)

    def get_trail_status(self, query, name):
        return self._call(query, "cloudtrail", "get-trail-status", "--name", name)

    def list_trail_objects(self, query, bucket, prefix, token):
        extra = ["--continuation-token", token] if token is not None else []
        return self._call(query, "s3api", "list-objects-v2", "--bucket", bucket,
                          "--prefix", prefix, "--max-keys", "1000",
                          "--expected-bucket-owner", query.account, "--no-paginate", *extra)

    def get_trail_object(self, query, bucket, key):
        target = Path(self.env["HOME"]) / ("object-" + secrets.token_hex(8))
        response = self._call(query, "s3api", "get-object", "--bucket", bucket,
                              "--key", key, "--expected-bucket-owner", query.account,
                              str(target))
        data = b""
        try:
            if (response.returncode == 0 and target.is_file()
                    and target.stat().st_size <= MAX_OBJECT_BYTES):
                data = target.read_bytes()
        finally:
            target.unlink(missing_ok=True)
        return subprocess.CompletedProcess(response.args, response.returncode, data,
                                           response.stderr)


@dataclass(frozen=True)
class Scope:
    sandbox_node: str
    agent_roles: tuple
    exclusions: tuple
    excluded_roles: tuple = ()

    @classmethod
    def parse(cls, raw, query):
        row = meter._strict_loads(raw.decode("utf-8"))
        required = {"schema", "sandbox_node", "agent_roles", "excluded_nodes"}
        _require(type(row) is dict and required <= set(row) <= required | {"excluded_roles"}
                 and row["schema"] == "bakata-a12-scope-v1", "invalid-scope")
        # The only role allowed to speak as an excluded node's own agent.
        excluded_roles = row.get("excluded_roles", [])
        _require(type(excluded_roles) is list
                 and len(excluded_roles) == len(set(excluded_roles)), "invalid-scope-role")
        for value in excluded_roles:
            arn = meter._parse_arn(value)
            parts = meter._arn_resource_parts(arn, "iam", "role/") if arn else None
            _require(parts and meter._iam_path(parts)
                     and arn["partition"] == meter.partition_for(query.region)
                     and arn["account"] == query.account
                     and value not in row.get("agent_roles", ()), "invalid-scope-role")
        node = row["sandbox_node"]
        _require(type(node) is str and MANAGED_NODE.fullmatch(node), "invalid-sandbox-node")
        roles = row["agent_roles"]
        _require(type(roles) is list and roles, "missing-scope-roles")
        for value in roles:
            arn = meter._parse_arn(value)
            parts = meter._arn_resource_parts(arn, "iam", "role/")
            _require(meter._iam_path(parts)
                     and arn["partition"] == meter.partition_for(query.region)
                     and arn["account"] == query.account, "invalid-scope-role")
        _require(len(roles) == len(set(roles)), "duplicate-scope-roles")
        exclusions = row["excluded_nodes"]
        _require(type(exclusions) is dict and node not in exclusions and all(
            MANAGED_NODE.fullmatch(key) and meter._clean_token(reference)
            for key, reference in exclusions.items()), "invalid-exclusions")
        return cls(node, tuple(sorted(roles)), tuple(sorted(exclusions.items())),
                   tuple(sorted(excluded_roles)))

    def _excluded_role(self, arn, role_name, linked):
        """Actor assumed one of ``excluded_roles`` (issuer and ARN must agree)."""
        for role in self.excluded_roles:
            target = meter._parse_arn(role)
            if (linked == role and (arn["partition"], arn["account"], role_name)
                    == (target["partition"], target["account"],
                        target["resource"].rsplit("/", 1)[-1])):
                return True
        return False

    def _classify_unknown(self, inner):
        """``userIdentity.type = Unknown``: only the agent's role-token request.

        The event carries no role and no session; the only native evidence is
        the managed-node ARN of the request (``resources``). It is attributed
        to the sandbox only through that ARN and only for the closed event list;
        every other shape fails with a precise reason, never silently ignored.
        The node-to-role binding is checked separately against the service
        (``Collector._service_read``: the node's registered ``IamRole``).
        """
        actor = inner["userIdentity"]
        _require(inner.get("eventSource") == SOURCES[0]
                 and inner.get("eventName") in UNKNOWN_IDENTITY_EVENTS,
                 "unknown-identity-unexpected-event")
        _require(set(actor) == {"accountId", "type"}, "unknown-identity-unexpected-fields")
        _require(type(actor["accountId"]) is str
                 and actor["accountId"] == inner.get("recipientAccountId"),
                 "unknown-identity-account-mismatch")
        resources = inner.get("resources")
        nodes = set()
        if type(resources) is list and len(resources) == 1 and type(resources[0]) is dict:
            entry = meter._parse_arn(resources[0].get("ARN"))
            prefix, _, node = entry["resource"].partition("/") if entry else ("", "", "")
            if (entry is not None and resources[0].get("type") == "AWS::SSM::ManagedNode"
                    and entry["service"] == "ssm" and entry["region"] == inner.get("awsRegion")
                    and entry["partition"] == meter.partition_for(entry["region"])
                    and entry["account"] == actor["accountId"]
                    and resources[0].get("accountId", entry["account"]) == entry["account"]
                    and prefix == "managed-instance" and MANAGED_NODE.fullmatch(node)):
                nodes.add(node)
        _require(len(nodes) == 1, "unknown-identity-no-node-evidence")
        node, = nodes
        if node == self.sandbox_node:
            return "attributable", ()
        exclusions = dict(self.exclusions)
        if node in exclusions:
            return "excluded", ((node, exclusions[node]),)
        return "unresolved", ()

    @staticmethod
    def _collector_read(actor, linked, inner, collector, excluded_roles):
        """A read-only call of the collector's own assumed identity (closed list).

        The ARN, the principal id and the account must all be the collector's:
        another identity with the same role name, or the same ARN in another
        account, is never exempt. Mutations are never exempt.
        """
        return (collector is not None and actor.get("type") == "AssumedRole"
                and inner.get("readOnly") is True
                and (inner.get("eventSource"), inner.get("eventName")) in COLLECTOR_READS
                and actor.get("arn") == collector.arn
                and actor.get("principalId") == collector.user_id
                and actor.get("accountId") == collector.account
                and linked not in excluded_roles)

    def classify(self, row, inner, collector=None):
        actor = inner["userIdentity"]
        if actor.get("type") == "Unknown":
            return self._classify_unknown(inner)
        arn = meter._parse_arn(actor.get("arn"))
        linked = actor.get("sessionContext", {}).get("sessionIssuer", {}).get("arn")
        session = meter._arn_resource_parts(arn, "sts", "assumed-role/")
        for role in self.agent_roles:
            target = meter._parse_arn(role)
            if (role in (linked, actor.get("roleArn"), actor.get("arn"))
                    or (session and (arn["partition"], arn["account"], session[0])
                        == (target["partition"], target["account"],
                            target["resource"].rsplit("/", 1)[-1]))):
                return "attributable", ()
        native = set()
        for resource in row.get("Resources", ()):
            name = resource.get("ResourceName", "")
            if (resource.get("ResourceType") in ("AWS::SSM::ManagedInstance", "AWS::SSM::Instance")
                    and MANAGED_NODE.fullmatch(name)):
                native.add(name)
        for resource in inner.get("resources", ()):
            entry = meter._parse_arn(resource.get("ARN"))
            if (entry is not None and entry["service"] == "ssm"
                    and entry["region"] == inner["awsRegion"]
                    and entry["partition"] == meter.partition_for(inner["awsRegion"])
                    and resource.get("accountId", entry["account"]) == entry["account"]):
                prefix, _, node = entry["resource"].partition("/")
                if prefix in ("instance", "managed-instance") and MANAGED_NODE.fullmatch(node):
                    native.add(node)
        # The agent's own calls (heartbeats) carry its node id as session name
        # and as ``instanceId``; no resource list. Only these operations, and
        # only when both agree, give a native link usable for an exclusion.
        # The actor's role must be the expected role of the excluded node
        # (``excluded_roles``): a human or another role using that session name
        # is never taken for the node's own agent.
        parameters = inner.get("requestParameters")
        if (session and len(session) == 2 and MANAGED_NODE.fullmatch(session[1])
                and self._excluded_role(arn, session[0], linked)
                and inner.get("eventSource") == SOURCES[0]
                and inner.get("eventName") in AGENT_NODE_EVENTS
                and type(parameters) is dict
                and parameters.get("instanceId") == session[1]):
            native.add(session[1])
        # Some SSM operations name nodes only in request parameters. Match
        # those for positive attribution, but require native resource links
        # before treating a row as an approved exclusion.
        normalized = meter.canonical_event(inner).decode("utf-8")
        mentioned = (set(NODE_IN_VALUE.findall(normalized))
                     | set(NODE_IN_VALUE.findall(meter.canonical_event(row.get("Resources", [])).decode("utf-8"))))
        # The collector's own read-only calls (sampling, exports) are not
        # activity of the node. Only when they name no node but the sandbox's:
        # a read naming an excluded or unknown node stays classified.
        if (self._collector_read(actor, linked, inner, collector, self.excluded_roles)
                and mentioned <= {self.sandbox_node}):
            return "exempt", (("collector-read", inner["eventName"]),)
        if self.sandbox_node in mentioned:
            return "attributable", ()
        exclusions = dict(self.exclusions)
        if native and mentioned == native and native <= exclusions.keys():
            return "excluded", tuple((node, exclusions[node]) for node in sorted(native))
        return "unresolved", ()


@dataclass(frozen=True)
class Context:
    query: Query
    caller: Caller
    scope: Scope


@dataclass(frozen=True)
class Page:
    raw: bytes
    chain_sha256: str


@dataclass(frozen=True)
class Source:
    name: str
    pages: tuple
    terminated: bool
    fingerprint: bytes
    counts: tuple
    seal: str


@dataclass(frozen=True)
class DataSource:
    """Trail log objects (data events), sealed like a management source."""
    pages: tuple
    keys: tuple
    terminated: bool
    fingerprint: bytes
    counts: tuple
    seal: str


@dataclass(frozen=True)
class Export:
    context: Context
    ordinal: int
    sources: tuple
    data: object = None


@dataclass(frozen=True)
class Instrument:
    """Where audit coverage is proven: the dedicated trail and control marks.

    ``T_MASK``/``T_CLOSE`` are the query window; the other marks bound the
    positive controls: ``[t_open, T_MASK)`` and ``[t_restore, t_count]``.
    """
    trail_name: str
    trail_bucket: str
    trail_prefix: str
    t_open: str
    t_stop: str
    t_restore: str
    t_count: str

    @classmethod
    def parse(cls, raw, query):
        row = meter._strict_loads(raw.decode("utf-8"))
        _require(type(row) is dict and set(row) == {
            "schema", "trail_name", "trail_bucket", "trail_prefix", "t_open", "t_stop",
            "t_restore", "t_count"} and row["schema"] == "bakata-a12-instrument-v1",
            "invalid-instrument")
        for name in ("trail_name", "trail_bucket", "trail_prefix"):
            _require(type(row[name]) is str, "invalid-instrument")
        _require(not {"." , ".."} & set(row["trail_prefix"].split("/")), "invalid-instrument")
        _require(TRAIL_NAME.fullmatch(row["trail_name"])
                 and TRAIL_BUCKET.fullmatch(row["trail_bucket"])
                 and TRAIL_PREFIX.fullmatch(row["trail_prefix"]), "invalid-instrument")
        opened = meter.exact_stamp(row["t_open"])
        stopped = meter.exact_stamp(row["t_stop"])
        restored = meter.exact_stamp(row["t_restore"])
        counted = meter.exact_stamp(row["t_count"])
        mask, close = meter.exact_stamp(query.start), meter.exact_stamp(query.end)
        # t_open < t_stop <= T_MASK <= T_CLOSE < t_restore <= t_count: the stop
        # command (M-3) is issued no more than MAX_TRANSITION_S before T_MASK.
        _require(opened < stopped <= mask
                 and (mask - stopped).total_seconds() <= MAX_TRANSITION_S
                 and close < restored <= counted, "invalid-instrument-marks")
        # CloudTrail latency race: counting sooner than 15 min after T_CLOSE
        # can miss events still in flight.
        _require((counted - close).total_seconds() >= MIN_COUNT_MARGIN_S,
                 "count-before-delivery-margin")
        return cls(row["trail_name"], row["trail_bucket"], row["trail_prefix"],
                   row["t_open"], row["t_stop"], row["t_restore"], row["t_count"])

    def windows(self, query):
        """Pre control ``[t_open, T_MASK)`` and post control ``[t_restore, t_count]``."""
        before = _iso(meter.exact_stamp(query.start) - _MICRO)
        return (self.t_open, before), (self.t_restore, self.t_count)


UNIT_ACTIVE = frozenset(("active", "inactive", "failed", "activating", "deactivating"))
UNIT_ENABLED = frozenset(("enabled", "disabled", "masked", "static", "indirect"))
PING_STATUS = frozenset(("Online", "ConnectionLost", "Inactive"))
MAX_SAMPLE_GAP_S = 120
MIN_WINDOW_S = 900
MAX_SAMPLES = 2000


def _natural(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class AgentState:
    """Evidence that the agent was STOPPED for the whole window.

    A provoked read call proves the instrument sees events; it says nothing
    about the agent. This bundle is sampled during the window by three
    independent paths: the host (``systemctl``/process/socket/log), the SSM
    service (read-only ``describe-instance-information``) and, outside this
    file, CloudTrail. The sampler starts at M-1 (``t_open``) and keeps the raw
    outputs; every sample carries the SHA-256 of the raw host and service
    outputs (unique per sample) so a reviewer can check the normalized rows
    against the kept files, and the collector adds its own read of the service
    side at proof time (``validate(..., service_read)``): rows alone are
    self-declared.

    Sampling runs from ``t_open`` to ``t_count``; samples in
    ``[t_stop, T_MASK)`` are the stop transition (no state required, at most
    ``MAX_TRANSITION_S`` long); everything before ``t_stop`` must show the
    agent running and everything in ``[T_MASK, T_CLOSE]`` stopped.
    """
    node: str
    samples: tuple
    sha256: str

    @classmethod
    def parse(cls, raw, scope):
        row = meter._strict_loads(raw.decode("utf-8"))
        _require(type(row) is dict and set(row) == {"schema", "node", "samples"}
                 and row["schema"] == "bakata-a12-agent-state-v1"
                 and row["node"] == scope.sandbox_node
                 and type(row["samples"]) is list
                 and 2 <= len(row["samples"]) <= MAX_SAMPLES, "invalid-agent-state")
        samples, hashes = [], set()
        for item in row["samples"]:
            _require(type(item) is dict and set(item) == {"at", "host", "service"}
                     and type(item["host"]) is dict and type(item["service"]) is dict
                     and set(item["host"]) == {
                         "unit_active", "unit_enabled", "processes", "ssm_connections",
                         "last_log", "local_heartbeats", "raw_sha256"}
                     and set(item["service"]) == {"ping_status", "last_ping", "raw_sha256"},
                     "invalid-agent-state-sample")
            host, service = item["host"], item["service"]
            _require(host["unit_active"] in UNIT_ACTIVE and host["unit_enabled"] in UNIT_ENABLED
                     and _natural(host["processes"]) and _natural(host["ssm_connections"])
                     and _natural(host["local_heartbeats"])
                     and service["ping_status"] in PING_STATUS, "invalid-agent-state-sample")
            for digest in (host["raw_sha256"], service["raw_sha256"]):
                _require(type(digest) is str and SHA256_HEX.fullmatch(digest),
                         "invalid-agent-state-raw-hash")
                _require(digest not in hashes, "agent-state-raw-hash-repeated")
                hashes.add(digest)
            samples.append({
                "at": meter.exact_stamp(item["at"]), "active": host["unit_active"],
                "enabled": host["unit_enabled"], "processes": host["processes"],
                "connections": host["ssm_connections"],
                "last_log": meter.exact_stamp(host["last_log"]),
                "heartbeats": host["local_heartbeats"],
                "ping": service["ping_status"],
                "last_ping": meter.exact_stamp(service["last_ping"])})
        times = [sample["at"] for sample in samples]
        _require(all(a < b for a, b in zip(times, times[1:])), "agent-state-not-ordered")
        return cls(row["node"], tuple(tuple(sorted(
            (key, value) for key, value in sample.items())) for sample in samples),
            _sha(meter.canonical_event(row)))

    def rows(self):
        return [dict(sample) for sample in self.samples]

    def validate(self, query, instrument, service_read=None):
        """Stopped for the whole window, running before and after (fail closed).

        ``service_read`` is the collector's own read of the node on the service
        side (``{"ping": ..., "last_ping": datetime}``); without it the rows are
        merely self-declared and nothing is proven.
        """
        _require(type(service_read) is dict, "agent-service-read-missing")
        mask, close = meter.exact_stamp(query.start), meter.exact_stamp(query.end)
        opened = meter.exact_stamp(instrument.t_open)
        stopped = meter.exact_stamp(instrument.t_stop)
        restored = meter.exact_stamp(instrument.t_restore)
        counted = meter.exact_stamp(instrument.t_count)
        gap = dt.timedelta(seconds=MAX_SAMPLE_GAP_S)
        _require((close - mask).total_seconds() > MIN_WINDOW_S, "window-not-longer-than-900s")
        rows = self.rows()
        _require(rows[0]["at"] >= opened and rows[-1]["at"] <= counted,
                 "agent-state-outside-marks")
        # Sampling starts at M-1: the first sample is within one gap of t_open.
        _require(rows[0]["at"] - opened <= gap, "agent-state-late-start")
        pre = [row for row in rows if row["at"] < stopped]
        transition = [row for row in rows if stopped <= row["at"] < mask]
        window = [row for row in rows if mask <= row["at"] <= close]
        post = [row for row in rows if row["at"] >= restored]
        _require(len(pre) >= 2 and len(post) >= 2, "agent-state-controls-missing")
        # The last running sample is immediately before the stop command.
        _require(stopped - pre[-1]["at"] <= gap, "agent-state-gap-before-stop")
        # Counters never go back while the agent runs up to T_MASK (a reset
        # means a restart); inside the window any change is local activity.
        _require(all(b["heartbeats"] >= a["heartbeats"]
                     for a, b in zip(rows, rows[1:]) if b["at"] < mask),
                 "agent-local-counter-regressed")
        # Independent service-side read, taken by the collector after restore.
        _require(service_read.get("ping") == "Online"
                 and service_read["last_ping"] >= restored
                 and service_read["last_ping"] >= max(row["last_ping"] for row in rows),
                 "agent-service-read-contradicts-evidence")
        # Controls before and after, through three independent observations:
        # unit/process/socket on the host, local heartbeat log lines, and the
        # service-side ping advancing.
        def running(row):
            return (row["active"] == "active" and row["enabled"] == "enabled"
                    and row["processes"] >= 1 and row["connections"] >= 1
                    and row["ping"] == "Online")

        _require(all(running(row) for row in pre), "agent-not-running-pre")
        _require(len({row["last_ping"] for row in pre}) >= 2
                 and pre[-1]["heartbeats"] - pre[0]["heartbeats"] >= 1
                 and pre[-1]["last_ping"] >= opened, "agent-control-without-heartbeats-pre")
        # After restoration the first samples may still show the old ping; the
        # control is the last sample: running, a new service ping, new local lines.
        _require(running(post[-1]), "agent-not-running-post")
        _require(post[-1]["last_ping"] >= restored, "agent-control-without-heartbeats-post")
        # Whole window: a gapless series (first/last within one gap of the bounds).
        _require(window and window[0]["at"] - mask <= gap and close - window[-1]["at"] <= gap
                 and all(b["at"] - a["at"] <= gap for a, b in zip(window, window[1:])),
                 "agent-state-gap-in-window")
        # Baseline for "no local activity": the last sample before T_MASK.
        last_pre = (pre + transition)[-1]
        for row in window:
            _require(row["active"] == "inactive" and row["enabled"] == "masked"
                     and row["processes"] == 0 and row["connections"] == 0,
                     "agent-running-in-window")
            _require(row["last_log"] <= mask and row["heartbeats"] == last_pre["heartbeats"],
                     "agent-local-activity-in-window")
            _require(row["last_ping"] <= mask, "agent-service-heartbeat-in-window")
        late = [row for row in window if (row["at"] - mask).total_seconds() > MIN_WINDOW_S]
        _require(late and late[-1]["ping"] == "ConnectionLost", "agent-service-still-online")
        _require(post[-1]["heartbeats"] > window[-1]["heartbeats"], "agent-not-restored")
        return {"node": self.node, "samples": len(rows), "pre": len(pre),
                "transition": len(transition), "window": len(window), "post": len(post),
                "service_read_last_ping": _iso(service_read["last_ping"]),
                "sha256": self.sha256,
                "max_gap_s": MAX_SAMPLE_GAP_S, "window_s": (close - mask).total_seconds()}


@dataclass(frozen=True)
class Proof:
    """Sealed verdict on audit coverage; only ``Collector`` can mint a valid one."""
    verdict: str
    reason: str
    report: dict
    seal: str


class _Pages:
    """The same pagination and attribution checks on collect and compare."""
    def __init__(self, context, source):
        self.context, self.source = context, source
        self.chain = _sha(meter.canonical_event({"context": asdict(context), "source": source}))
        self.tokens, self.ids = set(), set()
        self.token = None
        self.terminated = False
        self.items = []
        self.events = []
        self.classifications = []
        self.counts = {"attributable": 0, "excluded": 0, "unresolved": 0, "exempt": 0}

    def add(self, raw):
        _require(not self.terminated and len(self.items) < meter.MAX_EXPORT_PAGES,
                 "invalid-pagination")
        query = self.context.query
        events, token = meter.parse_cloudtrail_page(
            raw, source=self.source, region=query.region,
            window=(meter.exact_stamp(query.start), meter.exact_stamp(query.end)))
        _require(len(events) <= query.page_size, "page-size-exceeded")
        for event in events:
            event_id = event["EventId"]
            _require(event_id not in self.ids, "duplicate-event-id")
            self.ids.add(event_id)
            inner = meter._strict_loads(event["CloudTrailEvent"])
            category, exclusions = self.context.scope.classify(
                event, inner, self.context.caller)
            self.counts[category] += 1
            self.classifications.append((event_id, category, exclusions))
            self.events.append(dict(event, CloudTrailEvent=inner))
        if token is not None:
            _require(token not in self.tokens, "repeated-next-token")
            self.tokens.add(token)
        self.chain = _sha(meter.canonical_event({
            "previous": self.chain, "page": len(self.items) + 1,
            "raw_sha256": _sha(raw), "in": self.token, "out": token, "events": len(events)}))
        self.items.append(Page(raw, self.chain))
        self.token = token
        self.terminated = token is None

    def summary(self):
        _require(self.terminated and self.items, "unterminated-export")
        counts = dict(self.counts, total=len(self.events))
        return fingerprint(self.canonical()), tuple(sorted(counts.items()))

    def canonical(self):
        return b"".join(meter.canonical_event(row) + b"\n" for row in self.events)


def _inflate(raw):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_OBJECT_BYTES, "invalid-trail-object")
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = inflater.decompress(raw, MAX_INFLATED_BYTES + 1)
    except zlib.error:
        raise meter.MeterError("invalid-trail-object") from None
    _require(len(out) <= MAX_INFLATED_BYTES and not inflater.unconsumed_tail
             and inflater.eof and not inflater.unused_data, "invalid-trail-object")
    return out


def _json_doc(response, maximum):
    try:
        return meter._strict_loads(_direct_json(response, maximum).decode("utf-8"))
    except (UnicodeError, ValueError):
        raise meter.MeterError("invalid-document") from None


class _DataPages:
    """Strict reader of CloudTrail log objects (data events) for one window.

    Only complete, gzip, single-``Records`` documents of ``Data`` events from
    the SSM sources for this account and region are accepted; anything else in
    a dedicated trail (another category or source) aborts the measurement.
    """
    def __init__(self, context, window):
        self.context = context
        query = context.query
        self.window = (meter.exact_stamp(window[0]), meter.exact_stamp(window[1]))
        self.chain = _sha(meter.canonical_event({
            "context": asdict(context), "window": list(window), "kind": "trail-data"}))
        self.keys, self.items, self.ids = [], [], {}
        self.events, self.classifications = [], []
        self.counts = {"attributable": 0, "excluded": 0, "unresolved": 0, "exempt": 0}
        self.names = []
        self.terminated = False
        self._query = query

    def add(self, key, raw):
        _require(not self.terminated and len(self.items) < MAX_TRAIL_OBJECTS
                 and type(key) is str and key not in self.keys, "invalid-trail-listing")
        try:
            doc = meter._strict_loads(_inflate(raw).decode("utf-8"))
        except (UnicodeError, ValueError):
            raise meter.MeterError("invalid-trail-object") from None
        _require(type(doc) is dict and set(doc) == {"Records"}
                 and type(doc["Records"]) is list, "invalid-trail-object")
        for record in doc["Records"]:
            self._record(record)
        self.chain = _sha(meter.canonical_event({
            "previous": self.chain, "object": len(self.items) + 1, "key": key,
            "raw_sha256": _sha(raw), "records": len(doc["Records"])}))
        self.keys.append(key)
        self.items.append(Page(raw, self.chain))

    def _record(self, record):
        query = self._query
        _require(type(record) is dict and {
            "eventID", "eventTime", "eventSource", "eventName", "awsRegion",
            "recipientAccountId", "userIdentity", "eventCategory"} <= set(record),
            "invalid-trail-record")
        _require(record["eventCategory"] == "Data"
                 and record["eventSource"] in DATA_SOURCES
                 and record["awsRegion"] == query.region
                 and record["recipientAccountId"] == query.account
                 and meter._clean_token(record["eventID"])
                 and meter._clean_token(record["eventName"])
                 and type(record["userIdentity"]) is dict
                 and (record["userIdentity"].get("type") in ("AssumedRole", "IAMUser", "Root",
                                                            "FederatedUser", "AWSService",
                                                            "Unknown")),
                 "unexpected-trail-record")
        if "resources" in record:
            _require(meter._resource_list_attributable(record["resources"]),
                     "invalid-trail-record")
        stamp = meter.exact_stamp(record["eventTime"])
        canonical = meter.canonical_event(record)
        known = self.ids.get(record["eventID"])
        if known is not None:
            # CloudTrail is at-least-once: an identical redelivery is one event.
            _require(known == canonical, "duplicate-event-id")
            return
        self.ids[record["eventID"]] = canonical
        if not self.window[0] <= stamp <= self.window[1]:
            return
        category, exclusions = self.context.scope.classify(
            {"Resources": []}, record, self.context.caller)
        self.counts[category] += 1
        self.classifications.append((record["eventID"], category, exclusions))
        self.names.append((record["eventID"], record["eventName"], category, stamp))
        self.events.append(record)

    def summary(self):
        self.terminated = True
        counts = dict(self.counts, total=len(self.events))
        return fingerprint(self.canonical()), tuple(sorted(counts.items()))

    def canonical(self):
        ordered = sorted(self.events, key=lambda row: (row["eventTime"], row["eventID"]))
        return b"".join(meter.canonical_event(row) + b"\n" for row in ordered)

    def attributable_names(self):
        return [name for _id, name, category, _at in self.names if category == "attributable"]

    def attributable_events(self):
        """``(eventName, instant)`` of every attributable event, in time order."""
        return sorted(((name, at) for _id, name, category, at in self.names
                       if category == "attributable"), key=lambda item: item[1])


class Collector:
    """Formal verifier; evidence is valid only in the collecting process.

    The MAC binds the transport-verified context and the entire ordered
    chain, including terminal pagination and counts. Archive reports are
    evidence for review, never inputs which this comparator can trust.

    A PASS needs a sealed, passing ``Proof`` of audit coverage
    (``prove_instrument``): a zero count from an instrument that has not been
    shown to see the events is never reported as PASS.
    """
    def __init__(self, transport, query, scope, instrument=None, agent_state=None):
        _require(instrument is None or type(instrument) is Instrument, "invalid-instrument")
        _require(agent_state is None or type(agent_state) is AgentState, "invalid-agent-state")
        self._transport, self._query, self._scope = transport, query, scope
        self._instrument, self._agent_state = instrument, agent_state
        self.__key = secrets.token_bytes(32)
        self._ordinal = 0

    def __seal(self, pages, ordinal, line, counts):
        raw = meter.canonical_event({
            "context": asdict(pages.context), "source": pages.source,
            "ordinal": ordinal, "pages": len(pages.items), "chain": pages.chain,
            "terminated": pages.terminated, "fingerprint": line.decode("ascii"),
            "counts": counts})
        return hmac.new(self.__key, raw, hashlib.sha256).hexdigest()

    def __seal_data(self, pages, ordinal, line, counts):
        raw = meter.canonical_event({
            "context": asdict(pages.context), "source": "trail-data-events",
            "instrument": asdict(self._instrument), "ordinal": ordinal,
            "keys": list(pages.keys), "chain": pages.chain,
            "terminated": pages.terminated, "fingerprint": line.decode("ascii"),
            "counts": counts})
        return hmac.new(self.__key, raw, hashlib.sha256).hexdigest()

    def __seal_proof(self, verdict, reason, report):
        raw = meter.canonical_event({
            "query": asdict(self._query), "scope": asdict(self._scope),
            "instrument": None if self._instrument is None else asdict(self._instrument),
            "agent_state": None if self._agent_state is None else self._agent_state.sha256,
            "verdict": verdict, "reason": reason, "report": report})
        return hmac.new(self.__key, b"proof\n" + raw, hashlib.sha256).hexdigest()

    # --- audit-coverage proof -------------------------------------------------
    def prove_instrument(self):
        """Prove, read-only, that this instrument would have seen SSM events."""
        report = {}
        try:
            instrument = self._instrument
            _require(instrument is not None, "instrument-not-configured")
            caller = _caller(self._transport.get_caller_identity(self._query), self._query)
            report["coverage"] = self._coverage(instrument)
            report["trail_changes"] = self._trail_unchanged(caller, instrument)
            report["selectors_settled"] = self._selectors_settled(caller, instrument)
            pre, post = instrument.windows(self._query)
            report["heartbeats"] = {}
            report["data_events"] = {}
            for label, window, minimum in (("pre", pre, MIN_PRE_HEARTBEATS),
                                           ("post", post, MIN_POST_HEARTBEATS)):
                count = self._heartbeats(caller, window)
                report["heartbeats"][label] = count
                _require(count >= minimum, "instrument-blind-heartbeats-" + label)
            for label, window in (("pre", pre), ("post", post)):
                events = self._data_events(caller, instrument, window)
                found = {family: sum(1 for name, _at in events if name in members)
                         for family, members in DATA_FAMILIES}
                report["data_events"][label] = found
                _require(all(found.values()), "instrument-blind-data-events-" + label)
                if label == "pre":
                    # The FIRST restart (M-1) must itself be seen: channel events
                    # inside FIRST_RESTART_WINDOW_S after t_open. A selector set
                    # that only starts recording later is a blind instrument.
                    limit = (meter.exact_stamp(instrument.t_open)
                             + dt.timedelta(seconds=FIRST_RESTART_WINDOW_S))
                    first = sum(1 for name, at in events
                                if at <= limit and name in DATA_FAMILIES[0][1])
                    report["data_events"]["first_restart"] = {"control-channel": first}
                    _require(first >= 1, "instrument-blind-first-restart")
            # Coverage proves the instrument can see events; it does NOT prove
            # the agent was stopped. That needs its own, independent evidence.
            _require(self._agent_state is not None, "agent-state-evidence-missing")
            report["agent_state"] = self._agent_state.validate(
                self._query, instrument, self._service_read())
            verdict, reason = "PASS", "audit-coverage-and-agent-stopped-demonstrated"
        except meter.MeterError as error:
            verdict, reason = "FAIL", str(error)
        except Exception:
            verdict, reason = "FAIL", "instrument-validation-failed"
        return Proof(verdict, reason, report, self.__seal_proof(verdict, reason, report))

    def _valid_proof(self, proof):
        return (type(proof) is Proof and proof.verdict == "PASS"
                and type(proof.report) is dict and type(proof.seal) is str
                and hmac.compare_digest(
                    proof.seal, self.__seal_proof(proof.verdict, proof.reason, proof.report)))

    def _coverage(self, instrument):
        query = self._query
        trail = _json_doc(self._transport.get_trail(query, instrument.trail_name), 65536)
        row = trail.get("Trail") if type(trail) is dict else None
        _require(type(row) is dict and row.get("Name") == instrument.trail_name
                 and row.get("S3BucketName") == instrument.trail_bucket
                 and (row.get("S3KeyPrefix") or "") == instrument.trail_prefix
                 and row.get("HomeRegion") == query.region
                 and row.get("IsOrganizationTrail") is not True, "trail-mismatch")
        arn = meter._parse_arn(row.get("TrailARN"))
        _require(arn is not None and arn["service"] == "cloudtrail"
                 and arn["account"] == query.account and arn["region"] == query.region,
                 "trail-mismatch")
        selectors = _json_doc(
            self._transport.get_event_selectors(query, instrument.trail_name), 262144)
        _require(type(selectors) is dict and selectors.get("TrailARN") == row["TrailARN"]
                 and not selectors.get("EventSelectors")
                 and type(selectors.get("AdvancedEventSelectors")) is list
                 and selectors["AdvancedEventSelectors"], "data-event-coverage-missing")
        covered = self._selectors_cover(selectors["AdvancedEventSelectors"])
        status = _json_doc(self._transport.get_trail_status(query, instrument.trail_name), 65536)
        _require(type(status) is dict and status.get("IsLogging") is True
                 and not status.get("LatestDeliveryError")
                 and not status.get("LatestDigestDeliveryError"), "trail-not-logging")
        started = meter.exact_stamp(status.get("StartLoggingTime"))
        opened = meter.exact_stamp(instrument.t_open)
        _require(started <= opened, "trail-started-late")
        # Selector activation is not instantaneous: logging must have started
        # (T-5, after the selectors) at least SELECTOR_ACTIVATION_S before t_open.
        _require((opened - started).total_seconds() >= SELECTOR_ACTIVATION_S,
                 "selectors-not-settled-before-t-open")
        # Latency race: the trail must have delivered after t_count, or events
        # of the window may still be in flight (absent or stale = not proven).
        _require(status.get("LatestDeliveryTime") is not None, "trail-delivery-unproven")
        delivered = meter.exact_stamp(status["LatestDeliveryTime"])
        _require(delivered >= meter.exact_stamp(instrument.t_count), "trail-delivery-stale")
        return {"trail": instrument.trail_name, "logging": True, "types": sorted(covered),
                "latest_delivery": _iso(delivered)}

    def _trail_unchanged(self, caller, instrument):
        """Zero trail mutations in ``[t_open, t_count]`` (coverage held throughout).

        ``get-trail*`` reads happen once, at the end; this closes the gap before
        them: a ``StopLogging``/``UpdateTrail``/``PutEventSelectors`` and its
        reversal inside the window would leave the final read looking healthy.
        Read-only calls (our own reads) are counted but never fail.
        """
        query = replace(self._query, start=instrument.t_open, end=instrument.t_count)
        pages = _Pages(Context(query, caller, self._scope), TRAIL_SOURCE)
        while not pages.terminated:
            _require(len(pages.items) < meter.MAX_EXPORT_PAGES, "unbounded-pagination")
            pages.add(_direct_json(self._transport.fetch_trail_events(query, pages.token),
                                   MAX_PAGE_BYTES))
        changes = [event["EventName"] for event in pages.events
                   if event.get("ReadOnly") != "true"]
        _require(not changes, "trail-changed-in-window")
        return {"events": len(pages.events), "mutations": 0}

    def _selectors_settled(self, caller, instrument):
        """No trail mutation in ``[t_open - SELECTOR_ACTIVATION_S, t_open)``.

        ``StartLoggingTime`` only bounds the start; a later ``PutEventSelectors``
        or ``UpdateTrail`` would leave the selectors unsettled at ``t_open``.
        """
        opened = meter.exact_stamp(instrument.t_open)
        start = _iso(opened - dt.timedelta(seconds=SELECTOR_ACTIVATION_S))
        query = replace(self._query, start=start, end=_iso(opened - _MICRO))
        pages = _Pages(Context(query, caller, self._scope), TRAIL_SOURCE)
        while not pages.terminated:
            _require(len(pages.items) < meter.MAX_EXPORT_PAGES, "unbounded-pagination")
            pages.add(_direct_json(self._transport.fetch_trail_events(query, pages.token),
                                   MAX_PAGE_BYTES))
        changes = [event["EventName"] for event in pages.events
                   if event.get("ReadOnly") != "true"]
        _require(not changes, "selectors-not-settled-before-t-open")
        return {"window_s": SELECTOR_ACTIVATION_S, "mutations": 0}

    def _service_read(self):
        """Own, read-only view of the node on the SSM service side."""
        doc = _json_doc(self._transport.describe_node(self._query, self._scope.sandbox_node),
                        262144)
        rows = doc.get("InstanceInformationList") if type(doc) is dict else None
        _require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict
                 and rows[0].get("InstanceId") == self._scope.sandbox_node
                 and rows[0].get("ResourceType") == "ManagedInstance"
                 and rows[0].get("PingStatus") in PING_STATUS, "service-read-mismatch")
        # Node-to-role binding, from the service: role-token events carry no role,
        # so they are attributable to the sandbox only if this node is registered
        # with one of the scope's agent roles.
        names = {meter._parse_arn(role)["resource"].rsplit("/", 1)[-1]
                 for role in self._scope.agent_roles}
        _require(rows[0].get("IamRole") in names, "service-read-role-mismatch")
        return {"ping": rows[0]["PingStatus"],
                "last_ping": meter.exact_stamp(rows[0].get("LastPingDateTime"))}

    def _selectors_cover(self, selectors):
        query, node = self._query, self._scope.sandbox_node
        partition = meter.partition_for(query.region)
        sessions = []
        for role in self._scope.agent_roles:
            name = meter._parse_arn(role)["resource"].rsplit("/", 1)[-1]
            sessions.append(f"arn:{partition}:sts::{query.account}:assumed-role/{name}/{node}")
        node_arn = f"arn:{partition}:ssm:{query.region}:{query.account}:managed-instance/{node}"
        covered = set()
        for selector in selectors:
            _require(type(selector) is dict and type(selector.get("FieldSelectors")) is list,
                     "invalid-selector")
            fields = {}
            for item in selector["FieldSelectors"]:
                _require(type(item) is dict and type(item.get("Field")) is str, "invalid-selector")
                rule = {key: value for key, value in item.items() if key != "Field"}
                _require(rule and all(type(values) is list and values and all(
                    type(value) is str for value in values) for values in rule.values()),
                    "invalid-selector")
                fields.setdefault(item["Field"], []).append(rule)
            if fields.get("eventCategory") != [{"Equals": ["Data"]}]:
                continue
            kind = fields.get("resources.type")
            if (kind is None or len(kind) != 1 or set(kind[0]) != {"Equals"}
                    or len(kind[0]["Equals"]) != 1
                    or kind[0]["Equals"][0] not in DATA_RESOURCE_TYPES):
                continue
            resource_type = kind[0]["Equals"][0]
            _require(set(fields) <= SELECTOR_FIELDS, "selector-field-unsupported")
            for rule in fields.get("eventName", ()):
                _require(set(rule) == {"Equals"}
                         and REQUIRED_SELECTOR_NAMES[resource_type] <= set(rule["Equals"]),
                         "selector-excludes-required-events")
            for rule in fields.get("userIdentity.arn", ()):
                _require(len(rule) == 1 and set(rule) <= ADMITTING_OPERATORS
                         and any(_admits(rule, session) for session in sessions),
                         "selector-excludes-sandbox-identity")
            for rule in fields.get("resources.ARN", ()):
                if resource_type == "AWS::SSMMessages::ControlChannel":
                    # Channel ARNs carry a random id, never the node id: a
                    # channel ARN filter can only hide events. Scope channels by
                    # userIdentity.arn instead.
                    raise meter.MeterError("selector-filters-control-channel-arn")
                else:
                    _require(len(rule) == 1 and set(rule) <= ADMITTING_OPERATORS
                             and _admits(rule, node_arn), "selector-excludes-sandbox-node")
            covered.add(resource_type)
        _require(covered == set(DATA_RESOURCE_TYPES), "data-event-coverage-missing")
        return covered

    def _heartbeats(self, caller, window):
        query = replace(self._query, start=window[0], end=window[1])
        context = Context(query, caller, self._scope)
        pages = _Pages(context, SOURCES[0])
        while not pages.terminated:
            _require(len(pages.items) < meter.MAX_EXPORT_PAGES, "unbounded-pagination")
            response = self._transport.fetch_named(query, HEARTBEAT, pages.token)
            pages.add(_direct_json(response, MAX_PAGE_BYTES))
        _require(pages.terminated, "unterminated-export")
        return sum(1 for event, (_id, category, _x) in zip(pages.events, pages.classifications)
                   if category == "attributable" and event["EventName"] == HEARTBEAT)

    def _data_names(self, caller, instrument, window):
        return [name for name, _at in self._data_events(caller, instrument, window)]

    def _data_events(self, caller, instrument, window):
        query = replace(self._query, start=window[0], end=window[1])
        pages = self._read_data(Context(query, caller, self._scope), instrument, window)
        return pages.attributable_events()

    def _list_keys(self, query, instrument, window):
        first = (meter.exact_stamp(window[0]) - dt.timedelta(hours=1))
        last = meter.exact_stamp(window[1]).date() + dt.timedelta(days=1)
        span = (last - first.date()).days
        _require(0 <= span <= 4, "invalid-trail-window")
        base = instrument.trail_prefix + "/" if instrument.trail_prefix else ""
        floor = first.strftime("%Y%m%dT%H%MZ")
        keys = set()
        for offset in range(span + 1):
            day = first.date() + dt.timedelta(days=offset)
            prefix = (f"{base}AWSLogs/{query.account}/CloudTrail/{query.region}/"
                      f"{day:%Y/%m/%d}/")
            token, seen = None, set()
            for _ in range(MAX_LISTING_PAGES):
                doc = _json_doc(self._transport.list_trail_objects(
                    query, instrument.trail_bucket, prefix, token), MAX_LISTING_BYTES)
                _require(type(doc) is dict, "invalid-trail-listing")
                contents = doc.get("Contents", [])
                _require(type(contents) is list, "invalid-trail-listing")
                for item in contents:
                    key = item.get("Key") if type(item) is dict else None
                    shape = TRAIL_KEY.fullmatch(key) if type(key) is str else None
                    _require(shape is not None and key.startswith(prefix)
                             and shape.group(1) == query.account
                             and shape.group(2) == shape.group(3) == query.region,
                             "invalid-trail-listing")
                    if shape.group(4) >= floor:
                        keys.add(key)
                    _require(len(keys) <= MAX_TRAIL_OBJECTS, "invalid-trail-listing")
                if doc.get("IsTruncated") is not True:
                    break
                token = doc.get("NextContinuationToken")
                _require(meter._clean_token(token) and token not in seen, "invalid-trail-listing")
                seen.add(token)
            else:
                raise meter.MeterError("invalid-trail-listing")
        return sorted(keys)

    def _read_data(self, context, instrument, window):
        pages = _DataPages(context, window)
        for key in self._list_keys(context.query, instrument, window):
            response = self._transport.get_trail_object(
                context.query, instrument.trail_bucket, key)
            _require(type(response.returncode) is int and response.returncode == 0
                     and type(response.stdout) is bytes, "transport-command-failed")
            pages.add(key, response.stdout)
        pages.terminated = True
        return pages

    # --- exports --------------------------------------------------------------
    def collect(self):
        self._ordinal += 1
        ordinal = self._ordinal
        try:
            caller = _caller(self._transport.get_caller_identity(self._query), self._query)
            context = Context(self._query, caller, self._scope)
            sources = []
            event_ids = set()
            for name in SOURCES:
                pages = _Pages(context, name)
                while not pages.terminated:
                    _require(len(pages.items) < meter.MAX_EXPORT_PAGES, "unbounded-pagination")
                    response = self._transport.fetch(self._query, name, pages.token)
                    pages.add(_direct_json(response, MAX_PAGE_BYTES))
                _require(event_ids.isdisjoint(pages.ids), "duplicate-export-event-id")
                event_ids.update(pages.ids)
                line, counts = pages.summary()
                sources.append(Source(name, tuple(pages.items), True, line, counts,
                                      self.__seal(pages, ordinal, line, counts)))
            data = None
            if self._instrument is not None:
                data_pages = self._read_data(
                    context, self._instrument, (self._query.start, self._query.end))
                line, counts = data_pages.summary()
                data = DataSource(tuple(data_pages.items), tuple(data_pages.keys), True, line,
                                  counts, self.__seal_data(data_pages, ordinal, line, counts))
            return Export(context, ordinal, tuple(sources), data)
        except meter.MeterError:
            raise
        except Exception:
            raise meter.MeterError("export-transport-or-validation-failed") from None

    def _verify(self, export):
        _require(type(export) is Export and type(export.context) is Context
                 and type(export.context.caller) is Caller
                 and export.context.query == self._query and export.context.scope == self._scope
                 and type(export.sources) is tuple and len(export.sources) == len(SOURCES),
                 "invalid-export-context")
        verified = []
        ids = set()
        for name, source in zip(SOURCES, export.sources):
            _require(type(source) is Source and source.name == name
                     and source.terminated is True and type(source.pages) is tuple
                     and type(source.fingerprint) is bytes and SHA_LINE.fullmatch(source.fingerprint),
                     "invalid-source-provenance")
            pages = _Pages(export.context, name)
            for page in source.pages:
                _require(type(page) is Page and type(page.raw) is bytes
                         and len(page.raw) <= MAX_PAGE_BYTES, "invalid-page-evidence")
                pages.add(page.raw)
                _require(pages.chain == page.chain_sha256, "invalid-page-chain")
            line, counts = pages.summary()
            _require(source.fingerprint == line and source.counts == counts
                     and type(source.seal) is str and hmac.compare_digest(
                         source.seal, self.__seal(pages, export.ordinal, line, counts)),
                     "unaccredited-source-provenance")
            _require(ids.isdisjoint(pages.ids), "duplicate-export-event-id")
            ids.update(pages.ids)
            verified.append(pages)
        data = export.data
        if self._instrument is None:
            _require(data is None, "invalid-source-provenance")
            return verified, None
        _require(type(data) is DataSource and data.terminated is True
                 and type(data.pages) is tuple and type(data.keys) is tuple
                 and len(data.pages) == len(data.keys)
                 and type(data.fingerprint) is bytes and SHA_LINE.fullmatch(data.fingerprint),
                 "invalid-source-provenance")
        rebuilt = _DataPages(export.context, (self._query.start, self._query.end))
        for key, page in zip(data.keys, data.pages):
            _require(type(page) is Page and type(page.raw) is bytes
                     and len(page.raw) <= MAX_OBJECT_BYTES, "invalid-page-evidence")
            rebuilt.add(key, page.raw)
            _require(rebuilt.chain == page.chain_sha256, "invalid-page-chain")
        line, counts = rebuilt.summary()
        _require(data.fingerprint == line and data.counts == counts
                 and type(data.seal) is str and hmac.compare_digest(
                     data.seal, self.__seal_data(rebuilt, export.ordinal, line, counts)),
                 "unaccredited-source-provenance")
        return verified, rebuilt

    def compare(self, first, second, proof=None):
        """Verify both sources of both exports before deciding A12-6.

        ``proof`` is the sealed result of :meth:`prove_instrument`. Without a
        passing proof no export can yield PASS: zero events seen by an
        instrument of unproven coverage is not evidence of silence.
        """
        try:
            (before, data_before), (after, data_after) = self._verify(first), self._verify(second)
            _require(first.context == second.context
                     and type(first.ordinal) is int and type(second.ordinal) is int
                     and second.ordinal == first.ordinal + 1 == self._ordinal,
                     "exports-not-consecutive-with-same-context")
        except Exception:
            return {"verdict": "FAIL", "reason": "unverified-export-provenance"}
        stable = all(a.canonical() == b.canonical() for a, b in zip(before, after))
        zero = all(not (pages.counts["attributable"] or pages.counts["unresolved"])
                   for pages in after)
        if data_before is not None:
            stable = stable and data_before.canonical() == data_after.canonical()
            zero = zero and not (data_after.counts["attributable"]
                                 or data_after.counts["unresolved"])
        covered = self._instrument is not None and self._valid_proof(proof)
        # An exclusion is a reasoned way to ignore a PROD node's own background
        # traffic (heartbeats), never other activity naming it: that is a STOP.
        background = all(
            event["EventName"] in AGENT_NODE_EVENTS
            for pages in after
            for event, (_id, category, _x) in zip(pages.events, pages.classifications)
            if category == "excluded")
        if data_after is not None:
            background = background and not data_after.counts["excluded"]
        result = {"verdict": "PASS" if stable and zero and covered and background else "FAIL",
                  "stable": stable, "context": asdict(second.context),
                  "exports": [self._report(first, before, data_before),
                              self._report(second, after, data_after)]}
        if not covered:
            result["reason"] = "audit-coverage-unproven"
        else:
            result["coverage"] = proof.report
            if not background:
                result["reason"] = "prod-node-activity-in-window"
        return result

    @staticmethod
    def _report(export, pages_by_source, data_pages=None):
        report = {"ordinal": export.ordinal, "sources": {
            source.name: {
                "fingerprint": source.fingerprint.decode("ascii"),
                "counts": dict(source.counts), "terminated": source.terminated,
                "chain_sha256": [page.chain_sha256 for page in source.pages],
                "page_sha256": [_sha(page.raw) for page in source.pages],
                "events": [{key: row[key] for key in ("EventId", "EventName", "EventTime")}
                           for row in pages.events],
                "classifications": pages.classifications,
            } for source, pages in zip(export.sources, pages_by_source)}}
        if data_pages is not None:
            data = export.data
            report["data_events"] = {
                "fingerprint": data.fingerprint.decode("ascii"),
                "counts": dict(data.counts), "terminated": data.terminated,
                "keys": list(data.keys),
                "chain_sha256": [page.chain_sha256 for page in data.pages],
                "object_sha256": [_sha(page.raw) for page in data.pages],
                "events": [{"EventId": row["eventID"], "EventName": row["eventName"],
                            "EventTime": row["eventTime"]} for row in data_pages.events],
                "classifications": data_pages.classifications}
        return report


def _admits(rule, value):
    operator, = rule
    return any((operator == "Equals" and value == item)
               or (operator == "StartsWith" and value.startswith(item))
               or (operator == "EndsWith" and value.endswith(item))
               for item in rule[operator])


def await_selector_activation(transport, query, trail_name, *, timeout_s=1800, base_s=15,
                              max_s=120, clock=None, sleep=time.sleep):
    """Bounded wait, before ``T_OPEN``, until the trail's selectors can be trusted.

    The selectors are considered active ``SELECTOR_ACTIVATION_S`` after the
    later of ``StartLoggingTime`` and the last trail mutation. Reads only. The
    wait re-reads the trail with exponential backoff (``base_s`` doubling up to
    ``max_s``) so a change made while waiting restarts the count; if the moment
    cannot be reached inside ``timeout_s`` it fails with
    ``selector-activation-timeout`` instead of waiting indefinitely.
    """
    clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
    _require(type(timeout_s) is int and timeout_s > 0 and 0 < base_s <= max_s,
             "invalid-selector-wait")
    begun = clock()
    deadline = begun + dt.timedelta(seconds=timeout_s)
    delay = base_s
    for _ in range(timeout_s // max(1, base_s) + 2):
        now = clock()
        status = _json_doc(transport.get_trail_status(query, trail_name), 65536)
        _require(type(status) is dict and status.get("IsLogging") is True
                 and not status.get("LatestDeliveryError"), "trail-not-logging")
        latest = meter.exact_stamp(status.get("StartLoggingTime"))
        span = replace(query, start=_iso(now - dt.timedelta(seconds=TRAIL_MUTATIONS_LOOKBACK_S)),
                       end=_iso(now))
        window = (meter.exact_stamp(span.start), meter.exact_stamp(span.end))
        token, tokens = None, set()
        for _page in range(meter.MAX_EXPORT_PAGES):
            events, token = meter.parse_cloudtrail_page(
                _direct_json(transport.fetch_trail_events(span, token), MAX_PAGE_BYTES),
                source=TRAIL_SOURCE, region=query.region, window=window)
            for event in events:
                if event.get("ReadOnly") != "true":
                    latest = max(latest, meter.exact_stamp(event["EventTime"]))
            if token is None:
                break
            _require(token not in tokens, "repeated-next-token")
            tokens.add(token)
        else:
            raise meter.MeterError("unbounded-pagination")
        ready = latest + dt.timedelta(seconds=SELECTOR_ACTIVATION_S)
        if now >= ready:
            return {"selectors_active_since": _iso(ready), "last_change": _iso(latest),
                    "waited_s": (now - begun).total_seconds()}
        _require(ready <= deadline, "selector-activation-timeout")
        sleep(max(1.0, min(delay, (ready - now).total_seconds())))
        delay = min(delay * 2, max_s)
    raise meter.MeterError("selector-activation-timeout")


def _await_main(argv):
    parser = argparse.ArgumentParser(prog="host_agent_a12.py await-selectors")
    parser.add_argument("--account", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--trail-name", required=True)
    parser.add_argument("--timeout-s", type=int, default=1800)
    args = parser.parse_args(argv)
    try:
        stamp = _iso(dt.datetime.now(dt.timezone.utc))
        query = Query(args.account, args.region, stamp, stamp, 50)
        _require(TRAIL_NAME.fullmatch(args.trail_name), "invalid-instrument")
        executable = shutil.which("aws")
        _require(executable, "aws-cli-unavailable")
        from host_agent_operator_session import frozen_credentials
        with tempfile.TemporaryDirectory(prefix="bakata-a12-") as home:
            result = {"verdict": "PASS", **await_selector_activation(
                CliTransport(executable, home, frozen_credentials()), query, args.trail_name,
                timeout_s=args.timeout_s)}
    except meter.MeterError as error:
        result = {"verdict": "FAIL", "reason": str(error)}
    except Exception:
        result = {"verdict": "FAIL", "reason": "selector-wait-aborted"}
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["verdict"] == "PASS" else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["await-selectors"]:
        return _await_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--t-mask", required=True)
    parser.add_argument("--t-close", required=True)
    parser.add_argument("--page-size", type=int, default=50)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--instrument", type=Path, required=True)
    parser.add_argument("--agent-state", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        query = Query(args.account, args.region, args.t_mask, args.t_close, args.page_size)
        scope = Scope.parse(args.scope.read_bytes(), query)
        instrument = Instrument.parse(args.instrument.read_bytes(), query)
        agent_state = AgentState.parse(args.agent_state.read_bytes(), scope)
        executable = shutil.which("aws")
        _require(executable, "aws-cli-unavailable")
        from host_agent_operator_session import frozen_credentials
        with tempfile.TemporaryDirectory(prefix="bakata-a12-") as home:
            collector = Collector(CliTransport(executable, home, frozen_credentials()),
                                  query, scope, instrument, agent_state)
            proof = collector.prove_instrument()
            if proof.verdict != "PASS":
                # Blind or unproven instrument: stop before any measurement.
                result = {"verdict": "FAIL", "reason": proof.reason,
                          "instrument": proof.report}
            else:
                previous = collector.collect()
                for _ in range(4):
                    time.sleep(300)
                    current = collector.collect()
                    result = collector.compare(previous, current, proof)
                    if result.get("stable") is not False:
                        break
                    previous = current
    except meter.MeterError as error:
        # Reasons are fixed tokens (never event content): keep the precise one.
        result = {"verdict": "FAIL", "reason": str(error)}
    except Exception:
        result = {"verdict": "FAIL", "reason": "export-aborted"}
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
