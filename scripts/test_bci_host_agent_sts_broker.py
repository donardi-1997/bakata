"""Offline tests for the root host-local Host Agent STS broker and client.

Covers the interim design decisions D-1..D-18 (pending Sol MAX) and the
AC-00..AC-32 offline matrix: exact per-operation AssumeRole capture,
peer-credential authorization, policy cheap/negative validation, slot
re-read pins, anti-replay/single-flight, no fallback/ambiguous env
rejection, custody 0600 single-descriptor sidecar v2, audit without
secrets, limits and POSIX/WSL real-UID evidence where the platform
provides it. No AWS call, no real credential and no unit is installed.
"""
import base64
import contextlib
import copy
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "infra/host-agent"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(AGENT_DIR))

import host_agent_broker_client as client  # noqa: E402
import host_agent_claim as claim_mod  # noqa: E402
import host_agent_credentials as creds  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_iam as iam  # noqa: E402
import host_agent_identity as identity  # noqa: E402
import host_agent_observe as observe_mod  # noqa: E402
import host_agent_poll_signal as poll_signal_mod  # noqa: E402
import host_agent_receipt as receipt_mod  # noqa: E402
import host_agent_runtime as runtime_mod  # noqa: E402
import host_agent_session_policy as sp  # noqa: E402
import host_agent_slot as slot  # noqa: E402
import host_agent_state as state_mod  # noqa: E402
import host_agent_sts_broker as broker_mod  # noqa: E402
import host_agent_target as host_target  # noqa: E402
from test_bci_host_agent_ed25519 import owner_fixture_registry, signed_approval  # noqa: E402

HOST = iam.HOST_ID
NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
OP_A = "a" * 64
OP_B = "b" * 64
OP_C = "c" * 64
NONCE = "d" * 64
APPROVAL_SHA = "e" * 64
DIGEST = "3" * 64
OTHER_DIGEST = "4" * 64
ETAG = '"' + "f" * 32 + '"'
SECRET_SENTINEL = "BROKER-SECRET-SENTINEL-OFFLINE"
TOKEN_SENTINEL = "BROKER-TOKEN-SENTINEL-OFFLINE"
BASE_SECRET_SENTINEL = "BASE-SECRET-SENTINEL-OFFLINE"
BASE_TOKEN_SENTINEL = "BASE-TOKEN-SENTINEL-OFFLINE"
APPROVAL_VERSION = "approval-version-1"
SLOT_VERSION = "slot-version-1"
MAX_WINDOW = dt.timedelta(minutes=15)
RESOLVED_TRUST_ANCHOR_ARN = (
    "arn:aws:rolesanywhere:us-east-1:765761474007:trust-anchor/"
    "00000000-0000-4000-8000-000000000001")
RESOLVED_PROFILE_ARN = (
    "arn:aws:rolesanywhere:us-east-1:765761474007:profile/"
    "00000000-0000-4000-8000-000000000002")


def observe_operation(operation_id=OP_A, *, profile="host-health",
                      sequence=1, epoch=1, not_before=None,
                      claim_before=None):
    not_before = not_before or NOW
    claim_before = claim_before or not_before + MAX_WINDOW
    params = {"profile": profile}
    return {
        "schema": envelope.SCHEMA,
        "operation_id": operation_id,
        "nonce": NONCE,
        "host_id": HOST,
        "host_epoch": epoch,
        "sequence": sequence,
        "type": "observe",
        "parameters": params,
        "parameters_sha256": hashlib.sha256(
            envelope.canonical(params)).hexdigest(),
        "not_before": not_before.isoformat(),
        "claim_before": claim_before.isoformat(),
        "approval": {"version_id": APPROVAL_VERSION,
                     "sha256": APPROVAL_SHA},
    }


def stage_operation(operation_id=OP_A, *, digest=DIGEST, sequence=1,
                    epoch=1, not_before=None, claim_before=None):
    not_before = not_before or NOW
    claim_before = claim_before or not_before + MAX_WINDOW
    params = {
        "sha": "1" * 40,
        "ci_run_id": 101, "ci_run_attempt": 1,
        "bpr_run_id": 202, "bpr_run_attempt": 2, "bpr_artifact_id": 303,
        "bpr_artifact_digest": "2" * 64,
        "composite_digest": digest, "composite_version": "version-0001",
        "composite_bytes": 1024,
        "manifest_digest": "5" * 64,
        "migration_policy_digest": "6" * 64,
        "executor_package_digest": "7" * 64,
        "correlation_id": "8" * 64, "operation_id": operation_id,
    }
    row = observe_operation(operation_id, sequence=sequence, epoch=epoch,
                            not_before=not_before, claim_before=claim_before)
    row["type"] = "release.stage"
    row["parameters"] = params
    row["parameters_sha256"] = hashlib.sha256(
        envelope.canonical(params)).hexdigest()
    return row


class TestClock:
    def __init__(self, start=NOW):
        self.current = start
        self.start = start

    def now(self):
        return self.current

    def mono(self):
        return (self.current - self.start).total_seconds()

    def advance(self, seconds):
        self.current += dt.timedelta(seconds=seconds)


class _Body:
    def __init__(self, raw):
        self.data = raw
        self.pos = 0

    def read(self, size=-1):
        if size is None or size < 0:
            chunk = self.data[self.pos:]
            self.pos = len(self.data)
            return chunk
        chunk = self.data[self.pos:self.pos + size]
        self.pos += len(chunk)
        return chunk

    def close(self):
        pass


class FakeSlotS3:
    def __init__(self):
        self.raw = None
        self.version_id = SLOT_VERSION
        self.etag = ETAG
        self.get_calls = []
        self.error = None
        self.extra = {}

    def set_slot(self, raw):
        self.raw = raw

    def get_object(self, **kwargs):
        self.get_calls.append(dict(kwargs))
        if self.error is not None:
            raise self.error
        raw = self.raw
        if raw is None:
            raise RuntimeError("missing-slot")
        obj = {
            "Body": _Body(raw),
            "ContentLength": len(raw),
            "ContentType": "application/json",
            "ServerSideEncryption": "AES256",
            "ChecksumSHA256": envelope.checksum(raw),
            "VersionId": self.version_id,
            "ETag": self.etag,
            "DeleteMarker": False,
        }
        obj.update(self.extra)
        return obj


class FakeClientError(Exception):
    def __init__(self, status, code, request_id="req-error-1"):
        super().__init__(code)
        self.response = {
            "Error": {"Code": code},
            "ResponseMetadata": {"HTTPStatusCode": status,
                                 "RequestId": request_id},
        }


class FakeSTS:
    def __init__(self, clock):
        self.clock = clock
        self.calls = []
        self.behavior = "ok"
        self.ttl_seconds = 900
        self.access_key_id = "ASIA-BROKER-SESSION-KEY"
        self.secret_access_key = SECRET_SENTINEL
        self.session_token = TOKEN_SENTINEL
        self.assume_role_delay = 0.0

    def assume_role(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if self.assume_role_delay:
            time.sleep(self.assume_role_delay)
        if self.behavior == "timeout":
            raise TimeoutError("offline-timeout")
        if self.behavior == "403":
            raise FakeClientError(403, "AccessDenied", "req-403")
        if self.behavior == "400":
            raise FakeClientError(400, "ValidationError", "req-400")
        if self.behavior == "429":
            raise FakeClientError(429, "Throttling", "req-429")
        if self.behavior == "500":
            raise FakeClientError(500, "InternalFailure", "req-500")
        if self.behavior == "missing_creds":
            return {"ResponseMetadata": {"RequestId": "req-missing"}}
        if self.behavior == "bad_expiry":
            expiry = self.clock.now() + dt.timedelta(seconds=906)
        elif self.behavior == "short_expiry":
            expiry = self.clock.now() + dt.timedelta(seconds=120)
        elif self.behavior == "past_expiry":
            expiry = self.clock.now() - dt.timedelta(seconds=1)
        else:
            expiry = self.clock.now() + dt.timedelta(
                seconds=self.ttl_seconds)
        response = {
            "Credentials": {
                "AccessKeyId": self.access_key_id,
                "SecretAccessKey": self.secret_access_key,
                "SessionToken": self.session_token,
                "Expiration": expiry,
            },
            "ResponseMetadata": {"RequestId": "req-ok-1"},
        }
        if self.behavior == "wrong_arn":
            response["AssumedRoleUser"] = {
                "Arn": "arn:aws:sts::765761474007:assumed-role/Other/other"}
        elif self.behavior == "valid_arn":
            role_name = kwargs["RoleArn"].rsplit("/", 1)[-1]
            response["AssumedRoleUser"] = {
                "Arn": "arn:aws:sts::765761474007:assumed-role/{}/{}".format(
                    role_name, kwargs["RoleSessionName"])}
        elif self.behavior == "newline_secret":
            response["Credentials"]["SecretAccessKey"] = "bad\nvalue"
        return response


@contextlib.contextmanager
def clean_env(**extra):
    env = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if upper.startswith("AWS_") or upper in (
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE",
                "BOTO_DATA_PATH"):
            continue
        env[name] = value
    env["AWS_EC2_METADATA_DISABLED"] = "true"
    env["AWS_CONFIG_FILE"] = os.devnull
    env["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
    for name, value in extra.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    with patch.dict(os.environ, env, clear=True):
        yield


def choose_identities():
    if os.name == "posix":
        if os.geteuid() == 0:
            import pwd
            try:
                poller = pwd.getpwnam("bakata-poller")
                executor = pwd.getpwnam("bakata-executor")
                if (poller.pw_uid > 0 and executor.pw_uid > 0
                        and poller.pw_uid != executor.pw_uid
                        and poller.pw_gid > 0 and executor.pw_gid > 0
                        and poller.pw_gid != executor.pw_gid):
                    return {"poller": (poller.pw_uid, poller.pw_gid),
                            "executor": (executor.pw_uid, executor.pw_gid),
                            "stage": (0, 0)}
            except KeyError:
                pass
            return {"poller": (990, 990), "executor": (991, 991),
                    "stage": (0, 0)}
        uid, gid = os.geteuid(), os.getegid()
        return {"poller": (uid, gid),
                "executor": (uid + 4000, gid + 4000),
                "stage": (0, 0)}
    return {"poller": (1001, 1001), "executor": (1002, 1002),
            "stage": (0, 0)}


def _write(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes)
                     else data.encode("utf-8"))
    os.chmod(path, mode)


class Harness:
    def __init__(self, test, *, fake_writer=None, rate_limit=None,
                 validate_directories=None, proposals_tamper=None,
                 broker_config_mutator=None, state_corrupt=False,
                 identity_loader=None):
        self.test = test
        self.base = Path(tempfile.mkdtemp(prefix="bakata-broker-"))
        test.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self._brokers = []
        test.addCleanup(self._close_brokers)
        self.clock = TestClock()
        self.identities = choose_identities()
        self.expected_uid = os.geteuid() if os.name == "posix" else 0
        self.is_root_posix = os.name == "posix" and os.geteuid() == 0
        if self.is_root_posix:
            os.chmod(self.base, 0o755)
        if fake_writer is None:
            fake_writer = os.name == "posix" and os.geteuid() != 0
        self.fake_writer = fake_writer
        if validate_directories is None:
            validate_directories = not (os.name == "posix"
                                        and os.geteuid() != 0)
        self.validate_directories = validate_directories
        self.dirs = {}
        self.files = {}
        for service in ("poller", "executor", "stage"):
            directory = self.base / ("dir-" + service)
            directory.mkdir(mode=0o700)
            os.chmod(directory, 0o700)
            if self.is_root_posix:
                os.chown(directory, *self.identities[service])
            self.dirs[service] = directory
        self.files["poller"] = {
            "slot": self.dirs["poller"] / "aws-credentials"}
        self.files["executor"] = {
            "slot": self.dirs["executor"] / "aws-credentials-slot",
            "operation": self.dirs["executor"] / "aws-credentials-operation"}
        self.files["stage"] = {
            "slot": self.dirs["stage"] / "aws-credentials-slot",
            "operation": self.dirs["stage"] / "aws-credentials-operation"}
        self.state_dir = self.base / "state"
        self.state_dir.mkdir(mode=0o700)
        os.chmod(self.state_dir, 0o700)
        if self.is_root_posix:
            os.chown(self.state_dir, 0, 0)
        self.run_dir = self.base / "run"
        self.run_dir.mkdir(mode=0o755)
        os.chmod(self.run_dir, 0o755)
        if self.is_root_posix:
            os.chown(self.run_dir, 0, 0)
        self.socket_path = self.run_dir / "sts.sock"
        prop_dir = self.base / "proposals"
        prop_dir.mkdir(mode=0o755)
        os.chmod(prop_dir, 0o755)
        self.identity_proposal_path = prop_dir / "identity.proposed.json"
        self.broker_proposal_path = prop_dir / "broker.proposed.json"
        identity_doc = json.loads(
            (ROOT / iam.PROPOSAL).read_text(encoding="utf-8"))
        broker_doc = json.loads((
            AGENT_DIR / "bakata-host-agent-broker.proposed.json"
        ).read_text(encoding="utf-8"))
        if proposals_tamper:
            identity_doc, broker_doc = proposals_tamper(
                identity_doc, broker_doc)
        _write(self.identity_proposal_path,
               json.dumps(identity_doc, sort_keys=True, indent=1), 0o644)
        _write(self.broker_proposal_path,
               json.dumps(broker_doc, sort_keys=True, indent=1), 0o644)
        if self.is_root_posix:
            os.chown(self.identity_proposal_path, 0, 0)
            os.chown(self.broker_proposal_path, 0, 0)
        self.identity_path = self.base / "identity.json"
        _write(self.identity_path, envelope.canonical({
            "schema": "bakata-host-agent-registry-v1",
            "host_id": HOST, "epoch": 1}), 0o644)
        if self.is_root_posix:
            os.chown(self.identity_path, 0, 0)
        self.base_signer_path = self.base / "base-signer.json"
        self.config = {
            "schema": broker_mod.BROKER_CONFIG_SCHEMA,
            "host_id": HOST,
            "socket_path": str(self.socket_path),
            "state_dir": str(self.state_dir),
            "identity_registry": str(self.identity_path),
            "proposal_path": str(self.identity_proposal_path),
            "broker_proposal_path": str(self.broker_proposal_path),
            "base_signer_config": str(self.base_signer_path),
            "services": {},
            "rate_limit": {
                "requests_per_minute": (rate_limit or (1000, 1000))[0],
                "sts_per_minute": (rate_limit or (1000, 1000))[1],
            },
        }
        for service in ("poller", "executor", "stage"):
            uid, gid = self.identities[service]
            self.config["services"][service] = {
                "uid": uid, "gid": gid,
                "slot_file": str(self.files[service]["slot"]),
                "operation_file": (None if service == "poller"
                                   else str(self.files[service]["operation"])),
            }
        if broker_config_mutator:
            broker_config_mutator(self.config)
        self.config_path = self.base / "broker.json"
        _write(self.config_path,
               json.dumps(self.config, sort_keys=True), 0o600)
        if self.is_root_posix:
            os.chown(self.config_path, 0, 0)
        if state_corrupt:
            _write(self.state_dir / "replay.json", "{corrupt", 0o600)
            if self.is_root_posix:
                os.chown(self.state_dir / "replay.json", 0, 0)
        self.s3 = FakeSlotS3()
        self.sts = FakeSTS(self.clock)
        self.audit = []
        self.writer_calls = []
        self.base_calls = []

        def base_provider(wall):
            self.base_calls.append(wall)
            return {"access_key_id": "ASIA-BASE-KEY",
                    "secret_access_key": BASE_SECRET_SENTINEL,
                    "session_token": BASE_TOKEN_SENTINEL,
                    "expires_at": wall + dt.timedelta(seconds=900)}

        if self.fake_writer:
            def writer(path, ini_bytes, sidecar_row, *, owner_uid,
                       owner_gid=None, fsync_dir=None, staging_dir=None,
                       expected_uid=None, error_sink=None):
                self.writer_calls.append({
                    "path": str(path), "ini": ini_bytes,
                    "sidecar": dict(sidecar_row),
                    "owner_uid": owner_uid, "owner_gid": owner_gid})
                creds.write_managed_pair_v2(
                    path, ini_bytes, sidecar_row,
                    owner_uid=(os.geteuid() if os.name == "posix"
                               else owner_uid),
                    owner_gid=(os.getegid() if os.name == "posix"
                               else owner_gid),
                    fsync_dir=fsync_dir, staging_dir=staging_dir,
                    expected_uid=expected_uid, error_sink=error_sink)
        else:
            writer = None
        self.broker = None
        if not state_corrupt:
            self.build_broker(base_provider=base_provider, writer=writer,
                              identity_loader=identity_loader)

    def _close_brokers(self):
        for broker in self._brokers:
            try:
                broker.close()
            except Exception:
                pass
        self._brokers = []

    def build_broker(self, *, base_provider=None, writer=None,
                     identity_loader=None):
        if base_provider is None:
            def base_provider(wall):
                self.base_calls.append(wall)
                return {"access_key_id": "ASIA-BASE-KEY",
                        "secret_access_key": BASE_SECRET_SENTINEL,
                        "session_token": BASE_TOKEN_SENTINEL,
                        "expires_at": wall + dt.timedelta(seconds=900)}
        self.broker = broker_mod.Broker(
            self.config, expected_uid=self.expected_uid,
            now=self.clock.now, monotonic=self.clock.mono,
            base_provider=base_provider,
            s3_client_factory=lambda base: self.s3,
            sts_client_factory=lambda base: self.sts,
            pair_writer=writer,
            identity_loader=identity_loader,
            audit_sink=self.audit.append,
            validate_directories=self.validate_directories)
        self._brokers.append(self.broker)
        self.state = self.broker.state
        return self.broker

    def peer(self, service):
        uid, gid = self.identities[service]
        return {"pid": 4242, "uid": uid, "gid": gid}

    def publish_operation(self, operation, *, version_id=None, etag=None):
        raw = envelope.canonical(operation)
        self.s3.set_slot(raw)
        if version_id is not None:
            self.s3.version_id = version_id
        if etag is not None:
            self.s3.etag = etag
        return {
            "slot": {"version_id": self.s3.version_id,
                     "sha256": hashlib.sha256(raw).hexdigest(),
                     "etag": self.s3.etag},
            "approval": dict(operation["approval"]),
        }

    def process(self, service, frame):
        return self.broker.process_request(self.peer(service), frame)

    def slot_read(self, service="poller"):
        request = client.build_request(kind="slot.read")
        return self.process(service, client.encode_request(request))

    def operation_request(self, service, operation, pins):
        request = client.build_request(
            kind="operation", operation=operation,
            operation_id=operation["operation_id"], pins=pins)
        return self.process(service, client.encode_request(request))

    def transport(self, service):
        def _transport(socket_path, frame):
            response = self.process(service, frame)
            if response is None:
                return b""
            return json.dumps(
                response, sort_keys=True, separators=(",", ":")).encode() \
                + b"\n"
        return _transport

    def client_config(self, service="poller"):
        role = "poller" if service == "poller" else "executor"
        files = {"slot": str(self.files[service]["slot"])}
        if service != "poller":
            files["operation"] = str(self.files[service]["operation"])
        cfg = {
            "schema": creds.BROKER_CLIENT_SCHEMA,
            "role": role,
            "broker_socket": str(self.socket_path),
            "credentials_files": files,
            "ttl_seconds": 900,
            "refresh_margin_seconds": 120,
            "region": "us-east-1",
        }
        uid, gid = self.identities[service]
        if os.name == "posix" and (os.geteuid() == 0
                                   or uid == os.geteuid()):
            cfg["owner_uid"] = uid
            cfg["owner_gid"] = gid
        return cfg

    def write_client_config(self, service="poller", *, mode=0o600,
                            owner_uid=None, owner_gid=None):
        path = self.base / ("client-%s.json" % service)
        _write(path, json.dumps(self.client_config(service), sort_keys=True),
               mode)
        if os.name == "posix" and os.geteuid() == 0:
            if owner_uid is None:
                owner_uid, owner_gid = 0, 0
            os.chown(path, owner_uid, owner_gid)
        return path

    def read_audit_events(self):
        return list(self.broker.audit_events)


def policy_canonical(policy):
    return json.dumps(policy, sort_keys=True, separators=(",", ":"))


def expected_slot_policy():
    identity_doc = iam.load_proposal()
    return iam.render_poller_session(identity_doc)


def expected_policy_for(operation):
    return sp.build_session_policy(operation, host_id=HOST)


class ConfigAndProposalTests(unittest.TestCase):
    def test_repo_base_signer_template_cannot_launch_with_unresolved_arns(self):
        path = AGENT_DIR / "broker-base-signer.template.json"
        template = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(creds.validate_broker_base_signer_config(template), template)
        with patch.object(creds, "validate_broker_pki_custody") as custody, \
                patch.object(creds, "_default_runner") as runner:
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.load_signer_credentials_in_memory(template)
        self.assertEqual(caught.exception.code, "invalid-provisioned-config")
        custody.assert_not_called()
        runner.assert_not_called()

    def test_broker_cn_and_profile_derive_from_the_target_prod_unchanged(self):
        # No sandbox selection in this process: PROD values, equal to the
        # former literals ``bakata-host-agent-broker-<host_id>``.
        self.assertFalse(host_target.TARGET.sandbox)
        self.assertEqual(broker_mod.BROKER_CN, "bakata-host-agent-broker-" + iam.HOST_ID)
        self.assertEqual(broker_mod.BROKER_PROFILE_NAME, broker_mod.BROKER_CN)
        self.assertEqual(broker_mod.BROKER_CN, host_target.TARGET.broker_cn())
        self.assertEqual(broker_mod.BROKER_PROFILE_NAME, host_target.TARGET.broker_profile())
        self.assertEqual(creds.BROKER_PROFILE_NAME, broker_mod.BROKER_PROFILE_NAME)
        self.assertEqual(broker_mod.BROKER_CN, "bakata-host-agent-broker-bakata-prod-4gb")
        # The reviewed proposal states exactly these names.
        doc = json.loads((AGENT_DIR / "bakata-host-agent-broker.proposed.json"
                          ).read_text(encoding="utf-8"))
        self.assertEqual(doc["role"]["profile"]["name"], broker_mod.BROKER_PROFILE_NAME)
        self.assertEqual(doc["role"]["trust_policy"]["Statement"][0]["Condition"][
            "StringEquals"]["aws:PrincipalTag/x509Subject/CN"], broker_mod.BROKER_CN)

    def test_repo_broker_proposal_valid_and_offline_only(self):
        path = AGENT_DIR / "bakata-host-agent-broker.proposed.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(doc["activation"], False)
        self.assertIs(doc["execution_authority"], False)
        self.assertEqual(doc["role"]["role_name"], "BakataHostAgentBroker")
        self.assertIs(doc["role"]["profile"]["enabled_proposed"], False)
        self.assertEqual(doc["role"]["profile"]["duration_seconds"], 900)
        self.assertIs(doc["role"]["profile"]["accept_role_session_name"],
                      False)
        validated = broker_mod.validate_broker_proposal(doc)
        self.assertIs(validated, doc)
        # BROKER-D12 (cerrado por indicación Sol High; MAX confirma):
        # Role trust keeps the Roles Anywhere origin condition; destination
        # trusts only carry the exact broker principal ARN (no SourceAccount).
        role_condition = doc["role"]["trust_policy"]["Statement"][0][
            "Condition"]
        self.assertEqual(role_condition["StringEquals"]["aws:SourceAccount"],
                         iam.ACCOUNT)
        for dest in doc["destination_roles"].values():
            trust = dest["trust_policy"]
            self.assertNotIn("aws:SourceAccount", json.dumps(trust))
            row = trust["Statement"][0]
            self.assertEqual(row["Principal"], {"AWS": broker_mod.BROKER_ROLE_ARN})
            self.assertEqual(row["Condition"], {
                "ArnEquals": {"aws:PrincipalArn":
                              broker_mod.BROKER_ROLE_ARN}})
        # approved guards file untouched and no live changes
        approved = json.loads((ROOT / "infra/iam/"
                               "bakata-host-agent-bucket-guards.approved.json"
                               ).read_text(encoding="utf-8"))
        self.assertIn("DenyForeignHostAgentWriter",
                      json.dumps(approved))

    def test_broker_proposal_negative_tampering(self):
        base = json.loads((AGENT_DIR /
                           "bakata-host-agent-broker.proposed.json"
                           ).read_text(encoding="utf-8"))
        cases = []
        doc = copy.deepcopy(base)
        doc["activation"] = True
        cases.append(doc)
        doc = copy.deepcopy(base)
        doc["role"]["trust_policy"]["Statement"][0]["Principal"] = {
            "Service": "ssm.amazonaws.com"}
        cases.append(doc)
        doc = copy.deepcopy(base)
        doc["role"]["inline_policy"]["Statement"][1]["Resource"].append("*")
        cases.append(doc)
        doc = copy.deepcopy(base)
        doc["role"]["inline_policy"]["Statement"][0]["Action"] = [
            "s3:GetObject", "s3:PutObject"]
        cases.append(doc)
        doc = copy.deepcopy(base)
        doc["destination_roles"]["executor"]["trust_policy"]["Statement"][0][
            "Principal"] = {"Service": "rolesanywhere.amazonaws.com"}
        cases.append(doc)
        doc = copy.deepcopy(base)
        doc["destination_roles"]["poller"]["trust_policy"]["Statement"][0][
            "Action"].append("sts:AssumeRole")
        doc["destination_roles"]["poller"]["trust_policy"]["Statement"][0][
            "Action"] = list(set(doc["destination_roles"]["poller"][
                "trust_policy"]["Statement"][0]["Action"]) | {
                    "sts:AssumeRole"})
        doc = copy.deepcopy(base)
        doc["role"]["profile"]["enabled_proposed"] = True
        cases.append(doc)
        for target, key in (("StringNotEquals", "s3:if-match"),
                            ("StringEquals", "aws:PrincipalTag/bakata:purpose")):
            doc = copy.deepcopy(base)
            latch_write = doc["destination_roles"]["executor"][
                "install_latch_inline_policy"]["Statement"][1]
            del latch_write["Condition"][target][key]
            cases.append(doc)
        # CRÍTICO 1 regression: destination trust must reject
        # aws:SourceAccount (service-principal key) in either destination.
        for dest in ("poller", "executor"):
            doc = copy.deepcopy(base)
            doc["destination_roles"][dest]["trust_policy"]["Statement"][0][
                "Condition"]["StringEquals"] = {
                    "aws:SourceAccount": iam.ACCOUNT}
            cases.append(doc)
        for index, bad in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(broker_mod.BrokerError):
                    broker_mod.validate_broker_proposal(bad)

    def test_broker_config_validation_rejects_duplicate_identity_and_bad_paths(self):
        h = Harness(self)
        valid = broker_mod.validate_config(copy.deepcopy(h.config))
        self.assertEqual(set(valid["services"]), {"poller", "executor",
                                                  "stage"})
        bad_cases = []
        cfg = copy.deepcopy(h.config)
        cfg["services"]["executor"]["uid"] = cfg["services"]["poller"]["uid"]
        bad_cases.append(cfg)
        cfg = copy.deepcopy(h.config)
        cfg["services"]["executor"]["gid"] = cfg["services"]["poller"]["gid"]
        bad_cases.append(cfg)
        cfg = copy.deepcopy(h.config)
        cfg["services"]["stage"]["uid"] = 1
        bad_cases.append(cfg)
        cfg = copy.deepcopy(h.config)
        cfg["extra"] = 1
        bad_cases.append(cfg)
        cfg = copy.deepcopy(h.config)
        cfg["services"]["poller"]["slot_file"] = str(h.base / "x")
        bad_cases.append(cfg)
        cfg = copy.deepcopy(h.config)
        cfg["services"]["executor"]["operation_file"] = None
        bad_cases.append(cfg)
        cfg = copy.deepcopy(h.config)
        cfg["rate_limit"]["sts_per_minute"] = 0
        bad_cases.append(cfg)
        for index, bad in enumerate(bad_cases):
            with self.subTest(case=index):
                with self.assertRaises(broker_mod.BrokerError) as caught:
                    broker_mod.validate_config(bad)
                self.assertEqual(caught.exception.code,
                                 "invalid-broker-config")

    def test_startup_rejects_corrupt_state_and_invalid_proposals(self):
        h = Harness(self, state_corrupt=True)
        self.assertIsNone(h.broker)
        with self.assertRaises(broker_mod.BrokerError) as caught:
            h.build_broker()
        self.assertEqual(caught.exception.code, "state-invalid")
        # tampered proposal fails closed at startup
        h2 = Harness(self)
        p = h2.identity_proposal_path
        doc = json.loads(p.read_text(encoding="utf-8"))
        doc["activation"] = True
        _write(p, json.dumps(doc), 0o644)
        if os.name == "posix" and os.geteuid() == 0:
            os.chown(p, 0, 0)
        with self.assertRaises(broker_mod.BrokerError) as caught:
            h2.build_broker()
        self.assertEqual(caught.exception.code, "identity-policy-unavailable")

    @unittest.skipUnless(os.name == "posix",
                         "POSIX custody/mode only")
    def test_startup_rejects_bad_config_mode_and_target_dir_mode(self):
        h = Harness(self)
        os.chmod(h.config_path, 0o644)
        with self.assertRaises(broker_mod.BrokerError):
            broker_mod.load_config(h.config_path,
                                   expected_uid=h.expected_uid)
        os.chmod(h.config_path, 0o600)
        self.assertEqual(broker_mod.load_config(
            h.config_path, expected_uid=h.expected_uid)["host_id"], HOST)
        os.chmod(h.dirs["poller"], 0o755)
        if not h.is_root_posix:
            with self.assertRaises(creds.CredentialsError) as caught:
                creds._validate_target_directory(
                    h.dirs["poller"], *h.identities["poller"])
            self.assertEqual(caught.exception.code,
                             "credentials-custody-invalid")
        else:
            h.broker.close()
            with self.assertRaises(broker_mod.BrokerError) as caught:
                h.build_broker()
            self.assertEqual(caught.exception.code,
                             "invalid-broker-custody")
        os.chmod(h.dirs["poller"], 0o700)


class PolicyAndStsMatrixTests(unittest.TestCase):
    def test_only_pinned_install_gets_the_exact_latch_cas_grant(self):
        h = Harness(self)
        operation = dict(stage_operation(), type="release.install")
        pins = h.publish_operation(operation)
        failed_pins = copy.deepcopy(pins)
        failed_pins["approval"]["sha256"] = "0" * 64
        with clean_env():
            for service in ("poller", "executor"):
                response = h.operation_request(service, operation, pins)
                self.assertEqual(response["status"], "denied")
            response = h.operation_request("stage", operation, failed_pins)
            self.assertEqual(response["status"], "denied")
            self.assertEqual(h.sts.calls, [])
            response = h.operation_request("stage", operation, pins)
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual(len(h.sts.calls), 1)
        call = h.sts.calls[0]
        self.assertEqual(call["RoleArn"], broker_mod.EXECUTOR_ROLE_ARN)
        self.assertEqual(call["DurationSeconds"], 900)
        self.assertIn({"Key": "bakata:purpose", "Value": "release-install-latch"},
                      call["Tags"])
        self.assertLess(len(call["Policy"]), 2048)
        policy = json.loads(call["Policy"])
        exact_latch_arn = (iam.BUCKET_ARN
                           + "/observability/releases/production/dispatch-latch.json")
        references = [
            statement for statement in policy["Statement"]
            if exact_latch_arn in broker_mod._resources(statement)]
        self.assertEqual([row["Action"] for row in references],
                         ["s3:GetObject", "s3:PutObject"])
        self.assertEqual(references[1], {
            "Effect": "Allow", "Action": "s3:PutObject", "Resource": exact_latch_arn,
            "Condition": {
                "StringEquals": {"s3:ResourceAccount": iam.ACCOUNT,
                                 "s3:x-amz-server-side-encryption": "AES256"},
                "Null": {"s3:if-match": "false"},
                "StringNotEquals": {"s3:if-match": "*"},
            }})
        references[0]["Resource"].remove(exact_latch_arn)
        policy["Statement"].remove(references[1])
        base_policy = expected_policy_for(operation)
        for statement in base_policy["Statement"]:
            del statement["Sid"]
        self.assertEqual(policy, base_policy)

    def _assert_call(self, harness, call, *, service, kind, operation=None,
                     operation_id=None, policy, issuance=1):
        expected_arn = (broker_mod.POLLER_ROLE_ARN
                        if service == "poller"
                        else broker_mod.EXECUTOR_ROLE_ARN)
        self.assertEqual(set(call), {
            "RoleArn", "RoleSessionName", "Policy", "DurationSeconds",
            "Tags"})
        self.assertEqual(call["RoleArn"], expected_arn)
        self.assertEqual(call["DurationSeconds"], 900)
        self.assertNotIn("PolicyArns", call)
        # BROKER-D12 (cerrado por indicación Sol High; MAX confirma):
        # SourceIdentity is inherited from Roles Anywhere and MUST NOT be
        # sent in the chained AssumeRole (STS denies changing it).
        self.assertNotIn("SourceIdentity", call)
        policy_json = policy_canonical(policy)
        self.assertLess(len(policy_json.encode()), 2048)
        self.assertEqual(call["Policy"], policy_json)
        # expected SessionName deterministic formula (attribution) and no
        # caller tags: the 4 tags are broker-fixed only.
        digest = hashlib.sha256((
            "bakata-host-agent-sts-broker-session-v1\x00" + service + "\x00"
            + kind + "\x00" + (operation_id or "")).encode()).hexdigest()
        code = {"poller": "p", "executor": "e", "stage": "s"}[service]
        pcode = "s" if kind == "slot.read" else "o"
        self.assertEqual(call["RoleSessionName"],
                         "bakata-ha-%s-%s-%s-%d" % (
                             code, pcode, digest[:32], issuance))
        self.assertRegex(call["RoleSessionName"],
                         r"^bakata-ha-[pes]-[so]-[0-9a-f]{32}-[1-9][0-9]{0,15}$")
        self.assertLessEqual(len(call["RoleSessionName"]), 64)
        tag_purpose = ("slot-read" if kind == "slot.read" else
                       ("observe" if operation.startswith("observe/")
                        else "release-stage"))
        self.assertEqual(call["Tags"], [
            {"Key": "bakata:host", "Value": HOST},
            {"Key": "bakata:service", "Value": service},
            {"Key": "bakata:purpose", "Value": tag_purpose},
            {"Key": "bakata:operation_id",
             "Value": operation_id if kind == "operation" else "slot"},
        ])
        # Policy shape: no wildcard Action/Resource, exact conditions
        self.assertEqual(policy["Version"], "2012-10-17")
        for row in policy["Statement"]:
            actions = row["Action"] if isinstance(row["Action"], list) \
                else [row["Action"]]
            resources = row["Resource"] if isinstance(row["Resource"], list) \
                else [row["Resource"]]
            for action in actions:
                self.assertNotIn("*", action)
                self.assertNotIn("?", action)
            for resource in resources:
                self.assertNotIn("*", resource)
                self.assertNotIn("?", resource)
                self.assertTrue(resource.startswith(
                    iam.BUCKET_ARN + "/" + iam.PREFIX))
            condition = row.get("Condition", {}).get("StringEquals", {})
            self.assertEqual(condition.get("s3:ResourceAccount"),
                             iam.ACCOUNT)
            if "s3:PutObject" in actions:
                self.assertEqual(condition.get("s3:if-none-match"), "*")
                self.assertEqual(condition.get("s3:x-amz-server-side-encryption"),
                                 "AES256")
        sp.assert_policy_within_identity(policy)
        return policy

    def test_all_allowed_service_operation_combinations_capture_exact_call(self):
        combos = [
            ("poller", "slot.read", None),
            ("executor", "slot.read", None),
            ("executor", "operation", observe_operation(
                OP_A, profile="host-health")),
            ("executor", "operation", observe_operation(
                OP_B, profile="release-state")),
            ("executor", "operation", observe_operation(
                OP_C, profile="backup-status")),
            ("stage", "slot.read", None),
            ("stage", "operation", stage_operation(OP_A, digest=DIGEST)),
        ]
        for service, kind, operation in combos:
            with self.subTest(service=service, kind=kind,
                              operation=(operation or {}).get("parameters")):
                h = Harness(self)
                h.sts.behavior = "ok"
                with clean_env():
                    if kind == "slot.read":
                        response = h.slot_read(service)
                        policy = expected_slot_policy()
                        self.assertEqual(len(h.sts.calls), 1)
                        self._assert_call(
                            h, h.sts.calls[0], service=service,
                            kind="slot.read", policy=policy)
                        self.assertEqual(response["operation_id"], None)
                        self.assertEqual(response["slot_sha256"], None)
                        self.assertEqual(response["purpose"], "slot-read")
                    else:
                        pins = h.publish_operation(operation)
                        response = h.operation_request(service, operation,
                                                       pins)
                        policy = expected_policy_for(operation)
                        self.assertEqual(len(h.sts.calls), 1)
                        self._assert_call(
                            h, h.sts.calls[0], service=service,
                            kind="operation",
                            operation=pins and client.operation_label(
                                operation),
                            operation_id=operation["operation_id"],
                            policy=policy)
                        self.assertEqual(response["operation_id"],
                                         operation["operation_id"])
                        self.assertEqual(response["slot_sha256"],
                                         pins["slot"]["sha256"])
                        self.assertEqual(response["purpose"], "operation")
                        if operation["type"] == "release.stage":
                            text = json.dumps(policy)
                            self.assertIn(
                                "artifacts/" + DIGEST + ".zip", text)
                            self.assertNotIn(OTHER_DIGEST, text)
                        else:
                            text = json.dumps(policy)
                            self.assertNotIn("/artifacts/", text)
                self.assertEqual(response["schema"], broker_mod.RESPONSE_SCHEMA)
                self.assertEqual(response["status"], "ok", response)
                self.assertIsNone(response["source_identity"])
                self.assertIsNone(response["error"])
                self.assertEqual(response["role"],
                                 broker_mod._service_role(service))
                self.assertEqual(response["role_arn"],
                                 broker_mod._service_role_arn(service))
                for secret in (SECRET_SENTINEL, TOKEN_SENTINEL,
                               BASE_SECRET_SENTINEL, BASE_TOKEN_SENTINEL):
                    self.assertNotIn(secret, json.dumps(response))
                if h.fake_writer:
                    self.assertEqual(len(h.writer_calls), 1)
                    written = h.writer_calls[0]
                    self.assertEqual(written["sidecar"]["generation"],
                                     response["generation"])
                else:
                    # real writer: validate managed pair custody/readback
                    cfg = h.client_config(service)
                    snapshot = creds.read_managed_credentials_v2(
                        cfg, purpose=("slot" if kind == "slot.read"
                                      else "operation"),
                        now=h.clock.now(),
                        operation_id=(None if kind == "slot.read"
                                      else operation["operation_id"]),
                        slot_sha256=(None if kind == "slot.read"
                                     else pins["slot"]["sha256"]))
                    self.assertEqual(snapshot["generation"],
                                     response["generation"])
                    self.assertEqual(snapshot["access_key_id"],
                                     "ASIA-BROKER-SESSION-KEY")
                    self.assertEqual(snapshot["session_name"],
                                     response["session_name"])
                    if os.name == "posix":
                        target = Path(response["credentials_file"])
                        self.assertEqual(
                            stat.S_IMODE(os.stat(target).st_mode), 0o600)
                        self.assertEqual(
                            os.stat(target).st_uid,
                            h.identities[service][0])
                    sidecar = json.loads(Path(
                        response["credentials_file"]
                        + ".metadata.json").read_text(encoding="utf-8"))
                    self.assertEqual(sidecar["schema"],
                                     creds.META_SCHEMA_V2)
                    self.assertEqual(set(sidecar), creds.SIDECAR_V2_FIELDS)
                    self.assertNotIn(SECRET_SENTINEL,
                                     json.dumps(sidecar))

    def test_sts_call_exact_botocore_stubber_intercept(self):
        try:
            import boto3  # noqa: F401
            import botocore.stub  # noqa: F401
        except ImportError:
            self.skipTest("real boto3/botocore unavailable on this host")
        h = Harness(self)
        operation = observe_operation(OP_A, profile="host-health")
        pins = h.publish_operation(operation)
        h.broker.sts_client_factory = None
        # Build a real STS client from a fake base terna and let botocore
        # Stubber intercept the exact AssumeRole request before any network.
        os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
        os.environ["AWS_CONFIG_FILE"] = os.devnull
        os.environ["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
        session = boto3.session.Session(
            aws_access_key_id="ASIA-BASE", aws_secret_access_key="base-secret",
            aws_session_token="base-token", region_name="us-east-1")
        sts = session.client("sts", region_name="us-east-1")
        expiry = h.clock.now() + dt.timedelta(seconds=900)
        digest = hashlib.sha256((
            "bakata-host-agent-sts-broker-session-v1\x00executor\x00"
            "operation\x00" + OP_A).encode()).hexdigest()
        session_name = "bakata-ha-e-o-%s-1" % digest[:32]
        stubber = botocore.stub.Stubber(sts)
        stubber.add_response(
            "assume_role",
            {"Credentials": {
                "AccessKeyId": "ASIASTUBKEY00000001",
                "SecretAccessKey": SECRET_SENTINEL,
                "SessionToken": TOKEN_SENTINEL,
                "Expiration": expiry},
             "ResponseMetadata": {"RequestId": "stub-req-1"}},
            expected_params={
                "RoleArn": broker_mod.EXECUTOR_ROLE_ARN,
                "RoleSessionName": session_name,
                "Policy": policy_canonical(expected_policy_for(operation)),
                "DurationSeconds": 900,
                "Tags": [
                    {"Key": "bakata:host", "Value": HOST},
                    {"Key": "bakata:service", "Value": "executor"},
                    {"Key": "bakata:purpose", "Value": "observe"},
                    {"Key": "bakata:operation_id", "Value": OP_A},
                ],
            })
        h.broker.sts_client_factory = lambda base: sts
        with stubber:
            response = h.operation_request("executor", operation, pins)
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual(response["session_name"], session_name)
        self.assertIsNone(response["source_identity"])

    def test_policy_size_boundary_2047_2048_and_sensitivity(self):
        policy = expected_policy_for(observe_operation(OP_A))
        raw = broker_mod._canonical_bytes(policy)
        self.assertLess(len(raw), 2048)
        # pad exact resource path to reach exact bytes 2047 and 2048
        base_res = policy["Statement"][0]["Resource"][0]
        prefix = iam.BUCKET_ARN + "/" + iam.PREFIX

        def with_size(target):
            doc = copy.deepcopy(policy)
            stub = "x" * 10
            doc["Statement"][0]["Resource"] = [prefix + "pad/" + stub]
            current = len(broker_mod._canonical_bytes(doc))
            need = target - current
            self.assertGreaterEqual(need, 0)
            doc["Statement"][0]["Resource"] = [prefix + "pad/" + "x" * (10 + need)]
            self.assertEqual(len(broker_mod._canonical_bytes(doc)), target)
            return doc

        ok = with_size(2047)
        self.assertEqual(len(broker_mod._canonical_bytes(ok)), 2047)
        broker_mod._validate_policy_shape(ok)
        too_large = with_size(2048)
        with self.assertRaises(broker_mod.BrokerError) as caught:
            broker_mod._validate_policy_shape(too_large)
        self.assertEqual(caught.exception.code, "session-policy-too-large")
        # changing operation_id/digest changes expected policy bytes
        p1 = policy_canonical(expected_policy_for(observe_operation(OP_A)))
        p2 = policy_canonical(expected_policy_for(observe_operation(OP_B)))
        self.assertNotEqual(p1, p2)
        s1 = policy_canonical(expected_policy_for(
            stage_operation(OP_A, digest=DIGEST)))
        s2 = policy_canonical(expected_policy_for(
            stage_operation(OP_A, digest=OTHER_DIGEST)))
        self.assertNotEqual(s1, s2)

    def test_policy_validator_rejects_widening_tamper(self):
        policy = expected_policy_for(observe_operation(OP_A))
        cases = []
        doc = copy.deepcopy(policy)
        doc["Statement"][0]["Resource"].append(
            iam.BUCKET_ARN + "/" + iam.PREFIX + "claims/*")
        cases.append(doc)
        doc = copy.deepcopy(policy)
        doc["Statement"][0]["Action"] = "s3:GetObject"
        doc["Statement"].append({
            "Sid": "ExtraList", "Effect": "Allow", "Action": "s3:ListBucket",
            "Resource": iam.BUCKET_ARN,
            "Condition": {"StringEquals": {"s3:ResourceAccount": iam.ACCOUNT}}})
        cases.append(doc)
        doc = copy.deepcopy(policy)
        doc["Statement"][2]["Condition"]["StringEquals"][
            "s3:if-none-match"] = "anything"
        cases.append(doc)
        doc = copy.deepcopy(policy)
        doc["Statement"][0]["Action"] = ["s3:GetObject", "sts:AssumeRole"]
        cases.append(doc)
        for index, bad in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(broker_mod.BrokerError):
                    broker_mod._validate_policy_shape(bad)


class RequestValidationTests(unittest.TestCase):
    def _raw(self, h, service, doc):
        return h.process(service, json.dumps(
            doc, sort_keys=True, separators=(",", ":")).encode() + b"\n")

    def test_manipulated_extra_policy_fields_and_malformed_frames_no_sts(self):
        h = Harness(self)
        operation = observe_operation(OP_A)
        pins = h.publish_operation(operation)
        base_op = client.build_request(
            kind="operation", operation=operation,
            operation_id=OP_A, pins=pins)
        base_slot = client.build_request(kind="slot.read")
        cases = []
        for field, value in (
                ("Policy", "{}"), ("PolicyArns", []),
                ("RoleArn", broker_mod.POLLER_ROLE_ARN),
                ("RoleSessionName", "custom"), ("Tags", []),
                ("SourceIdentity", "custom"), ("service", "stage"),
                ("DurationSeconds", 900)):
            doc = dict(base_op, **{field: value})
            cases.append(("operation", doc))
        for field, value in (
                ("operation", "observe/host-health"),
                ("operation_id", OP_A), ("pins", pins)):
            doc = dict(base_slot, **{field: value})
            cases.append(("operation", doc))
        # schema / kind / ttl negatives
        for mutate in (
                {"schema": "wrong"}, {"kind": "slot.read.view"},
                {"ttl_seconds": 901}, {"ttl_seconds": 3600},
                {"ttl_seconds": True}, {"ttl_seconds": "900"},
                {"ttl_seconds": 900.0}):
            cases.append(("operation", dict(base_op, **mutate)))
        # pins manipulations
        for slot_pin in (
                {"version_id": None, "sha256": pins["slot"]["sha256"],
                 "etag": ETAG},
                {"version_id": SLOT_VERSION, "sha256": "A" * 64,
                 "etag": ETAG},
                {"version_id": SLOT_VERSION, "sha256": pins["slot"]["sha256"],
                 "etag": "not-etag"},
                {"version_id": SLOT_VERSION, "sha256": pins["slot"]["sha256"],
                 "etag": ETAG, "extra": 1}):
            bad_pins = {"slot": slot_pin, "approval": pins["approval"]}
            cases.append(("operation", dict(base_op, pins=bad_pins)))
        for approval in (
                {"version_id": "", "sha256": APPROVAL_SHA},
                {"version_id": "null", "sha256": APPROVAL_SHA},
                {"version_id": APPROVAL_VERSION, "sha256": "short"}):
            cases.append(("operation", dict(
                base_op, pins={"slot": pins["slot"], "approval": approval})))
        # slot.read with operation fields
        for extra in ({"operation_id": OP_A}, {"pins": pins}):
            cases.append(("poller", dict(base_slot, **extra)))
        # raw malformed
        raw_frames = [
            b"", b"\n", b"not-json\n",
            json.dumps(base_slot).encode() + b"\n",  # non-canonical
            json.dumps(base_slot, sort_keys=True,
                       separators=(",", ":")).encode(),  # no newline
            b'{"schema":"bakata-host-agent-sts-broker-request-v1",'
            b'"schema":"bakata-host-agent-sts-broker-request-v1"}\n',
            (b" " * 4097) + b"\n",
            json.dumps(base_slot, sort_keys=True,
                       separators=(",", ":")).encode() + b"\n" + b"{}\n",
        ]
        for index, (service, doc) in enumerate(cases):
            with self.subTest(kind="case", case=index):
                response = self._raw(h, service if service in (
                    "poller", "executor", "stage") else "executor", doc)
                self.assertIsNotNone(response)
                self.assertEqual(response["status"], "denied")
                self.assertIn(response["error"], (
                    "invalid-request", "operation-not-allowed-for-service",
                    "source-identity-not-settable"))
        for index, frame in enumerate(raw_frames):
            with self.subTest(kind="raw", case=index):
                response = h.process("executor", frame)
                self.assertIsNotNone(response)
                self.assertEqual(response["status"], "denied")
                self.assertEqual(response["error"], "invalid-request")
        self.assertEqual(h.sts.calls, [])
        self.assertEqual(h.writer_calls, [])

    def test_peer_credentials_exact_and_operation_matrix(self):
        h = Harness(self)
        operation = observe_operation(OP_A)
        pins = h.publish_operation(operation)
        # unauthorized peers: wrong gid, unknown uid, nobody, root wrong gid
        for peer in (
                {"pid": 4242, "uid": h.identities["poller"][0],
                 "gid": h.identities["poller"][1] + 1},
                {"pid": 4242, "uid": 65534, "gid": 65534},
                {"pid": 4242, "uid": h.identities["poller"][0],
                 "gid": h.identities["executor"][1]},
                {"pid": 0, "uid": h.identities["poller"][0],
                 "gid": h.identities["poller"][1]},
                {"pid": 4242, "uid": 0, "gid": 1234}):
            with self.subTest(peer=peer):
                response = h.broker.process_request(
                    peer, client.encode_request(
                        client.build_request(kind="slot.read")))
                self.assertIsNone(response)
        self.assertEqual(h.sts.calls, [])
        self.assertEqual(h.writer_calls, [])
        unauthorized = [e for e in h.audit
                        if e.get("error") == "unauthorized-peer"]
        self.assertEqual(len(unauthorized), 5)
        # service-operation authorization matrix
        denied = [
            ("poller", "observe/host-health"),
            ("poller", "release.stage"),
            ("poller", "release.install"),
            ("executor", "release.stage"),
            ("executor", "release.install"),
            ("stage", "observe/host-health"),
            ("stage", "observe/release-state"),
        ]
        for service, label in denied:
            with self.subTest(service=service, operation=label):
                doc = {"schema": broker_mod.REQUEST_SCHEMA,
                       "kind": "operation", "operation": label,
                       "operation_id": OP_A, "pins": pins,
                       "ttl_seconds": 900}
                response = self._raw(h, service, doc)
                self.assertEqual(response["status"], "denied")
                self.assertEqual(response["error"],
                                 "operation-not-allowed-for-service")
        for bad_label in ("observe/bcs", "observe/scheduler-counts",
                          "backup.capture"):
            doc = {"schema": broker_mod.REQUEST_SCHEMA,
                   "kind": "operation", "operation": bad_label,
                   "operation_id": OP_A, "pins": pins,
                   "ttl_seconds": 900}
            response = self._raw(h, "executor", doc)
            self.assertEqual(response["status"], "denied")
            self.assertEqual(response["error"], "unsupported-operation")
        self.assertEqual(h.sts.calls, [])

    def test_slot_pins_operation_and_environment_mismatch_no_sts(self):
        h = Harness(self)
        operation = observe_operation(OP_A)
        pins = h.publish_operation(operation)
        cases = [
            ("slot-pin-mismatch", dict(
                pins, slot=dict(pins["slot"], version_id="other-version"))),
            ("slot-pin-mismatch", dict(
                pins, slot=dict(pins["slot"], sha256="0" * 64))),
            ("slot-pin-mismatch", dict(
                pins, slot=dict(pins["slot"], etag='"' + "0" * 32 + '"'))),
            ("operation-mismatch", dict(
                pins, approval={"version_id": "other",
                                "sha256": APPROVAL_SHA})),
            ("operation-mismatch", dict(
                pins, approval={"version_id": APPROVAL_VERSION,
                                "sha256": "1" * 64})),
        ]
        for expected_code, bad_pins in cases:
            with self.subTest(code=expected_code):
                response = h.operation_request("executor", operation,
                                               bad_pins)
                self.assertEqual(response["status"], "denied")
                self.assertEqual(response["error"], expected_code)
        # operation_id mismatch in request vs slot operation (raw request:
        # the client builds only matching id/operation pairs, so this
        # negative is a forged frame checked broker-side)
        bad_req = {
            "schema": broker_mod.REQUEST_SCHEMA, "kind": "operation",
            "operation": "observe/host-health", "operation_id": OP_B,
            "pins": pins, "ttl_seconds": 900}
        response = h.process("executor", json.dumps(
            bad_req, sort_keys=True, separators=(",", ":")).encode() + b"\n")
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "operation-mismatch")
        # epoch mismatch from re-read identity registry
        h.clock.advance(0)
        _write(h.identity_path, envelope.canonical({
            "schema": "bakata-host-agent-registry-v1",
            "host_id": HOST, "epoch": 2}), 0o644)
        if h.is_root_posix:
            os.chown(h.identity_path, 0, 0)
        response = h.operation_request("executor", operation, pins)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "host-epoch-mismatch")
        # restore epoch; expired window
        _write(h.identity_path, envelope.canonical({
            "schema": "bakata-host-agent-registry-v1",
            "host_id": HOST, "epoch": 1}), 0o644)
        if h.is_root_posix:
            os.chown(h.identity_path, 0, 0)
        expired = observe_operation(
            OP_B, not_before=NOW - dt.timedelta(minutes=20),
            claim_before=NOW - dt.timedelta(minutes=5))
        pins_exp = h.publish_operation(expired)
        response = h.operation_request("executor", expired, pins_exp)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "operation-expired")
        not_yet = observe_operation(
            OP_C, not_before=NOW + dt.timedelta(minutes=1),
            claim_before=NOW + dt.timedelta(minutes=10))
        pins_ny = h.publish_operation(not_yet)
        response = h.operation_request("executor", not_yet, pins_ny)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "operation-not-yet-valid")
        # idle/suspended/invalid slot states and unavailable S3
        idle = envelope.canonical({
            "schema": envelope.SLOT_SCHEMA, "state": "idle",
            "host_id": HOST, "host_epoch": 1, "sequence": 3,
            "updated_at": NOW.isoformat()})
        h.s3.set_slot(idle)
        pins_idle = {"slot": {"version_id": h.s3.version_id,
                              "sha256": hashlib.sha256(idle).hexdigest(),
                              "etag": h.s3.etag},
                     "approval": dict(operation["approval"])}
        response = h.operation_request("executor", operation, pins_idle)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "slot-unavailable")
        h.s3.set_slot(b"not-a-valid-slot")
        pins_bad = {"slot": {"version_id": h.s3.version_id,
                             "sha256": hashlib.sha256(b"not-a-valid-slot"
                                                      ).hexdigest(),
                             "etag": h.s3.etag},
                    "approval": dict(operation["approval"])}
        response = h.operation_request("executor", operation, pins_bad)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "slot-invalid")
        h.s3.error = RuntimeError("transport down")
        response = h.operation_request("executor", operation, pins)
        self.assertIn(response["status"], ("denied", "unavailable"))
        self.assertEqual(response["error"], "slot-unavailable")
        self.assertEqual(h.sts.calls, [])
        self.assertEqual(h.writer_calls, [])
        # slot S3 read is pinned to exact key/owner/checksum mode
        call = h.s3.get_calls[-1]
        self.assertEqual(call["Bucket"], iam.BUCKET)
        self.assertEqual(call["Key"], slot.slot_key(HOST))
        self.assertEqual(call["ExpectedBucketOwner"], iam.ACCOUNT)
        self.assertEqual(call["ChecksumMode"], "ENABLED")


