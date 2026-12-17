"""Apply the six reviewed Denies once, with a private Linux evidence dossier."""
import argparse
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

import host_agent_bucket_guards as guards
from host_agent_cli import _pinned_sdk_config, _verify_kwarg
from host_agent_operator_session import boto_session, frozen_credentials
import host_agent_policy_custody as custody
from host_agent_runtime import ClockGuard
from host_agent_slot import REGION


VERIFIED, INVALID_INPUT, STOPPED, UNKNOWN = 0, 2, 3, 4
STATES = {VERIFIED: "VERIFICADO", INVALID_INPUT: "ENTRADA_INVÁLIDA",
          STOPPED: "STOP_SIN_PUT", UNKNOWN: "DESCONOCIDO"}
TARGET = {"bucket": guards.BUCKET, "account": guards.ACCOUNT, "region": REGION}
BASE = "/var/lib/bakata/host-agent-policy-operator"
GUARDS_FILE = "infra/iam/bakata-host-agent-bucket-guards.approved.json"
CHECKOUT = Path(__file__).resolve().parents[2]
HEX = re.compile(r"[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{40}")
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.,@+=:/-]{0,255}")
ATTEMPT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")
UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)",
                 re.ASCII)
MARGIN = dt.timedelta(seconds=35)  # 2 x (5 s connect + 10 s read) + 5 s
MAX_FILE = 65536
ATTESTATION_SCHEMA = "bakata-bucket-policy-freeze-v1"
FREEZE_FIELDS = {
    "schema", *TARGET, "owner", "writer_arn", "ticket", "attempt", "reviewed_sha",
    "window_start_utc", "window_end_utc", "freeze_iac_confirmed",
    "freeze_other_writers_confirmed", "freeze_record"}
BEGIN_SCHEMA = "bakata-bucket-policy-attempt-v1"
INTENT_SCHEMA = "bakata-bucket-policy-intention-v1"
RESULT_SCHEMA = "bakata-bucket-policy-result-v1"
DOCUMENTS = ("attestation", "before", "before-reread", "merged", "readback")
EXCHANGES = ("before", "before-reread", "put", "readback")
ARTIFACTS = ({name + suffix for name in DOCUMENTS for suffix in (".json", ".sha256")}
             | {name + ".http.json" for name in EXCHANGES}
             | {"begin.json", "writer.json", "intention.json"})
DESTINATIONS = ARTIFACTS | {"result.json", "closed.sha256"}


class Stop(ValueError):
    """Reason evaluated before transport; may be recorded as a certified STOP."""


class Expired(ValueError):
    pass


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def stamp(value):
    if type(value) is not str or not UTC.fullmatch(value):
        raise ValueError("invalid-utc")
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def json_bytes(doc):
    return (json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def document(raw):
    doc = guards.strict_json_loads(raw.decode("utf-8"))
    if type(doc) is not dict:
        raise ValueError("expected-json-object")
    return doc


def hash_line(value):
    return (value + "\n").encode("ascii")


@dataclass(frozen=True)
class Request:
    reviewed_sha: str
    attempt: str
    owner: str
    ticket: str
    attestation: str
    attestation_sha256: str

    def check(self):
        for value, pattern in ((self.reviewed_sha, SHA), (self.attempt, ATTEMPT),
                               (self.owner, TOKEN), (self.ticket, TOKEN),
                               (self.attestation_sha256, HEX)):
            if type(value) is not str or not pattern.fullmatch(value):
                raise ValueError("invalid-attempt-pins")

    def binding(self):
        return dict(TARGET, reviewed_sha=self.reviewed_sha, attempt=self.attempt,
                    owner=self.owner, ticket=self.ticket,
                    attestation_sha256=self.attestation_sha256)


@dataclass(frozen=True)
class Provisioning:
    parent: str = BASE + "/attempts"
    attestations: str = BASE + "/attestations"


def reviewed_guards(sha):
    # No path or Git configuration supplied by the caller. The checkout
    # must be the reviewed revision and its operator code/data unmodified.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(*args):
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(CHECKOUT), *args],
            env=env, check=True, capture_output=True, timeout=10).stdout

    if git("rev-parse", "--verify", "HEAD") != hash_line(sha):
        raise ValueError("checkout-not-reviewed-sha")
    if git("status", "--porcelain", "--untracked-files=all", "--",
           "infra/host-agent", GUARDS_FILE):
        raise ValueError("checkout-not-clean")
    raw = git("cat-file", "blob", f"{sha}:{GUARDS_FILE}")
    if raw != (CHECKOUT / GUARDS_FILE).read_bytes():
        raise ValueError("guards-not-reviewed-bytes")
    return document(raw)


