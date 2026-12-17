"""Collect and compare two fresh, attributable CloudTrail exports for A12-6."""
import argparse
from dataclasses import asdict, dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time

import host_agent_ssm_meter as meter


SOURCES = meter.CLOUDTRAIL_SOURCES
MAX_PAGE_BYTES = 8 * 1024 * 1024
MANAGED_NODE = re.compile(r"mi-[a-z0-9]{1,64}")
NODE_IN_VALUE = re.compile(r"(?<![a-zA-Z0-9_-])mi-[a-z0-9]+(?![a-zA-Z0-9_-])")
SHA_LINE = re.compile(rb"[0-9a-f]{64}\n")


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
        return self.runner(
            [self.executable, service, operation, "--region", query.region,
             "--endpoint-url", f"https://{service}.{query.region}.{domain}",
             "--output", "json", "--no-cli-pager", *args],
            env=self.env, capture_output=True, stdin=subprocess.DEVNULL, timeout=45)

    def get_caller_identity(self, query):
        return self._call(query, "sts", "get-caller-identity")

    def fetch(self, query, source, token):
        return self._call(query, "cloudtrail", "lookup-events", "--no-paginate",
                          "--cli-input-json", json.dumps(query.parameters(source, token)))


@dataclass(frozen=True)
class Scope:
    sandbox_node: str
    agent_roles: tuple
    exclusions: tuple

    @classmethod
    def parse(cls, raw, query):
        row = meter._strict_loads(raw.decode("utf-8"))
        _require(type(row) is dict and set(row) == {
            "schema", "sandbox_node", "agent_roles", "excluded_nodes"}
            and row["schema"] == "bakata-a12-scope-v1", "invalid-scope")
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
        return cls(node, tuple(sorted(roles)), tuple(sorted(exclusions.items())))

    def classify(self, row, inner):
        actor = inner["userIdentity"]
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
        # Some SSM operations name nodes only in request parameters. Match
        # those for positive attribution, but require native resource links
        # before treating a row as an approved exclusion.
        normalized = meter.canonical_event(inner).decode("utf-8")
        mentioned = (set(NODE_IN_VALUE.findall(normalized))
                     | set(NODE_IN_VALUE.findall(meter.canonical_event(row.get("Resources", [])).decode("utf-8"))))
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
class Export:
    context: Context
    ordinal: int
    sources: tuple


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
        self.counts = {"attributable": 0, "excluded": 0, "unresolved": 0}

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
            category, exclusions = self.context.scope.classify(event, inner)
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


class Collector:
    """Formal verifier; evidence is valid only in the collecting process.

    The MAC binds the transport-verified context and the entire ordered
    chain, including terminal pagination and counts. Archive reports are
    evidence for review, never inputs which this comparator can trust.
    """
    def __init__(self, transport, query, scope):
        self._transport, self._query, self._scope = transport, query, scope
        self.__key = secrets.token_bytes(32)
        self._ordinal = 0

    def __seal(self, pages, ordinal, line, counts):
        raw = meter.canonical_event({
            "context": asdict(pages.context), "source": pages.source,
            "ordinal": ordinal, "pages": len(pages.items), "chain": pages.chain,
            "terminated": pages.terminated, "fingerprint": line.decode("ascii"),
            "counts": counts})
        return hmac.new(self.__key, raw, hashlib.sha256).hexdigest()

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
            return Export(context, ordinal, tuple(sources))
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
        return verified

    def compare(self, first, second):
        """Verify both sources of both exports before deciding A12-6."""
        try:
            before, after = self._verify(first), self._verify(second)
            _require(first.context == second.context
                     and type(first.ordinal) is int and type(second.ordinal) is int
                     and second.ordinal == first.ordinal + 1 == self._ordinal,
                     "exports-not-consecutive-with-same-context")
        except Exception:
            return {"verdict": "FAIL", "reason": "unverified-export-provenance"}
        stable = all(a.canonical() == b.canonical() for a, b in zip(before, after))
        zero = all(not (pages.counts["attributable"] or pages.counts["unresolved"])
                   for pages in after)
        return {"verdict": "PASS" if stable and zero else "FAIL", "stable": stable,
                "context": asdict(second.context),
                "exports": [self._report(first, before), self._report(second, after)]}

    @staticmethod
    def _report(export, pages_by_source):
        return {"ordinal": export.ordinal, "sources": {
            source.name: {
                "fingerprint": source.fingerprint.decode("ascii"),
                "counts": dict(source.counts), "terminated": source.terminated,
                "chain_sha256": [page.chain_sha256 for page in source.pages],
                "page_sha256": [_sha(page.raw) for page in source.pages],
                "events": [{key: row[key] for key in ("EventId", "EventName", "EventTime")}
                           for row in pages.events],
                "classifications": pages.classifications,
            } for source, pages in zip(export.sources, pages_by_source)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--t-mask", required=True)
    parser.add_argument("--t-close", required=True)
    parser.add_argument("--page-size", type=int, default=50)
    parser.add_argument("--scope", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        query = Query(args.account, args.region, args.t_mask, args.t_close, args.page_size)
        scope = Scope.parse(args.scope.read_bytes(), query)
        executable = shutil.which("aws")
        _require(executable, "aws-cli-unavailable")
        from host_agent_operator_session import frozen_credentials
        with tempfile.TemporaryDirectory(prefix="bakata-a12-") as home:
            collector = Collector(CliTransport(executable, home, frozen_credentials()), query, scope)
            previous = collector.collect()
            for _ in range(4):
                time.sleep(300)
                current = collector.collect()
                result = collector.compare(previous, current)
                if result.get("stable") is not False:
                    break
                previous = current
    except Exception:
        result = {"verdict": "FAIL", "reason": "export-aborted"}
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