class ReplayAndSingleFlightTests(unittest.TestCase):
    def test_slot_read_replay_idempotent_or_rejected_without_second_sts(self):
        h = Harness(self)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok")
        self.assertEqual(len(h.sts.calls), 1)
        # same request again while fresh: no second STS call; the managed
        # pair is intact so the broker returns idempotent metadata
        second = h.slot_read("poller")
        self.assertEqual(second["status"], "ok", second)
        self.assertEqual(second["generation"], first["generation"])
        self.assertEqual(second["session_name"], first["session_name"])
        self.assertTrue(any(e.get("idempotent_replay")
                            for e in h.read_audit_events()))
        self.assertEqual(len(h.sts.calls), 1)
        # remove file: broker must reject operation-already-issued, no STS
        for path in h.files["poller"].values():
            try:
                Path(path).unlink()
            except FileNotFoundError:
                pass
            try:
                Path(str(path) + ".metadata.json").unlink()
            except FileNotFoundError:
                pass
        rejected = h.slot_read("poller")
        self.assertEqual(rejected["status"], "denied")
        self.assertEqual(rejected["error"], "operation-already-issued")
        self.assertEqual(len(h.sts.calls), 1)
        # renewal at margin <=120 s: allowed, issuance increments
        h.clock.advance(780)
        renewed = h.slot_read("poller")
        self.assertEqual(renewed["status"], "ok", renewed)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertTrue(renewed["session_name"].endswith("-2"))
        self.assertNotEqual(renewed["session_name"], first["session_name"])
        self.assertEqual(renewed["source_identity"], first["source_identity"])
        self.assertIsNone(renewed["source_identity"])

    def test_operation_id_reuse_permanent_and_pins_binding(self):
        h = Harness(self)
        operation = observe_operation(OP_A)
        pins = h.publish_operation(operation)
        first = h.operation_request("executor", operation, pins)
        self.assertEqual(first["status"], "ok", first)
        self.assertEqual(len(h.sts.calls), 1)
        # different pins for same operation_id => permanent reuse rejection
        other_pins = dict(pins, slot=dict(
            pins["slot"], version_id="slot-version-2"))
        second = h.operation_request("executor", operation, other_pins)
        self.assertEqual(second["status"], "denied")
        self.assertEqual(second["error"], "operation-id-reused")
        self.assertEqual(len(h.sts.calls), 1)
        # same id requested by a service not allowed that operation
        # (poller only may slot.read) is rejected before STS
        response = h.operation_request("poller", operation, pins)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"],
                         "operation-not-allowed-for-service")
        self.assertEqual(len(h.sts.calls), 1)

    def test_operation_renewal_at_margin_and_failed_definitive_retry(self):
        h = Harness(self)
        operation = observe_operation(OP_A)
        pins = h.publish_operation(operation)
        first = h.operation_request("executor", operation, pins)
        self.assertEqual(first["status"], "ok", first)
        self.assertEqual(len(h.sts.calls), 1)
        # still fresh: second call no STS and idempotent if file intact
        second = h.operation_request("executor", operation, pins)
        self.assertEqual(len(h.sts.calls), 1)
        if second["status"] == "ok":
            self.assertEqual(second["generation"], first["generation"])
        else:
            self.assertEqual(second["error"], "operation-already-issued")
        # advance to margin (expires_at = NOW+900 => at NOW+780 renewal)
        h.clock.advance(780)
        renewed = h.operation_request("executor", operation, pins)
        self.assertEqual(renewed["status"], "ok", renewed)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertTrue(renewed["session_name"].endswith("-2"))
        # definitive STS 403: failed state, no credentials, retry allowed
        operation_b = observe_operation(
            OP_B, sequence=2, not_before=h.clock.now(),
            claim_before=h.clock.now() + MAX_WINDOW)
        pins_b = h.publish_operation(operation_b)
        h.sts.behavior = "403"
        failed = h.operation_request("executor", operation_b, pins_b)
        self.assertEqual(len(h.sts.calls), 3)
        self.assertEqual(failed["status"], "denied")
        self.assertEqual(failed["error"], "sts-denied")
        # Previous operation A is preserved when B fails before publishing.
        self.assertTrue(h.files["executor"]["operation"].exists())
        kept = creds.read_managed_credentials_v2(
            h.client_config("executor"), purpose="operation",
            role="executor", now=h.clock.now(),
            operation_id=OP_A, slot_sha256=pins["slot"]["sha256"])
        self.assertEqual(kept["operation_id"], OP_A)
        h.sts.behavior = "ok"
        retry = h.operation_request("executor", operation_b, pins_b)
        self.assertEqual(len(h.sts.calls), 4)
        self.assertEqual(retry["status"], "ok", retry)
        self.assertTrue(retry["session_name"].endswith("-2"))

    def test_uncertain_sts_blocks_until_horizon_no_reemission(self):
        h = Harness(self)
        h.sts.behavior = "500"
        failed = h.slot_read("poller")
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(failed["status"], "uncertain")
        self.assertEqual(failed["error"], "sts-uncertain")
        self.assertFalse(h.files["poller"]["slot"].exists())
        h.sts.behavior = "ok"
        # ALTA 2 horizonte (ronda 3): no defensible remote issuance bound;
        # the local clock alone never releases an unreconciled emission.
        # The fixed persisted bound is at attempt+920 but it is only a
        # lower barrier, not an authority to re-emit at/after it.
        for delta in (904, 15, 2, 500, 5000):
            h.clock.advance(delta)
            blocked = h.slot_read("poller")
            self.assertEqual(blocked["status"], "uncertain")
            self.assertEqual(blocked["error"], "operation-uncertain")
            self.assertEqual(len(h.sts.calls), 1)

    def test_pending_state_written_before_sts_and_restart_blocks(self):
        h = Harness(self)
        seen_pending = {}
        contract = h.sts

        class InspectSTS:
            def assume_role(self, **kwargs):
                state_path = h.state_dir / "replay.json"
                doc = json.loads(state_path.read_text(encoding="utf-8"))
                seen_pending.update(doc["records"])
                return contract.assume_role(**kwargs)

        h.broker.sts_client_factory = lambda base: InspectSTS()
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        rec = seen_pending["slot:poller"]
        self.assertEqual(rec["state"], "pending")
        self.assertEqual(rec["issuance"], 1)
        self.assertIn("retry_not_before", rec)
        # simulate crash-left pending state and restart: blocked, zero STS
        h2 = Harness(self)
        h2.state.records["slot:poller"] = dict(rec)
        h2.state.save()
        h2.broker.close()
        h2.build_broker()
        h2.sts.behavior = "ok"
        response = h2.slot_read("poller")
        self.assertEqual(response["status"], "uncertain")
        self.assertEqual(response["error"], "operation-uncertain")
        self.assertEqual(h2.sts.calls, [])
        final = json.loads((h2.state_dir / "replay.json").read_text(
            encoding="utf-8"))
        self.assertEqual(final["schema"], broker_mod.REPLAY_SCHEMA)

    def test_concurrent_requests_single_sts_call(self):
        h = Harness(self)
        h.sts.assume_role_delay = 0.05
        responses = []

        def call():
            responses.append(h.slot_read("poller"))

        threads = [threading.Thread(target=call) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(responses), 2)
        self.assertEqual(len(h.sts.calls), 1)
        statuses = sorted(row["status"] for row in responses)
        self.assertIn("ok", statuses)
        self.assertEqual(statuses[-1], "ok")

    def test_sts_ambiguous_responses_rejected_as_uncertain_no_file(self):
        for behavior in ("timeout", "429", "500", "missing_creds",
                         "bad_expiry", "short_expiry", "past_expiry",
                         "wrong_arn", "newline_secret"):
            with self.subTest(behavior=behavior):
                h = Harness(self)
                h.sts.behavior = behavior
                response = h.slot_read("poller")
                self.assertEqual(response["status"], "uncertain", response)
                self.assertEqual(response["error"], "sts-uncertain")
                self.assertEqual(len(h.sts.calls), 1)
                self.assertFalse(h.files["poller"]["slot"].exists())
                self.assertNotIn(SECRET_SENTINEL, json.dumps(response))

    def test_valid_assumed_role_arn_accepted_and_corrupt_state_rejected(self):
        h = Harness(self)
        h.sts.behavior = "valid_arn"
        response = h.slot_read("executor")
        self.assertEqual(response["status"], "ok", response)
        # corrupt state file on restart fails startup closed
        state_path = h.state_dir / "replay.json"
        state_path.write_text('{"schema":"wrong","records":{}}',
                              encoding="utf-8")
        if os.name == "posix":
            os.chmod(state_path, 0o600)
        h.broker.close()
        with self.assertRaises(broker_mod.BrokerError) as caught:
            h.build_broker()
        self.assertEqual(caught.exception.code, "state-invalid")