def _writer_arn(value):
    pattern = (r"arn:aws:(?:iam::" + TARGET["account"]
               + r":(?:root|user/(?:[A-Za-z0-9_+=,.@-]+/)*[A-Za-z0-9_+=,.@-]+)"
               + r"|sts::" + TARGET["account"]
               + r":(?:assumed-role/[A-Za-z0-9_+=,.@-]{1,64}/[A-Za-z0-9_+=,.@-]{2,64}"
               + r"|federated-user/[A-Za-z0-9_+=,.@-]{2,64}))")
    return type(value) is str and bool(re.fullmatch(pattern, value))


def attestation(raw, request):
    if digest(raw) != request.attestation_sha256:
        raise ValueError("attestation-pin-mismatch")
    row = document(raw)
    pins = request.binding()
    del pins["attestation_sha256"]
    if (set(row) != FREEZE_FIELDS or row["schema"] != ATTESTATION_SCHEMA
            or any(row[key] != value for key, value in pins.items())
            or row["freeze_iac_confirmed"] is not True
            or row["freeze_other_writers_confirmed"] is not True
            or not _writer_arn(row["writer_arn"])
            or type(row["freeze_record"]) is not str
            or not TOKEN.fullmatch(row["freeze_record"])):
        raise ValueError("invalid-freeze-attestation")
    beginning, end = stamp(row["window_start_utc"]), stamp(row["window_end_utc"])
    if beginning >= end:
        raise ValueError("invalid-freeze-window")
    return row, beginning, end


@dataclass(frozen=True)
class Exchange:
    status: int | None = None
    request_id: str | None = None
    sends: int = 0
    body_sha256: str | None = None
    success: bool = False
    lost_ack: bool = False
    policy: bytes | None = None

    def record(self, at):
        return {"status": self.status, "request_id": self.request_id,
                "sends": self.sends, "body_sha256": self.body_sha256,
                "success": self.success, "lost_ack": self.lost_ack,
                "at": at.isoformat()}


class BucketTransport:
    """Guard the actual SDK HTTP send, including sends attempted by retry hooks."""

    def __init__(self, session, *, intercept=None):
        config = _pinned_sdk_config()
        self.sts = session.client(
            "sts", region_name=REGION, endpoint_url=f"https://sts.{REGION}.amazonaws.com",
            config=config, **_verify_kwarg())
        from botocore.config import Config
        self.s3 = session.client(
            "s3", region_name=REGION, endpoint_url=f"https://s3.{REGION}.amazonaws.com",
            config=config.merge(Config(signature_version="s3v4", s3={
                "addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"})),
            **_verify_kwarg())
        wire = self.s3._endpoint.http_session
        self.send = wire.send if intercept is None else intercept
        wire.send = self._send
        self.args = {"Bucket": TARGET["bucket"], "ExpectedBucketOwner": TARGET["account"]}
        self.put_started = False
        self._method = None

    def caller(self):
        result = self.sts.get_caller_identity()
        meta = result["ResponseMetadata"]
        if meta["HTTPStatusCode"] != 200:
            raise ValueError("caller-identity-unavailable")
        return {"account": result["Account"], "arn": result["Arn"],
                "user_id": result["UserId"], "request_id": meta["RequestId"]}

    def _begin(self, method, body=None):
        self._method, self._body = method, body
        self._status = self._request_id = self._body_sha256 = None
        self._sends = 0
        self._lost_ack = False

    def _send(self, request):
        from botocore.exceptions import ReadTimeoutError

        url = urlsplit(request.url)
        host = f"{TARGET['bucket']}.s3.{REGION}.amazonaws.com"
        owner = request.headers.get("x-amz-expected-bucket-owner")
        if (self._sends or request.method != self._method
                or (url.scheme, url.netloc, url.path, url.query, url.fragment)
                != ("https", host, "/", "policy", "")
                or owner != TARGET["account"].encode("ascii")
                or (self._body is not None and request.body != self._body)):
            raise ValueError("unexpected-policy-http-request")
        self._sends += 1
        if self._body is not None:
            self._body_sha256 = digest(request.body)
        try:
            response = self.send(request)
        except ReadTimeoutError:
            # The HTTP sender entered its response read. A connect or
            # generic connection failure cannot prove loss at that point.
            self._lost_ack = True
            raise
        self._status = response.status_code
        self._request_id = _safe_token(response.headers.get("x-amz-request-id"))
        if not 200 <= self._status < 300:
            # Do not hand an explicit redirect/error to the S3 redirector.
            # The status was observed even if its body cannot be parsed.
            raise ValueError("explicit-policy-http-error")
        return response

    def _finish(self, response, policy=None):
        success = (type(self._status) is int and 200 <= self._status < 300
                   and type(response) is dict
                   and response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                   == self._status)
        return Exchange(self._status, self._request_id, self._sends, self._body_sha256,
                        success, self._lost_ack, policy)

    def get(self):
        self._begin("GET")
        try:
            response = self.s3.get_bucket_policy(**self.args)
            policy = response.get("Policy")
            raw = policy.encode("utf-8") if type(policy) is str else None
        except Exception:
            return self._finish(None)
        return self._finish(response, raw)

    def prepare_put(self, raw):
        args = dict(self.args, Policy=raw.decode("utf-8"))
        sdk_put = self.s3.put_bucket_policy

        def dispatch(freeze):
            if self.put_started:
                raise ValueError("policy-put-already-dispatched")
            self.put_started = True
            self._begin("PUT", raw)
            freeze()
            try:
                response = sdk_put(**args)
            except Exception:
                response = None
            return self._finish(response)
        return dispatch


def _safe_token(value):
    return value if type(value) is str and TOKEN.fullmatch(value) else None


def _writer(row, expected):
    if (type(row) is not dict or set(row) != {"account", "arn", "user_id", "request_id"}
            or row["account"] != TARGET["account"] or row["arn"] != expected
            or not _safe_token(row["user_id"]) or not _safe_token(row["request_id"])):
        raise Stop("writer-identity-mismatch")
    principal = row["user_id"]
    if ":assumed-role/" in expected:
        pattern = r"AROA[A-Z0-9]{17}:" + re.escape(expected.rsplit("/", 1)[-1])
    elif ":federated-user/" in expected:
        pattern = TARGET["account"] + ":" + re.escape(expected.rsplit("/", 1)[-1])
    elif expected.endswith(":root"):
        pattern = TARGET["account"]
    else:
        pattern = r"AIDA[A-Z0-9]{17}"
    if not re.fullmatch(pattern, principal):
        raise Stop("writer-principal-mismatch")
    return row


class Dossier:
    def __init__(self, directory, *, fresh):
        self.directory = directory
        self.files = {}
        self.pins = {}
        if fresh and os.listdir(directory.fd):
            raise custody.CustodyError("nonempty-new-dossier")
        if not fresh and set(os.listdir(directory.fd)) != DESTINATIONS:
            raise custody.CustodyError("incomplete-dossier")
        for name in sorted(DESTINATIONS):
            self.files[name] = custody.File(directory, name, reserve=fresh,
                                            readonly=not fresh)
        if fresh:
            self.sync()

    def read(self, name):
        return self.files[name].read(MAX_FILE)

    def write(self, name, raw):
        self.files[name].write_once(raw)
        self.pins[name] = digest(raw)

    def write_json(self, name, row):
        self.write(name, json_bytes(row))

    def snapshot(self, name, raw):
        self.write(name + ".json", raw)
        self.write(name + ".sha256", hash_line(digest(raw)))

    def pinned(self, name, expected):
        raw = self.read(name + ".json")
        if digest(raw) != expected or self.read(name + ".sha256") != hash_line(expected):
            raise custody.CustodyError("snapshot-pin-mismatch")
        return raw

    def check(self, expected):
        self.directory.check(private=True)
        if set(os.listdir(self.directory.fd)) != DESTINATIONS:
            raise custody.CustodyError("changed-dossier-entries")
        for name in self.files:
            raw = self.read(name)
            if name in expected:
                if digest(raw) != expected[name]:
                    raise custody.CustodyError("changed-dossier-content")
            elif raw:
                raise custody.CustodyError("unexpected-dossier-content")

    def sync(self):
        for file in self.files.values():
            file.sync()
        self.directory.sync()
        self.directory.parent.sync()

    def close(self, begin, code, reason, now, *, freeze, ack=None):
        self.check(self.pins)
        row = {"schema": RESULT_SCHEMA, "begin_sha256": digest(json_bytes(begin)), "code": code,
               "reason": reason, "ack": ack, "at": now.isoformat(),
               "artifacts": dict(self.pins)}
        self.write_json("result.json", row)
        freeze()
        self.write("closed.sha256", hash_line(self.pins["result.json"]))
        self.check(self.pins)
        self.sync()