class ClientInvariantTests(unittest.TestCase):
    def _valid_slot_file(self, h, service="poller"):
        h.sts.behavior = "ok"
        with clean_env():
            snapshot = client.ensure_slot_credentials(
                h.client_config(service), now=h.clock.now(),
                transport=h.transport(service))
        return snapshot

    def test_client_environment_contamination_rejected_before_socket(self):
        h = Harness(self)
        contaminants = {
            "AWS_ACCESS_KEY_ID": "AKIA-CONTAMINANT",
            "AWS_SECRET_ACCESS_KEY": "contaminant-secret",
            "AWS_SESSION_TOKEN": "contaminant-token",
            "AWS_PROFILE": "contaminant",
            "AWS_DEFAULT_PROFILE": "contaminant",
            "AWS_SHARED_CREDENTIALS_FILE": "/not/dev/null/creds",
            "AWS_CONFIG_FILE": "/not/dev/null/config",
            "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI": "/v2/creds",
            "AWS_CONTAINER_CREDENTIALS_FULL_URI": "http://169.254.170.2/x",
            "AWS_WEB_IDENTITY_TOKEN_FILE": "/tmp/token",
            "AWS_ENDPOINT_URL": "https://evil.invalid",
            "AWS_ENDPOINT_URL_S3": "https://evil.invalid/s3",
            "AWS_CA_BUNDLE": "/evil/ca.pem",
            "AWS_DATA_PATH": "/evil/models",
            "AWS_USE_FIPS_ENDPOINT": "true",
            "AWS_USE_DUALSTACK_ENDPOINT": "true",
            "AWS_EC2_METADATA_SERVICE_ENDPOINT": "http://169.254.169.254",
            "AWS_EC2_METADATA_DISABLED": "false",
            "HTTP_PROXY": "http://proxy.invalid:3128",
            "HTTPS_PROXY": "http://proxy.invalid:3128",
            "ALL_PROXY": "socks5://proxy.invalid:1080",
            "NO_PROXY": "example.invalid",
            "AWS_REGION": "eu-west-1",
        }
        scenes = [{"AWS_EC2_METADATA_DISABLED": None}]
        for name, value in contaminants.items():
            scenes.append({name: value})
        for index, extra in enumerate(scenes):
            with self.subTest(scene=index, extra=extra):
                calls = []

                def spy(socket_path, frame):
                    calls.append(frame)
                    raise AssertionError("socket contacted")

                with clean_env(**extra):
                    with self.assertRaises(client.BrokerClientError) as caught:
                        client.ensure_slot_credentials(
                            h.client_config("poller"), now=h.clock.now(),
                            transport=spy)
                self.assertEqual(caught.exception.code,
                                 "ambiguous-environment")
                self.assertEqual(calls, [])
                self.assertEqual(h.sts.calls, [])

    def test_client_no_fallback_when_broker_down_revokes_pair(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        # poller is current uid on non-root POSIX or root WSL with real uid
        snapshot = self._valid_slot_file(h, "poller")
        self.assertEqual(snapshot["source"], "sts-broker")
        managed = Path(h.files["poller"]["slot"])
        self.assertTrue(managed.exists())
        self.assertTrue(Path(str(managed) + ".metadata.json").exists())
        calls = []

        def down(socket_path, frame):
            calls.append(frame)
            raise client.BrokerClientError("broker-unavailable")

        with clean_env():
            with self.assertRaises(client.BrokerClientError) as caught:
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now(),
                    transport=down)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        self.assertEqual(len(calls), 1)
        # ALTA 5/3 (ronda 3): the client rejects locally and never unlinks
        # the managed pair by path; the broker/owner cleans it under the
        # shared exclusion. The intact pair is still not served without OK.
        self.assertTrue(managed.exists())
        self.assertTrue(Path(str(managed) + ".metadata.json").exists())
        # no boto3 default session/STS built on the broker path
        sessions = []

        class ExplodingSession:
            def __init__(self, *a, **kw):
                sessions.append(kw)
                raise AssertionError("boto3 default session built")

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = ExplodingSession
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("AWS_")}
        env["AWS_EC2_METADATA_DISABLED"] = "true"
        env["AWS_CONFIG_FILE"] = os.devnull
        env["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
        with patch.dict(sys.modules, {"boto3": fake_boto3}), \
                clean_env():
            with self.assertRaises(client.BrokerClientError):
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now(),
                    transport=down)
        self.assertEqual(sessions, [])

    def test_client_rejects_ambiguous_managed_pairs_before_socket(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        snapshot = self._valid_slot_file(h, "poller")
        self.assertEqual(snapshot["source"], "sts-broker")
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        original_ini = target.read_bytes()
        original_sidecar = sidecar.read_bytes()

        def rewrite(path, data):
            path.write_bytes(data)
            os.chmod(path, 0o600)
            if os.name == "posix" and os.geteuid() == 0:
                os.chown(path, *h.identities["poller"])

        def expect_no_socket(code):
            calls = []

            def spy(socket_path, frame):
                calls.append(frame)
                raise AssertionError("socket contacted")

            with clean_env():
                with self.assertRaises(client.BrokerClientError) as caught:
                    client.ensure_slot_credentials(
                        h.client_config("poller"), now=h.clock.now(),
                        transport=spy)
            self.assertIn(caught.exception.code, code)
            self.assertEqual(calls, [])

        # sidecar missing => partial pair rejected locally without unlinking
        sidecar.unlink()
        expect_no_socket(("credentials-invalid",))
        self.assertTrue(target.exists())
        self.assertFalse(sidecar.exists())
        # credential file missing but sidecar present
        target.unlink(missing_ok=True)
        rewrite(sidecar, original_sidecar)
        expect_no_socket(("credentials-invalid",))
        self.assertFalse(target.exists())
        self.assertTrue(sidecar.exists())
        # restore then tamper generation mismatch: rejected, files untouched
        rewrite(target, original_ini)
        rewrite(sidecar, original_sidecar)
        row = json.loads(original_sidecar.decode())
        row["generation"] = "0" * 64
        rewrite(sidecar, json.dumps(row, sort_keys=True).encode())
        tampered_ini, tampered_meta = target.read_bytes(), sidecar.read_bytes()
        expect_no_socket(("credentials-invalid",))
        self.assertEqual(target.read_bytes(), tampered_ini)
        self.assertEqual(sidecar.read_bytes(), tampered_meta)
        # access key mismatch between INI and sidecar
        rewrite(target, original_ini)
        row = json.loads(original_sidecar.decode())
        row["access_key_id"] = "ASIA-OTHER"
        rewrite(sidecar, json.dumps(row, sort_keys=True).encode())
        expect_no_socket(("credentials-invalid",))
        self.assertTrue(target.exists())
        self.assertTrue(sidecar.exists())
        # extra sidecar field
        rewrite(target, original_ini)
        row = json.loads(original_sidecar.decode())
        row["extra"] = "x"
        rewrite(sidecar, json.dumps(row, sort_keys=True).encode())
        expect_no_socket(("credentials-invalid",))
        # put valid pair back for read_managed_credentials_v2 negatives
        rewrite(target, original_ini)
        rewrite(sidecar, original_sidecar)
        # H-1: an intact but expired pair is NOT a local dead end any
        # more: it is never used and never unlinked, but the broker is
        # asked for a new session (broker down => fail closed).
        row = json.loads(original_sidecar.decode())
        row["expires_at"] = (h.clock.now() - dt.timedelta(seconds=1)
                             ).isoformat()
        rewrite(sidecar, json.dumps(row, sort_keys=True).encode())
        expired_calls = []

        def broker_down(socket_path, frame):
            expired_calls.append(frame)
            raise client.BrokerClientError("broker-unavailable")

        with clean_env():
            with self.assertRaises(client.BrokerClientError) as caught:
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now(),
                    transport=broker_down)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        self.assertEqual(len(expired_calls), 1)
        self.assertTrue(target.exists())
        self.assertTrue(sidecar.exists())
        rewrite(target, original_ini)
        rewrite(sidecar, original_sidecar)
        row = json.loads(original_sidecar.decode())
        bad_rows = []
        for mutate in (
                {"schema": "wrong"}, {"role": "executor"},
                {"role_arn": broker_mod.EXECUTOR_ROLE_ARN},
                {"session_name": "custom"}, {"purpose": "operation"},
                {"operation_id": OP_A}, {"slot_sha256": "a" * 64},
                {"expires_at": (h.clock.now() - dt.timedelta(seconds=1)
                                ).isoformat()},
                {"expires_at": (h.clock.now() + dt.timedelta(seconds=901)
                                ).isoformat()},
                {"expires_at": "2026-12-17T12:15:00"}):
            bad_rows.append(dict(row, **mutate))
        for index, bad in enumerate(bad_rows):
            with self.subTest(sidecar_case=index):
                rewrite(sidecar, json.dumps(bad, sort_keys=True).encode())
                with self.assertRaises(creds.CredentialsError):
                    creds.read_managed_credentials_v2(
                        h.client_config("poller"), purpose="slot",
                        now=h.clock.now())
        rewrite(sidecar, original_sidecar)
        # INI tampering / invalid shapes
        bad_inis = [
            b"[default]\naws_access_key_id = X\n",
            b"[wrong]\naws_access_key_id = X\naws_secret_access_key = S\n"
            b"aws_session_token = T\nregion = us-east-1\n",
            original_ini.replace(b"us-east-1", b"eu-west-1"),
            original_ini.replace(b"region = us-east-1\n", b""),
            original_ini.replace(
                b"aws_access_key_id = ASIA-BROKER-SESSION-KEY",
                b"aws_access_key_id = ASIA-TAMPERED"),
        ]
        for index, bad_ini in enumerate(bad_inis):
            with self.subTest(ini_case=index):
                rewrite(target, bad_ini)
                with self.assertRaises(creds.CredentialsError):
                    creds.read_managed_credentials_v2(
                        h.client_config("poller"), purpose="slot",
                        now=h.clock.now())
        rewrite(target, original_ini)

    def test_client_second_distinct_operation_after_previous_pair_processed(self):
        # ALTA 4: an intact managed pair from operation A must NOT be
        # treated as an error for operation B; B is requested and processed
        # in the same cycle (state still in place while asking the broker).
        h = Harness(self, validate_directories=False)
        op_a = observe_operation(OP_A, not_before=h.clock.now(),
                                 claim_before=h.clock.now() + MAX_WINDOW)
        pins_a = h.publish_operation(op_a)
        with clean_env():
            first = client.ensure_operation_credentials(
                h.client_config("executor"), op_a, pins_a,
                now=h.clock.now(), transport=h.transport("executor"))
        manager = Path(h.files["executor"]["operation"])
        self.assertTrue(manager.exists())
        first_generation = first["generation"]
        op_b = observe_operation(OP_B, sequence=2,
                                 not_before=h.clock.now(),
                                 claim_before=h.clock.now() + MAX_WINDOW)
        pins_b = h.publish_operation(op_b)
        seen = []

        def observing_transport(socket_path, frame):
            h.clock.advance(1)
            seen.append(frame)
            return h.transport("executor")(socket_path, frame)

        with clean_env():
            second = client.ensure_operation_credentials(
                h.client_config("executor"), op_b, pins_b,
                now=h.clock.now, transport=observing_transport)
        self.assertEqual(len(seen), 1)
        self.assertEqual(second["operation_id"], OP_B)
        self.assertEqual(second["slot_sha256"], pins_b["slot"]["sha256"])
        self.assertNotEqual(second["session_name"], first["session_name"])
        self.assertEqual(len(h.sts.calls), 2)
        self.assertTrue(manager.exists())
        sidecar = json.loads(Path(
            str(manager) + ".metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(sidecar["operation_id"], OP_B)
        self.assertEqual(sidecar["slot_sha256"], pins_b["slot"]["sha256"])

    def test_client_ambiguous_operation_pair_still_rejected_before_socket(self):
        # ALTA 4: tampered/ambiguous pair (not a coherent previous
        # operation) is still rejected locally and revoked without socket.
        h = Harness(self, validate_directories=False)
        op_a = observe_operation(OP_A, not_before=h.clock.now(),
                                 claim_before=h.clock.now() + MAX_WINDOW)
        pins_a = h.publish_operation(op_a)
        with clean_env():
            client.ensure_operation_credentials(
                h.client_config("executor"), op_a, pins_a,
                now=h.clock.now(), transport=h.transport("executor"))
        manager = Path(h.files["executor"]["operation"])
        sidecar = Path(str(manager) + ".metadata.json")
        row = json.loads(sidecar.read_text(encoding="utf-8"))
        row["generation"] = "0" * 64
        sidecar.write_text(json.dumps(row, sort_keys=True), encoding="utf-8")
        os.chmod(sidecar, 0o600)
        if os.name == "posix" and os.geteuid() == 0:
            os.chown(sidecar, *h.identities["executor"])
        op_b = observe_operation(OP_B, sequence=2,
                                 not_before=h.clock.now(),
                                 claim_before=h.clock.now() + MAX_WINDOW)
        pins_b = h.publish_operation(op_b)
        calls = []

        def spy(socket_path, frame):
            calls.append(frame)
            raise AssertionError("socket contacted")

        with clean_env():
            with self.assertRaises(client.BrokerClientError) as caught:
                client.ensure_operation_credentials(
                    h.client_config("executor"), op_b, pins_b,
                    now=h.clock.now(), transport=spy)
        self.assertEqual(caught.exception.code, "credentials-invalid")
        self.assertEqual(calls, [])
        # Rejected locally; the client never unlinks by path, and the
        # tampered pair is never served.
        self.assertTrue(manager.exists())
        self.assertTrue(sidecar.exists())

    def test_client_rejects_response_metadata_mismatch_and_revokes(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        with clean_env():
            first = client.ensure_slot_credentials(
                h.client_config("poller"), now=h.clock.now(),
                transport=h.transport("poller"))
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        self.assertTrue(target.exists())
        original_ini = target.read_bytes()
        original_meta = sidecar.read_bytes()
        # tampered broker response metadata must fail closed (no unlink)
        base_response = {
            "schema": broker_mod.RESPONSE_SCHEMA, "status": "ok",
            "error": None, "service": "poller", "purpose": "slot-read",
            "role": "poller", "role_arn": broker_mod.POLLER_ROLE_ARN,
            "credentials_file": str(target),
            "access_key_id": first["access_key_id"],
            "expires_at": first["expires_at"].astimezone(
                dt.timezone.utc).isoformat(),
            "generation": first["generation"],
            "session_name": first["session_name"],
            "operation_id": None, "slot_sha256": None,
            "source_identity": None,
        }
        for index, mutate in enumerate((
                {"generation": "0" * 64},
                {"access_key_id": "ASIA-OTHER"},
                {"expires_at": (h.clock.now() + dt.timedelta(seconds=899)
                                ).astimezone(dt.timezone.utc).isoformat()},
                {"role": "executor"},
                {"role_arn": broker_mod.EXECUTOR_ROLE_ARN},
                {"purpose": "operation"},
                {"credentials_file": "/tmp/other"},
                {"operation_id": OP_A},
                {"slot_sha256": "a" * 64},
                {"source_identity": "bakata-ha-e-s-0000000000000000"},
                {"session_name": "bad-name"})):
            with self.subTest(case=index):
                bad = dict(base_response, **mutate)
                raw = json.dumps(
                    bad, sort_keys=True, separators=(",", ":")).encode() + b"\n"
                with clean_env():
                    with self.assertRaises(client.BrokerClientError) as caught:
                        client.ensure_slot_credentials(
                            h.client_config("poller"), now=h.clock.now(),
                            transport=lambda spath, frame, r=raw: r)
                self.assertIn(caught.exception.code, (
                    "broker-protocol-invalid", "credentials-invalid"))
                # ALTA 5/3 (ronda 3): invalid response never unlinks by path.
                self.assertTrue(target.exists())
                self.assertTrue(sidecar.exists())
                self.assertEqual(target.read_bytes(), original_ini)
                self.assertEqual(sidecar.read_bytes(), original_meta)

    def test_audit_no_secrets_and_required_fields(self):
        h = Harness(self)
        operation = observe_operation(OP_A)
        pins = h.publish_operation(operation)
        response = h.operation_request("executor", operation, pins)
        self.assertEqual(response["status"], "ok", response)
        h.sts.behavior = "403"
        # second op fails definitively
        op_b = observe_operation(OP_B, sequence=2, not_before=h.clock.now(),
                                 claim_before=h.clock.now() + MAX_WINDOW)
        pins_b = h.publish_operation(op_b)
        failed = h.operation_request("executor", op_b, pins_b)
        self.assertEqual(failed["status"], "denied")
        events = h.read_audit_events()
        self.assertEqual(len(events), 2)
        for event in events:
            for field in ("time_utc", "peer_pid", "peer_uid", "peer_gid",
                          "service", "kind", "operation", "operation_id",
                          "pins_sha256", "slot_version_id", "slot_etag",
                          "slot_sha256", "policy_sha256", "policy_bytes",
                          "role_arn", "duration_seconds", "session_name",
                          "tags", "source_identity", "generation",
                          "expires_at", "status", "error"):
                self.assertIn(field, event)
        ok_event, fail_event = events
        self.assertEqual(ok_event["status"], "ok")
        self.assertEqual(ok_event["duration_seconds"], 900)
        self.assertEqual(ok_event["operation_id"], OP_A)
        self.assertEqual(ok_event["sts_request_id"], "req-ok-1")
        self.assertEqual(fail_event["status"], "denied")
        self.assertEqual(fail_event["error"], "sts-denied")
        self.assertEqual(fail_event["sts_request_id"], "req-403")
        self.assertEqual(fail_event["sts_http_status"], 403)
        self.assertEqual(fail_event["sts_error_code"], "AccessDenied")
        blob = json.dumps(events) + json.dumps(h.audit)
        status_file = h.state_dir / "replay.json"
        if status_file.exists():
            blob += status_file.read_text(encoding="utf-8")
        for sentinel in (SECRET_SENTINEL, TOKEN_SENTINEL,
                         BASE_SECRET_SENTINEL, BASE_TOKEN_SENTINEL):
            self.assertNotIn(sentinel, blob)
        self.assertNotIn(ok_event["operation_id"], json.dumps(
            {"secret": SECRET_SENTINEL}))

    def test_rate_limits_by_uid_and_sts_emissions(self):
        h = Harness(self, rate_limit=(2, 1))
        # first request consumes one request slot and one STS emission
        first = h.slot_read("executor")
        self.assertEqual(first["status"], "ok", first)
        self.assertEqual(len(h.sts.calls), 1)
        # second request: within margin; may be idempotent/denied but uses
        # 2nd request slot; no new STS
        second = h.slot_read("executor")
        self.assertEqual(len(h.sts.calls), 1)
        # third request in same minute exceeds requests_per_minute=2
        third = h.slot_read("executor")
        self.assertEqual(third["status"], "denied")
        self.assertEqual(third["error"], "rate-limited")
        self.assertEqual(len(h.sts.calls), 1)
        # sts_per_minute limit: different operation within same minute
        h2 = Harness(self, rate_limit=(10, 1))
        op_a = observe_operation(OP_A, not_before=h2.clock.now(),
                                 claim_before=h2.clock.now() + MAX_WINDOW)
        pins_a = h2.publish_operation(op_a)
        ok = h2.operation_request("executor", op_a, pins_a)
        self.assertEqual(ok["status"], "ok", ok)
        self.assertEqual(len(h2.sts.calls), 1)
        op_b = observe_operation(OP_B, sequence=2,
                                 not_before=h2.clock.now(),
                                 claim_before=h2.clock.now() + MAX_WINDOW)
        pins_b = h2.publish_operation(op_b)
        limited = h2.operation_request("executor", op_b, pins_b)
        self.assertEqual(limited["status"], "denied")
        self.assertEqual(limited["error"], "rate-limited")
        self.assertEqual(len(h2.sts.calls), 1)
        # state persisted pending? rate limit is before pending mutation
        self.assertNotIn("operation:" + OP_B, h2.state.records)

    def test_write_failure_uncertain_revokes_pair_and_no_partial(self):
        h = Harness(self)

        def failing_writer(path, ini_bytes, sidecar_row, **kw):
            raise creds.CredentialsError("credentials-write-failed")

        h.broker.pair_writer = failing_writer
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable")
        self.assertEqual(response["error"], "credentials-write-failed")
        self.assertFalse(h.files["poller"]["slot"].exists())
        self.assertFalse(Path(str(h.files["poller"]["slot"])
                              + ".metadata.json").exists())
        self.assertEqual(h.state.records["slot:poller"]["state"], "uncertain")
        # retry blocked until horizon, no second STS
        retry = h.slot_read("poller")
        self.assertEqual(retry["status"], "uncertain")
        self.assertEqual(len(h.sts.calls), 1)

    def test_symlink_and_foreign_temp_attacks_fail_closed(self):
        try:
            probe = Path(tempfile.mkdtemp()) / "probe"
            probe.symlink_to(probe)
            probe.unlink()
            can_symlink = True
        except (OSError, NotImplementedError):
            can_symlink = False
        if not can_symlink:
            self.skipTest("symlink creation unavailable on this host")
        h = Harness(self, fake_writer=False, validate_directories=False)
        target = Path(h.files["poller"]["slot"])
        outside = h.base / "outside-target"
        outside.write_text("outside-untouched", encoding="utf-8")
        target.symlink_to(outside)
        os.unlink(str(target) + ".metadata.json") if Path(
            str(target) + ".metadata.json").exists() else None
        response = h.slot_read("poller")
        # O_NOFOLLOW/O_EXCL+replace never writes through the symlink
        self.assertEqual(response["status"], "ok", response)
        self.assertFalse(target.is_symlink())
        self.assertEqual(outside.read_text(encoding="utf-8"),
                         "outside-untouched")
        # unsafe pre-existing temp (directory entry) is not destroyed
        h2 = Harness(self, fake_writer=False, validate_directories=False)
        temp = h2.files["poller"]["slot"].parent / ".aws-credentials.new"
        temp.mkdir()
        response = h2.slot_read("poller")
        self.assertEqual(response["status"], "unavailable")
        self.assertEqual(response["error"], "credentials-write-failed")
        self.assertTrue(temp.is_dir())
        self.assertEqual(len(h2.sts.calls), 1)

    @unittest.skipUnless(os.name == "posix", "POSIX custody modes only")
    def test_posix_mode_and_custody_on_managed_file(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        # non-root can only deliver poller (uid=current); root covers all
        snapshot = self._valid_slot_file(h, "poller")
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        for path in (target, sidecar):
            info = os.stat(path)
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
            self.assertEqual(info.st_uid, h.identities["poller"][0])
        # mode widening rejects and revokes
        os.chmod(target, 0o644)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials_v2(
                h.client_config("poller"), purpose="slot",
                now=h.clock.now())
        self.assertEqual(caught.exception.code, "credentials-custody-invalid")

    def test_activated_socket_rejects_bad_activation_env(self):
        if os.name != "posix" or not hasattr(socket, "SO_PEERCRED"):
            self.skipTest("POSIX SO_PEERCRED only")
        bad_envs = [
            {"LISTEN_PID": str(os.getpid() + 1), "LISTEN_FDS": "1"},
            {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "2"},
            {"LISTEN_PID": str(os.getpid()), "LISTEN_FDS": "0"},
        ]
        for env in bad_envs:
            with self.subTest(env=env):
                with patch.dict(os.environ, env, clear=False):
                    with self.assertRaises(broker_mod.BrokerError) as caught:
                        broker_mod.activated_socket()
                self.assertEqual(caught.exception.code,
                                 "socket-activation-invalid")

    def test_limits_request_response_frames(self):
        h = Harness(self)
        # valid request max size rejection / acceptance boundaries
        req = client.build_request(kind="slot.read")
        frame = client.encode_request(req)
        self.assertLessEqual(len(frame) - 1, 4096)
        # oversized raw frame rejected
        response = h.process("executor", b"x" * 4097 + b"\n")
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "invalid-request")
        # client parser limits
        for raw in (b"", b"{}\n", b"x" * 4098,
                    json.dumps({"schema": broker_mod.RESPONSE_SCHEMA}).encode() + b"\n"):
            with self.assertRaises(client.BrokerClientError):
                client._parse_response(raw)
        # TTL boundary exact
        for ttl in (900.0, True, 899, 901):
            bad = dict(req, ttl_seconds=ttl)
            response = h.process("executor", json.dumps(
                bad, sort_keys=True, separators=(",", ":")).encode() + b"\n")
            self.assertEqual(response["error"], "invalid-request")


class BrokerUnitBindingTests(unittest.TestCase):
    def _text(self, name):
        return (AGENT_DIR / "systemd" / name).read_text(encoding="utf-8")

    def test_new_broker_units_are_inert_and_hardened(self):
        for name in ("bakata-host-agent-sts-broker.service",
                     "bakata-host-agent-sts-broker.socket"):
            text = self._text(name)
            self.assertIn("NOT installed", text)
            self.assertIn("PROPOSAL", text)
        sock = self._text("bakata-host-agent-sts-broker.socket")
        for fragment in (
                "ListenStream=/run/bakata-host-agent-sts-broker/sts.sock",
                "SocketUser=root", "SocketGroup=root", "SocketMode=0666",
                "DirectoryMode=0755", "Accept=no", "Backlog=8",
                "RemoveOnStop=yes", "WantedBy=sockets.target"):
            self.assertIn(fragment, sock)
        svc = self._text("bakata-host-agent-sts-broker.service")
        for fragment in (
                "Type=simple", "User=root", "Group=root",
                "Requires=bakata-host-agent-sts-broker.socket",
                "After=network-online.target "
                "bakata-host-agent-sts-broker.socket",
                "NoNewPrivileges=true", "ProtectSystem=strict",
                "ProtectHome=true", "PrivateTmp=true", "PrivateDevices=true",
                "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
                "RestrictNamespaces=true", "LockPersonality=true",
                "SystemCallArchitectures=native", "LimitCORE=0",
                "UMask=0077", "MemoryMax=192M", "TasksMax=32",
                "CapabilityBoundingSet=CAP_CHOWN CAP_DAC_OVERRIDE CAP_FOWNER",
                "ReadWritePaths=/var/lib/bakata/host-agent-broker "
                "/var/lib/bakata/host-agent-poller "
                "/var/lib/bakata/host-agent /var/lib/bakata/host-agent-stage",
                "ReadOnlyPaths=/opt/bakata-host-agent "
                "/etc/bakata/host-agent /etc/bakata/host-agent-broker",
                "AWS_EC2_METADATA_DISABLED=true",
                "AWS_CONFIG_FILE=/dev/null",
                "AWS_SHARED_CREDENTIALS_FILE=/dev/null",
                "host_agent_sts_broker.py --config "
                "/etc/bakata/host-agent-broker/broker.json"):
            self.assertIn(fragment, svc)

    def test_existing_units_carry_broker_client_env_and_no_new_privilege(self):
        for name in ("bakata-host-agent-poller@.service",
                     "bakata-host-agent-executor@.service",
                     "bakata-host-agent-stage@.service",
                     "bakata-host-agent@.service"):
            text = self._text(name)
            self.assertIn("Environment=AWS_EC2_METADATA_DISABLED=true", text)
            self.assertIn("Environment=AWS_CONFIG_FILE=/dev/null", text)
            self.assertIn("Environment=AWS_SHARED_CREDENTIALS_FILE=/dev/null", text)
            self.assertIn("--credentials-config", text)
            self.assertNotIn("CapabilityBoundingSet=CAP_", text)
            if "stage" not in name:
                self.assertNotIn("User=root", text)

    def test_cli_broker_factory_legacy_manual_flag_explicit(self):
        import host_agent_cli as cli
        # default factory without config fails closed
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("AWS_")
               and k != cli.CREDENTIALS_CONFIG_ENV}
        env["AWS_EC2_METADATA_DISABLED"] = "true"
        env["AWS_CONFIG_FILE"] = os.devnull
        env["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
        with patch.dict(os.environ, env, clear=True):
            factory = cli._default_session_policy_client_factory(HOST, None)
            with self.assertRaises(sp.SessionPolicyUnavailable):
                factory(observe_operation())
        # parser requires config or explicit --legacy-manual for poll
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["poll", "--no-stage", "--registry", "x",
                          "--state-dir", str(Path(tempfile.mkdtemp()))])
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["poll", "--legacy-manual", "--credentials-config",
                          "/etc/bakata/x.json", "--registry", "x",
                          "--state-dir", str(Path(tempfile.mkdtemp()))])


class CliBrokerIntegrationTests(unittest.TestCase):
    def _custody(self, path):
        info = os.stat(path)
        return (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))

    def _fake_boto3(self):
        sessions = []
        services = []

        class RecordingSession:
            def __init__(self, *args, **kwargs):
                sessions.append(dict(kwargs))

            def client(self, service, **kwargs):
                services.append(service)
                if service in ("sts", "ssm", "ssmmessages"):
                    raise AssertionError(
                        "unexpected AWS client in broker mode: " + service)
                return types.SimpleNamespace(service=service)

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = RecordingSession
        fake_config_module = types.ModuleType("botocore.config")

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_config_module.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config_module
        modules = {"boto3": fake_boto3, "botocore": fake_botocore,
                   "botocore.config": fake_config_module}
        return sessions, services, modules

    def test_cli_provisioned_slot_and_operation_use_broker_no_sts(self):
        import host_agent_cli as cli
        h = Harness(self)
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        h.clock.start = base_now
        h.clock.current = base_now
        operation = observe_operation(OP_A, not_before=base_now,
                                      claim_before=base_now + MAX_WINDOW)
        h.publish_operation(operation)
        poller_cfg = h.write_client_config("poller")
        executor_cfg = h.write_client_config("executor")
        sessions, services, modules = self._fake_boto3()
        delivery = types.SimpleNamespace(
            version_id=h.s3.version_id,
            sha256=hashlib.sha256(envelope.canonical(operation)).hexdigest(),
            etag=h.s3.etag)
        with patch.dict(sys.modules, modules), clean_env():
            with patch.object(
                    client, "send_frame",
                    side_effect=lambda path, frame, **kw:
                    h.transport("poller")(path, frame)):
                s3 = cli._client(
                    None, "poller", str(poller_cfg),
                    config_custody=self._custody(poller_cfg))
            self.assertEqual(s3.service, "s3")
            self.assertEqual(len(h.sts.calls), 1)
            factory = cli._default_session_policy_client_factory(
                HOST, None, credentials_config=str(executor_cfg),
                required=True, config_service="executor",
                config_custody=self._custody(executor_cfg))
            factory.bind_delivery(delivery)
            with patch.object(
                    client, "send_frame",
                    side_effect=lambda path, frame, **kw:
                    h.transport("executor")(path, frame)):
                narrowed = factory(operation)
            self.assertEqual(narrowed.service, "s3")
            self.assertEqual(len(h.sts.calls), 2)
        self.assertEqual(services, ["s3", "s3"])
        self.assertEqual(len(sessions), 2)
        for kwargs in sessions:
            self.assertEqual(kwargs["aws_access_key_id"],
                             "ASIA-BROKER-SESSION-KEY")
            self.assertEqual(kwargs["region_name"], "us-east-1")
            self.assertNotIn("profile_name", kwargs)
        # audit events and sidecars carry no secret sentinels (the managed
        # INI file itself legitimately holds the broker tssued terna)
        blob = json.dumps(h.read_audit_events()) + json.dumps(
            [call["sidecar"] for call in h.writer_calls])
        for sentinel in (SECRET_SENTINEL, TOKEN_SENTINEL,
                         BASE_SECRET_SENTINEL, BASE_TOKEN_SENTINEL):
            self.assertNotIn(sentinel, blob)
        # the managed sidecar in writer_calls contains no secret and the
        # INI is written with the exact managed format
        for call in h.writer_calls:
            self.assertNotIn(SECRET_SENTINEL, json.dumps(call["sidecar"]))
            self.assertNotIn(TOKEN_SENTINEL, json.dumps(call["sidecar"]))
            self.assertIn(b"aws_secret_access_key = ", call["ini"])
            self.assertTrue(call["ini"].startswith(b"[default]\n"))

    def test_cli_broker_factory_broker_down_fails_closed_no_boto3(self):
        import host_agent_cli as cli
        h = Harness(self)
        operation = observe_operation(OP_A)
        h.publish_operation(operation)
        executor_cfg = h.write_client_config("executor")
        sessions = []

        class ExplodingSession:
            def __init__(self, *args, **kwargs):
                sessions.append(kwargs)
                raise AssertionError("boto3 session built while broker down")

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = ExplodingSession
        env_clean = clean_env()
        with patch.dict(sys.modules, {"boto3": fake_boto3}), env_clean:
            factory = cli._default_session_policy_client_factory(
                HOST, None, credentials_config=str(executor_cfg),
                required=True, config_service="executor",
                config_custody=self._custody(executor_cfg))
            delivery = types.SimpleNamespace(
                version_id=h.s3.version_id,
                sha256=hashlib.sha256(
                    envelope.canonical(operation)).hexdigest(),
                etag=h.s3.etag)
            factory.bind_delivery(delivery)

            def down(socket_path, frame, **kw):
                raise client.BrokerClientError("broker-unavailable")

            with patch.object(client, "send_frame", side_effect=down):
                with self.assertRaises(sp.SessionPolicyUnavailable) as caught:
                    factory(operation)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        self.assertEqual(sessions, [])
        self.assertEqual(h.sts.calls, [])
        self.assertFalse(h.files["executor"]["operation"].exists())
        self.assertFalse(Path(
            str(h.files["executor"]["operation"]) + ".metadata.json").exists())

    def test_cli_broker_factory_without_delivery_pins_fails_closed(self):
        import host_agent_cli as cli
        h = Harness(self)
        operation = observe_operation(OP_A)
        h.publish_operation(operation)
        executor_cfg = h.write_client_config("executor")
        sessions, _services, modules = self._fake_boto3()
        with patch.dict(sys.modules, modules), clean_env():
            factory = cli._default_session_policy_client_factory(
                HOST, None, credentials_config=str(executor_cfg),
                required=True, config_service="executor",
                config_custody=self._custody(executor_cfg))
            with patch.object(
                    client, "send_frame",
                    side_effect=AssertionError("socket contacted")):
                with self.assertRaises(sp.SessionPolicyUnavailable):
                    factory(operation)
        self.assertEqual(sessions, [])
        self.assertEqual(h.sts.calls, [])


@unittest.skipUnless(os.name == "posix",
                     "POSIX/WSL real SO_PEERCRED evidence only")