def _good_get(record):
    return (type(record["status"]) is int and 200 <= record["status"] < 300
            and type(record["sends"]) is int and record["sends"] == 1
            and record["success"] is True and record["lost_ack"] is False
            and record["body_sha256"] is None and _safe_token(record["request_id"]) is not None)


def _ack(record, put_sha):
    if (type(record["sends"]) is not int or record["sends"] != 1
            or record["body_sha256"] != put_sha):
        return None
    status = record["status"]
    if (type(status) is int and 200 <= status < 300 and record["success"] is True
            and record["lost_ack"] is False and _safe_token(record["request_id"]) is not None):
        return "normal"
    if (status is None and record["request_id"] is None
            and record["lost_ack"] is True and record["success"] is False):
        return "ack-perdido"
    return None


def _intention(begin, put_sha, at):
    return {"schema": INTENT_SCHEMA, "binding": begin["binding"],
            "put_sha256": put_sha, "at": at}


def _historic(dossier, request, approved):
    """No transport, no clock test against today's time and no continuation."""
    raw = dossier.read("result.json")
    seal = dossier.read("closed.sha256")
    if not raw or seal != hash_line(digest(raw)):
        return UNKNOWN, "cierre-no-acreditado", None
    result = document(raw)
    if (set(result) != {"schema", "begin_sha256", "code", "reason", "ack", "at", "artifacts"}
            or result["schema"] != RESULT_SCHEMA):
        raise ValueError("invalid-historic-result")
    pins = result["artifacts"]
    if type(pins) is not dict or not set(pins) <= ARTIFACTS:
        raise ValueError("invalid-historic-artifacts")
    dossier.check(dict(pins, **{"result.json": digest(raw), "closed.sha256": digest(seal)}))
    begin_raw = dossier.read("begin.json")
    begin = document(begin_raw)
    source_raw = dossier.pinned("attestation", request.attestation_sha256)
    freeze, start, end = attestation(source_raw, request)
    if (digest(begin_raw) != result["begin_sha256"] or begin["schema"] != BEGIN_SCHEMA
            or begin["binding"] != request.binding()
            or begin["attestation_path"] != request.attestation or begin["uid"] != os.geteuid()
            or begin["dossier"] != list(dossier.directory.identity)
            or begin["parent"] != list(dossier.directory.parent.identity)
            or begin["reservations"] != {name: list(file.identity)
                                         for name, file in dossier.files.items()}):
        raise ValueError("invalid-historic-binding")
    opened, closed = stamp(begin["at"]), stamp(result["at"])
    if not start <= opened <= closed < end:
        raise ValueError("invalid-historic-window")
    if (type(result["code"]) is int and result["code"] == STOPPED
            and result["ack"] is None
            and not ({"intention.json", "put.http.json", "readback.http.json",
                      "readback.json", "readback.sha256"} & pins.keys())):
        dossier.sync()
        return STOPPED, "stop-historico-acreditado", None
    if type(result["code"]) is not int or result["code"] != VERIFIED or pins.keys() != ARTIFACTS:
        return UNKNOWN, "cierre-no-acreditado", None
    writer = document(dossier.read("writer.json"))
    _writer(writer["identity"], freeze["writer_arn"])
    before, reread, merged, readback = [
        dossier.pinned(name, pins[name + ".json"]) for name in DOCUMENTS[1:]]
    before_doc, merged_doc = document(before), document(merged)
    if before != reread or not guards.documents_identical(before_doc, document(reread)):
        raise ValueError("invalid-historic-reread")
    guards.validate_merged(before_doc, approved, merged_doc)
    guards.verify_readback(merged_doc, document(readback))
    intent = document(dossier.read("intention.json"))
    put_sha = digest(merged)
    if intent != _intention(begin, put_sha, intent["at"]):
        raise ValueError("invalid-historic-intention")
    exchanges = {name: document(dossier.read(name + ".http.json")) for name in EXCHANGES}
    timeline = [opened, stamp(writer["at"]), stamp(exchanges["before"]["at"]),
                stamp(exchanges["before-reread"]["at"]), stamp(intent["at"]),
                stamp(exchanges["put"]["at"]), stamp(exchanges["readback"]["at"]), closed]
    ack = _ack(exchanges["put"], put_sha)
    if (timeline != sorted(timeline) or ack is None or ack != result["ack"]
            or not all(_good_get(exchanges[name]) for name in EXCHANGES if name != "put")):
        raise ValueError("invalid-historic-transport")
    dossier.sync()
    return VERIFIED, "readback-historico-acreditado", ack


class Apply:
    def __init__(self, request, provision, transport_factory, now, load_guards, *,
                 monotonic=time.monotonic):
        self.request = request
        self.provision = provision
        self.transport_factory = transport_factory
        self.now = now
        self.clock = ClockGuard(now, monotonic)
        self.load_guards = load_guards
        self.dossier = None

    def _window(self, margin=dt.timedelta(0)):
        at = self.clock.check()
        if not self.window[0] <= at or at + margin >= self.window[1]:
            raise Expired("freeze-window-expired-or-insufficient")
        return at

    def _anchors(self):
        for chain in self.chains:
            for directory in chain[:-1]:
                directory.check()
            chain[-1].check(private=True)
        self.lock.check()
        if self.source.read(MAX_FILE) != self.source_raw:
            raise custody.CustodyError("changed-attestation-origin")

    def _freeze(self, margin=dt.timedelta(0)):
        self._anchors()
        self.dossier.check(self.dossier.pins)
        if self.dossier.pinned("attestation", self.request.attestation_sha256) != self.source_raw:
            raise custody.CustodyError("changed-attestation-copy")
        return self._window(margin)

    def _exchange(self, transport, name):
        response = transport.get()
        record = response.record(self.now())
        self.dossier.write_json(name + ".http.json", record)
        raw = response.policy
        if type(raw) is bytes and raw and len(raw) <= MAX_FILE:
            self.dossier.snapshot(name, raw)
        if not _good_get(record) or type(raw) is not bytes or not raw.strip() or len(raw) > MAX_FILE:
            raise Stop("policy-get-unverified")
        return raw

    def _fresh(self):
        dossier = self.dossier
        dossier.write_json("begin.json", self.begin)
        dossier.snapshot("attestation", self.source_raw)
        self._freeze()
        try:
            try:
                transport = self.transport_factory()
                writer = _writer(transport.caller(), self.freeze["writer_arn"])
            except Exception:
                raise Stop("writer-not-accredited") from None
            dossier.write_json("writer.json", {"identity": writer, "at": self.now().isoformat()})
            self._freeze()
            before = self._exchange(transport, "before")
            try:
                before_doc = document(before)
                merged = json_bytes(guards.merge_guards(before_doc, self.approved))
            except (ValueError, RecursionError):
                raise Stop("before-or-merge-invalid") from None
            dossier.snapshot("merged", merged)
            reread = self._exchange(transport, "before-reread")
            if reread != before or not guards.documents_identical(before_doc, document(reread)):
                raise Stop("before-reread-drift")
            dossier.pinned("before", digest(before))
            dossier.pinned("before-reread", digest(before))
            b_put = dossier.pinned("merged", digest(merged))
            put_sha = digest(b_put)
            put_doc = document(b_put)
            guards.validate_merged(before_doc, self.approved, put_doc)
            dispatch = transport.prepare_put(b_put)
            dossier.write_json("intention.json", _intention(
                self.begin, put_sha, self.now().isoformat()))
        except Stop as exc:
            closed = self._freeze()
            dossier.close(self.begin, STOPPED, str(exc), closed, freeze=self._freeze)
            return STOPPED, str(exc), None

        # The adapter calls this freeze as its last control before entering
        # the SDK. All bytes, destinations and the intention precede it.
        put = dispatch(lambda: self._freeze(MARGIN))
        put_record = put.record(self.now())
        dossier.write_json("put.http.json", put_record)
        ack = _ack(put_record, put_sha)
        try:
            readback = self._exchange(transport, "readback")
            accredited = dossier.pinned("readback", digest(readback))
            guards.verify_readback(put_doc, document(accredited))
        except (Stop, ValueError, RecursionError):
            ack = None
        closed = self._freeze()
        code, reason = ((VERIFIED, "readback-acreditado") if ack
                        else (UNKNOWN, "put-o-readback-no-acreditado"))
        dossier.close(self.begin, code, reason, closed, freeze=self._freeze, ack=ack)
        return code, reason, ack

    def run(self):
        if not sys.platform.startswith("linux"):
            return INVALID_INPUT, "plataforma-requiere-linux", None
        new = False
        existing = False
        try:
            self.request.check()
            parts = custody.path_parts(self.request.attestation)
            if "/" + "/".join(parts[:-1]) != self.provision.attestations:
                raise ValueError("attestation-outside-provisioning")
            self.approved = self.load_guards(self.request.reviewed_sha)
            guards.validate_guards(self.approved)
            with custody.resources() as resources:
                parent_chain = custody.anchor(resources, self.provision.parent)
                parent = parent_chain[-1]
                self.lock = custody.exclusive(parent, "policy.lock")
                try:
                    parent.stat(self.request.attempt)
                except FileNotFoundError:
                    pass
                else:
                    existing = True
                    directory = custody.Directory(resources, self.request.attempt, parent)
                    directory.check(private=True)
                    for ancestor in parent_chain:
                        ancestor.check(private=ancestor is parent)
                    self.lock.check()
                    return _historic(Dossier(directory, fresh=False), self.request, self.approved)
                source_chain = custody.anchor(resources, self.provision.attestations)
                self.chains = (parent_chain, source_chain)
                self.source = custody.File(source_chain[-1], parts[-1], readonly=True)
                self.source_raw = self.source.read(MAX_FILE)
                self.freeze, *self.window = attestation(self.source_raw, self.request)
                self._anchors()
                opened = self._window()
                try:
                    os.mkdir(self.request.attempt, 0o700, dir_fd=parent.fd)
                except FileExistsError:
                    existing = True
                    raise
                new = True
                directory = custody.Directory(resources, self.request.attempt, parent)
                directory.check(private=True)
                self.dossier = Dossier(directory, fresh=True)
                self.begin = {"schema": BEGIN_SCHEMA, "binding": self.request.binding(),
                              "dossier": list(directory.identity),
                              "source": list(self.source.identity),
                              "attestation_path": self.request.attestation,
                              "uid": os.geteuid(),
                              "parent": list(parent.identity),
                              "reservations": {name: list(file.identity)
                                               for name, file in self.dossier.files.items()},
                              "at": opened.isoformat()}
                return self._fresh()
        except Exception as exc:
            # Never echo transport errors, policy contents, paths or credentials.
            code = UNKNOWN if new or existing else INVALID_INPUT
            if isinstance(exc, Expired):
                reason = "ventana-no-acreditada"
            else:
                reason = "custodia-o-evidencia-no-acreditada"
            return code, reason, None


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        raise ValueError("invalid-invocation")


def main(argv=None):
    parser = _ArgumentParser(description=__doc__, allow_abbrev=False, add_help=False)
    command = parser.add_subparsers(dest="command", required=True).add_parser(
        "apply", allow_abbrev=False, add_help=False)
    for name in ("reviewed-sha", "attempt", "owner", "ticket", "attestation",
                 "attestation-sha256"):
        command.add_argument("--" + name, required=True)
    try:
        args = vars(parser.parse_args(argv))
        del args["command"]
    except ValueError:
        code, reason, ack = INVALID_INPUT, "invocacion-invalida", None
    else:
        request = Request(**args)
        code, reason, ack = Apply(
            request, Provisioning(),
            lambda: BucketTransport(boto_session(frozen_credentials())),
            utcnow, reviewed_guards).run()
    print(json.dumps({"state": STATES[code], "reason": reason, "ack": ack},
                     ensure_ascii=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