class PosixPeerCredEvidenceTests(unittest.TestCase):
    """WSL/POSIX real socket + SO_PEERCRED with two configurable UIDs.

    Runs only as root with real distinct service UIDs/GIDs available (the
    WSL Ubuntu distro has bakata-poller/bakata-executor and root). On
    non-root POSIX or Windows these tests skip honestly; the offline
    parity is covered by the fake-peer tests above.
    """

    def setUp(self):
        if os.geteuid() != 0:
            self.skipTest("requires WSL/root euid 0 for real UIDs")
        import pwd
        try:
            self.poller = pwd.getpwnam("bakata-poller")
            self.executor = pwd.getpwnam("bakata-executor")
        except KeyError:
            self.skipTest("bakata-poller/bakata-executor users absent")
        self.h = Harness(self, fake_writer=False, validate_directories=True)
        self.assertTrue(self.h.is_root_posix)

    def test_socket_activation_peercred_matrix_and_custody(self):
        # Prepare socket file/dir exactly like the proposed socket unit.
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.h.socket_path))
        os.chmod(self.h.socket_path, 0o666)
        os.chmod(self.h.run_dir, 0o755)
        os.chown(self.h.run_dir, 0, 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.h.socket_path).st_mode),
                         0o666)
        self.assertEqual(stat.S_IMODE(os.stat(self.h.run_dir).st_mode),
                         0o755)
        server.listen(8)
        fd = server.fileno()
        # Write a slot with an observe operation for executor operation.
        # child clock matches the host real UTC second so the client's
        # default real-clock expiry validation accepts NOW+900.
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        operation = observe_operation(OP_A, not_before=base_now,
                                     claim_before=base_now + MAX_WINDOW)
        pins = self.h.publish_operation(operation)
        stage_op = stage_operation(OP_B, digest=DIGEST,
                                   not_before=base_now,
                                   claim_before=base_now + MAX_WINDOW)
        # The child broker needs the durable lifetime lock; release the
        # in-process harness broker before starting it.
        self.h.broker.close()
        # server script injects fakes and uses real broker activated_socket
        script = self.h.base / "serve_test_broker.py"
        op_file = self.h.base / "slot-payload.bin"
        op_file.write_bytes(envelope.canonical(operation))
        op_file.chmod(0o644)
        calls_file = self.h.base / "sts-calls.jsonl"
        audit_file = self.h.base / "audit-events.jsonl"
        script.write_text(
            "import json, os, sys, datetime as dt\n"
            "sys.path.insert(0, %r)\n"
            "import host_agent_sts_broker as b\n"
            "import host_agent_envelope as e\n"
            "os.environ['LISTEN_PID'] = str(os.getpid())\n"
            "os.environ['LISTEN_FDS'] = '1'\n"
            "fd = int(sys.argv[1])\n"
            "if fd != 3:\n"
            "    os.dup2(fd, 3)\n"
            "sock = b.activated_socket()\n"
            "slot_file = %r\n"
            "class Body:\n"
            "    def __init__(self, data): self.data = data; self.p = 0\n"
            "    def read(self, n=-1):\n"
            "        if n is None or n < 0: n = len(self.data) - self.p\n"
            "        out = self.data[self.p:self.p+n]; self.p += len(out); return out\n"
            "    def close(self): pass\n"
            "class S3:\n"
            "    def get_object(self, **kw):\n"
            "        raw = open(slot_file, 'rb').read()\n"
            "        return {'Body': Body(raw), 'ContentLength': len(raw),\n"
            "                'ContentType': 'application/json',\n"
            "                'ServerSideEncryption': 'AES256',\n"
            "                'ChecksumSHA256': e.checksum(raw),\n"
            "                'VersionId': %r, 'ETag': %r,\n"
            "                'DeleteMarker': False}\n"
            "class STS:\n"
            "    def assume_role(self, **kw):\n"
            "        with open(%r, 'a') as f:\n"
            "            f.write(json.dumps(kw, sort_keys=True) + '\\n')\n"
            "        exp = dt.datetime.fromisoformat(%r) + dt.timedelta(seconds=900)\n"
            "        return {'Credentials': {\n"
            "            'AccessKeyId': 'ASIA-REAL-SOCKET',\n"
            "            'SecretAccessKey': %r, 'SessionToken': %r,\n"
            "            'Expiration': exp},\n"
            "            'ResponseMetadata': {'RequestId': 'req-sock'}}\n"
            "def now():\n"
            "    return dt.datetime.fromisoformat(%r)\n"
            "def mono(): return 0.0\n"
            "def base(wall):\n"
            "    return {'access_key_id': 'ASIA-BASE',\n"
            "            'secret_access_key': %r, 'session_token': %r,\n"
            "            'expires_at': wall + dt.timedelta(seconds=900)}\n"
            "def audit(ev):\n"
            "    with open(%r, 'a') as f:\n"
            "        f.write(json.dumps(ev, sort_keys=True) + '\\n')\n"
            "broker = b.from_config_path(%r, expected_uid=0,\n"
            "    now=now, monotonic=mono, base_provider=base,\n"
            "    s3_client_factory=lambda x: S3(),\n"
            "    sts_client_factory=lambda x: STS(),\n"
            "    audit_sink=audit, validate_directories=True)\n"
            "open(%r, 'w').write('ready')\n"
            "broker.serve(sock)\n" % (
                str(AGENT_DIR), str(op_file), SLOT_VERSION, ETAG,
                str(calls_file), base_now.isoformat(), SECRET_SENTINEL,
                TOKEN_SENTINEL, base_now.isoformat(),
                BASE_SECRET_SENTINEL, BASE_TOKEN_SENTINEL, str(audit_file),
                str(self.h.config_path),
                str(self.h.base / "ready")))
        # The child must be able to read temp script/config: base 0755,
        # config 0600 root owned; child runs as root.
        proc = subprocess.Popen(
            [sys.executable, str(script), str(fd)],
            pass_fds=(fd,), cwd=str(self.h.base),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def stop_child():
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            for pipe in (proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except Exception:
                    pass

        self.addCleanup(stop_child)
        ready = self.h.base / "ready"
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                self.fail("broker test child exited: %s" %
                          (proc.stderr.read() if proc.stderr else ""))
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "broker child did not become ready")
        # client config files per service custody (root:group 0640)
        poller_cfg = self.h.base / "client-poller.json"
        executor_cfg = self.h.base / "client-executor.json"
        stage_cfg = self.h.base / "client-stage.json"
        _write(poller_cfg, json.dumps(self.h.client_config("poller"),
                                      sort_keys=True), 0o640)
        _write(executor_cfg, json.dumps(self.h.client_config("executor"),
                                        sort_keys=True), 0o640)
        _write(stage_cfg, json.dumps(self.h.client_config("stage"),
                                     sort_keys=True), 0o600)
        os.chown(poller_cfg, 0, self.poller.pw_gid)
        os.chown(executor_cfg, 0, self.executor.pw_gid)
        os.chown(stage_cfg, 0, 0)
        # Ensure group names exist for service config custody; if not,
        # use explicit custody triple via a wrapper (honest adaptation).
        client_script = (
            "import json, os, sys\n"
            "sys.path.insert(0, %r)\n"
            "from pathlib import Path\n"
            "import host_agent_broker_client as c\n"
            "kind = sys.argv[1]\n"
            "cfg_path = sys.argv[2]\n"
            "service = sys.argv[3]\n"
            "if kind == 'slot':\n"
            "    snap = c.ensure_slot_credentials(cfg_path, service=service)\n"
            "else:\n"
            "    op = json.loads(Path(sys.argv[4]).read_text())\n"
            "    pins = json.loads(sys.argv[5])\n"
            "    snap = c.ensure_operation_credentials(cfg_path, op, pins,\n"
            "        service=service)\n"
            "print(json.dumps({'access_key_id': snap['access_key_id'],\n"
            "    'generation': snap['generation'],\n"
            "    'purpose': snap['purpose'],\n"
            "    'role': snap['role'],\n"
            "    'source': snap['source'], 'file': snap['credentials_file']},\n"
            "    sort_keys=True))\n") % str(AGENT_DIR)
        client_script_path = self.h.base / "client-test.py"
        _write(client_script_path, client_script, 0o644)
        op_file.chmod(0o644)
        pins_json = json.dumps(pins, sort_keys=True)

        def child_env():
            env = {k: v for k, v in os.environ.items()
                   if not k.upper().startswith("AWS_")}
            env["AWS_EC2_METADATA_DISABLED"] = "true"
            env["AWS_CONFIG_FILE"] = os.devnull
            env["AWS_SHARED_CREDENTIALS_FILE"] = os.devnull
            return env

        def run_as(user_uid, user_gid, args):
            def demote():
                os.setgroups([])
                os.setgid(user_gid)
                os.setuid(user_uid)
            return subprocess.run(
                args, capture_output=True, text=True, env=child_env(),
                cwd=str(self.h.base), preexec_fn=demote, timeout=20)

        base_cmd = [sys.executable, str(client_script_path)]
        uid = self.poller.pw_uid
        gid = self.poller.pw_gid
        # poller slot.read OK via real SO_PEERCRED (real service custody)
        poller = run_as(
            uid, gid, base_cmd + ["slot", str(poller_cfg), "poller"])
        self.assertEqual(poller.returncode, 0, poller.stderr)
        poller_json = json.loads(poller.stdout)
        self.assertEqual(poller_json["access_key_id"], "ASIA-REAL-SOCKET")
        self.assertEqual(poller_json["purpose"], "slot-read")
        managed = self.h.files["poller"]["slot"]
        self.assertEqual(stat.S_IMODE(os.stat(managed).st_mode), 0o600)
        self.assertEqual(os.stat(managed).st_uid, uid)
        # executor slot.read OK and observe operation OK
        executor = run_as(
            self.executor.pw_uid, self.executor.pw_gid,
            base_cmd + ["slot", str(executor_cfg), "executor"])
        self.assertEqual(executor.returncode, 0, executor.stderr)
        op_res = run_as(
            self.executor.pw_uid, self.executor.pw_gid,
            base_cmd + ["operation", str(executor_cfg), "executor",
                        str(op_file), pins_json])
        self.assertEqual(op_res.returncode, 0, op_res.stderr)
        op_out = json.loads(op_res.stdout)
        self.assertEqual(op_out["purpose"], "operation")
        self.assertEqual(op_out["role"], "executor")
        managed_exec = self.h.files["executor"]["operation"]
        self.assertEqual(stat.S_IMODE(os.stat(managed_exec).st_mode), 0o600)
        self.assertEqual(os.stat(managed_exec).st_uid,
                         self.executor.pw_uid)
        # executor requesting release.stage must be rejected without file
        stage_pins = {
            "slot": {"version_id": SLOT_VERSION,
                     "sha256": hashlib.sha256(
                         envelope.canonical(stage_op)).hexdigest(),
                     "etag": ETAG},
            "approval": dict(stage_op["approval"]),
        }
        stage_op_file = self.h.base / "stage-op.json"
        _write(stage_op_file, json.dumps(stage_op, sort_keys=True), 0o644)
        denied = run_as(
            self.executor.pw_uid, self.executor.pw_gid,
            base_cmd + ["operation", str(executor_cfg), "executor",
                        str(stage_op_file), json.dumps(stage_pins,
                                                       sort_keys=True)])
        self.assertNotEqual(denied.returncode, 0)
        # Denied operation does not disturb the previously issued pair.
        self.assertTrue(self.h.files["executor"]["operation"].exists())
        kept_exec = creds.read_managed_credentials_v2(
            json.loads(executor_cfg.read_text(encoding="utf-8")),
            purpose="operation", role="executor",
            now=dt.datetime.now(dt.timezone.utc), operation_id=OP_A,
            slot_sha256=pins["slot"]["sha256"])
        self.assertEqual(kept_exec["operation_id"], OP_A)
        # root stage: slot.read OK
        root_slot = run_as(0, 0, base_cmd + [
            "slot", str(stage_cfg), "stage"])
        self.assertEqual(root_slot.returncode, 0, root_slot.stderr)
        # root stage observe is rejected before slot/STS
        stage_observe_denied = run_as(0, 0, base_cmd + [
            "operation", str(stage_cfg), "stage", str(op_file),
            pins_json])
        self.assertNotEqual(stage_observe_denied.returncode, 0)
        # root stage release.stage OK: server reads the new slot payload
        _write(op_file, envelope.canonical(stage_op), 0o644)
        root_stage = run_as(0, 0, base_cmd + [
            "operation", str(stage_cfg), "stage", str(stage_op_file),
            json.dumps(stage_pins, sort_keys=True)])
        self.assertEqual(root_stage.returncode, 0, root_stage.stderr)
        stage_out = json.loads(root_stage.stdout)
        self.assertEqual(stage_out["purpose"], "operation")
        managed_stage = self.h.files["stage"]["operation"]
        self.assertEqual(stat.S_IMODE(os.stat(managed_stage).st_mode), 0o600)
        self.assertEqual(os.stat(managed_stage).st_uid, 0)
        # unauthorized nobody is closed without response or file (config
        # passed as dict so file custody is not the confound)
        nobody_script = (
            "import json, sys\n"
            "sys.path.insert(0, %r)\n"
            "import host_agent_broker_client as c\n"
            "c.ensure_slot_credentials(json.loads(sys.argv[1]))\n"
            % str(AGENT_DIR))
        nobody_path = self.h.base / "nobody-test.py"
        _write(nobody_path, nobody_script, 0o644)
        nobody_cfg = json.dumps(self.h.client_config("poller"),
                                sort_keys=True)
        nobody = run_as(65534, 65534, [
            sys.executable, str(nobody_path), nobody_cfg])
        self.assertNotEqual(nobody.returncode, 0)
        self.assertFalse(Path("/nonexistent").exists())
        calls = [json.loads(line) for line in
                 calls_file.read_text(encoding="utf-8").splitlines()
                 if line.strip()] if calls_file.exists() else []
        self.assertGreaterEqual(len(calls), 5)
        for call in calls:
            self.assertEqual(call["DurationSeconds"], 900)
            self.assertIn("Policy", call)
            self.assertNotIn("SecretAccessKey", json.dumps(call))
        events = [json.loads(line) for line in
                  audit_file.read_text(encoding="utf-8").splitlines()
                  if line.strip()] if audit_file.exists() else []
        self.assertTrue(any(e.get("error") == "unauthorized-peer"
                            and e.get("peer_uid") == 65534 for e in events))
        # custody checks with real service users (test ! -r)
        def access_check(user_uid, user_gid, path, readable):
            code = ("import os, sys; ok = os.access(sys.argv[1], os.R_OK);"
                    "sys.exit(0 if ok == %s else 1)" % bool(readable))
            return run_as(user_uid, user_gid, [
                sys.executable, "-c", code, str(path)])
        self.assertEqual(access_check(uid, gid, managed, True).returncode, 0)
        self.assertEqual(access_check(
            uid, gid, self.h.files["executor"]["slot"], False).returncode, 0)
        self.assertEqual(access_check(
            self.executor.pw_uid, self.executor.pw_gid,
            managed, False).returncode, 0)
        self.assertEqual(access_check(
            self.executor.pw_uid, self.executor.pw_gid,
            self.h.files["executor"]["slot"], True).returncode, 0)
        self.assertEqual(access_check(
            uid, gid, self.h.config_path, False).returncode, 0)
        self.assertEqual(access_check(
            uid, gid, self.h.state_dir, False).returncode, 0)
        # stop broker: client fails closed; it never unlinks the existing
        # publication by path (owner/shared exclusion cleanup), and the
        # pair remains unusable without a fresh broker OK.
        proc.terminate()
        proc.wait(timeout=5)
        server.close()
        stopped = run_as(
            uid, gid, base_cmd + ["slot", str(poller_cfg), "poller"])
        self.assertNotEqual(stopped.returncode, 0)
        self.assertTrue(Path(self.h.files["poller"]["slot"]).exists())
        self.assertTrue(Path(
            str(self.h.files["poller"]["slot"]) + ".metadata.json").exists())


def broker_base_signer_doc(**overrides):
    doc = {
        "schema": creds.BROKER_BASE_SIGNER_SCHEMA,
        "role": creds.BROKER_EMITTER_ROLE,
        "signer_command": [creds.BROKER_SIGNER_COMMAND],
        "signer_args": list(creds.BROKER_BASE_SIGNER_ARGS),
        "certificate": creds.BROKER_CERTIFICATE,
        "key": creds.BROKER_KEY,
        "trust_anchor": creds.BROKER_CA_BUNDLE,
        "trust_anchor_arn": creds.BROKER_TRUST_ANCHOR_ARN,
        "profile_arn": creds.BROKER_PROFILE_ARN,
        "emitter_role_arn": creds.BROKER_EMITTER_ROLE_ARN,
        "ttl_seconds": 900,
        "refresh_margin_seconds": 120,
        "region": "us-east-1",
    }
    doc.update(overrides)
    return doc


def resolved_broker_base_signer_doc(**overrides):
    doc = broker_base_signer_doc(
        trust_anchor_arn=RESOLVED_TRUST_ANCHOR_ARN,
        profile_arn=RESOLVED_PROFILE_ARN)
    doc.update(overrides)
    return doc


def legacy_v1_signer_doc(role="poller"):
    return {
        "schema": creds.SCHEMA,
        "role": role,
        "signer_command": [creds.BROKER_SIGNER_COMMAND],
        "signer_args": [
            "credential-process", "--certificate", "{certificate}",
            "--private-key", "{key}", "--region", "us-east-1",
            "--trust-anchor-arn", "arn:aws:rolesanywhere:us-east-1:"
            "765761474007:trust-anchor/other",
            "--profile-arn", "other-profile",
            "--role-arn", broker_mod.POLLER_ROLE_ARN,
            "--session-duration", "{ttl_seconds}"],
        "certificate": "/etc/bakata/host-agent/pki/poller/poller-client.pem",
        "key": "/etc/bakata/host-agent/pki/poller/poller-client.key",
        "trust_anchor": "/etc/bakata/host-agent/pki/host-agent-ca.pem",
        "profile_arn": "other-profile",
        "credentials_file": "/var/lib/bakata/host-agent-poller/aws-credentials",
        "ttl_seconds": 900,
        "refresh_margin_seconds": 120,
        "region": "us-east-1",
    }


class ReviewCorrectionTests(unittest.TestCase):
    # -- CRÍTICO 1 ------------------------------------------------------
    def test_d12_call_omits_source_identity_and_rejects_caller_tags(self):
        h = Harness(self)
        op = observe_operation(OP_A)
        pins = h.publish_operation(op)
        base = client.build_request(
            kind="operation", operation=op, operation_id=OP_A, pins=pins)
        # MEDIO: SourceIdentity is rejected by the real parser/entry point
        # with its own stable code (never reachable only via test-only extra).
        doc = dict(base, SourceIdentity="caller-identity")
        response = h.process("executor", json.dumps(
            doc, sort_keys=True, separators=(",", ":")).encode() + b"\n")
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "source-identity-not-settable")
        # Other caller fields remain generic invalid-request.
        doc = dict(base, Tags=[{"Key": "caller", "Value": "x"}])
        response = h.process("executor", json.dumps(
            doc, sort_keys=True, separators=(",", ":")).encode() + b"\n")
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "invalid-request")
        self.assertEqual(h.sts.calls, [])
        response = h.operation_request("executor", op, pins)
        self.assertEqual(response["status"], "ok", response)
        call = h.sts.calls[0]
        self.assertNotIn("SourceIdentity", call)
        self.assertEqual(call["Tags"], [
            {"Key": "bakata:host", "Value": HOST},
            {"Key": "bakata:service", "Value": "executor"},
            {"Key": "bakata:purpose", "Value": "observe"},
            {"Key": "bakata:operation_id", "Value": OP_A},
        ])
        self.assertIsNone(response["source_identity"])

    # -- ALTA 2 ---------------------------------------------------------
    def test_client_latency_fresh_clock_accepts_valid_issuance(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        h.clock.start = base_now
        h.clock.current = base_now

        def transport(socket_path, frame):
            h.clock.advance(1)
            response = h.process("poller", frame)
            return json.dumps(
                response, sort_keys=True, separators=(",", ":")).encode() \
                + b"\n"

        with clean_env():
            snapshot = client.ensure_slot_credentials(
                h.client_config("poller"), now=h.clock.now,
                transport=transport)
        self.assertEqual(snapshot["purpose"], "slot-read")
        self.assertTrue(Path(h.files["poller"]["slot"]).exists())
        self.assertEqual(len(h.sts.calls), 1)

    def test_client_response_loss_never_serves_local_pair(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        h.clock.start = base_now
        h.clock.current = base_now
        with clean_env():
            client.ensure_slot_credentials(
                h.client_config("poller"), now=h.clock.now(),
                transport=h.transport("poller"))
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        self.assertTrue(target.exists())
        # Renewal window, broker writes the renewed file but response is lost
        h.clock.advance(780)
        processed = []

        def lossy(socket_path, frame):
            response = h.process("poller", frame)
            processed.append(response["status"])
            raise client.BrokerClientError("broker-unavailable")

        with clean_env():
            with self.assertRaises(client.BrokerClientError) as caught:
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now(),
                    transport=lossy)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        self.assertEqual(processed, ["ok"])
        self.assertEqual(len(h.sts.calls), 2)
        # ALTA 5/3 (ronda 3): the client no longer unlinks the broker-published
        # generation B on response loss. Without a fresh OK the local pair is
        # never served; the retry gets idempotent metadata for the intact B
        # without another STS call.
        self.assertTrue(target.exists())
        self.assertTrue(sidecar.exists())
        with clean_env():
            with self.assertRaises(client.BrokerClientError):
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now(),
                    transport=lossy)
        self.assertEqual(len(h.sts.calls), 2)
        with clean_env():
            retried = client.ensure_slot_credentials(
                h.client_config("poller"), now=h.clock.now(),
                transport=h.transport("poller"))
        self.assertEqual(retried["session_name"][-2:], "-2")
        self.assertEqual(len(h.sts.calls), 2)
        self.assertTrue(target.exists())

    def test_broker_validates_fresh_clock_around_sts(self):
        h = Harness(self)

        class SlowValidSTS:
            def assume_role(self, **kwargs):
                time.sleep(0)
                h.clock.advance(10)
                return {
                    "Credentials": {
                        "AccessKeyId": "ASIA-SLOW",
                        "SecretAccessKey": SECRET_SENTINEL,
                        "SessionToken": TOKEN_SENTINEL,
                        "Expiration": h.clock.now() + dt.timedelta(
                            seconds=900)},
                    "ResponseMetadata": {"RequestId": "req-slow"}}

        h.broker.sts_client_factory = lambda base: SlowValidSTS()
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual(response["expires_at"],
                         (h.clock.now() + dt.timedelta(seconds=900)
                          ).isoformat())
        # Operation window crossing during the STS call is rejected around
        # the call (no file; uncertain durable state).
        h2 = Harness(self)
        op = observe_operation(
            OP_A, not_before=h2.clock.now(),
            claim_before=h2.clock.now() + dt.timedelta(seconds=300))
        pins = h2.publish_operation(op)

        class CrossingSTS:
            def assume_role(self, **kwargs):
                h2.clock.advance(400)
                return {
                    "Credentials": {
                        "AccessKeyId": "ASIA-CROSS",
                        "SecretAccessKey": SECRET_SENTINEL,
                        "SessionToken": TOKEN_SENTINEL,
                        "Expiration": h2.clock.now() + dt.timedelta(
                            seconds=900)}}

        h2.broker.sts_client_factory = lambda base: CrossingSTS()
        crossed = h2.operation_request("executor", op, pins)
        self.assertEqual(crossed["status"], "denied", crossed)
        self.assertEqual(crossed["error"], "operation-expired")
        self.assertFalse(h2.files["executor"]["operation"].exists())
        self.assertEqual(h2.state.records["operation:" + OP_A]["state"],
                         "uncertain")
        # Deadline alignment constants: client read budget covers the
        # complete broker signer/S3/STS budget; durable horizon covers the
        # last possible emission (fresh attempt + STS budget + 900 + skew).
        self.assertGreaterEqual(
            client.READ_TIMEOUT_SECONDS,
            creds.BROKER_END_TO_END_BUDGET_SECONDS)
        self.assertEqual(
            broker_mod.PENDING_RETRY_SECONDS,
            900 + creds.STS_REQUEST_BUDGET_SECONDS + 5)

    # -- ALTA 3 ---------------------------------------------------------
    def test_replay_revalidates_slot_epoch_window_before_idempotent_ok(self):
        h = Harness(self)
        op = observe_operation(OP_A)
        pins = h.publish_operation(op)
        first = h.operation_request("executor", op, pins)
        self.assertEqual(first["status"], "ok", first)
        second = h.operation_request("executor", op, pins)
        if not h.fake_writer:
            self.assertEqual(second["status"], "ok", second)
            self.assertTrue(any(e.get("idempotent_replay")
                                for e in h.read_audit_events()))
        else:
            # Non-root offline fixture writes files with the current euid,
            # not the configured non-root executor uid; idempotent metadata
            # is then unavailable and the broker correctly fails closed.
            self.assertEqual(second["status"], "denied")
            self.assertEqual(second["error"], "operation-already-issued")
        self.assertEqual(len(h.sts.calls), 1)
        # slot moved to another operation: idempotent replay must NOT be ok
        op_b = observe_operation(OP_B, sequence=2,
                                 not_before=h.clock.now(),
                                 claim_before=h.clock.now() + MAX_WINDOW)
        h.publish_operation(op_b)
        moved = h.operation_request("executor", op, pins)
        self.assertEqual(moved["status"], "denied", moved)
        self.assertEqual(moved["error"], "slot-pin-mismatch")
        self.assertEqual(len(h.sts.calls), 1)
        # slot restored: replay ok again (when idempotent custody is
        # available for this fixture)
        h.publish_operation(op)
        restored = h.operation_request("executor", op, pins)
        if not h.fake_writer:
            self.assertEqual(restored["status"], "ok", restored)
        else:
            self.assertEqual(restored["status"], "denied")
        # epoch changed: idempotent replay must NOT be ok
        _write(h.identity_path, envelope.canonical({
            "schema": "bakata-host-agent-registry-v1",
            "host_id": HOST, "epoch": 2}), 0o644)
        if h.is_root_posix:
            os.chown(h.identity_path, 0, 0)
        epoch_changed = h.operation_request("executor", op, pins)
        self.assertEqual(epoch_changed["status"], "denied", epoch_changed)
        self.assertEqual(epoch_changed["error"], "host-epoch-mismatch")
        self.assertEqual(len(h.sts.calls), 1)
        _write(h.identity_path, envelope.canonical({
            "schema": "bakata-host-agent-registry-v1",
            "host_id": HOST, "epoch": 1}), 0o644)
        if h.is_root_posix:
            os.chown(h.identity_path, 0, 0)
        # window expired: idempotent replay must NOT be ok and no STS
        h.clock.advance(901)
        expired = h.operation_request("executor", op, pins)
        self.assertEqual(expired["status"], "denied", expired)
        self.assertEqual(expired["error"], "operation-expired")
        self.assertEqual(len(h.sts.calls), 1)

    def test_state_lifetime_lock_fails_second_instance_before_loading(self):
        h = Harness(self)
        h.slot_read("poller")
        # Corrupt the ledger while the first broker holds the lock: a second
        # instance must fail on the lock before even reading the ledger.
        state_file = h.state_dir / "replay.json"
        state_file.write_text("{corrupt", encoding="utf-8")
        if os.name == "posix" and os.geteuid() == 0:
            os.chmod(state_file, 0o600)
            os.chown(state_file, 0, 0)
        with self.assertRaises(broker_mod.BrokerError) as caught:
            broker_mod.Broker(
                copy.deepcopy(h.config), expected_uid=h.expected_uid,
                now=h.clock.now, monotonic=h.clock.mono,
                base_provider=lambda wall: {
                    "access_key_id": "ASIA-BASE-KEY",
                    "secret_access_key": BASE_SECRET_SENTINEL,
                    "session_token": BASE_TOKEN_SENTINEL,
                    "expires_at": wall + dt.timedelta(seconds=900)},
                validate_directories=False)
        self.assertEqual(caught.exception.code, "state-locked")
        h.broker.close()
        with self.assertRaises(broker_mod.BrokerError) as after:
            broker_mod.Broker(
                copy.deepcopy(h.config), expected_uid=h.expected_uid,
                now=h.clock.now, monotonic=h.clock.mono,
                base_provider=lambda wall: {
                    "access_key_id": "ASIA-BASE-KEY",
                    "secret_access_key": BASE_SECRET_SENTINEL,
                    "session_token": BASE_TOKEN_SENTINEL,
                    "expires_at": wall + dt.timedelta(seconds=900)},
                validate_directories=False)
        self.assertEqual(after.exception.code, "state-invalid")

    def test_replay_late_attempt_restart_blocks_until_conservative_horizon(self):
        h = Harness(self)

        class LateTimeoutSTS:
            def assume_role(self, **kwargs):
                h.clock.advance(12)
                raise TimeoutError("late-timeout")

        h.broker.sts_client_factory = lambda base: LateTimeoutSTS()
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "uncertain", response)
        record = json.loads((h.state_dir / "replay.json").read_text(
            encoding="utf-8"))["records"]["slot:poller"]
        retry_at = dt.datetime.fromisoformat(
            record["retry_not_before"].replace("Z", "+00:00"))
        # ALTA 2 horizonte (ronda 3): fixed subdeadline persisted before
        # pending (attempt NOW + 15 s), bound = sts_deadline + 900 + 5 =
        # NOW + 920; a late exception does NOT extend it and prior records
        # are never shortened.
        self.assertEqual(retry_at, NOW + dt.timedelta(seconds=920))
        self.assertEqual(
            dt.datetime.fromisoformat(
                record["sts_deadline_at"].replace("Z", "+00:00")),
            NOW + dt.timedelta(seconds=15))
        # Restart with the pending/uncertain record: it stays blocked at
        # 915 s and even after retry_not_before because there is no
        # defensible remote issuance bound yet (BROKER-D9/D11): the local
        # clock alone never releases an unreconciled emission.
        h2 = Harness(self)
        h2.state.records["slot:poller"] = dict(record)
        h2.state.save()
        h2.broker.close()
        h2.build_broker()
        h2.clock.advance(915)
        blocked = h2.slot_read("poller")
        self.assertEqual(blocked["status"], "uncertain")
        self.assertEqual(blocked["error"], "operation-uncertain")
        self.assertEqual(h2.sts.calls, [])
        h2.clock.advance(100)
        blocked2 = h2.slot_read("poller")
        self.assertEqual(blocked2["status"], "uncertain")
        self.assertEqual(blocked2["error"], "operation-uncertain")
        self.assertEqual(h2.sts.calls, [])

    def test_attempt_time_captured_after_slow_base_preparation(self):
        h = Harness(self)

        def slow_base(wall):
            h.base_calls.append(wall)
            h.clock.advance(30)
            return {"access_key_id": "ASIA-BASE-KEY",
                    "secret_access_key": BASE_SECRET_SENTINEL,
                    "session_token": BASE_TOKEN_SENTINEL,
                    "expires_at": h.clock.now() + dt.timedelta(seconds=900)}

        h.broker.base_provider = slow_base
        seen = {}

        class InspectSTS:
            def assume_role(self, **kwargs):
                state_path = h.state_dir / "replay.json"
                seen.update(json.loads(state_path.read_text(
                    encoding="utf-8"))["records"])
                return h.sts.assume_role(**kwargs)

        h.broker.sts_client_factory = lambda base: InspectSTS()
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        rec = seen["slot:poller"]
        attempt = dt.datetime.fromisoformat(
            rec["attempt_at"].replace("Z", "+00:00"))
        retry = dt.datetime.fromisoformat(
            rec["retry_not_before"].replace("Z", "+00:00"))
        # Signer delay happened before pending: attempt_at is fresh (+30 s).
        self.assertEqual(attempt, NOW + dt.timedelta(seconds=30))
        self.assertEqual(retry, attempt + dt.timedelta(seconds=920))

    # -- MEDIA 7 --------------------------------------------------------
    def test_slot_read_issuance_crosses_999_without_exhaustion(self):
        h = Harness(self)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok", first)
        rec = h.state.records["slot:poller"]
        rec["issuance"] = 999
        rec["expires_at"] = (h.clock.now() - dt.timedelta(seconds=1)
                             ).isoformat()
        h.state.save()
        crossed = h.slot_read("poller")
        self.assertEqual(crossed["status"], "ok", crossed)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertTrue(crossed["session_name"].endswith("-1000"))
        self.assertLessEqual(len(crossed["session_name"]), 64)
        self.assertRegex(
            crossed["session_name"],
            r"^bakata-ha-[pes]-[so]-[0-9a-f]{32}-[1-9][0-9]{0,15}$")
        max_name = broker_mod._session_name(
            "poller", "slot.read", None, creds.MAX_ISSUANCE)
        self.assertLessEqual(len(max_name), 64)
        self.assertRegex(max_name, creds._SESSION_NAME_RE)
        with self.assertRaises(broker_mod.BrokerError) as caught:
            broker_mod._session_name(
                "poller", "slot.read", None, creds.MAX_ISSUANCE + 1)
        self.assertEqual(caught.exception.code, "issuance-exhausted")

    # -- ALTA 5 ---------------------------------------------------------
    def test_publication_sidecar_first_and_cut_rejects_mixed_pair(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok", first)
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        old_ini = target.read_bytes()
        old_gen = hashlib.sha256(old_ini).hexdigest()
        h.clock.advance(780)
        real_replace = os.replace
        order = []

        def recording_replace(src, dst, *args, **kwargs):
            order.append(Path(dst).name)
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(creds.os, "replace", side_effect=recording_replace):
            second = h.slot_read("poller")
        self.assertEqual(second["status"], "ok", second)
        managed_order = [name for name in order
                         if name in (target.name,
                                     sidecar.name)]
        self.assertEqual(managed_order,
                         [sidecar.name, target.name])
        self.assertEqual(
            set(p.name for p in target.parent.iterdir()),
            {target.name, sidecar.name, creds.BROKER_STAGING_DIRNAME})
        self.assertEqual(
            [p for p in h.state_dir.iterdir()
             if p.name.startswith(".bakata-stage-")], [])
        # Cut between sidecar and INI publication on the next renewal;
        # suppress cleanup to emulate a hard crash after sidecar rename.
        h.clock.advance(780)
        h.sts.access_key_id = "ASIA-THIRD-KEY"
        calls = {"managed": 0}

        def cutting_replace(src, dst, *args, **kwargs):
            if Path(dst).name in (target.name, sidecar.name):
                calls["managed"] += 1
                if calls["managed"] == 2:
                    raise OSError("simulated-cut-between-publications")
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(creds.os, "replace", side_effect=cutting_replace), \
                patch.object(creds, "_unlink_relative", return_value=True):
            third = h.slot_read("poller")
        self.assertEqual(third["status"], "unavailable", third)
        self.assertEqual(third["error"], "credentials-write-failed")
        # Ronda 3: a cut between renames restores the verified previous
        # generation A (here second == first INI bytes) instead of leaving
        # or deleting a mixed pair.
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(),
                         old_gen)
        restored = creds.read_managed_credentials_v2(
            h.client_config("poller"), purpose="slot", now=h.clock.now())
        self.assertEqual(restored["generation"], old_gen)
        self.assertEqual(restored["session_name"], second["session_name"])

    def test_cleanup_failure_is_reported_not_silenced(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        if os.name == "posix":
            os.chmod(base, 0o700)
        uid = os.geteuid() if os.name == "posix" else 0
        gid = os.getegid() if os.name == "posix" else None
        target = base / "aws-credentials"
        ini = (b"[default]\naws_access_key_id = A\n"
               b"aws_secret_access_key = B\naws_session_token = C\n"
               b"region = us-east-1\n")
        expiry = (dt.datetime.now(dt.timezone.utc)
                  + dt.timedelta(seconds=900)).isoformat()
        sidecar = {
            "schema": creds.META_SCHEMA_V2, "role": "poller",
            "access_key_id": "A", "expires_at": expiry,
            "role_arn": creds._role_arn_for("poller"),
            "session_name": "bakata-ha-p-s-" + "0" * 32 + "-1",
            "purpose": "slot-read", "operation_id": None,
            "slot_sha256": None,
            "generation": hashlib.sha256(ini).hexdigest(),
        }
        creds.write_managed_pair_v2(
            target, ini, sidecar, owner_uid=uid, owner_gid=gid,
            staging_dir=base, expected_uid=uid)
        events = []
        with patch.object(creds.os, "unlink",
                          side_effect=PermissionError("denied")):
            ok = creds.revoke_managed_pair(target, error_sink=events.append)
        self.assertFalse(ok)
        self.assertTrue(any(
            e.get("event") == "credentials-cleanup-failed"
            and e.get("operation") == "revoke-managed-file"
            for e in events), events)
        self.assertTrue(target.exists())

    # -- ALTA 6 ---------------------------------------------------------
    def test_broker_base_signer_descriptor_exclusive_and_role_bound(self):
        valid = broker_base_signer_doc()
        clean = creds.validate_broker_base_signer_config(valid)
        self.assertEqual(clean["role"], "broker")
        self.assertEqual(clean["emitter_role_arn"], broker_mod.BROKER_ROLE_ARN)
        # v1 service config with poller/executor label or foreign role is
        # rejected by the exclusive broker base path.
        for role in ("poller", "executor"):
            with self.subTest(v1_role=role):
                with self.assertRaises(creds.CredentialsError):
                    creds.validate_broker_base_signer_config(
                        legacy_v1_signer_doc(role))
        tamper_cases = [
            {"role": "poller"},
            {"emitter_role_arn": broker_mod.POLLER_ROLE_ARN},
            {"trust_anchor_arn": "arn:aws:rolesanywhere:us-east-1:"
             "000000000000:trust-anchor/other"},
            {"profile_arn": "other-profile"},
            {"region": "eu-west-1"},
            {"signer_command": ["/bin/sh"]},
            {"signer_args": [
                "credential-process", "--certificate", "{certificate}",
                "--private-key", "{key}", "--region", "us-east-1",
                "--trust-anchor-arn", creds.BROKER_TRUST_ANCHOR_ARN,
                "--profile-arn", creds.BROKER_PROFILE_ARN,
                "--role-arn", broker_mod.POLLER_ROLE_ARN,
                "--session-duration", "{ttl_seconds}"]},
            {"certificate": "/etc/bakata/host-agent/pki/poller/x.pem"},
            {"extra": 1},
        ]
        for index, override in enumerate(tamper_cases):
            with self.subTest(case=index):
                with self.assertRaises(creds.CredentialsError):
                    creds.validate_broker_base_signer_config(
                        broker_base_signer_doc(**override))
        # Broker _base_credentials with a v1 config fails closed, no STS.
        h = Harness(self)
        v1_path = h.base / "legacy-base-signer.json"
        _write(v1_path, json.dumps(legacy_v1_signer_doc("poller")), 0o600)
        if h.is_root_posix:
            os.chown(v1_path, 0, 0)
        h.broker.base_provider = None
        h.broker.config["base_signer_config"] = str(v1_path)
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "base-credentials-unavailable")
        self.assertEqual(h.sts.calls, [])

    def test_provisioned_host_legacy_manual_rejected(self):
        import host_agent_cli as cli
        marker = Path(tempfile.mkdtemp()) / "sts.sock"
        self.addCleanup(lambda: shutil.rmtree(marker.parent, ignore_errors=True))
        marker.write_text("", encoding="utf-8")
        with patch.object(cli, "LEGACY_MANUAL_GATE_PATHS", (str(marker),)):
            self.assertTrue(cli.provisioned_host_detected())
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    cli.main(["poll", "--no-stage", "--legacy-manual",
                              "--registry", "x",
                              "--state-dir", str(marker.parent / "state")])
            sessions = []

            class ExplodingSession:
                def __init__(self, *args, **kwargs):
                    sessions.append(kwargs)
                    raise AssertionError("boto3 built on provisioned host")

            fake_boto3 = types.ModuleType("boto3")
            fake_boto3.Session = ExplodingSession
            with patch.dict(sys.modules, {"boto3": fake_boto3}):
                factory = cli._default_session_policy_client_factory(
                    HOST, None, legacy_manual=True)
                with self.assertRaises(sp.SessionPolicyUnavailable) as caught:
                    factory(observe_operation())
            self.assertEqual(
                caught.exception.code,
                "legacy-manual-forbidden-on-provisioned-host")
            self.assertEqual(sessions, [])
        with patch.object(cli, "LEGACY_MANUAL_GATE_PATHS",
                          (str(marker.parent / "missing"),)):
            self.assertFalse(cli.provisioned_host_detected())

    def test_startup_broker_failure_unified_blocked_outcome(self):
        import host_agent_cli as cli
        state_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(state_dir, ignore_errors=True))
        out = io.StringIO()
        with patch.object(
                cli, "_build_client",
                side_effect=client.BrokerClientError("broker-unavailable")), \
                contextlib.redirect_stdout(out):
            code = cli.main([
                "poll", "--no-stage", "--registry", "x",
                "--state-dir", str(state_dir),
                "--credentials-config", str(state_dir / "client.json")])
        self.assertEqual(code, 1)
        row = json.loads(out.getvalue().splitlines()[0])
        self.assertEqual(row["state"], "blocked")
        self.assertEqual(row["reason"], "session-policy-unavailable")
        self.assertEqual(row["error"], "broker-unavailable")
        self.assertIs(row["executed"], False)
        self.assertIsNone(row["operation_id"])
        self.assertIsNone(row["receipt"])
        # poll-signal initial failure yields the same unified outcome
        out2 = io.StringIO()
        with patch.object(
                cli, "_run_poll_signal",
                side_effect=creds.CredentialsError("broker-unavailable")), \
                contextlib.redirect_stdout(out2):
            code2 = cli.main([
                "poll-signal", "--no-stage", "--registry", "x",
                "--state-dir", str(state_dir),
                "--credentials-config", str(state_dir / "client.json")])
        self.assertEqual(code2, 1)
        row2 = json.loads(out2.getvalue().splitlines()[0])
        self.assertEqual(row2["state"], "blocked")
        self.assertEqual(row2["reason"], "session-policy-unavailable")
        self.assertEqual(row2["error"], "broker-unavailable")
        self.assertEqual(row, row2)
        # Per-operation factory maps the same broker failure to
        # SessionPolicyUnavailable (runtime blocked/session-policy-unavailable).
        cfg_path = state_dir / "client.json"
        cfg = {
            "schema": creds.BROKER_CLIENT_SCHEMA, "role": "executor",
            "broker_socket": str(state_dir / "absent.sock"),
            "credentials_files": {
                "slot": str(state_dir / "aws-credentials-slot"),
                "operation": str(state_dir / "aws-credentials-operation")},
            "ttl_seconds": 900, "refresh_margin_seconds": 120,
            "region": "us-east-1",
        }
        _write(cfg_path, json.dumps(cfg, sort_keys=True), 0o600)
        uid = os.geteuid() if os.name == "posix" else 0
        gid = os.getegid() if os.name == "posix" else 0
        factory = cli._default_session_policy_client_factory(
            HOST, None, credentials_config=str(cfg_path), required=True,
            config_service="executor",
            config_custody=(uid, gid, 0o600))
        factory.bind_delivery(types.SimpleNamespace(
            version_id=SLOT_VERSION, sha256="a" * 64, etag=ETAG))
        with clean_env():
            with self.assertRaises(sp.SessionPolicyUnavailable) as caught:
                factory(observe_operation())
        self.assertEqual(caught.exception.code, "broker-unavailable")

    # -- RONDA 2: ALTO 1 ------------------------------------------------
    def test_signer_latency_20s_real_loader_obtains_terna(self):
        h = Harness(self)
        _write(h.base_signer_path,
               json.dumps(broker_base_signer_doc(
                   trust_anchor_arn=RESOLVED_TRUST_ANCHOR_ARN,
                   profile_arn=RESOLVED_PROFILE_ARN), sort_keys=True), 0o600)
        if h.is_root_posix:
            os.chown(h.base_signer_path, 0, 0)
        h.broker.base_provider = None
        h.broker._base_cache = None
        real_is_file = Path.is_file

        def helper_is_file(path_obj):
            if str(path_obj).replace("\\", "/") \
                    == creds.BROKER_SIGNER_COMMAND:
                return True
            return real_is_file(path_obj)

        def slow_runner(argv, timeout):
            # Real helper latency: 20 s between broker pre-request clock and
            # signer issuance (expiry = issuance + 900 s).
            h.clock.advance(20)
            expiry = h.clock.now() + dt.timedelta(seconds=900)
            row = {"AccessKeyId": "ASIA-BASE-LATENT",
                   "SecretAccessKey": BASE_SECRET_SENTINEL,
                   "SessionToken": BASE_TOKEN_SENTINEL,
                   "Expiration": expiry.isoformat()}
            return 0, json.dumps(row).encode(), b""

        with patch.object(creds, "validate_broker_pki_custody",
                          lambda *a, **k: True), \
                patch.object(Path, "is_file", helper_is_file), \
                patch.object(creds, "_default_runner", side_effect=slow_runner):
            response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(
            response["expires_at"],
            (NOW + dt.timedelta(seconds=20 + 900)).isoformat())

    def test_expiry_single_contract_3s_skew_and_clamp(self):
        h = Harness(self)
        h.sts.ttl_seconds = 903
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        # Effective expiry clamped at broker wall + 900 (never widens TTL).
        self.assertEqual(response["expires_at"],
                         (NOW + dt.timedelta(seconds=900)).isoformat())
        target = Path(h.files["poller"]["slot"])
        snapshot = creds.read_managed_credentials_v2(
            h.client_config("poller"), purpose="slot", role="poller",
            now=h.clock.now())
        self.assertEqual(snapshot["expires_at"].astimezone(
            dt.timezone.utc).isoformat(), response["expires_at"])
        # Client accepts broker ok and does not revoke the pair.
        with clean_env():
            accepted = client.ensure_slot_credentials(
                h.client_config("poller"), expected_role="poller",
                now=h.clock.now, transport=h.transport("poller"))
        self.assertEqual(accepted["expires_at"].astimezone(
            dt.timezone.utc).isoformat(), response["expires_at"])
        self.assertTrue(target.exists())
        self.assertTrue(Path(str(target) + ".metadata.json").exists())
        self.assertEqual(len(h.sts.calls), 1)
        # One shared helper: 903 within 5 s skew clamps to 900; 906 rejects.
        self.assertEqual(
            creds.effective_expiry(
                NOW + dt.timedelta(seconds=903), now=NOW,
                ttl_seconds=900, skew_seconds=creds.EXPIRY_SKEW_SECONDS),
            NOW + dt.timedelta(seconds=900))
        with self.assertRaises(ValueError):
            creds.effective_expiry(
                NOW + dt.timedelta(seconds=906), now=NOW,
                ttl_seconds=900, skew_seconds=creds.EXPIRY_SKEW_SECONDS)
        # Stored metadata/reader enforce the effective contract (no +901).
        with self.assertRaises(creds.CredentialsError) as caught:
            creds._validate_sidecar_v2_row(
                {"schema": creds.META_SCHEMA_V2, "role": "poller",
                 "access_key_id": "ASIA-K", "expires_at": (
                     NOW + dt.timedelta(seconds=901)).isoformat(),
                 "role_arn": creds._role_arn_for("poller"),
                 "session_name": "bakata-ha-p-s-" + "0" * 32 + "-1",
                 "purpose": "slot-read", "operation_id": None,
                 "slot_sha256": None, "generation": "0" * 64},
                now=NOW, ttl_seconds=900)
        self.assertEqual(caught.exception.code, "credentials-invalid")
        # A 6 s skewed STS expiration is rejected uncertain without a file.
        h6 = Harness(self)
        h6.sts.ttl_seconds = 906
        rejected = h6.slot_read("poller")
        self.assertEqual(rejected["status"], "uncertain", rejected)
        self.assertEqual(rejected["error"], "sts-uncertain")
        self.assertFalse(Path(h6.files["poller"]["slot"]).exists())
        self.assertEqual(len(h6.sts.calls), 1)

    # -- RONDA 2: ALTO 2 ------------------------------------------------
    def test_send_frame_absolute_monotonic_deadline_no_late_response(self):
        frame = b'{"schema":"late"}\n'

        class SlowPhaseSocket:
            def __init__(self):
                self.timeouts = []
                self.closed = False

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, path):
                pass

            def sendall(self, data):
                # Send phase consumes 0.15 s of the 0.25 s total budget.
                time.sleep(0.15)

            def shutdown(self, how):
                pass

            def recv(self, size):
                # Socket ignores timeout and returns at 0.27 s total (>0.25).
                time.sleep(0.12)
                return frame

            def close(self):
                self.closed = True

        fake = SlowPhaseSocket()
        started = time.monotonic()
        with patch.object(client.socket, "AF_UNIX", 1, create=True), \
                patch.object(client.socket, "socket", return_value=fake):
            with self.assertRaises(client.BrokerClientError) as caught:
                client.send_frame("/nonexistent/sts.sock", b"{}\n",
                                  connect_timeout=2.0, read_timeout=0.25)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        self.assertLess(time.monotonic() - started, 0.45)
        self.assertTrue(fake.closed)
        # Remaining budget (not a fresh 0.25 s) reached the recv phase.
        self.assertLessEqual(fake.timeouts[-1], 0.12)

    def test_client_timeout_revokes_existing_generation_without_extra_sts(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        h.clock.start = base_now
        h.clock.current = base_now
        with clean_env():
            first = client.ensure_slot_credentials(
                h.client_config("poller"), now=h.clock.now,
                transport=h.transport("poller"))
        self.assertEqual(first["purpose"], "slot-read")
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        self.assertTrue(target.exists())
        h.clock.advance(780)
        started = time.monotonic()

        class NeverResponds:
            def __init__(self):
                self.timeouts = []

            def settimeout(self, value):
                self.timeouts.append(value)

            def connect(self, path):
                pass

            def sendall(self, data):
                time.sleep(0.05)

            def shutdown(self, how):
                pass

            def recv(self, size):
                time.sleep(0.08)
                return b'{"late":true}\n'

            def close(self):
                pass

        fake = NeverResponds()
        with clean_env(), \
                patch.object(client, "READ_TIMEOUT_SECONDS", 0.10), \
                patch.object(client.socket, "AF_UNIX", 1, create=True), \
                patch.object(client.socket, "socket", return_value=fake):
            with self.assertRaises(client.BrokerClientError) as caught:
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        self.assertLess(time.monotonic() - started, 0.25)
        # ALTA 5/3 (ronda 3): client timeout never unlinks the existing
        # generation by path; the owner cleans up. No second STS call.
        self.assertTrue(target.exists())
        self.assertTrue(sidecar.exists())
        self.assertEqual(len(h.sts.calls), 1)
        snapshot = creds.read_managed_credentials_v2(
            h.client_config("poller"), purpose="slot", role="poller",
            now=h.clock.now())
        self.assertEqual(snapshot["source"], "sts-broker")

    def test_delivery_loss_before_and_after_publication_revokes_no_extra_sts(self):
        # Loss BEFORE STS (observable disconnect): the pre-STS barrier
        # rejects with ZERO STS calls and a definitive failed state; a later
        # legitimate request can emit once.
        h = Harness(self)
        frame = client.encode_request(client.build_request(kind="slot.read"))
        before = h.broker.process_request(
            h.peer("poller"), frame, delivery_check=lambda: False)
        self.assertEqual(before["status"], "unavailable", before)
        self.assertEqual(before["error"], "delivery-failed")
        target = Path(h.files["poller"]["slot"])
        self.assertFalse(target.exists())
        self.assertFalse(Path(str(target) + ".metadata.json").exists())
        self.assertEqual(h.sts.calls, [])
        self.assertEqual(h.state.records["slot:poller"]["state"], "failed")
        retried = h.slot_read("poller")
        self.assertEqual(retried["status"], "ok", retried)
        self.assertEqual(len(h.sts.calls), 1)
        # Loss AFTER publication (response send fails): broker retires only
        # THIS generation, flips the ledger to uncertain barrier, terminal
        # audit is not ok, and a retry emits zero additional STS calls.
        h2 = Harness(self)
        uid, gid = h2.identities["poller"]
        frame2 = client.encode_request(client.build_request(kind="slot.read"))

        class DroppingConn:
            def __init__(self):
                self.buf = bytearray(frame2)

            def getsockopt(self, level, opt, size):
                return struct.pack("3i", 4242, uid, gid)

            def settimeout(self, value):
                pass

            def recv(self, size):
                out = bytes(self.buf[:size])
                self.buf = self.buf[size:]
                return out

            def sendall(self, raw):
                raise OSError("simulated-response-loss")

            def shutdown(self, how):
                pass

            def close(self):
                pass

        with patch.object(broker_mod.socket, "SO_PEERCRED", 17,
                          create=True):
            h2.broker.handle_connection(DroppingConn())
        target2 = Path(h2.files["poller"]["slot"])
        self.assertFalse(target2.exists())
        self.assertFalse(Path(str(target2) + ".metadata.json").exists())
        self.assertEqual(len(h2.sts.calls), 1)
        self.assertEqual(h2.state.records["slot:poller"]["state"], "uncertain")
        terminal = [e for e in h2.read_audit_events()
                    if e.get("event") == "sts-broker"]
        self.assertTrue(terminal)
        self.assertNotEqual(terminal[-1]["status"], "ok")
        self.assertEqual(terminal[-1]["error"], "delivery-failed")
        retry2 = h2.slot_read("poller")
        self.assertEqual(retry2["status"], "uncertain", retry2)
        self.assertEqual(retry2["error"], "operation-uncertain")
        self.assertEqual(len(h2.sts.calls), 1)

    # -- RONDA 2: ALTO 3 ------------------------------------------------
    def test_pending_save_delay_crossing_window_aborts_before_sts(self):
        h = Harness(self)
        op = observe_operation(
            OP_A, not_before=h.clock.now(),
            claim_before=h.clock.now() + dt.timedelta(seconds=5))
        pins = h.publish_operation(op)
        real_save = h.broker.state.save
        calls = {"n": 0}

        def delayed_save():
            calls["n"] += 1
            if calls["n"] == 1:
                h.clock.advance(6)
            return real_save()

        with patch.object(h.broker.state, "save", side_effect=delayed_save):
            response = h.operation_request("executor", op, pins)
        self.assertEqual(response["status"], "denied", response)
        self.assertEqual(response["error"], "operation-expired")
        self.assertEqual(h.sts.calls, [])
        self.assertFalse(Path(h.files["executor"]["operation"]).exists())
        self.assertEqual(h.state.records["operation:" + OP_A]["state"],
                         "failed")
        self.assertGreaterEqual(calls["n"], 1)

    def test_pending_save_exhausting_attempt_budget_aborts_before_sts(self):
        h = Harness(self)
        op = observe_operation(OP_A, not_before=h.clock.now(),
                               claim_before=h.clock.now() + MAX_WINDOW)
        pins = h.publish_operation(op)
        real_save = h.broker.state.save
        calls = {"n": 0}

        def slow_save():
            calls["n"] += 1
            if calls["n"] == 1:
                h.clock.advance(broker_mod.REQUEST_BUDGET_SECONDS + 1)
            return real_save()

        with patch.object(h.broker.state, "save", side_effect=slow_save):
            response = h.operation_request("executor", op, pins)
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "request-deadline-exceeded")
        self.assertEqual(h.sts.calls, [])
        self.assertFalse(Path(h.files["executor"]["operation"]).exists())

    def test_idempotent_pair_read_delay_crossing_window_not_ok(self):
        h = Harness(self)
        if h.fake_writer:
            self.skipTest("non-root POSIX fake writer pair custody cannot "
                          "satisfy configured service uid; covered as root")
        op = observe_operation(
            OP_A, not_before=h.clock.now(),
            claim_before=h.clock.now() + dt.timedelta(seconds=780))
        pins = h.publish_operation(op)
        first = h.operation_request("executor", op, pins)
        self.assertEqual(first["status"], "ok", first)
        h.clock.advance(778)
        real_idem = h.broker._idempotent_response_if_intact

        def slow_idem(*args, **kwargs):
            result = real_idem(*args, **kwargs)
            h.clock.advance(3)
            return result

        with patch.object(h.broker, "_idempotent_response_if_intact",
                          side_effect=slow_idem):
            second = h.operation_request("executor", op, pins)
        self.assertEqual(second["status"], "denied", second)
        self.assertEqual(second["error"], "operation-expired")
        self.assertEqual(len(h.sts.calls), 1)
        self.assertTrue(Path(h.files["executor"]["operation"]).exists())

    # -- RONDA 2: ALTO 4 ------------------------------------------------
    @unittest.skipUnless(os.name == "posix",
                         "anchored directory fsync is POSIX-only")
    def test_directory_fsync_failure_aborts_pending_before_sts(self):
        h = Harness(self)
        real_fsync = os.fsync
        failed_dirs = []

        def failing_dir_fsync(fd):
            try:
                info = os.fstat(fd)
            except OSError:
                return real_fsync(fd)
            if stat.S_ISDIR(info.st_mode):
                failed_dirs.append(fd)
                raise OSError("injected-directory-fsync-failure")
            return real_fsync(fd)

        with patch.object(creds.os, "fsync", side_effect=failing_dir_fsync):
            response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "state-invalid")
        self.assertTrue(failed_dirs)
        self.assertEqual(h.sts.calls, [])
        self.assertNotIn("slot:poller", h.state.records)
        self.assertFalse(Path(h.files["poller"]["slot"]).exists())

    @unittest.skipUnless(os.name == "posix",
                         "anchored directory fsync is POSIX-only")
    def test_publication_fsync_failure_revokes_and_reports_cleanup(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        if os.name == "posix":
            os.chmod(base, 0o700)
        uid = os.geteuid() if os.name == "posix" else 0
        gid = os.getegid() if os.name == "posix" else None
        target = base / "aws-credentials"
        ini = (b"[default]\naws_access_key_id = A\n"
               b"aws_secret_access_key = B\naws_session_token = C\n"
               b"region = us-east-1\n")
        expiry = (dt.datetime.now(dt.timezone.utc)
                  + dt.timedelta(seconds=900)).isoformat()
        sidecar = {
            "schema": creds.META_SCHEMA_V2, "role": "poller",
            "access_key_id": "A", "expires_at": expiry,
            "role_arn": creds._role_arn_for("poller"),
            "session_name": "bakata-ha-p-s-" + "0" * 32 + "-1",
            "purpose": "slot-read", "operation_id": None,
            "slot_sha256": None,
            "generation": hashlib.sha256(ini).hexdigest(),
        }
        real_fsync = os.fsync
        failed = {"dir": 0}

        def failing_dir_fsync(fd):
            try:
                info = os.fstat(fd)
            except OSError:
                return real_fsync(fd)
            if stat.S_ISDIR(info.st_mode):
                failed["dir"] += 1
                raise OSError("injected-directory-fsync-failure")
            return real_fsync(fd)

        events = []
        with patch.object(creds.os, "fsync", side_effect=failing_dir_fsync):
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.write_managed_pair_v2(
                    target, ini, sidecar, owner_uid=uid, owner_gid=gid,
                    staging_dir=base, expected_uid=uid,
                    error_sink=events.append)
        self.assertEqual(caught.exception.code, "credentials-write-failed")
        self.assertGreaterEqual(failed["dir"], 2)
        self.assertFalse(target.exists())
        self.assertFalse(Path(str(target) + ".metadata.json").exists())
        self.assertTrue(any(
            event.get("event") == "credentials-cleanup-failed"
            and event.get("operation") == "cleanup-fsync-directory"
            for event in events), events)

    # -- RONDA 2: MEDIO -------------------------------------------------
    def test_source_identity_rejected_through_real_parser_entrypoint(self):
        h = Harness(self)
        op = observe_operation(OP_A)
        pins = h.publish_operation(op)
        request = client.build_request(
            kind="operation", operation=op, operation_id=OP_A, pins=pins)
        request["SourceIdentity"] = "caller-identity"
        raw = json.dumps(request, sort_keys=True,
                         separators=(",", ":")).encode() + b"\n"
        response = h.process("executor", raw)
        self.assertEqual(response["status"], "denied")
        self.assertEqual(response["error"], "source-identity-not-settable")
        self.assertEqual(h.sts.calls, [])

    # -- RONDA 2: ALTO 6 (offline parity) --------------------------------
    def test_legacy_gate_unreadable_marker_blocks_and_missing_allows(self):
        import host_agent_cli as cli
        real_lstat = os.lstat

        def permission_denied(path, *args, **kwargs):
            if str(path) == "/root/private/sts.sock":
                raise PermissionError("denied")
            return real_lstat(path, *args, **kwargs)

        with patch.object(cli.os, "lstat", side_effect=permission_denied):
            self.assertTrue(cli.provisioned_host_detected(
                ["/root/private/sts.sock"]))
        with patch.object(cli.os, "lstat",
                          side_effect=FileNotFoundError("missing")):
            self.assertFalse(cli.provisioned_host_detected(
                ["/definitely/missing-marker"]))
        # Factory rejects legacy before any legacy helper/config work.
        factory = cli._default_session_policy_client_factory(
            HOST, None, legacy_manual=True)
        with patch.object(cli, "provisioned_host_detected",
                          return_value=True):
            with self.assertRaises(sp.SessionPolicyUnavailable) as caught:
                factory(observe_operation())
        self.assertEqual(caught.exception.code,
                         "legacy-manual-forbidden-on-provisioned-host")


class Round3RefactorTests(unittest.TestCase):
    """Targeted refactor regressions: horizon, budget, barriers,
    publication by generation, client expiry resample, mount IDs and
    legacy v1 dispatch/placeholders (offline doubles)."""

    # -- P0 horizonte durable -------------------------------------------
    def test_horizon_22s_pending_exhausts_fixed_subdeadline_zero_sts(self):
        h = Harness(self)
        real_save = h.broker.state.save
        calls = {"n": 0}

        def delayed_save():
            calls["n"] += 1
            if calls["n"] == 1:
                h.clock.advance(22)
            return real_save()

        with patch.object(h.broker.state, "save", side_effect=delayed_save):
            response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "request-deadline-exceeded")
        self.assertEqual(h.sts.calls, [])
        self.assertFalse(Path(h.files["poller"]["slot"]).exists())
        self.assertEqual(h.state.records["slot:poller"]["state"], "failed")

    def test_horizon_cut_after_dispatch_restart_t920_zero_sts(self):
        h = Harness(self)

        class CutSTS:
            def assume_role(self, **kwargs):
                raise SystemExit("simulated-cut-after-dispatch")

        h.broker.sts_client_factory = lambda base: CutSTS()
        with self.assertRaises(SystemExit):
            h.slot_read("poller")
        rec = dict(h.state.records["slot:poller"])
        self.assertEqual(rec["state"], "pending")
        self.assertIn("sts_deadline_at", rec)
        h2 = Harness(self)
        h2.state.records["slot:poller"] = dict(rec)
        h2.state.save()
        h2.broker.close()
        h2.build_broker()
        h2.clock.advance(920)
        response = h2.slot_read("poller")
        self.assertEqual(response["status"], "uncertain", response)
        self.assertEqual(response["error"], "operation-uncertain")
        self.assertEqual(h2.sts.calls, [])
        # even much later with a valid-looking local session there is no
        # release without reconciliation
        h2.clock.advance(5000)
        later = h2.slot_read("poller")
        self.assertEqual(later["status"], "uncertain")
        self.assertEqual(later["error"], "operation-uncertain")
        self.assertEqual(h2.sts.calls, [])

    def test_horizon_legacy_records_stay_blocked(self):
        for state_name in ("pending", "uncertain"):
            with self.subTest(state=state_name):
                h = Harness(self)
                h.state.records["slot:poller"] = {
                    "service": "poller", "kind": "slot.read",
                    "state": state_name, "issuance": 1,
                    "attempt_at": NOW.isoformat(),
                    "retry_not_before": (
                        NOW + dt.timedelta(seconds=1)).isoformat()}
                h.state.save()
                h.broker.close()
                h.build_broker()
                h.clock.advance(100000)
                response = h.slot_read("poller")
                self.assertEqual(response["status"], "uncertain", response)
                self.assertEqual(response["error"], "operation-uncertain")
                self.assertEqual(h.sts.calls, [])

    def test_horizon_transition_save_failures_keep_barrier(self):
        # Pre-STS failed transition save failure: barrier stays pending in
        # memory/disk and later requests stay blocked with zero STS.
        h = Harness(self)
        real_save = h.broker.state.save
        calls = {"n": 0}

        def saving():
            calls["n"] += 1
            if calls["n"] == 1:
                h.clock.advance(22)
                return real_save()
            if calls["n"] == 2:
                raise broker_mod.BrokerError("state-invalid", "unavailable")
            return real_save()

        with patch.object(h.broker.state, "save", side_effect=saving):
            response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(h.sts.calls, [])
        self.assertEqual(h.state.records["slot:poller"]["state"], "pending")
        again = h.slot_read("poller")
        self.assertEqual(again["status"], "uncertain")
        self.assertEqual(again["error"], "operation-uncertain")
        self.assertEqual(h.sts.calls, [])
        # Post-publication issued transition save failure: own generation
        # retired, pending barrier restored, retry emits no extra STS.
        h2 = Harness(self)
        real_save2 = h2.broker.state.save
        calls2 = {"n": 0}

        def save2():
            calls2["n"] += 1
            if calls2["n"] == 2:
                raise broker_mod.BrokerError("state-invalid", "unavailable")
            return real_save2()

        with patch.object(h2.broker.state, "save", side_effect=save2):
            failed = h2.slot_read("poller")
        self.assertEqual(failed["status"], "unavailable", failed)
        self.assertIn(failed["error"], ("state-invalid",
                                        "credentials-write-failed"))
        self.assertEqual(len(h2.sts.calls), 1)
        self.assertFalse(Path(h2.files["poller"]["slot"]).exists())
        self.assertEqual(h2.state.records["slot:poller"]["state"], "pending")
        retry = h2.slot_read("poller")
        self.assertEqual(retry["status"], "uncertain")
        self.assertEqual(len(h2.sts.calls), 1)

    # -- P0 presupuesto efectivo ----------------------------------------
    def test_budget_signer_25ms_no_floor_or_no_launch(self):
        doc = resolved_broker_base_signer_doc()
        calls = []

        def runner(argv, timeout):
            calls.append((list(argv), timeout))
            row = {"AccessKeyId": "AKIA-SIGNER",
                   "SecretAccessKey": "secret", "SessionToken": "token",
                   "Expiration": (NOW + dt.timedelta(seconds=900)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        real_is_file = Path.is_file

        def helper_is_file(path_obj):
            if str(path_obj).replace("\\", "/") \
                    == creds.BROKER_SIGNER_COMMAND:
                return True
            return real_is_file(path_obj)

        with patch.object(creds, "validate_broker_pki_custody",
                          lambda *a, **k: True), \
                patch.object(Path, "is_file", helper_is_file):
            creds.load_signer_credentials_in_memory(
                doc, expected_uid=0, now=NOW, runner=runner,
                remaining=lambda: 0.025)
            self.assertEqual(len(calls), 1)
            self.assertLessEqual(calls[0][1], 0.025)
            self.assertGreater(calls[0][1], 0)
            calls.clear()
            with self.assertRaises(creds.CredentialsError) as caught:
                creds.load_signer_credentials_in_memory(
                    doc, expected_uid=0, now=NOW, runner=runner,
                    remaining=lambda: 0.0)
            self.assertEqual(caught.exception.code,
                             "request-deadline-exceeded")
            self.assertEqual(calls, [])
        # Through the broker: 25 ms request deadline reaches the signer
        # bounded (<= 25 ms) or does not launch, never 30 s or 0.1 s floor.
        h = Harness(self)
        _write(h.base_signer_path,
               json.dumps(doc, sort_keys=True), 0o600)
        if h.is_root_posix:
            os.chown(h.base_signer_path, 0, 0)
        h.broker.base_provider = None
        h.broker._base_cache = None
        calls2 = []

        def runner2(argv, timeout):
            calls2.append((list(argv), timeout))
            row = {"AccessKeyId": "AKIA-SIGNER",
                   "SecretAccessKey": "secret", "SessionToken": "token",
                   "Expiration": (h.clock.now() + dt.timedelta(
                       seconds=900)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        frame = client.encode_request(client.build_request(kind="slot.read"))
        with patch.object(creds, "validate_broker_pki_custody",
                          lambda *a, **k: True), \
                patch.object(Path, "is_file", helper_is_file), \
                patch.object(creds, "_default_runner",
                             side_effect=runner2):
            h.broker.process_request(
                h.peer("poller"), frame,
                deadline=h.clock.mono() + 0.025)
        if calls2:
            self.assertLessEqual(calls2[0][1], 0.025)

    def test_budget_sts_50ms_config_bounds_not_5_10(self):
        h = Harness(self)
        h.broker.sts_client_factory = None
        captured = {}

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class FakeSTSClient:
            def assume_role(self, **kwargs):
                return {"Credentials": {
                    "AccessKeyId": "ASIA-50MS",
                    "SecretAccessKey": SECRET_SENTINEL,
                    "SessionToken": TOKEN_SENTINEL,
                    "Expiration": h.clock.now() + dt.timedelta(seconds=900)},
                    "ResponseMetadata": {"RequestId": "req-50ms"}}

        class FakeSession:
            def __init__(self, *args, **kwargs):
                pass

            def client(self, service, **kwargs):
                captured[service] = kwargs.get("config")
                if service != "sts":
                    raise AssertionError("unexpected service " + service)
                return FakeSTSClient()

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = FakeSession
        fake_config_module = types.ModuleType("botocore.config")
        fake_config_module.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config_module
        modules = {"boto3": fake_boto3, "botocore": fake_botocore,
                   "botocore.config": fake_config_module}
        base = {"access_key_id": "A", "secret_access_key": "B",
                "session_token": "C",
                "expires_at": NOW + dt.timedelta(seconds=900)}
        with patch.dict(sys.modules, modules), clean_env():
            h.broker._sts_client(base, deadline=h.clock.mono() + 0.05)
            self.assertIn("sts", captured)
            cfg = captured["sts"]
            self.assertLessEqual(cfg.kwargs["connect_timeout"], 0.05)
            self.assertLessEqual(cfg.kwargs["read_timeout"], 0.05)
            self.assertNotEqual(cfg.kwargs["connect_timeout"], 5)
            self.assertNotEqual(cfg.kwargs["read_timeout"], 10)
            self.assertEqual(cfg.kwargs["retries"],
                             {"total_max_attempts": 1})
            # Through the request path with 50 ms budget too.
            captured.clear()
            frame = client.encode_request(
                client.build_request(kind="slot.read"))
            response = h.broker.process_request(
                h.peer("poller"), frame,
                deadline=h.clock.mono() + 0.05)
            self.assertIn("sts", captured)
            self.assertLessEqual(
                captured["sts"].kwargs["connect_timeout"], 0.05)
            self.assertLessEqual(
                captured["sts"].kwargs["read_timeout"], 0.05)
            self.assertEqual(response["status"], "ok", response)

    def test_budget_s3_fragmented_body_exceeds_deadline_closes_zero_sts(self):
        h = Harness(self)
        op = observe_operation(
            OP_A, not_before=h.clock.now(),
            claim_before=h.clock.now() + MAX_WINDOW)
        raw = envelope.canonical(op)

        class SlowBody:
            def __init__(self):
                self.pos = 0
                self.closed = False

            def read(self, size=-1):
                h.clock.advance(3.0)
                if self.pos >= len(raw):
                    return b""
                take = 1 if size is None or size < 0 else min(size, 1)
                chunk = raw[self.pos:self.pos + take]
                self.pos += len(chunk)
                return chunk

            def close(self):
                self.closed = True

        body = SlowBody()

        class FragmentedS3:
            def get_object(self, **kwargs):
                return {"Body": body, "ContentLength": len(raw),
                        "ContentType": "application/json",
                        "ServerSideEncryption": "AES256",
                        "ChecksumSHA256": envelope.checksum(raw),
                        "VersionId": SLOT_VERSION, "ETag": ETAG,
                        "DeleteMarker": False}

        h.broker.s3_client_factory = lambda base: FragmentedS3()
        pins = {
            "slot": {"version_id": SLOT_VERSION,
                     "sha256": hashlib.sha256(raw).hexdigest(),
                     "etag": ETAG},
            "approval": dict(op["approval"])}
        frame = client.encode_request(client.build_request(
            kind="operation", operation=op, operation_id=OP_A, pins=pins))
        response = h.broker.process_request(
            h.peer("executor"), frame, deadline=h.clock.mono() + 5.0)
        self.assertEqual(response["status"], "unavailable", response)
        self.assertTrue(body.closed)
        self.assertEqual(h.sts.calls, [])
        self.assertFalse(Path(h.files["executor"]["operation"]).exists())

    def test_budget_late_sts_response_no_publish_no_ok(self):
        h = Harness(self)

        class LateSTS:
            def assume_role(self, **kwargs):
                h.sts.calls.append(dict(kwargs))
                h.clock.advance(20)
                return {"Credentials": {
                    "AccessKeyId": "ASIA-LATE",
                    "SecretAccessKey": SECRET_SENTINEL,
                    "SessionToken": TOKEN_SENTINEL,
                    "Expiration": h.clock.now() + dt.timedelta(
                        seconds=900)},
                    "ResponseMetadata": {"RequestId": "req-late"}}

        h.broker.sts_client_factory = lambda base: LateSTS()
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "request-deadline-exceeded")
        self.assertFalse(Path(h.files["poller"]["slot"]).exists())
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(h.state.records["slot:poller"]["state"], "uncertain")
        retry = h.slot_read("poller")
        self.assertEqual(retry["status"], "uncertain")
        self.assertEqual(retry["error"], "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        self.assertFalse(any(e.get("status") == "ok"
                             for e in h.read_audit_events()))

    # -- P0 barreras -----------------------------------------------------
    def test_barrier_pre_sts_epoch_change_zero_sts(self):
        h = Harness(self)
        op = observe_operation(
            OP_A, not_before=h.clock.now(),
            claim_before=h.clock.now() + MAX_WINDOW)
        pins = h.publish_operation(op)
        real_save = h.broker.state.save
        calls = {"n": 0}

        def save_and_flip_epoch():
            calls["n"] += 1
            result = real_save()
            if calls["n"] == 1:
                _write(h.identity_path, envelope.canonical({
                    "schema": "bakata-host-agent-registry-v1",
                    "host_id": HOST, "epoch": 2}), 0o644)
                if h.is_root_posix:
                    os.chown(h.identity_path, 0, 0)
            return result

        with patch.object(h.broker.state, "save",
                          side_effect=save_and_flip_epoch):
            response = h.operation_request("executor", op, pins)
        self.assertEqual(response["status"], "denied", response)
        self.assertEqual(response["error"], "host-epoch-mismatch")
        self.assertEqual(h.sts.calls, [])
        self.assertFalse(Path(h.files["executor"]["operation"]).exists())
        self.assertEqual(h.state.records["operation:" + OP_A]["state"],
                         "failed")

    def test_barrier_not_before_and_claim_before_inclusive_limits(self):
        # not_before early rejected; exact not_before and exact claim_before
        # accepted (inclusive window); one second past claim_before denied.
        h = Harness(self)
        op = observe_operation(
            OP_A, not_before=NOW, claim_before=NOW + dt.timedelta(seconds=60))
        pins = h.publish_operation(op)
        h.clock.start = NOW - dt.timedelta(seconds=1)
        h.clock.current = NOW - dt.timedelta(seconds=1)
        early = h.operation_request("executor", op, pins)
        self.assertEqual(early["status"], "denied", early)
        self.assertEqual(early["error"], "operation-not-yet-valid")
        self.assertEqual(h.sts.calls, [])
        h.clock.start = NOW
        h.clock.current = NOW
        at_start = h.operation_request("executor", op, pins)
        self.assertEqual(at_start["status"], "ok", at_start)
        self.assertEqual(len(h.sts.calls), 1)
        h2 = Harness(self)
        op2 = observe_operation(
            OP_A, not_before=NOW, claim_before=NOW + dt.timedelta(seconds=60))
        pins2 = h2.publish_operation(op2)
        h2.clock.start = NOW + dt.timedelta(seconds=60)
        h2.clock.current = NOW + dt.timedelta(seconds=60)
        at_end = h2.operation_request("executor", op2, pins2)
        self.assertEqual(at_end["status"], "ok", at_end)
        self.assertEqual(len(h2.sts.calls), 1)
        h2.clock.advance(1)
        past = h2.operation_request("executor", op2, pins2)
        self.assertEqual(past["status"], "denied", past)
        self.assertEqual(past["error"], "operation-expired")
        self.assertEqual(len(h2.sts.calls), 1)

    def test_barrier_delay_after_sts_staging_and_ledger_no_ok_cleanup(self):
        # Delay during staging/pre-first-rename barrier after STS: no ok,
        # own temporaries cleaned, barrier uncertain, zero extra STS.
        h = Harness(self, fake_writer=False, validate_directories=False)
        real_prepare = creds.prepare_managed_pair_v2

        def slow_prepare(*args, **kwargs):
            prepared = real_prepare(*args, **kwargs)
            h.clock.advance(80)
            return prepared

        with patch.object(creds, "prepare_managed_pair_v2",
                          side_effect=slow_prepare):
            response = h.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "request-deadline-exceeded")
        self.assertEqual(len(h.sts.calls), 1)
        self.assertFalse(Path(h.files["poller"]["slot"]).exists())
        self.assertEqual(h.state.records["slot:poller"]["state"], "uncertain")
        staging = creds.ensure_broker_staging_root(
            h.dirs["poller"], expected_uid=os.geteuid()
            if os.name == "posix" else 0,
            expected_gid=(h.state_dir.stat().st_gid
                          if os.name == "posix" else None))
        self.assertEqual(
            [p for p in staging.iterdir()
             if p.name.startswith((".bakata-stage-", ".bakata-backup-"))],
            [])
        retry = h.slot_read("poller")
        self.assertEqual(retry["status"], "uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        self.assertFalse(any(e.get("status") == "ok"
                             for e in h.read_audit_events()))
        # Delay during the issued ledger save after publication: final ok
        # barrier catches the elapsed deadline, own generation is retired,
        # barrier stays uncertain; no ok.
        h2 = Harness(self, fake_writer=False, validate_directories=False)
        real_save = h2.broker.state.save
        calls = {"n": 0}

        def slow_save():
            calls["n"] += 1
            result = real_save()
            if calls["n"] == 2:
                h2.clock.advance(80)
            return result

        with patch.object(h2.broker.state, "save", side_effect=slow_save):
            second = h2.slot_read("poller")
        self.assertEqual(second["status"], "unavailable", second)
        self.assertEqual(second["error"], "request-deadline-exceeded")
        self.assertEqual(len(h2.sts.calls), 1)
        self.assertFalse(Path(h2.files["poller"]["slot"]).exists())
        self.assertEqual(h2.state.records["slot:poller"]["state"], "uncertain")
        retry2 = h2.slot_read("poller")
        self.assertEqual(retry2["status"], "uncertain")
        self.assertEqual(len(h2.sts.calls), 1)
        self.assertFalse(any(e.get("status") == "ok"
                             for e in h2.read_audit_events()))

    # -- P0 publicación por generación -----------------------------------
    def test_publication_failure_before_first_rename_preserves_A(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok", first)
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        a_ini, a_meta = target.read_bytes(), sidecar.read_bytes()
        h.clock.advance(780)
        h.sts.access_key_id = "ASIA-B-GEN"
        real_replace = os.replace

        def fail_first_managed(src, dst, *args, **kwargs):
            if Path(str(dst)).name in (target.name, sidecar.name):
                raise OSError("simulated-B-failure-before-first-rename")
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(creds.os, "replace",
                          side_effect=fail_first_managed):
            second = h.slot_read("poller")
        self.assertEqual(second["status"], "unavailable", second)
        self.assertEqual(second["error"], "credentials-write-failed")
        self.assertEqual(target.read_bytes(), a_ini)
        self.assertEqual(sidecar.read_bytes(), a_meta)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertEqual(h.state.records["slot:poller"]["state"], "uncertain")
        snapshot = creds.read_managed_credentials_v2(
            h.client_config("poller"), purpose="slot", role="poller",
            now=h.clock.now())
        self.assertEqual(snapshot["session_name"], first["session_name"])
        self.assertTrue(target.exists())
        staging = creds.ensure_broker_staging_root(
            h.dirs["poller"], expected_uid=os.geteuid()
            if os.name == "posix" else 0,
            expected_gid=(h.state_dir.stat().st_gid
                          if os.name == "posix" else None))
        self.assertEqual(
            [p for p in staging.iterdir()
             if p.name.startswith((".bakata-stage-", ".bakata-backup-"))],
            [])
        # Real client keeps A intact and refuses to serve it on error.
        with clean_env():
            with self.assertRaises(client.BrokerClientError) as caught:
                client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now(),
                    transport=h.transport("poller"))
        self.assertEqual(caught.exception.code, "operation-uncertain")
        self.assertEqual(target.read_bytes(), a_ini)
        self.assertEqual(sidecar.read_bytes(), a_meta)

    def test_publication_cut_between_renames_restores_A_or_mixed_unusable(self):
        # Cut between sidecar and INI renames with a prior A: A is restored
        # only because its backup verifies and the target correspondence
        # matches; pair remains readable as A.
        h = Harness(self, fake_writer=False, validate_directories=False)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok", first)
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        a_ini, a_meta = target.read_bytes(), sidecar.read_bytes()
        h.clock.advance(780)
        h.sts.access_key_id = "ASIA-CUT-GEN"
        real_replace = os.replace
        calls = {"managed": 0}

        def cutting_replace(src, dst, *args, **kwargs):
            if Path(str(dst)).name in (target.name, sidecar.name):
                calls["managed"] += 1
                if calls["managed"] == 2:
                    raise OSError("simulated-cut-between-renames")
            return real_replace(src, dst, *args, **kwargs)

        with patch.object(creds.os, "replace", side_effect=cutting_replace):
            second = h.slot_read("poller")
        self.assertEqual(second["status"], "unavailable", second)
        self.assertEqual(second["error"], "credentials-write-failed")
        self.assertEqual(target.read_bytes(), a_ini)
        self.assertEqual(sidecar.read_bytes(), a_meta)
        restored = creds.read_managed_credentials_v2(
            h.client_config("poller"), purpose="slot", role="poller",
            now=h.clock.now())
        self.assertEqual(restored["session_name"], first["session_name"])
        # Mixed partial where target INI no longer matches A backup: no
        # blind delete/restore; pair is left mixed and unusable.
        h2 = Harness(self, fake_writer=False, validate_directories=False)
        first2 = h2.slot_read("poller")
        self.assertEqual(first2["status"], "ok", first2)
        target2 = Path(h2.files["poller"]["slot"])
        sidecar2 = Path(str(target2) + ".metadata.json")
        h2.clock.advance(780)
        h2.sts.access_key_id = "ASIA-MIXED-GEN"
        real_replace2 = os.replace
        calls2 = {"managed": 0}

        def corrupt_cut(src, dst, *args, **kwargs):
            if Path(str(dst)).name in (target2.name, sidecar2.name):
                calls2["managed"] += 1
                if calls2["managed"] == 2:
                    Path(target2).write_bytes(b"corrupted-by-foreign-change")
                    raise OSError("simulated-mixed-partial")
            return real_replace2(src, dst, *args, **kwargs)

        with patch.object(creds.os, "replace", side_effect=corrupt_cut):
            mixed = h2.slot_read("poller")
        self.assertEqual(mixed["status"], "unavailable", mixed)
        self.assertTrue(target2.exists())
        self.assertTrue(sidecar2.exists())
        with self.assertRaises(creds.CredentialsError):
            creds.read_managed_credentials_v2(
                h2.client_config("poller"), purpose="slot", role="poller",
                now=h2.clock.now())

    def test_publication_late_cleanup_never_removes_foreign_generation(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        if os.name == "posix":
            os.chmod(base, 0o700)
        uid = os.geteuid() if os.name == "posix" else 0
        gid = os.getegid() if os.name == "posix" else None
        target = base / "aws-credentials"
        expiry = (dt.datetime.now(dt.timezone.utc)
                  + dt.timedelta(seconds=900)).isoformat()

        def ini_for(key):
            return ("[default]\naws_access_key_id = %s\n"
                    "aws_secret_access_key = S\naws_session_token = T\n"
                    "region = us-east-1\n" % key).encode()

        def sidecar_for(key, ini):
            return {
                "schema": creds.META_SCHEMA_V2, "role": "poller",
                "access_key_id": key, "expires_at": expiry,
                "role_arn": creds._role_arn_for("poller"),
                "session_name": "bakata-ha-p-s-" + "0" * 32 + "-1",
                "purpose": "slot-read", "operation_id": None,
                "slot_sha256": None,
                "generation": hashlib.sha256(ini).hexdigest()}

        ini_b = ini_for("KEY-B")
        ini_c = ini_for("KEY-C")
        creds.write_managed_pair_v2(
            target, ini_b, sidecar_for("KEY-B", ini_b), owner_uid=uid,
            owner_gid=gid, staging_dir=base, expected_uid=uid)
        gen_b = hashlib.sha256(ini_b).hexdigest()
        creds.write_managed_pair_v2(
            target, ini_c, sidecar_for("KEY-C", ini_c), owner_uid=uid,
            owner_gid=gid, staging_dir=base, expected_uid=uid)
        gen_c = hashlib.sha256(ini_c).hexdigest()
        meta = Path(str(target) + ".metadata.json")
        sink = []
        # Delayed cleanup of B while C exists: C untouched.
        self.assertFalse(creds.revoke_managed_pair_if_generation(
            target, gen_b, expected_uid=uid, expected_gid=gid,
            error_sink=sink.append))
        self.assertEqual(target.read_bytes(), ini_c)
        self.assertTrue(meta.exists())
        # Absence/malformed sidecar does not prove ownership: nothing removed.
        meta.unlink()
        self.assertFalse(creds.revoke_managed_pair_if_generation(
            target, gen_c, expected_uid=uid, expected_gid=gid,
            error_sink=sink.append))
        self.assertTrue(target.exists())
        self.assertFalse(meta.exists())
        meta.write_bytes(b"{malformed")
        os.chmod(meta, 0o600)
        if os.name == "posix":
            os.chown(meta, uid, gid if gid is not None else os.getegid())
        self.assertFalse(creds.revoke_managed_pair_if_generation(
            target, gen_c, expected_uid=uid, expected_gid=gid,
            error_sink=sink.append))
        self.assertTrue(target.exists())
        self.assertTrue(meta.exists())
        # Own generation, verified by descriptors: removed.
        meta.unlink()
        creds.write_managed_pair_v2(
            target, ini_c, sidecar_for("KEY-C", ini_c), owner_uid=uid,
            owner_gid=gid, staging_dir=base, expected_uid=uid)
        self.assertTrue(creds.revoke_managed_pair_if_generation(
            target, gen_c, expected_uid=uid, expected_gid=gid,
            error_sink=sink.append))
        self.assertFalse(target.exists())
        self.assertFalse(meta.exists())

    def test_replay_failed_delivery_does_not_retire_generation(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok", first)
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        ini, meta = target.read_bytes(), sidecar.read_bytes()
        uid, gid = h.identities["poller"]
        frame = client.encode_request(
            client.build_request(kind="slot.read"))

        class DroppingConn:
            def __init__(self):
                self.buf = bytearray(frame)

            def getsockopt(self, level, opt, size):
                return struct.pack("3i", 4242, uid, gid)

            def settimeout(self, value):
                pass

            def recv(self, size):
                out = bytes(self.buf[:size])
                self.buf = self.buf[size:]
                return out

            def sendall(self, raw):
                raise OSError("simulated-replay-send-failure")

            def shutdown(self, how):
                pass

            def close(self):
                pass

        with patch.object(broker_mod.socket, "SO_PEERCRED", 17,
                          create=True):
            h.broker.handle_connection(DroppingConn())
        self.assertEqual(target.read_bytes(), ini)
        self.assertEqual(sidecar.read_bytes(), meta)
        self.assertEqual(h.state.records["slot:poller"]["state"], "issued")
        self.assertEqual(len(h.sts.calls), 1)
        terminal = [e for e in h.read_audit_events()
                    if e.get("event") == "sts-broker"]
        self.assertNotEqual(terminal[-1]["status"], "ok")
        self.assertEqual(terminal[-1]["error"], "delivery-failed")
        retried = h.slot_read("poller")
        self.assertEqual(retried["status"], "ok", retried)
        self.assertEqual(retried["generation"], first["generation"])
        self.assertEqual(len(h.sts.calls), 1)

    # -- P1 caducidad al devolver ----------------------------------------
    def test_client_expiry_resampled_just_before_return(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        target = Path(h.files["poller"]["slot"])
        config = h.client_config("poller")
        expiry = dt.datetime.fromisoformat(
            response["expires_at"].replace("Z", "+00:00"))
        clock_state = {"now": expiry - dt.timedelta(seconds=2)}
        real_read = creds.read_managed_credentials_v2

        def clock():
            return clock_state["now"]

        def read_with_finish(finish_at):
            def wrapped(*args, **kwargs):
                result = real_read(*args, **kwargs)
                clock_state["now"] = finish_at
                return result
            return wrapped

        # finishes before expiry: returns terna
        with patch.object(creds, "read_managed_credentials_v2",
                          side_effect=read_with_finish(
                              expiry - dt.timedelta(seconds=0.5))):
            snapshot = client._validate_ok_response(
                response, config, request_kind="slot.read",
                clock=clock)
        self.assertEqual(snapshot["generation"], response["generation"])
        # finishes at expiry: no terna
        clock_state["now"] = expiry - dt.timedelta(seconds=2)
        with patch.object(creds, "read_managed_credentials_v2",
                          side_effect=read_with_finish(expiry)):
            with self.assertRaises(client.BrokerClientError) as caught:
                client._validate_ok_response(
                    response, config, request_kind="slot.read",
                    clock=clock)
        self.assertEqual(caught.exception.code, "credentials-expired")
        # finishes 1 s after expiry: no terna
        clock_state["now"] = expiry - dt.timedelta(seconds=2)
        with patch.object(creds, "read_managed_credentials_v2",
                          side_effect=read_with_finish(
                              expiry + dt.timedelta(seconds=1))):
            with self.assertRaises(client.BrokerClientError) as caught2:
                client._validate_ok_response(
                    response, config, request_kind="slot.read",
                    clock=clock)
        self.assertEqual(caught2.exception.code, "credentials-expired")
        self.assertTrue(target.exists())

    # -- P1 legado: placeholders y gate común ----------------------------
    def test_legacy_placeholders_rejected_and_resolved_synthetic_argv_exact(self):
        # v1 descriptor with any broker placeholder is rejected before any
        # helper invocation.
        for mutate in (
                {"profile_arn": creds.BROKER_PROFILE_ARN},
                {"signer_args": [
                    "credential-process", "--certificate", "{certificate}",
                    "--private-key", "{key}", "--region", "us-east-1",
                    "--trust-anchor-arn", creds.BROKER_TRUST_ANCHOR_ARN,
                    "--profile-arn", "other-profile",
                    "--role-arn", broker_mod.POLLER_ROLE_ARN,
                    "--session-duration", "{ttl_seconds}"]},
                {"signer_args": ["{trust_anchor_arn}"]}):
            with self.subTest(mutate=list(mutate)):
                holder = Path(tempfile.mkdtemp())
                self.addCleanup(lambda p=holder: shutil.rmtree(
                    p, ignore_errors=True))
                doc = dict(legacy_v1_signer_doc("poller"),
                           signer_command=[sys.executable],
                           certificate=str(holder / "poller.pem"),
                           key=str(holder / "poller.key"),
                           trust_anchor=str(holder / "ca.pem"),
                           credentials_file=str(holder / "aws-credentials"))
                doc.update(mutate)
                calls = []

                def runner(argv, timeout):
                    calls.append((argv, timeout))
                    return 0, b"{}", b""

                path = holder / "creds.json"
                _write(path, json.dumps(doc, sort_keys=True), 0o600)
                if os.name == "posix":
                    os.chown(path, os.geteuid(), os.getegid())
                with self.assertRaises(creds.CredentialsError):
                    creds.ensure(path, runner=runner, now=NOW)
                self.assertEqual(calls, [])
        # Broker proposal descriptor placeholders validate as proposal but
        # the loader rejects unresolved ARNs before invoking the helper.
        clean = creds.validate_broker_base_signer_config(
            broker_base_signer_doc())
        with self.assertRaises(creds.CredentialsError):
            creds._argv(clean)
        calls2 = []
        real_is_file = Path.is_file

        def helper_is_file(path_obj):
            if str(path_obj).replace("\\", "/") \
                    == creds.BROKER_SIGNER_COMMAND:
                return True
            return real_is_file(path_obj)

        with patch.object(creds, "validate_broker_pki_custody",
                          lambda *a, **k: True), \
                patch.object(Path, "is_file", helper_is_file):
            with self.assertRaises(creds.CredentialsError):
                creds.load_signer_credentials_in_memory(
                    broker_base_signer_doc(), expected_uid=0, now=NOW,
                    runner=lambda argv, timeout: calls2.append(argv))
        self.assertEqual(calls2, [])
        # Resolved synthetic descriptor: exact argv captured offline.
        resolved = resolved_broker_base_signer_doc()
        argv = creds._argv(
            creds.validate_broker_base_signer_config(resolved))
        expected = [
            creds.BROKER_SIGNER_COMMAND, "credential-process",
            "--certificate", creds.BROKER_CERTIFICATE,
            "--private-key", creds.BROKER_KEY, "--region", "us-east-1",
            "--trust-anchor-arn", RESOLVED_TRUST_ANCHOR_ARN,
            "--profile-arn", RESOLVED_PROFILE_ARN,
            "--role-arn", creds.BROKER_EMITTER_ROLE_ARN,
            "--session-duration", "900"]
        self.assertEqual(argv, expected)
        captured = []

        def runner3(argv_value, timeout):
            captured.append(list(argv_value))
            row = {"AccessKeyId": "AKIA-RESOLVED",
                   "SecretAccessKey": "secret", "SessionToken": "token",
                   "Expiration": (NOW + dt.timedelta(seconds=900)).isoformat()}
            return 0, json.dumps(row).encode(), b""

        with patch.object(creds, "validate_broker_pki_custody",
                          lambda *a, **k: True), \
                patch.object(Path, "is_file", helper_is_file):
            loaded = creds.load_signer_credentials_in_memory(
                resolved, expected_uid=0, now=NOW, runner=runner3)
        self.assertEqual(captured, [expected])
        self.assertEqual(loaded["role"], creds.BROKER_EMITTER_ROLE)
        self.assertEqual(loaded["access_key_id"], "AKIA-RESOLVED")

    def test_legacy_common_dispatch_gate_without_flag_and_custody(self):
        import host_agent_cli as cli
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        if os.name == "posix":
            os.chmod(base, 0o700)
        uid = os.geteuid() if os.name == "posix" else 0
        gid = os.getegid() if os.name == "posix" else 0
        v1_path = base / "credentials-poller.json"
        v1_doc = dict(legacy_v1_signer_doc("poller"),
                      signer_command=[sys.executable],
                      certificate=str(base / "poller.pem"),
                      key=str(base / "poller.key"),
                      trust_anchor=str(base / "ca.pem"),
                      credentials_file=str(base / "aws-credentials"))
        _write(v1_path, json.dumps(v1_doc, sort_keys=True), 0o600)
        if os.name == "posix":
            os.chown(v1_path, uid, gid)
        pins = (uid, gid, 0o600)
        helper_calls = []
        sessions = []

        class ExplodingSession:
            def __init__(self, *args, **kwargs):
                sessions.append(kwargs)
                raise AssertionError("boto3 built on provisioned host")

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = ExplodingSession
        with patch.object(cli, "provisioned_host_detected",
                          return_value=True), \
                patch.object(cli.credentials_helper, "ensure_credentials",
                             side_effect=lambda *a, **k: helper_calls.append(
                                 (a, k))), \
                patch.dict(sys.modules, {"boto3": fake_boto3}):
            with self.assertRaises(creds.CredentialsError) as caught:
                cli._provisioned_credentials(
                    "poller", str(v1_path), required=True,
                    config_service="poller", config_custody=pins)
        self.assertEqual(caught.exception.code,
                         "legacy-manual-forbidden-on-provisioned-host")
        self.assertEqual(helper_calls, [])
        self.assertEqual(sessions, [])
        # Absent marker: manual v1 seam with explicit custody is permitted.
        with patch.object(cli, "provisioned_host_detected",
                          return_value=False), \
                patch.object(cli.credentials_helper, "ensure_credentials",
                             return_value={"role": "poller",
                                           "credentials_file": str(
                                               base / "aws-credentials")}) \
                as spy:
            meta = cli._provisioned_credentials(
                "poller", str(v1_path), required=True,
                config_service="poller", config_custody=pins)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(meta["role"], "poller")
        # Broker-client route remains normal even when provisioned marker
        # is present.
        broker_cfg = base / "credentials-broker.json"
        broker_doc = {
            "schema": creds.BROKER_CLIENT_SCHEMA, "role": "poller",
            "broker_socket": str(base / "sts.sock"),
            "credentials_files": {
                "slot": str(base / "poller" / "aws-credentials")},
            "ttl_seconds": 900, "refresh_margin_seconds": 120,
            "region": "us-east-1"}
        _write(broker_cfg, json.dumps(broker_doc, sort_keys=True), 0o600)
        if os.name == "posix":
            os.chown(broker_cfg, uid, gid)
        with patch.object(cli, "provisioned_host_detected",
                          return_value=True), \
                patch.object(cli.credentials_helper, "ensure_credentials",
                             side_effect=AssertionError("legacy helper")), \
                patch.object(cli.broker_client, "ensure_slot_credentials",
                             return_value={"source": "sts-broker",
                                           "role": "poller"}) as broker_spy:
            broker_meta = cli._provisioned_credentials(
                "poller", str(broker_cfg), required=True,
                config_service="poller", config_custody=pins)
        self.assertEqual(broker_meta["source"], "sts-broker")
        self.assertEqual(broker_spy.call_count, 1)


    def test_publication_failure_after_commit_restores_verified_A(self):
        h = Harness(self, fake_writer=False, validate_directories=False)
        first = h.slot_read("poller")
        self.assertEqual(first["status"], "ok", first)
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        a_ini, a_meta = target.read_bytes(), sidecar.read_bytes()
        h.clock.advance(780)
        h.sts.access_key_id = "ASIA-AFTER-COMMIT-GEN"
        real_verify = creds._verify_published_relative
        calls = {"n": 0}

        def failing_verify(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise creds.CredentialsError("credentials-write-failed")
            return real_verify(*args, **kwargs)

        with patch.object(creds, "_verify_published_relative",
                          side_effect=failing_verify):
            second = h.slot_read("poller")
        self.assertEqual(second["status"], "unavailable", second)
        self.assertEqual(second["error"], "credentials-write-failed")
        self.assertEqual(len(h.sts.calls), 2)
        self.assertEqual(target.read_bytes(), a_ini)
        self.assertEqual(sidecar.read_bytes(), a_meta)
        self.assertEqual(h.state.records["slot:poller"]["state"], "uncertain")
        snapshot = creds.read_managed_credentials_v2(
            h.client_config("poller"), purpose="slot", role="poller",
            now=h.clock.now())
        self.assertEqual(snapshot["session_name"], first["session_name"])

class _Ac24NullHandle:
    def release(self):
        pass


class _Ac24FakeError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _Ac24UnifiedS3:
    """Shared S3 double for broker re-read and executor runtime (AC-24)."""

    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self._counter = 0

    def put_object(self, **kwargs):
        self.puts.append(dict(kwargs))
        key = kwargs["Key"]
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise _Ac24FakeError("PreconditionFailed")
        body = kwargs["Body"]
        if isinstance(body, str):
            body = body.encode("utf-8")
        body = bytes(body)
        self._counter += 1
        record = {
            "Body": body, "VersionId": "version-%04d" % self._counter,
            "ETag": '"' + hashlib.md5(body).hexdigest() + '"',
            "ChecksumSHA256": base64.b64encode(
                hashlib.sha256(body).digest()).decode(),
            "ServerSideEncryption": kwargs.get("ServerSideEncryption"),
            "ContentType": kwargs.get("ContentType"),
        }
        self.objects.setdefault(key, []).append(record)
        return {name: record[name] for name in (
            "VersionId", "ETag", "ChecksumSHA256",
            "ServerSideEncryption")}

    def get_object(self, **kwargs):
        self.gets.append(dict(kwargs))
        versions = self.objects.get(kwargs["Key"], [])
        if kwargs.get("VersionId") is not None:
            versions = [row for row in versions
                        if row["VersionId"] == kwargs["VersionId"]]
        if not versions:
            raise _Ac24FakeError("NoSuchKey")
        record = versions[-1]
        return {
            "Body": io.BytesIO(record["Body"]),
            "ContentLength": len(record["Body"]),
            "VersionId": record["VersionId"], "ETag": record["ETag"],
            "ChecksumSHA256": record["ChecksumSHA256"],
            "ServerSideEncryption": record["ServerSideEncryption"],
            "ContentType": record["ContentType"],
            "DeleteMarker": False,
        }

    def put_raw(self, key, body, **extra):
        return self.put_object(
            Bucket=slot.BUCKET, Key=key, Body=body,
            ContentType="application/json", ServerSideEncryption="AES256",
            ChecksumAlgorithm="SHA256", **extra)


class Ac24OfflineFlowTests(unittest.TestCase):
    """AC-24 offline equivalent: poll-signal -> .path gate -> executor
    observe with the real in-process broker/client (doubles for STS/S3,
    SSM never constructed/masked), 1 signal/1 claim/1 receipt and a second
    pass skipped/signal-already-consumed without constructing a session."""

    def test_poll_signal_executor_observe_broker_and_second_pass_skipped(self):
        h = Harness(self)
        s3 = _Ac24UnifiedS3()
        h.broker.s3_client_factory = lambda base: s3
        op = observe_operation(OP_A)
        approval = {
            "schema": envelope.APPROVAL_SCHEMA,
            "operation_id": op["operation_id"],
            "type": op["type"],
            "parameters_sha256": op["parameters_sha256"],
            "host_id": HOST, "host_epoch": 1, "sequence": op["sequence"],
            "owner_sub": "12345678-1234-1234-1234-123456789abc",
            "not_before": op["not_before"],
            "claim_before": op["claim_before"],
            "approved_at": op["not_before"],
        }
        raw_approval = envelope.canonical(signed_approval(op, approval))
        approval_result = s3.put_raw(
            slot.approval_key(HOST, OP_A), raw_approval)
        op = dict(op, approval={
            "version_id": approval_result["VersionId"],
            "sha256": envelope.digest(raw_approval)})
        s3.put_raw(slot.slot_key(HOST), envelope.canonical(op))
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        local = state_mod.LocalState(
            root, lock_factory=lambda path: _Ac24NullHandle(),
            fsync_dir=lambda path: None)
        signaler = poll_signal_mod.PollSignaler(
            slot.SlotReader(s3, HOST), local, now=lambda: NOW)
        signaled = signaler.signal_once()
        self.assertEqual(signaled["state"], "ready")
        self.assertIs(signaled["signaled"], True)
        snapshot = local.local_signal()
        self.assertIsNotNone(snapshot)

        class BrokerBackedFactory:
            def __init__(self):
                self.calls = 0
                self.delivery = None
                self.snapshots = []

            def bind_delivery(self, delivery):
                self.delivery = delivery

            def __call__(self, operation):
                self.calls += 1
                pins = {
                    "slot": {"version_id": self.delivery.version_id,
                             "sha256": self.delivery.sha256,
                             "etag": self.delivery.etag},
                    "approval": dict(operation["approval"]),
                }
                snapshot_creds = client.ensure_operation_credentials(
                    h.client_config("executor"), operation, pins,
                    now=lambda: h.clock.now(),
                    transport=h.transport("executor"))
                self.snapshots.append(snapshot_creds)
                return s3

        factory = BrokerBackedFactory()
        observations = []

        def observe_fn(operation):
            observations.append(operation["operation_id"])
            return {"schema": observe_mod.OBSERVATION_SCHEMA,
                    "profile": operation["parameters"]["profile"],
                    "captured": NOW.isoformat()}

        agent = runtime_mod.Agent(
            identity.HostIdentity(HOST, 1),
            slot.SlotReader(s3, HOST),
            slot.ApprovalReader(s3, HOST, load_owner_keys=owner_fixture_registry,
                                now=lambda: NOW),
            claim_mod.ClaimStore(s3, HOST),
            local,
            receipt_mod.ReceiptStore(s3, HOST),
            observe_fn,
            now=lambda: NOW, monotonic=lambda: 1000.0,
            session_policy_client_factory=factory)
        first = slot.run_poll(
            agent.slot, agent.process, cycles=1,
            adjudicate=lambda read: agent.process_signal(snapshot, read),
            sleeper=lambda _seconds: None)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["state"], "succeeded", first)
        self.assertEqual(first[0]["operation_id"], OP_A)
        self.assertEqual(observations, [OP_A])
        self.assertEqual(factory.calls, 1)
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(
            factory.snapshots[0]["purpose"], "operation")
        self.assertRegex(factory.snapshots[0]["session_name"],
                         creds._SESSION_NAME_RE)
        receipt_rows = s3.objects[slot.receipt_key(HOST, OP_A)]
        self.assertEqual(len(receipt_rows), 1)
        receipt_row = json.loads(receipt_rows[0]["Body"])
        self.assertEqual(receipt_row["state"], "succeeded")
        self.assertIs(receipt_row["deployment_verified"], False)
        self.assertIs(receipt_row["execution_authorized"], False)
        self.assertIn(slot.claim_key(HOST, OP_A), s3.objects)
        self.assertTrue(local.signal_consumed(snapshot))
        claim_count = len(s3.objects[slot.claim_key(HOST, OP_A)])
        self.assertTrue(Path(h.files["executor"]["operation"]).exists())
        # Second pass: skipped/signal-already-consumed BEFORE constructing a
        # narrowed/client session (factory and STS counts unchanged).
        second = slot.run_poll(
            agent.slot, agent.process, cycles=1,
            adjudicate=lambda read: agent.process_signal(snapshot, read),
            sleeper=lambda _seconds: None)
        self.assertEqual(second[0]["state"], "skipped", second)
        self.assertEqual(second[0]["reason"], "signal-already-consumed")
        self.assertIs(second[0]["executed"], False)
        self.assertEqual(factory.calls, 1)
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(len(s3.objects[slot.receipt_key(HOST, OP_A)]), 1)
        self.assertEqual(
            len(s3.objects[slot.claim_key(HOST, OP_A)]), claim_count)
        self.assertEqual(observations, [OP_A])


    def test_ac24_via_real_cli_entrypoints_poll_signal_gate_and_observe(self):
        """AC-24 (ronda 3): pass through the REAL CLI entrypoints:
        poll-signal with the broker client, path-trigger equivalent gate in
        cli.main('poll'), and the real _default_session_policy_client_factory
        for observe. Offline doubles only (STS/S3, boto3 session)."""
        import host_agent_cli as cli
        if os.name == "posix" and os.geteuid() != 0:
            self.skipTest("real AC-24 CLI broker delivery requires "
                          "POSIX root or Windows (two-UID fixture)")
        h = Harness(self, fake_writer=False)
        s3 = _Ac24UnifiedS3()
        h.broker.s3_client_factory = lambda base: s3
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        h.clock.start = base_now
        h.clock.current = base_now
        op = observe_operation(
            OP_A, not_before=base_now,
            claim_before=base_now + MAX_WINDOW)
        approval = {
            "schema": envelope.APPROVAL_SCHEMA,
            "operation_id": op["operation_id"],
            "type": op["type"],
            "parameters_sha256": op["parameters_sha256"],
            "host_id": HOST, "host_epoch": 1, "sequence": op["sequence"],
            "owner_sub": "12345678-1234-1234-1234-123456789abc",
            "not_before": op["not_before"],
            "claim_before": op["claim_before"],
            "approved_at": op["not_before"],
        }
        raw_approval = envelope.canonical(signed_approval(op, approval))
        approval_result = s3.put_raw(
            slot.approval_key(HOST, OP_A), raw_approval)
        op = dict(op, approval={
            "version_id": approval_result["VersionId"],
            "sha256": envelope.digest(raw_approval)})
        s3.put_raw(slot.slot_key(HOST), envelope.canonical(op))

        root = Path(tempfile.mkdtemp(prefix="bakata-ac24-cli-"))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        if os.name == "posix":
            os.chmod(root, 0o755)
        poller_state = root / "poller-state"
        executor_state = root / "executor-state"
        signal_dir = root / "signal"
        consumed_dir = root / "consumed"
        for directory in (signal_dir, consumed_dir):
            directory.mkdir(mode=0o755)
            os.chmod(directory, 0o755)

        poller_sock = root / "poller.sock"
        executor_sock = root / "executor.sock"
        poller_doc = dict(h.client_config("poller"),
                          broker_socket=str(poller_sock))
        executor_doc = dict(h.client_config("executor"),
                            broker_socket=str(executor_sock))
        poller_cfg = root / "credentials-poller.json"
        executor_cfg = root / "credentials-executor.json"
        _write(poller_cfg, json.dumps(poller_doc, sort_keys=True), 0o600)
        _write(executor_cfg, json.dumps(
            executor_doc, sort_keys=True), 0o600)
        uid = os.geteuid() if os.name == "posix" else 0
        gid = os.getegid() if os.name == "posix" else 0
        if os.name == "posix":
            os.chown(poller_cfg, uid, gid)
            os.chown(executor_cfg, uid, gid)

        sessions = []
        services = []

        class FakeSession:
            def __init__(self, *args, **kwargs):
                sessions.append(dict(kwargs))

            def client(self, service, **kwargs):
                services.append(service)
                if service != "s3":
                    raise AssertionError("unexpected AWS client " + service)
                return s3

        class FakeConfig:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        fake_boto3 = types.ModuleType("boto3")
        fake_boto3.Session = FakeSession
        fake_config_module = types.ModuleType("botocore.config")
        fake_config_module.Config = FakeConfig
        fake_botocore = types.ModuleType("botocore")
        fake_botocore.config = fake_config_module
        modules = {"boto3": fake_boto3, "botocore": fake_botocore,
                   "botocore.config": fake_config_module}

        def send_frame(socket_path, frame, **kwargs):
            service = ("poller" if str(socket_path) == str(poller_sock)
                       else "executor")
            return h.transport(service)(socket_path, frame)

        observations = []

        def observe_fn(operation, paths, now=None):
            observations.append(operation["operation_id"])
            return {"schema": observe_mod.OBSERVATION_SCHEMA,
                    "profile": operation["parameters"]["profile"],
                    "captured": h.clock.now().isoformat()}

        patches = [
            patch.dict(sys.modules, modules),
            clean_env(),
            patch.object(client, "send_frame", side_effect=send_frame),
            patch.object(creds, "service_config_custody",
                         side_effect=lambda service: (uid, gid, 0o600)),
            patch.object(cli, "_utcnow", side_effect=h.clock.now),
            patch.object(cli.observe, "execute", side_effect=observe_fn),
            patch.object(slot.owner_approval, "load_registry", owner_fixture_registry),
        ]
        if os.name == "posix" and os.geteuid() != 0:
            patches.append(patch.object(
                cli.identity.HostIdentity, "load",
                side_effect=lambda path, expected_uid=0:
                identity.HostIdentity(HOST, 1)))
        if os.name != "posix":
            patches.append(patch.object(
                state_mod, "_fsync_dir", lambda path: None))
            patches.append(patch.object(
                state_mod, "_flock", lambda path: _Ac24NullHandle()))
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for patcher in patches:
            stack.enter_context(patcher)

        signal_out = io.StringIO()
        with contextlib.redirect_stdout(signal_out):
            signal_code = cli.main([
                "poll-signal", "--no-stage",
                "--registry", str(h.identity_path),
                "--state-dir", str(poller_state),
                "--signal-dir", str(signal_dir),
                "--consumed-signal-dir", str(consumed_dir),
                "--credentials-config", str(poller_cfg),
                "--cycles", "1"])
        self.assertEqual(signal_code, 0, signal_out.getvalue())
        signal_row = json.loads(signal_out.getvalue().splitlines()[0])
        self.assertEqual(signal_row["state"], "ready", signal_row)
        self.assertIs(signal_row["signaled"], True)
        signal_path = signal_dir / "signal.json"
        self.assertTrue(signal_path.exists())
        signal_bytes = signal_path.read_bytes()
        self.assertEqual(
            state_mod.LocalState(
                executor_state, signal_dir=signal_dir,
                consumed_signal_dir=consumed_dir).local_signal()[
                    "operation_id"], OP_A)

        poll_args = [
            "poll", "--no-stage", "--cycles", "1",
            "--registry", str(h.identity_path),
            "--state-dir", str(executor_state),
            "--signal-dir", str(signal_dir),
            "--consumed-signal-dir", str(consumed_dir),
            "--credentials-config", str(executor_cfg)]
        poll_out = io.StringIO()
        with contextlib.redirect_stdout(poll_out):
            poll_code = cli.main(poll_args)
        self.assertEqual(poll_code, 0, poll_out.getvalue())
        poll_lines = [json.loads(line) for line in
                      poll_out.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(poll_lines), 1, poll_lines)
        first = poll_lines[0]
        self.assertEqual(first["state"], "succeeded", first)
        self.assertEqual(first["operation_id"], OP_A)
        self.assertEqual(observations, [OP_A])
        self.assertEqual(
            len(s3.objects[slot.claim_key(HOST, OP_A)]), 1)
        receipt_rows = s3.objects[slot.receipt_key(HOST, OP_A)]
        self.assertEqual(len(receipt_rows), 1)
        receipt_row = json.loads(receipt_rows[0]["Body"])
        self.assertEqual(receipt_row["state"], "succeeded")
        self.assertIs(receipt_row["deployment_verified"], False)
        self.assertIs(receipt_row["execution_authorized"], False)
        self.assertNotIn("ssm", services)
        self.assertNotIn("sts", services)
        sts_before = len(h.sts.calls)
        claim_count = len(s3.objects[slot.claim_key(HOST, OP_A)])
        receipt_count = len(s3.objects[slot.receipt_key(HOST, OP_A)])
        session_count = len(sessions)
        # Second pass: CLI poll gate returns skipped/signal-already-consumed
        # BEFORE building any client/session/factory or calling STS.
        second_out = io.StringIO()
        with contextlib.redirect_stdout(second_out):
            second_code = cli.main(poll_args)
        self.assertEqual(second_code, 0, second_out.getvalue())
        second = json.loads(second_out.getvalue().splitlines()[0])
        self.assertEqual(second["state"], "skipped", second)
        self.assertEqual(second["reason"], "signal-already-consumed")
        self.assertIs(second["executed"], False)
        self.assertEqual(len(h.sts.calls), sts_before)
        self.assertEqual(len(sessions), session_count)
        self.assertEqual(len(observations), 1)
        self.assertEqual(
            len(s3.objects[slot.claim_key(HOST, OP_A)]), claim_count)
        self.assertEqual(
            len(s3.objects[slot.receipt_key(HOST, OP_A)]), receipt_count)
        self.assertEqual(signal_path.read_bytes(), signal_bytes)


@unittest.skipUnless(os.name == "posix",
                     "POSIX/WSL custody and two-UID real checks only")
class PosixReviewCorrectionTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0:
            self.skipTest("requires WSL/root euid 0 for real UIDs")
        import pwd
        try:
            self.poller = pwd.getpwnam("bakata-poller")
            self.executor = pwd.getpwnam("bakata-executor")
        except KeyError:
            self.skipTest("bakata-poller/bakata-executor users absent")
        self.h = Harness(self, fake_writer=False, validate_directories=True)

    def test_wrong_gid_and_special_file_rejected_without_blocking(self):
        response = self.h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        target = Path(self.h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        # Wrong GID with correct UID/mode is rejected at read.
        os.chown(sidecar, self.poller.pw_uid, self.executor.pw_gid)
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials_v2(
                self.h.client_config("poller"), purpose="slot",
                now=self.h.clock.now())
        self.assertEqual(caught.exception.code,
                         "credentials-custody-invalid")
        os.chown(sidecar, self.poller.pw_uid, self.poller.pw_gid)
        # Special FIFO at the managed path is rejected without blocking.
        # Keep the valid sidecar so the reader reaches the managed path.
        target.unlink()
        os.mkfifo(target, 0o600)
        os.chown(target, self.poller.pw_uid, self.poller.pw_gid)
        started = time.monotonic()
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.read_managed_credentials_v2(
                self.h.client_config("poller"), purpose="slot",
                now=self.h.clock.now())
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(caught.exception.code,
                         "credentials-custody-invalid")
        # Privileged broker JSON load rejects FIFO without blocking too.
        fifo = self.h.base / "fifo-config"
        os.mkfifo(fifo, 0o600)
        started = time.monotonic()
        with self.assertRaises(broker_mod.BrokerError) as caught:
            broker_mod._load_custody_json(
                fifo, expected_uid=0, max_bytes=1024, exact_mode=0o600)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(caught.exception.code, "invalid-broker-config")

    def test_concurrent_name_substitution_two_uids(self):
        outside = self.h.base / "outside-target"
        outside.write_text("outside-untouched", encoding="utf-8")
        os.chown(outside, 0, 0)
        os.chmod(outside, 0o644)
        stop = self.h.base / "stop-attacker"
        attacker_script = self.h.base / "attacker.py"
        attacker_script.write_text(
            "import os, pathlib, sys, time\n"
            "d = pathlib.Path(sys.argv[1])\n"
            "outside = sys.argv[2]\n"
            "stop = sys.argv[3]\n"
            "targets = [d / 'aws-credentials',\n"
            "           d / 'aws-credentials.metadata.json']\n"
            "while not pathlib.Path(stop).exists():\n"
            "    for t in targets:\n"
            "        try:\n"
            "            os.unlink(t)\n"
            "        except OSError:\n"
            "            pass\n"
            "        try:\n"
            "            os.symlink(outside, t)\n"
            "        except OSError:\n"
            "            pass\n"
            "    time.sleep(0.001)\n",
            encoding="utf-8")
        os.chmod(attacker_script, 0o644)

        def demote():
            os.setgroups([])
            os.setgid(self.poller.pw_gid)
            os.setuid(self.poller.pw_uid)

        proc = subprocess.Popen(
            [sys.executable, str(attacker_script),
             str(self.h.dirs["poller"]), str(outside), str(stop)],
            preexec_fn=demote, cwd=str(self.h.base),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def stop_attacker():
            stop.write_text("x", encoding="utf-8")
            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
            for pipe in (proc.stdout, proc.stderr):
                try:
                    pipe.close()
                except Exception:
                    pass

        self.addCleanup(stop_attacker)
        time.sleep(0.1)
        last = None
        for _ in range(3):
            last = self.h.slot_read("poller")
            if last["status"] == "ok":
                break
            self.h.clock.advance(780)
        self.assertIn(last["status"], ("ok", "unavailable", "uncertain"))
        stop_attacker()
        self.assertEqual(outside.read_text(encoding="utf-8"),
                         "outside-untouched")
        self.assertEqual(
            [p for p in self.h.state_dir.iterdir()
             if p.name.startswith(".bakata-stage-")], [])
        # Whatever the attacker left in the directory, the reader either
        # fails closed or returns a coherent pair -- never a mixed/unsafe one.
        try:
            snapshot = creds.read_managed_credentials_v2(
                self.h.client_config("poller"), purpose="slot",
                now=self.h.clock.now())
        except creds.CredentialsError as exc:
            self.assertIn(exc.code, (
                "credentials-custody-invalid", "credentials-invalid",
                "credentials-unavailable"))
        else:
            self.assertRegex(snapshot["generation"], r"^[0-9a-f]{64}$")

    def test_two_real_broker_processes_wsl_single_sts_call(self):
        root = self.h
        # Release the in-process harness broker before spawning processes
        # that must contend for the same durable lifetime lock.
        root.broker.close()
        # Two distinct broker processes sharing the SAME state/ledger and
        # service directories, on distinct socket paths.
        calls_file = root.base / "sts-calls-two-procs.jsonl"
        audit_file = root.base / "audit-two-procs.jsonl"
        base_now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        child_script = root.base / "broker_proc.py"
        child_script.write_text(
            "import datetime as dt, json, os, socket, sys, traceback\n"
            "sys.path.insert(0, %r)\n"
            "import host_agent_sts_broker as b\n"
            "import host_agent_envelope as e\n"
            "cfg_path, sock_path, ready_path, calls_file, audit_file = "
            "sys.argv[1:6]\n"
            "os.environ['AWS_EC2_METADATA_DISABLED'] = 'true'\n"
            "os.environ['AWS_CONFIG_FILE'] = os.devnull\n"
            "os.environ['AWS_SHARED_CREDENTIALS_FILE'] = os.devnull\n"
            "try:\n"
            "    class STS:\n"
            "        def assume_role(self, **kw):\n"
            "            with open(calls_file, 'a') as f:\n"
            "                f.write(json.dumps(kw, sort_keys=True) + '\\n')\n"
            "            exp = dt.datetime.now(dt.timezone.utc) + "
            "dt.timedelta(seconds=900)\n"
            "            return {'Credentials': {\n"
            "                'AccessKeyId': 'ASIA-TWO-PROC',\n"
            "                'SecretAccessKey': %r, 'SessionToken': %r,\n"
            "                'Expiration': exp},\n"
            "                'ResponseMetadata': {'RequestId': 'req-proc'}}\n"
            "    def base(wall):\n"
            "        return {'access_key_id': 'ASIA-BASE',\n"
            "                'secret_access_key': %r, 'session_token': %r,\n"
            "                'expires_at': wall + "
            "dt.timedelta(seconds=900)}\n"
            "    broker = b.from_config_path(\n"
            "        cfg_path, expected_uid=0, base_provider=base,\n"
            "        sts_client_factory=lambda x: STS(),\n"
            "        s3_client_factory=lambda x: (_ for _ in ()).throw("
            "RuntimeError('unused-s3')),\n"
            "        audit_sink=lambda ev: open(audit_file, 'a').write("
            "json.dumps(ev, sort_keys=True) + '\\n'),\n"
            "        validate_directories=True)\n"
            "    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "    sock.bind(sock_path)\n"
            "    os.chmod(sock_path, 0o666)\n"
            "    sock.listen(8)\n"
            "    open(ready_path, 'w').write(str(os.getpid()))\n"
            "    broker.serve(sock)\n"
            "except Exception as exc:\n"
            "    print(json.dumps({'error': getattr(exc, 'code', "
            "type(exc).__name__)}), file=sys.stderr, flush=True)\n"
            "    sys.exit(1)\n" % (
                str(AGENT_DIR), SECRET_SENTINEL, TOKEN_SENTINEL,
                BASE_SECRET_SENTINEL, BASE_TOKEN_SENTINEL),
            encoding="utf-8")
        os.chmod(child_script, 0o644)
        configs = []
        for index in ("a", "b"):
            cfg = copy.deepcopy(root.config)
            sock = root.run_dir / ("sts-%s.sock" % index)
            cfg["socket_path"] = str(sock)
            cfg_path = root.base / ("broker-%s.json" % index)
            _write(cfg_path, json.dumps(cfg, sort_keys=True), 0o600)
            os.chown(cfg_path, 0, 0)
            ready = root.base / ("ready-%s" % index)
            configs.append((cfg_path, sock, ready))
        procs = []
        for cfg_path, sock, ready in configs:
            procs.append(subprocess.Popen(
                [sys.executable, str(child_script), str(cfg_path),
                 str(sock), str(ready), str(calls_file), str(audit_file)],
                cwd=str(root.base), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True))

        def cleanup_procs():
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                for pipe in (proc.stdout, proc.stderr):
                    try:
                        pipe.close()
                    except Exception:
                        pass

        self.addCleanup(cleanup_procs)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            ready_count = sum(1 for _, _, r in configs if r.exists())
            exited = [p for p in procs if p.poll() is not None]
            if ready_count == 1 and len(exited) == 1:
                break
            time.sleep(0.05)
        ready_configs = [(cfg_path, sock, r)
                         for cfg_path, sock, r in configs if r.exists()]
        self.assertEqual(len(ready_configs), 1,
                         [p.poll() for p in procs])
        loser = [p for p in procs if p.poll() is not None][0]
        self.assertNotEqual(loser.returncode, 0)
        self.assertIn("state-locked", loser.stderr.read())
        # Send the same slot.read twice to the single winner (two client
        # connections); only ONE STS call may happen.
        winner_sock = ready_configs[0][1]
        frame = client.encode_request(client.build_request(kind="slot.read"))
        responses = []

        def client_call():
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(10)
            s.connect(str(winner_sock))
            s.sendall(frame)
            s.shutdown(socket.SHUT_WR)
            data = b""
            while not data.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
            s.close()
            responses.append(json.loads(data))

        threads = [threading.Thread(target=client_call) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual(len(responses), 2)
        self.assertEqual(sorted(r["status"] for r in responses),
                         ["ok", "ok"])
        lines = (calls_file.read_text(encoding="utf-8").splitlines()
                 if calls_file.exists() else [])
        self.assertEqual(len(lines), 1)

    # -- RONDA 2: ALTO 5 (WSL two bind mounts) ---------------------------
    def test_two_bind_mounts_no_exdev_and_mismatch_fails_before_sts(self):
        h = self.h
        h.broker.close()
        base = Path(tempfile.mkdtemp(prefix="bakata-bind-"))
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        os.chmod(base, 0o700)
        src_state = base / "src-state"
        src_target = base / "src-target"
        mnt_state = base / "mnt-state"
        mnt_target = base / "mnt-target"
        for directory in (src_state, src_target, mnt_state, mnt_target):
            directory.mkdir(mode=0o700)
            os.chmod(directory, 0o700)
        os.chown(src_state, 0, 0)
        os.chown(mnt_state, 0, 0)
        os.chown(src_target, self.poller.pw_uid, self.poller.pw_gid)
        os.chown(mnt_target, self.poller.pw_uid, self.poller.pw_gid)
        mounted = []

        def bind(source, mountpoint):
            result = subprocess.run(
                ["mount", "--bind", str(source), str(mountpoint)],
                capture_output=True, text=True)
            if result.returncode != 0:
                self.skipTest("bind mount unavailable: %s"
                              % result.stderr.strip())
            mounted.append(mountpoint)

        bind(src_state, mnt_state)
        bind(src_target, mnt_target)

        def unmount_all():
            for mountpoint in reversed(mounted):
                subprocess.run(["umount", "-l", str(mountpoint)],
                               capture_output=True, text=True)
        self.addCleanup(unmount_all)
        # Same underlying st_dev, distinct Linux mount IDs (two binds).
        self.assertEqual(os.stat(mnt_state).st_dev,
                         os.stat(mnt_target).st_dev)
        self.assertNotEqual(
            creds._fd_mount_id(os.open(str(mnt_state), os.O_RDONLY
                                       | os.O_DIRECTORY)),
            creds._fd_mount_id(os.open(str(mnt_target), os.O_RDONLY
                                       | os.O_DIRECTORY)))
        # Old layout (staging in state_dir mount, target in another bind)
        # now fails closed BEFORE creating/publishing anything with clear
        # error, instead of rename -> EXDEV after STS.
        target = mnt_target / "aws-credentials"
        ini = (b"[default]\naws_access_key_id = A\n"
               b"aws_secret_access_key = B\naws_session_token = C\n"
               b"region = us-east-1\n")
        expiry = (dt.datetime.now(dt.timezone.utc)
                  + dt.timedelta(seconds=900)).isoformat()
        sidecar = {
            "schema": creds.META_SCHEMA_V2, "role": "poller",
            "access_key_id": "A", "expires_at": expiry,
            "role_arn": creds._role_arn_for("poller"),
            "session_name": "bakata-ha-p-s-" + "0" * 32 + "-1",
            "purpose": "slot-read", "operation_id": None,
            "slot_sha256": None,
            "generation": hashlib.sha256(ini).hexdigest(),
        }
        with self.assertRaises(creds.CredentialsError) as caught:
            creds.write_managed_pair_v2(
                target, ini, sidecar, owner_uid=self.poller.pw_uid,
                owner_gid=self.poller.pw_gid, staging_dir=str(mnt_state),
                expected_uid=0)
        self.assertEqual(caught.exception.code, "staging-mount-mismatch")
        self.assertFalse(target.exists())
        self.assertFalse(Path(str(target) + ".metadata.json").exists())
        self.assertEqual(list(mnt_target.iterdir()), [])
        # Broker with per-target staging root INSIDE the target bind mount:
        # rename never crosses mounts (no EXDEV), pair delivered and valid.
        h.dirs["poller"] = mnt_target
        h.state_dir = mnt_state
        h.files["poller"]["slot"] = mnt_target / "aws-credentials"
        h.config["state_dir"] = str(mnt_state)
        h.config["services"]["poller"]["slot_file"] = str(
            mnt_target / "aws-credentials")
        h.build_broker()
        response = h.slot_read("poller")
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual(len(h.sts.calls), 1)
        self.assertTrue(target.exists())
        self.assertTrue(Path(str(target) + ".metadata.json").exists())
        staging = creds.ensure_broker_staging_root(
            mnt_target, expected_uid=0, expected_gid=0)
        self.assertEqual(stat.S_IMODE(os.stat(staging).st_mode), 0o700)
        self.assertEqual(os.stat(staging).st_uid, 0)
        self.assertEqual(os.stat(staging).st_gid, 0)
        self.assertEqual(
            [p for p in staging.iterdir()
             if p.name.startswith(".bakata-stage-")], [])

    # -- RONDA 2: ALTO 6 (real poller UID) --------------------------------
    def test_legacy_gate_unreadable_marker_blocks_under_real_poller_uid(self):
        base = Path(tempfile.mkdtemp(prefix="bakata-gate-"))
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        os.chmod(base, 0o755)
        private = base / "private"
        private.mkdir(mode=0o700)
        os.chmod(private, 0o700)
        os.chown(private, 0, 0)
        private_marker = private / "sts.sock"  # absent; lstat EACCES
        missing = base / "missing-marker"
        script = base / "gate-child.py"
        script.write_text(
            "import json, sys\n"
            "sys.path.insert(0, %r)\n"
            "sys.path.insert(0, %r)\n"
            "import host_agent_cli as cli\n"
            "import host_agent_session_policy as sp\n"
            "private_path, missing_path = sys.argv[1:3]\n"
            "blocked = cli.provisioned_host_detected([private_path])\n"
            "missing_ok = cli.provisioned_host_detected([missing_path])\n"
            "cli.LEGACY_MANUAL_GATE_PATHS = (private_path,)\n"
            "factory = cli._default_session_policy_client_factory(\n"
            "    %r, None, legacy_manual=True)\n"
            "try:\n"
            "    factory(%r)\n"
            "    factory_code = 'unexpected-pass'\n"
            "except sp.SessionPolicyUnavailable as exc:\n"
            "    factory_code = exc.code\n"
            "print(json.dumps({'blocked': blocked, 'missing': missing_ok,\n"
            "    'factory_code': factory_code}, sort_keys=True))\n" % (
                str(ROOT / "scripts"), str(AGENT_DIR), HOST,
                observe_operation()))
        os.chmod(script, 0o644)

        def demote():
            os.setgroups([])
            os.setgid(self.poller.pw_gid)
            os.setuid(self.poller.pw_uid)

        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("AWS_")}
        result = subprocess.run(
            [sys.executable, str(script), str(private_marker), str(missing)],
            capture_output=True, text=True, env=env, cwd=str(base),
            preexec_fn=demote, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)
        self.assertIs(row["blocked"], True)
        self.assertIs(row["missing"], False)
        self.assertEqual(row["factory_code"],
                         "legacy-manual-forbidden-on-provisioned-host")



    # -- RONDA 3: P1 montaje y P1 legado con UID real ---------------------
    def test_mount_id_missing_or_mismatch_fails_before_sts(self):
        for label in ("one_missing", "both_missing", "different"):
            with self.subTest(case=label):
                h = Harness(self, fake_writer=False,
                            validate_directories=True)
                real_mount_id = creds._fd_mount_id
                calls = {"n": 0}

                def fake_mount_id(fd):
                    calls["n"] += 1
                    if label == "both_missing":
                        return None
                    if label == "one_missing":
                        return real_mount_id(fd) if calls["n"] % 2 == 1 \
                            else None
                    return 1001 if calls["n"] % 2 == 1 else 1002

                with patch.object(creds, "_fd_mount_id",
                                  side_effect=fake_mount_id):
                    response = h.slot_read("poller")
                self.assertEqual(response["status"], "unavailable", response)
                self.assertEqual(response["error"], "staging-mount-mismatch")
                self.assertEqual(h.sts.calls, [])
                self.assertFalse(Path(h.files["poller"]["slot"]).exists())

    def test_route_swap_between_preflight_and_commit_not_redirected(self):
        # Swap before the request: detected at preflight before STS.
        h = Harness(self, fake_writer=False, validate_directories=True)
        original = h.dirs["poller"]
        backup = h.base / "orig-poller-a"
        os.rename(original, backup)
        os.mkdir(original, 0o700)
        os.chmod(original, 0o700)
        os.chown(original, *self.h.identities["poller"])
        before = h.slot_read("poller")
        self.assertEqual(before["status"], "unavailable", before)
        self.assertEqual(before["error"], "staging-mount-mismatch")
        self.assertEqual(h.sts.calls, [])
        self.assertEqual(list(original.iterdir()), [])
        # Swap DURING STS (after preflight/pre-STS barrier): writes stay
        # anchored to the held descriptors; new path receives nothing; no ok.
        h2 = Harness(self, fake_writer=False, validate_directories=True)
        original2 = h2.dirs["poller"]
        backup2 = h2.base / "orig-poller-b"
        poller_identity = self.h.identities["poller"]

        class SwapSTS:
            def assume_role(self, **kwargs):
                h2.sts.calls.append(dict(kwargs))
                os.rename(original2, backup2)
                os.mkdir(original2, 0o700)
                os.chmod(original2, 0o700)
                os.chown(original2, *poller_identity)
                return {"Credentials": {
                    "AccessKeyId": "ASIA-SWAP",
                    "SecretAccessKey": SECRET_SENTINEL,
                    "SessionToken": TOKEN_SENTINEL,
                    "Expiration": h2.clock.now() + dt.timedelta(
                        seconds=900)},
                    "ResponseMetadata": {"RequestId": "req-swap"}}

        h2.broker.sts_client_factory = lambda base: SwapSTS()
        response = h2.slot_read("poller")
        self.assertEqual(response["status"], "unavailable", response)
        self.assertEqual(response["error"], "staging-mount-mismatch")
        self.assertEqual(len(h2.sts.calls), 1)
        self.assertEqual(list(original2.iterdir()), [])
        self.assertFalse((backup2 / "aws-credentials").exists())
        self.assertFalse(
            (backup2 / "aws-credentials.metadata.json").exists())
        staging = backup2 / creds.BROKER_STAGING_DIRNAME
        if staging.exists():
            self.assertEqual(
                [p for p in staging.iterdir()
                 if p.name.startswith((".bakata-stage-",
                                       ".bakata-backup-"))], [])
        self.assertFalse(any(
            e.get("status") == "ok"
            for e in h2.read_audit_events()))

    def test_legacy_gate_real_poller_uid_v1_custody_without_flag(self):
        base = Path(tempfile.mkdtemp(prefix="bakata-r3-gate-"))
        self.addCleanup(lambda: shutil.rmtree(base, ignore_errors=True))
        os.chmod(base, 0o755)
        private = base / "private"
        private.mkdir(mode=0o700)
        os.chmod(private, 0o700)
        os.chown(private, 0, 0)
        private_marker = private / "sts.sock"
        missing = base / "missing-marker"
        v1_path = base / "credentials-poller.json"
        v1_doc = {
            "schema": creds.SCHEMA, "role": "poller",
            "signer_command": ["/bin/true"],
            "signer_args": ["--profile-arn", "{profile_arn}",
                            "--certificate", "{certificate}",
                            "--private-key", "{key}",
                            "--session-duration", "{ttl_seconds}"],
            "certificate": "/etc/bakata/host-agent/pki/poller/x.pem",
            "key": "/etc/bakata/host-agent/pki/poller/x.key",
            "trust_anchor": "/etc/bakata/host-agent/pki/ca.pem",
            "profile_arn": "other-profile",
            "credentials_file":
                "/var/lib/bakata/host-agent-poller/aws-credentials",
            "ttl_seconds": 900, "refresh_margin_seconds": 120,
            "region": "us-east-1"}
        _write(v1_path, json.dumps(v1_doc, sort_keys=True), 0o640)
        os.chown(v1_path, 0, self.poller.pw_gid)
        script = base / "legacy-gate-child.py"
        script.write_text(
            "import json, sys\n"
            "sys.path.insert(0, %r)\n"
            "sys.path.insert(0, %r)\n"
            "import host_agent_cli as cli\n"
            "import host_agent_credentials as creds\n"
            "private_path, missing_path, cfg, gid = sys.argv[1:5]\n"
            "calls = []\n"
            "def fake_ensure(config, role=None):\n"
            "    calls.append(role)\n"
            "    return {'role': 'poller', 'credentials_file': "
            "'/tmp/aws-credentials'}\n"
            "creds.ensure_credentials = fake_ensure\n"
            "cli.credentials_helper.ensure_credentials = fake_ensure\n"
            "pin = (0, int(gid), 0o640)\n"
            "out = {}\n"
            "for label, marker in (('private', private_path), "
            "('missing', missing_path)):\n"
            "    cli.LEGACY_MANUAL_GATE_PATHS = (marker,)\n"
            "    calls.clear()\n"
            "    try:\n"
            "        meta = cli._provisioned_credentials(\n"
            "            'poller', cfg, required=True,\n"
            "            config_service='poller', config_custody=pin)\n"
            "        out[label] = {'ok': True, 'calls': len(calls)}\n"
            "    except Exception as exc:\n"
            "        out[label] = {'ok': False,\n"
            "            'code': getattr(exc, 'code', type(exc).__name__),\n"
            "            'calls': len(calls)}\n"
            "print(json.dumps(out, sort_keys=True))\n" % (
                str(ROOT / "scripts"), str(AGENT_DIR)))
        os.chmod(script, 0o644)

        def demote():
            os.setgroups([])
            os.setgid(self.poller.pw_gid)
            os.setuid(self.poller.pw_uid)

        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("AWS_")}
        result = subprocess.run(
            [sys.executable, str(script), str(private_marker),
             str(missing), str(v1_path), str(self.poller.pw_gid)],
            capture_output=True, text=True, env=env, cwd=str(base),
            preexec_fn=demote, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)
        self.assertIs(row["private"]["ok"], False)
        self.assertEqual(row["private"]["code"],
                         "legacy-manual-forbidden-on-provisioned-host")
        self.assertEqual(row["private"]["calls"], 0)
        self.assertIs(row["missing"]["ok"], True)
        self.assertEqual(row["missing"]["calls"], 1)


class PollerRenewalH1Tests(unittest.TestCase):
    """H-1: the poller session (900 s) renews on time and, once expired,
    asks the broker for a NEW session instead of dying locally.

    Everything runs on the injected ``TestClock`` shared by broker and
    client; nothing sleeps and no network, AWS or real clock is used.
    """

    def _harness(self):
        return Harness(self, fake_writer=False, validate_directories=False)

    def _rotating(self, h):
        """Each emission gets a distinct access key so sessions differ."""
        counter = {"n": 0}
        original = h.sts.assume_role

        def assume_role(**kwargs):
            counter["n"] += 1
            h.sts.access_key_id = "ASIA-SESSION-%d" % counter["n"]
            return original(**kwargs)

        h.sts.assume_role = assume_role

    def _transport(self, h, calls):
        inner = h.transport("poller")

        def wired(socket_path, frame):
            calls.append(h.clock.now())
            return inner(socket_path, frame)

        return wired

    def _ensure(self, h, transport, *, now=None):
        with clean_env():
            return client.ensure_slot_credentials(
                h.client_config("poller"),
                now=h.clock.now if now is None else now,
                transport=transport)

    def _pair_bytes(self, h):
        target = Path(h.files["poller"]["slot"])
        return (target.read_bytes(),
                Path(str(target) + ".metadata.json").read_bytes())

    def test_constants_match_broker_contract(self):
        self.assertEqual(client.TTL_SECONDS, 900)
        self.assertEqual(client.REFRESH_MARGIN_SECONDS, 120)
        self.assertEqual(broker_mod.REFRESH_MARGIN_SECONDS, 120)
        self.assertEqual(slot.CREDENTIAL_RETRY_CAP, 120)

    def test_renewal_on_time_inside_margin_issues_new_session(self):
        h = self._harness()
        self._rotating(h)
        calls = []
        wire = self._transport(h, calls)
        first = self._ensure(h, wire)
        self.assertEqual(first["access_key_id"], "ASIA-SESSION-1")
        self.assertEqual(client.slot_pair_state(
            h.client_config("poller"), h.clock.now())[0], "fresh")
        # 779 s: margin not open yet => idempotent replay, no new STS call.
        h.clock.advance(779)
        again = self._ensure(h, wire)
        self.assertEqual(again["generation"], first["generation"])
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(client.slot_pair_state(
            h.client_config("poller"), h.clock.now())[0], "fresh")
        # 780 s: margin opens (expires - 120) => a new session on time.
        h.clock.advance(1)
        self.assertEqual(client.slot_pair_state(
            h.client_config("poller"), h.clock.now())[0], "renew")
        renewed = self._ensure(h, wire)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertEqual(renewed["access_key_id"], "ASIA-SESSION-2")
        self.assertGreater(renewed["expires_at"], first["expires_at"])
        self.assertEqual((renewed["expires_at"] - h.clock.now()).total_seconds(),
                         900)

    def test_expired_pair_requests_new_session_and_never_serves_old(self):
        h = self._harness()
        self._rotating(h)
        calls = []
        wire = self._transport(h, calls)
        first = self._ensure(h, wire)
        old_files = self._pair_bytes(h)
        # Skip the whole margin window: the poller missed every cycle.
        h.clock.advance(901)
        state, stale = client.slot_pair_state(
            h.client_config("poller"), h.clock.now())
        self.assertEqual(state, "expired")
        self.assertEqual(stale["generation"], first["generation"])
        before = len(calls)
        fresh = self._ensure(h, wire)
        # The expired pair DID reach the broker (H-1) exactly once and the
        # caller got a different, still-valid session.
        self.assertEqual(len(calls) - before, 1)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertEqual(fresh["access_key_id"], "ASIA-SESSION-2")
        self.assertNotEqual(fresh["generation"], first["generation"])
        self.assertGreater(fresh["expires_at"], h.clock.now())
        self.assertNotEqual(self._pair_bytes(h), old_files)

    def test_expiry_boundary_is_inclusive_of_expired(self):
        h = self._harness()
        self._rotating(h)
        calls = []
        wire = self._transport(h, calls)
        self._ensure(h, wire)
        h.clock.advance(900)  # exactly at expiry: not usable any more
        self.assertEqual(client.slot_pair_state(
            h.client_config("poller"), h.clock.now())[0], "expired")
        renewed = self._ensure(h, wire)
        self.assertEqual(renewed["access_key_id"], "ASIA-SESSION-2")
        self.assertEqual(len(h.sts.calls), 2)

    def test_expired_pair_never_used_when_broker_unavailable(self):
        h = self._harness()
        self._rotating(h)
        self._ensure(h, self._transport(h, []))
        h.clock.advance(901)
        before_files = self._pair_bytes(h)
        down_calls = []

        def down(socket_path, frame):
            down_calls.append(frame)
            raise client.BrokerClientError("broker-unavailable")

        with self.assertRaises(client.BrokerClientError) as caught:
            self._ensure(h, down)
        self.assertEqual(caught.exception.code, "broker-unavailable")
        # One attempt, no retry/re-execution, no unlink, no STS call and
        # the stale pair was not returned to the caller.
        self.assertEqual(len(down_calls), 1)
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(self._pair_bytes(h), before_files)

    def test_replayed_old_response_for_expired_pair_is_rejected(self):
        h = self._harness()
        self._rotating(h)
        captured = []
        inner = h.transport("poller")

        def capture(socket_path, frame):
            raw = inner(socket_path, frame)
            captured.append(raw)
            return raw

        self._ensure(h, capture)
        h.clock.advance(901)
        stale_reply = captured[0]

        def replay_old(socket_path, frame):
            return stale_reply

        with self.assertRaises(client.BrokerClientError) as caught:
            self._ensure(h, replay_old)
        self.assertEqual(caught.exception.code, "credentials-expired")

    def test_corrupt_expired_pair_still_rejected_before_socket(self):
        h = self._harness()
        self._ensure(h, self._transport(h, []))
        target = Path(h.files["poller"]["slot"])
        sidecar = Path(str(target) + ".metadata.json")
        row = json.loads(sidecar.read_text(encoding="utf-8"))
        row["generation"] = "0" * 64
        sidecar.write_text(json.dumps(row, sort_keys=True), encoding="utf-8")
        os.chmod(sidecar, 0o600)
        h.clock.advance(901)
        calls = []

        def spy(socket_path, frame):
            calls.append(frame)
            raise AssertionError("socket contacted")

        with self.assertRaises(client.BrokerClientError) as caught:
            self._ensure(h, spy)
        self.assertEqual(caught.exception.code, "credentials-invalid")
        self.assertEqual(calls, [])

    def test_future_dated_expired_state_cannot_be_forged(self):
        # A pair whose expiry is NOT in the past must never be classified
        # "expired" (and so skip validation) through the relaxed read.
        h = self._harness()
        self._ensure(h, self._transport(h, []))
        config = h.client_config("poller")
        with patch.object(
                creds, "read_managed_credentials_v2",
                side_effect=[creds.CredentialsError("credentials-expired"),
                             {"expires_at": h.clock.now()
                              + dt.timedelta(seconds=500),
                              "generation": "1" * 64}]):
            with self.assertRaises(client.BrokerClientError) as caught:
                client.slot_pair_state(config, h.clock.now())
        self.assertEqual(caught.exception.code, "credentials-invalid")

    def test_broker_latency_before_and_after_issue(self):
        h = self._harness()
        self._rotating(h)
        self._ensure(h, self._transport(h, []))
        h.clock.advance(901)
        inner = h.transport("poller")

        def slow(socket_path, frame):
            h.clock.advance(25)  # client waits before the broker answers
            raw = inner(socket_path, frame)
            h.clock.advance(20)  # and after it published the pair
            return raw

        fresh = self._ensure(h, slow)
        self.assertEqual(fresh["access_key_id"], "ASIA-SESSION-2")
        self.assertGreater(fresh["expires_at"], h.clock.now())
        self.assertEqual(len(h.sts.calls), 2)
        # Latency so large that the new session ends before the client
        # finishes: no terna is returned, the caller fails closed.
        h.clock.advance(901)
        inner2 = h.transport("poller")

        def stalled(socket_path, frame):
            raw = inner2(socket_path, frame)
            h.clock.advance(900)
            return raw

        with self.assertRaises(client.BrokerClientError) as caught:
            self._ensure(h, stalled)
        self.assertEqual(caught.exception.code, "credentials-expired")

    def test_renewal_failure_fails_closed_without_reexecution(self):
        # (behavior, first code, outcome of the next cycle). 403/400 are
        # definitive denials: the next cycle recovers with a new session.
        # 429 is an explicit STS rejection: the broker records
        # ``not-emitted`` evidence and (H-2) releases it after the bounded
        # backoff, so the next cycle recovers. 5xx/timeout stay ambiguous
        # ``uncertain`` records: the broker refuses to re-emit without
        # manual reconciliation; the test pins it so the client never
        # papers over it.
        matrix = (("403", "sts-denied", True),
                  ("400", "sts-denied", True),
                  ("429", "sts-uncertain", True),
                  ("500", "sts-uncertain", False),
                  ("timeout", "sts-uncertain", False))
        for behavior, first_code, recovers in matrix:
            with self.subTest(behavior=behavior):
                h = self._harness()
                self._rotating(h)
                self._ensure(h, self._transport(h, []))
                old_files = self._pair_bytes(h)
                h.clock.advance(901)
                h.sts.behavior = behavior
                calls = []
                with self.assertRaises(client.BrokerClientError) as caught:
                    self._ensure(h, self._transport(h, calls))
                self.assertEqual(caught.exception.code, first_code)
                # One request to the broker, one STS attempt (no client
                # retry loop); the expired pair is neither served nor
                # deleted.
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(h.sts.calls), 2)
                self.assertEqual(self._pair_bytes(h), old_files)
                h.sts.behavior = "ok"
                h.clock.advance(120)
                if recovers:
                    fresh = self._ensure(h, self._transport(h, calls))
                    self.assertGreater(fresh["expires_at"], h.clock.now())
                    self.assertNotEqual(self._pair_bytes(h), old_files)
                    self.assertEqual(len(h.sts.calls), 3)
                else:
                    with self.assertRaises(client.BrokerClientError) as again:
                        self._ensure(h, self._transport(h, calls))
                    self.assertEqual(again.exception.code,
                                     "operation-uncertain")
                    self.assertEqual(len(h.sts.calls), 2)
                    self.assertEqual(self._pair_bytes(h), old_files)

    def test_credential_backoff_is_capped_below_session_lifetime(self):
        top = lambda low, high: high  # noqa: E731
        low = lambda low, high: low  # noqa: E731
        delays = [slot.credential_backoff_delay(i, top) for i in range(12)]
        self.assertEqual(delays[:4], [15, 30, 60, 120])
        self.assertTrue(all(d <= 120 for d in delays))
        self.assertTrue(all(slot.credential_backoff_delay(i, low) <= 120
                            for i in range(12)))
        # The generic curve is untouched (still reaches 900 s).
        self.assertEqual(slot.backoff_delay(11, top), 900)

    def test_poll_loops_use_bounded_backoff_only_for_credential_failures(self):
        top = lambda low, high: high  # noqa: E731

        def boom():
            raise creds.CredentialsError("signer-failed")

        sleeps = []

        class Reader:
            def read(self):
                raise slot.SlotUnavailable("slot-unavailable")

        results = slot.run_poll(
            Reader(), lambda delivery: {}, cycles=10, before_cycle=boom,
            sleeper=sleeps.append, rand=top)
        self.assertEqual(len(results), 10)
        self.assertLessEqual(max(sleeps), 120)
        self.assertEqual(sleeps[:4], [15, 30, 60, 120])
        # Slot-read unavailability keeps the generic curve.
        sleeps.clear()
        slot.run_poll(Reader(), lambda delivery: {}, cycles=10,
                      sleeper=sleeps.append, rand=top)
        self.assertEqual(max(sleeps), 900)
        # The signal poller (the real systemd unit) follows the same rule.
        sleeps.clear()

        class Signaler:
            def signal_once(self):
                return {"state": "blocked", "signaled": False,
                        "rearmed": False, "reason": "slot-unavailable"}

        poll_signal_mod.run_poll_signal(
            Signaler(), cycles=10, before_cycle=boom,
            sleeper=sleeps.append, rand=top)
        self.assertLessEqual(max(sleeps), 120)
        sleeps.clear()
        poll_signal_mod.run_poll_signal(
            Signaler(), cycles=10, sleeper=sleeps.append, rand=top)
        self.assertEqual(max(sleeps), 900)

    def test_unbounded_blind_window_regression_timeline(self):
        """Deterministic replay of the retry timeline (see docs).

        Cycles follow the real backoff curve (rand = upper bound) with
        the broker unreachable for the first 3 cycles after expiry. The
        poller must probe the broker within 120 s of each failure and
        obtain a new session on the first cycle after the broker returns.
        """
        h = self._harness()
        self._rotating(h)
        inner = h.transport("poller")
        up = {"value": True}
        probes = []

        def wire(socket_path, frame):
            probes.append(h.clock.now())
            if not up["value"]:
                raise client.BrokerClientError("broker-unavailable")
            return inner(socket_path, frame)

        self._ensure(h, wire)
        h.clock.advance(901)
        up["value"] = False
        attempt = 0
        gaps = []
        recovered = None
        for _cycle in range(8):
            if _cycle == 3:
                up["value"] = True
            try:
                recovered = self._ensure(h, wire)
                break
            except client.BrokerClientError:
                delay = slot.credential_backoff_delay(
                    attempt, lambda low, high: high)
                attempt += 1
                gaps.append(delay)
                h.clock.advance(delay)
        self.assertIsNotNone(recovered)
        self.assertEqual(gaps, [15, 30, 60])
        self.assertLessEqual(max(gaps), 120)
        self.assertEqual(recovered["access_key_id"], "ASIA-SESSION-2")
        self.assertGreater(recovered["expires_at"], h.clock.now())


class UncertainReconciliationH2Tests(unittest.TestCase):
    """H-2: bounded reconciliation of ``uncertain``/``pending`` records.

    Deterministic: shared injected ``TestClock`` (broker + client), the
    durable ledger (``replay.json`` + the managed pair on disk) is the only
    evidence, no sleeps, no network/AWS.
    """

    KEY = "slot:poller"

    def _harness(self):
        return Harness(self, fake_writer=False, validate_directories=False)

    def _rotating(self, h):
        counter = {"n": 0}
        original = h.sts.assume_role

        def assume_role(**kwargs):
            counter["n"] += 1
            h.sts.access_key_id = "ASIA-SESSION-%d" % counter["n"]
            return original(**kwargs)

        h.sts.assume_role = assume_role

    def _events(self, h, name):
        return [e for e in h.audit if e.get("event") == name]

    def _restart(self, h):
        h.broker.close()
        h.build_broker()
        h.sts.behavior = "ok"

    def _record(self, h):
        return h.state.records[self.KEY]

    def _pair_bytes(self, h):
        target = Path(h.files["poller"]["slot"])
        return (target.read_bytes(),
                Path(str(target) + ".metadata.json").read_bytes())

    # -- not emitted ------------------------------------------------------
    def test_explicit_rejection_released_after_backoff_single_retry(self):
        h = self._harness()
        self._rotating(h)
        h.sts.behavior = "429"
        failed = h.slot_read("poller")
        self.assertEqual(failed["status"], "uncertain")
        self.assertEqual(failed["error"], "sts-uncertain")
        rec = self._record(h)
        self.assertEqual(rec["state"], "uncertain")
        self.assertEqual(rec["emission_evidence"], "not-emitted")
        self.assertEqual(len(h.sts.calls), 1)
        h.sts.behavior = "ok"
        # Still inside the bounded backoff (30 s): blocked, zero STS.
        for delta in (0, 10, 19):
            h.clock.advance(delta)
            blocked = h.slot_read("poller")
            self.assertEqual(blocked["error"], "operation-uncertain")
            self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(self._record(h)["state"], "uncertain")
        h.clock.advance(1)  # exactly 30 s after the uncertain mark
        released = h.slot_read("poller")
        self.assertEqual(released["status"], "ok", released)
        self.assertEqual(len(h.sts.calls), 2)
        self.assertTrue(released["session_name"].endswith("-2"))
        rec = self._record(h)
        self.assertEqual(rec["state"], "issued")
        self.assertEqual(rec["issuance"], 2)
        for stale in ("reconcile_retries", "emission_evidence",
                      "uncertain_at", "alert_reason"):
            self.assertNotIn(stale, rec)
        steps = [(t["from"], t["to"]) for t in rec["transitions"]]
        self.assertEqual(steps, [("pending", "uncertain"),
                                 ("uncertain", "failed")])
        self.assertLessEqual(len(rec["transitions"]),
                             broker_mod.MAX_RECORD_TRANSITIONS)
        kinds = [(e["from"], e["to"], e["reason"])
                 for e in self._events(h, "sts-broker-reconcile")]
        self.assertEqual(kinds, [("uncertain", "failed",
                                  "reconcile-released-not-emitted")])
        self.assertEqual(self._events(h, "sts-broker-reconcile-alert"), [])

    def test_only_one_retry_then_blocked_with_alert(self):
        h = self._harness()
        h.sts.behavior = "429"
        h.slot_read("poller")
        h.clock.advance(30)
        second = h.slot_read("poller")  # the single permitted retry
        self.assertEqual(second["error"], "sts-uncertain")
        self.assertEqual(len(h.sts.calls), 2)
        self.assertEqual(self._record(h)["reconcile_retries"], 1)
        self.assertEqual(self._record(h)["emission_evidence"], "not-emitted")
        h.sts.behavior = "ok"
        for delta in (30, 120, 900, 5000):
            h.clock.advance(delta)
            blocked = h.slot_read("poller")
            self.assertEqual(blocked["error"], "operation-uncertain")
            self.assertEqual(len(h.sts.calls), 2)
        alerts = self._events(h, "sts-broker-reconcile-alert")
        self.assertEqual([a["reason"] for a in alerts],
                         ["reconcile-retries-exhausted"])
        self.assertEqual(alerts[0]["action"],
                         "manual-reconciliation-required")

    def test_definitive_failure_or_success_resets_retry_budget(self):
        h = self._harness()
        h.sts.behavior = "429"
        h.slot_read("poller")
        h.clock.advance(30)
        h.sts.behavior = "403"
        denied = h.slot_read("poller")
        self.assertEqual(denied["error"], "sts-denied")
        self.assertNotIn("reconcile_retries", self._record(h))
        h.sts.behavior = "429"
        h.slot_read("poller")  # failed -> new uncertain episode
        h.clock.advance(30)
        h.sts.behavior = "ok"
        again = h.slot_read("poller")
        self.assertEqual(again["status"], "ok", again)
        self.assertEqual(len(h.sts.calls), 4)

    def test_backoff_is_bounded_and_survives_restart(self):
        self.assertEqual(
            [broker_mod.Broker._reconcile_backoff(i) for i in range(6)],
            [30, 60, 120, 120, 120, 120])
        h = self._harness()
        h.sts.behavior = "429"
        h.slot_read("poller")
        h.clock.advance(20)
        self._restart(h)
        self.assertEqual(h.slot_read("poller")["error"],
                         "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        h.clock.advance(10)  # 30 s measured from the persisted mark
        self.assertEqual(h.slot_read("poller")["status"], "ok")
        self.assertEqual(len(h.sts.calls), 2)

    def test_release_save_failure_keeps_record_and_never_emits(self):
        h = self._harness()
        h.sts.behavior = "429"
        h.slot_read("poller")
        h.sts.behavior = "ok"
        h.clock.advance(30)
        real_save = h.state.save

        def failing_save():
            raise broker_mod.BrokerError("state-invalid", "unavailable")

        h.state.save = failing_save
        response = h.slot_read("poller")
        self.assertNotEqual(response["status"], "ok")
        self.assertEqual(len(h.sts.calls), 1)
        self.assertEqual(self._record(h)["state"], "uncertain")
        h.state.save = real_save
        self.assertEqual(h.slot_read("poller")["status"], "ok")
        self.assertEqual(len(h.sts.calls), 2)

    # -- ambiguous ----------------------------------------------------------
    def test_ambiguous_failures_stay_uncertain_with_single_alert(self):
        for behavior in ("500", "timeout", "missing_creds", "wrong_arn"):
            with self.subTest(behavior=behavior):
                h = self._harness()
                h.sts.behavior = behavior
                h.slot_read("poller")
                self.assertEqual(self._record(h)["emission_evidence"],
                                 "unknown")
                h.sts.behavior = "ok"
                for delta in (30, 900, 5000, 50000):
                    h.clock.advance(delta)
                    blocked = h.slot_read("poller")
                    self.assertEqual(blocked["error"], "operation-uncertain")
                self.assertEqual(len(h.sts.calls), 1)
                alerts = self._events(h, "sts-broker-reconcile-alert")
                self.assertEqual([a["reason"] for a in alerts],
                                 ["emission-ambiguous"])
                self.assertEqual(self._record(h)["state"], "uncertain")

    def _fail_with(self, h, status, code):
        def assume_role(**kwargs):
            h.sts.calls.append(copy.deepcopy(kwargs))
            raise FakeClientError(status, code, "req-%d" % status)

        h.sts.assume_role = assume_role

    def test_only_429_and_throttling_prefix_count_as_not_emitted(self):
        # (HTTP status, code, expected evidence). 503 ServiceUnavailable,
        # RequestTimeTooSkewed and TooManyRequestsException are NOT proof
        # of non-emission: PENDING Sol MAX ratification keeps them manual.
        cases = ((429, "Throttling", "not-emitted"),
                 (400, "Throttling", "not-emitted"),
                 (400, "ThrottlingException", "not-emitted"),
                 (503, "ServiceUnavailable", "unknown"),
                 (400, "RequestTimeTooSkewed", "unknown"),
                 (400, "TooManyRequestsException", "unknown"),
                 (500, "InternalFailure", "unknown"),
                 (502, "BadGateway", "unknown"),
                 (504, "GatewayTimeout", "unknown"))
        for status, code, expected in cases:
            with self.subTest(status=status, code=code):
                h = self._harness()
                self._fail_with(h, status, code)
                failed = h.slot_read("poller")
                self.assertEqual(failed["error"], "sts-uncertain", failed)
                self.assertEqual(self._record(h)["emission_evidence"],
                                 expected)
                self.assertEqual(len(h.sts.calls), 1)

    def test_503_service_unavailable_stays_ambiguous_and_blocked(self):
        h = self._harness()
        self._fail_with(h, 503, "ServiceUnavailable")
        self.assertEqual(h.slot_read("poller")["error"], "sts-uncertain")
        h.sts.behavior = "ok"
        del h.sts.assume_role  # back to the class implementation
        for delta in (30, 900, 100000):
            h.clock.advance(delta)
            self.assertEqual(h.slot_read("poller")["error"],
                             "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        alerts = self._events(h, "sts-broker-reconcile-alert")
        self.assertEqual([a["reason"] for a in alerts],
                         ["emission-ambiguous"])
        self.assertEqual(self._record(h)["state"], "uncertain")

    def test_legacy_records_without_evidence_stay_blocked(self):
        h = self._harness()
        h.sts.behavior = "500"
        h.slot_read("poller")
        legacy = dict(self._record(h))
        for field in ("emission_evidence", "uncertain_at", "transitions"):
            legacy.pop(field)
        h.state.records[self.KEY] = legacy
        h.state.save()
        self._restart(h)
        h.clock.advance(100000)
        self.assertEqual(h.slot_read("poller")["error"],
                         "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)

    def test_emitted_but_unpublished_never_reemitted(self):
        h = Harness(self)  # default writer: fake/real as the host allows

        def failing_writer(path, ini_bytes, sidecar_row, **kw):
            raise creds.CredentialsError("credentials-write-failed")

        h.broker.pair_writer = failing_writer
        self.assertEqual(h.slot_read("poller")["error"],
                         "credentials-write-failed")
        self.assertEqual(self._record(h)["emission_evidence"],
                         "emitted-unpublished")
        h.broker.pair_writer = None
        h.sts.behavior = "ok"
        for delta in (30, 900, 100000):
            h.clock.advance(delta)
            self.assertEqual(h.slot_read("poller")["error"],
                             "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        alerts = self._events(h, "sts-broker-reconcile-alert")
        self.assertEqual([a["reason"] for a in alerts],
                         ["emitted-credentials-unrecoverable"])

    # -- emitted and published ------------------------------------------------
    def _strand(self, h, state_name):
        """Leave the ledger as a crash/rollback would, keeping the pair."""
        rec = dict(self._record(h))
        rec.update({"state": state_name, "expires_at": None,
                    "generation": None, "access_key_id": None,
                    "error": "stranded"})
        h.state.records[self.KEY] = rec
        h.state.save()
        self._restart(h)

    def test_published_emission_is_adopted_not_reemitted(self):
        for state_name in ("pending", "uncertain"):
            with self.subTest(state=state_name):
                h = self._harness()
                first = h.slot_read("poller")
                self.assertEqual(first["status"], "ok", first)
                disk = self._pair_bytes(h)
                self._strand(h, state_name)
                again = h.slot_read("poller")
                self.assertEqual(again["status"], "ok", again)
                self.assertEqual(again["generation"], first["generation"])
                self.assertEqual(again["session_name"],
                                 first["session_name"])
                self.assertEqual(len(h.sts.calls), 1)
                self.assertEqual(self._pair_bytes(h), disk)
                rec = self._record(h)
                self.assertEqual(rec["state"], "issued")
                self.assertEqual(rec["generation"], first["generation"])
                self.assertEqual(rec["issuance"], 1)
                self.assertEqual(rec["transitions"][-1]["reason"],
                                 "reconcile-adopted-published")
                events = self._events(h, "sts-broker-reconcile")
                self.assertEqual(
                    [(e["from"], e["to"]) for e in events],
                    [(state_name, "issued")])

    def test_adopted_but_expired_emission_renews_with_new_issuance(self):
        h = self._harness()
        first = h.slot_read("poller")
        self._strand(h, "uncertain")
        h.clock.advance(901)
        renewed = h.slot_read("poller")
        self.assertEqual(renewed["status"], "ok", renewed)
        # Adopted issuance 1 (no second emission of it), then one normal
        # renewal as issuance 2.
        self.assertEqual(len(h.sts.calls), 1 + 1)
        self.assertTrue(first["session_name"].endswith("-1"))
        self.assertTrue(renewed["session_name"].endswith("-2"))
        self.assertEqual(self._record(h)["issuance"], 2)

    def test_foreign_or_tampered_pair_is_not_adopted(self):
        h = self._harness()
        h.slot_read("poller")
        self._strand(h, "uncertain")
        rec = dict(self._record(h))
        rec["session_name"] = rec["session_name"][:-1] + "9"
        h.state.records[self.KEY] = rec
        h.state.save()
        self._restart(h)
        self.assertEqual(h.slot_read("poller")["error"],
                         "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        # Corrupt pair: generation mismatch also stays blocked.
        h2 = self._harness()
        h2.slot_read("poller")
        self._strand(h2, "uncertain")
        sidecar = Path(str(h2.files["poller"]["slot"]) + ".metadata.json")
        row = json.loads(sidecar.read_text(encoding="utf-8"))
        row["generation"] = "0" * 64
        sidecar.write_text(json.dumps(row, sort_keys=True), encoding="utf-8")
        os.chmod(sidecar, 0o600)
        self.assertEqual(h2.slot_read("poller")["error"],
                         "operation-uncertain")
        self.assertEqual(len(h2.sts.calls), 1)

    # -- poller recovery through the real client ------------------------------
    def test_poller_recovers_after_not_emitted_renewal_failure(self):
        h = self._harness()
        self._rotating(h)
        calls = []
        inner = h.transport("poller")

        def wire(socket_path, frame):
            calls.append(h.clock.now())
            return inner(socket_path, frame)

        def ensure():
            with clean_env():
                return client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now,
                    transport=wire)

        first = ensure()
        old = self._pair_bytes(h)
        h.clock.advance(800)  # inside the 120 s margin, session still valid
        h.sts.behavior = "429"
        with self.assertRaises(client.BrokerClientError) as caught:
            ensure()
        self.assertEqual(caught.exception.code, "sts-uncertain")
        self.assertEqual(self._pair_bytes(h), old)  # old pair untouched
        h.sts.behavior = "ok"
        # The poller backoff for credential failures (<= 120 s) outlasts
        # the 30 s broker backoff: the next cycle self-recovers.
        delay = slot.credential_backoff_delay(0, lambda low, high: low)
        self.assertLessEqual(delay, 120)
        h.clock.advance(max(delay, 30))
        fresh = ensure()
        self.assertNotEqual(fresh["generation"], first["generation"])
        # Call 2 was the rejected 429 (it consumed a rotating key); call 3
        # is the single retry. No further emission happened.
        self.assertEqual(fresh["access_key_id"], "ASIA-SESSION-3")
        self.assertGreater(fresh["expires_at"], h.clock.now())
        self.assertEqual(len(h.sts.calls), 3)  # 1 + 429 + one retry only

    def test_poller_stays_failed_closed_for_ambiguous_failures(self):
        h = self._harness()
        self._rotating(h)
        inner = h.transport("poller")

        def ensure():
            with clean_env():
                return client.ensure_slot_credentials(
                    h.client_config("poller"), now=h.clock.now,
                    transport=inner)

        ensure()
        h.clock.advance(901)
        h.sts.behavior = "500"
        with self.assertRaises(client.BrokerClientError):
            ensure()
        h.sts.behavior = "ok"
        for delta in (120, 900, 100000):
            h.clock.advance(delta)
            with self.assertRaises(client.BrokerClientError) as caught:
                ensure()
            self.assertEqual(caught.exception.code, "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 2)

    # -- operations are covered by the same rule ----------------------------
    def test_operation_explicit_rejection_single_retry_no_double_session(self):
        h = Harness(self)
        if h.fake_writer:
            self.skipTest("non-root POSIX fake writer pair custody cannot "
                          "satisfy configured service uid; covered as root")
        operation = observe_operation(
            OP_A, sequence=1, not_before=h.clock.now(),
            claim_before=h.clock.now() + MAX_WINDOW)
        pins = h.publish_operation(operation)
        h.sts.behavior = "429"
        first = h.operation_request("executor", operation, pins)
        self.assertEqual(first["error"], "sts-uncertain")
        h.sts.behavior = "ok"
        self.assertEqual(
            h.operation_request("executor", operation, pins)["error"],
            "operation-uncertain")
        self.assertEqual(len(h.sts.calls), 1)
        h.clock.advance(30)
        ok = h.operation_request("executor", operation, pins)
        self.assertEqual(ok["status"], "ok", ok)
        self.assertEqual(len(h.sts.calls), 2)
        # Replay of the issued operation is idempotent: no third session.
        replay = h.operation_request("executor", operation, pins)
        self.assertEqual(replay["status"], "ok", replay)
        self.assertEqual(replay["generation"], ok["generation"])
        self.assertEqual(len(h.sts.calls), 2)


if __name__ == "__main__":
    unittest.main()
