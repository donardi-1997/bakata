"""Offline tests for the one-shot Host Agent verifier and observer signers.

Deterministic: keys are generated in memory per test, the filesystem is an
in-memory model (``MemFs``) so ownership/mode/replay rules are exercised
identically on every platform, and the clock is fixed. One extra test drives
the real ``PosixFs`` on POSIX hosts and asserts the closed refusal elsewhere.
No AWS, network, Docker, host or real key.
"""
import ast
import datetime
import hashlib
import io
import json
import os
import posixpath
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infra/host-agent"))

import host_agent_ed25519 as ed  # noqa: E402
import host_agent_envelope as envelope  # noqa: E402
import host_agent_observer as observer  # noqa: E402
import host_agent_receipt as receipt_module  # noqa: E402
import host_agent_verifier as verifier  # noqa: E402

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding, PrivateFormat, PublicFormat, NoEncryption)

T0 = int(datetime.datetime(2026, 12, 19, 10, 0, 0,
                           tzinfo=datetime.timezone.utc).timestamp())
STARTED, INSTALLED, COMPLETED = T0, T0 + 30, T0 + 40
COLLECTED, OBSERVED, NOW = T0 + 100, T0 + 200, T0 + 300
VERIFIER_UID, OBSERVER_UID = 2001, 2002
CUSTODY = {"verifier": "/srv/custody/verifier", "observer": "/srv/custody/observer"}
CORRELATION, OPERATION = "9" * 64, "a" * 64
IDENT = {"owner": "owner-1", "verifier": "verifier-1", "host": "host-id-1",
         "observer": "observer-1"}
INPUTS = "/in"


def b64(raw):
    return verifier.b64(raw)


def public_raw(private):
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def seed_text(private):
    return b64(private.private_bytes(Encoding.Raw, PrivateFormat.Raw,
                                     NoEncryption())).encode("ascii") + b"\n"


def pin(private):
    return hashlib.sha256(public_raw(private)).hexdigest()


def entry(purpose, private, *, not_before=0, not_after=4102444800, revoked_at=None):
    text = b64(public_raw(private))
    return {"key_id": ed.key_id_for(purpose, text), "purpose": purpose,
            "public_key": text, "not_before": not_before,
            "not_after": not_after, "revoked_at": revoked_at}


def registry_bytes(entries, updated_at=T0):
    return envelope.canonical({"schema": ed.REGISTRY_SCHEMA,
                               "updated_at": updated_at, "keys": entries})


def stamp(seconds):
    return datetime.datetime.fromtimestamp(
        seconds, datetime.timezone.utc).isoformat()


def install_receipt(*, state="succeeded", operation=OPERATION):
    release_digest = "c" * 64
    release_name = "d" * 40 + "-" + release_digest
    observation = reason = None
    if state == "succeeded":
        observation = {
            "schema": "bakata-host-agent-installation-accreditation-v1",
            "operation_id": operation, "correlation_id": CORRELATION,
            "sha": "d" * 40, "release_name": release_name,
            "release_digest": release_digest,
            "predecessor": {"release_name": "e" * 40 + "-" + "f" * 64,
                            "runtime_sha256": "1" * 64},
            "backup": {"directory": "backup-20261219T095500Z",
                       "captured": stamp(T0 - 300),
                       "database_sha256": "2" * 64, "wordpress_sha256": "3" * 64},
            "operations": {"lock_path": "/srv/lock", "lock_held": True,
                           "journal_path": "/srv/journal",
                           "journal_state": "succeeded",
                           "activation_path": "/srv/activation",
                           "activation_state": "active",
                           "releases_root": "/srv/releases",
                           "installation_marker": "absent"},
            "latch": {"generation": 3, "phase_before": "send-intent",
                      "phase_after": "reconciliation-required",
                      "version_id_before": "v1", "etag_before": '"' + "a" * 32 + '"',
                      "version_id_after": "v2", "etag_after": '"' + "b" * 32 + '"'},
            "installer": {"schema": "bakata-prod-release-cli-v1",
                          "state": "succeeded", "verified": True, "returncode": 0},
            "installed_at": stamp(INSTALLED),
            "deployment_verified": False, "execution_authorized": False}
    else:
        reason, release_name, release_digest = "observe-failed", None, None
    row = {
        "schema": receipt_module.SCHEMA, "operation_id": operation,
        "nonce": "4" * 64, "host_id": "host-a1", "host_epoch": 1, "sequence": 1,
        "type": "release.install", "profile": None, "state": state,
        "reason": reason, "slot_version_id": "slot-v1", "slot_sha256": "5" * 64,
        "claim_version_id": "claim-v1", "claim_sha256": "6" * 64,
        "approval_version_id": "approval-v1", "approval_sha256": "7" * 64,
        "started_at": stamp(STARTED), "completed_at": stamp(COMPLETED),
        "observation": observation,
        "observation_sha256": (envelope.digest(envelope.canonical(observation))
                               if observation else None),
        "release_name": release_name, "release_digest": release_digest,
        "deployment_verified": False, "execution_authorized": False}
    receipt_module.validate(row)
    return envelope.canonical(row)


def evidence_bytes(receipt_raw, **over):
    row = {"schema": verifier.EVIDENCE_SCHEMA, "correlation_id": CORRELATION,
           "operation_id": OPERATION,
           "receipt_sha256": hashlib.sha256(receipt_raw).hexdigest(),
           "release_name": "d" * 40 + "-" + "c" * 64,
           "release_digest": "c" * 64, "collected_at": COLLECTED}
    row.update(over)
    return verifier.dump(row)


def roster_bytes(**over):
    row = {"schema": verifier.ROSTER_SCHEMA, "owner_identity": IDENT["owner"],
           "verifier_identity": IDENT["verifier"], "host_identity": IDENT["host"]}
    row.update(over)
    return verifier.dump(row)


class MemFs:
    """In-memory custody filesystem with a simulated OS permission check."""

    def __init__(self, shared, euid):
        self.s, self.euid_value = shared, euid

    @staticmethod
    def shared():
        return {"nodes": {}, "inputs": {}, "reads": [], "writes": [],
                "lock_writes": [], "locks": set(), "real": {}}

    def as_user(self, euid):
        return MemFs(self.s, euid)

    # -- model construction
    def add_dir(self, path, uid, mode):
        self.s["nodes"][path] = (verifier.Stat("dir", uid, mode), None)

    def add_file(self, directory, name, raw, uid, mode, *, kind="file", nlink=1):
        self.s["nodes"][posixpath.join(directory, name)] = (
            verifier.Stat(kind, uid, mode, nlink), raw)

    # -- simulated OS: a 0700 directory of another uid is unreadable
    def _denied(self, path):
        parent = posixpath.dirname(path)
        while parent not in ("", "/"):
            node = self.s["nodes"].get(parent)
            if (node and node[0].kind == "dir" and node[0].uid != self.euid_value
                    and not node[0].mode & 0o007):
                return True
            parent = posixpath.dirname(parent)
        return False

    # -- verifier.PosixFs interface
    def euid(self):
        return self.euid_value

    def realpath(self, path):
        return self.s["real"].get(path, path)

    def stat(self, directory, name=None):
        path = directory if name is None else posixpath.join(directory, name)
        node = self.s["nodes"].get(path)
        return None if node is None else node[0]

    def read_input(self, path, limit):
        self.s["reads"].append(path)
        node = self.s["nodes"].get(path)
        raw = self.s["inputs"].get(path, node[1] if node else None)
        if raw is None or self._denied(path):
            raise verifier.Rejected("input-unreadable")
        if len(raw) > limit:
            raise verifier.Rejected("input-too-large")
        return raw

    def read_custody(self, directory, name, limit):
        path = posixpath.join(directory, name)
        self.s["reads"].append(path)
        node = self.s["nodes"].get(path)
        if node is None or node[0].kind != "file" or self._denied(path):
            raise verifier.Rejected("input-unreadable")
        return node[1]

    def acquire_lock(self, directory):
        if directory in self.s["locks"]:
            raise verifier.Rejected("custody-busy")
        self.s["locks"].add(directory)
        self.s["lock_writes"].append(posixpath.join(directory, verifier.LOCK_FILE))

    def release_lock(self, directory):
        self.s["locks"].discard(directory)

    def replace_state(self, directory, raw):
        path = posixpath.join(directory, verifier.STATE_FILE)
        self.s["writes"].append(path)
        self.s["nodes"][path] = (
            verifier.Stat("file", self.euid_value, 0o600), raw)


class Env:
    """One closed world: keys, registry, two custodies, receipt and evidence."""

    def __init__(self, *, revoke=None, extra=None):
        self.keys = {name: Ed25519PrivateKey.generate()
                     for name in ("owner", "verifier", "host", "observer")}
        purposes = {"owner": "owner-authorization", "verifier": "verifier-attestation",
                    "host": "host-identity", "observer": "observer-attestation"}
        self.purposes = purposes
        entries = []
        for name, private in self.keys.items():
            kw = (revoke or {}).get(name, {})
            entries.append(entry(purposes[name], private, **kw))
        entries.extend(extra(self.keys) if extra else ())
        self.registry = registry_bytes(entries)
        self.mem = MemFs(MemFs.shared(), 0)
        self.mem.add_dir("/srv/custody", 0, 0o755)
        for service, uid in (("verifier", VERIFIER_UID), ("observer", OBSERVER_UID)):
            self.set_custody(service, uid, self.keys[service])
        self.receipt = install_receipt()
        self.evidence = evidence_bytes(self.receipt)
        self.writes_after_setup = 0

    def set_custody(self, service, uid, private, *, marker=None, dir_mode=0o700,
                    key_mode=0o600, key_raw=None, key_kind="file", nlink=1):
        directory = CUSTODY[service]
        self.mem.add_dir(directory, uid, dir_mode)
        self.mem.add_file(directory, verifier.MARKER_FILE, verifier.dump({
            "schema": verifier.CUSTODY_SCHEMA, "service": marker or service}),
            uid, 0o600)
        self.mem.add_file(directory, verifier.KEY_FILE,
                          seed_text(private) if key_raw is None else key_raw,
                          uid, key_mode, kind=key_kind, nlink=nlink)

    # -- request builders (hashes always computed from the actual bytes)
    def verifier_request(self, **over):
        row = {"schema": verifier.REQUEST_SCHEMA, "correlation_id": CORRELATION,
               "receipt_sha256": hashlib.sha256(self.receipt).hexdigest(),
               "evidence_sha256": hashlib.sha256(self.evidence).hexdigest(),
               "interval_start": STARTED, "interval_end": COMPLETED,
               "results": {name: "PASS" for name in verifier.CHECKS}}
        row.update(over)
        return verifier.dump(row)

    def observer_request(self, **over):
        row = {"schema": observer.REQUEST_SCHEMA, "correlation_id": CORRELATION,
               "operation_id": OPERATION,
               "receipt_sha256": hashlib.sha256(self.receipt).hexdigest(),
               "evidence_sha256": hashlib.sha256(self.evidence).hexdigest(),
               "observed_at": OBSERVED}
        row.update(over)
        return verifier.dump(row)

    # -- one CLI invocation of a service
    def run(self, service, *, request=None, receipt=None, evidence=None,
            roster=None, registry=None, euid=None, custody=None, pin_of=None,
            identity=None, now=NOW):
        own = verifier if service == "verifier" else observer
        s = self.mem.s
        s["inputs"].update({
            INPUTS + "/registry": self.registry if registry is None else registry,
            INPUTS + "/roster": roster or roster_bytes(),
            INPUTS + "/receipt": self.receipt if receipt is None else receipt,
            INPUTS + "/evidence": self.evidence if evidence is None else evidence,
            INPUTS + "/request": request or (
                self.verifier_request() if service == "verifier"
                else self.observer_request())})
        uid = VERIFIER_UID if service == "verifier" else OBSERVER_UID
        fs = self.mem.as_user(uid if euid is None else euid)
        argv = ["--custody", custody or CUSTODY[service],
                "--registry", INPUTS + "/registry",
                "--pin-sha256", pin_of or pin(self.keys[service]),
                "--%s-identity" % service, identity or IDENT[service],
                "--roster", INPUTS + "/roster", "--receipt", INPUTS + "/receipt",
                "--evidence", INPUTS + "/evidence", "--request", INPUTS + "/request"]
        out = io.StringIO()
        code = own.main(argv, fs=fs, clock=lambda: now, out=out)
        lines = out.getvalue().splitlines()
        self.assert_closed(lines, code)
        return code, json.loads(lines[0])

    def assert_closed(self, lines, code):
        assert len(lines) == 1
        result = json.loads(lines[0])
        assert set(result) == verifier.RESULT_FIELDS
        assert result["execution_authorized"] is False
        assert result["ok"] is (code == 0)
        assert (result["attestation"] is not None) is result["ok"]

    def state(self, service):
        node = self.mem.s["nodes"].get(posixpath.join(CUSTODY[service], "state.json"))
        return None if node is None else json.loads(node[1])

    def verify(self, act):
        return ed.verify_act(verifier.dump(act), self.registry, now=NOW, live=True)


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()

    def reject(self, reason, detail=None, **kw):
        before = list(self.env.mem.s["writes"])
        code, result = self.env.run("verifier", **kw)
        self.assertEqual((code, result["ok"], result["reason"]), (2, False, reason),
                         result)
        if detail is not None:
            self.assertEqual(result["detail"], detail)
        self.assertEqual(self.env.mem.s["writes"], before)  # nothing signed or stored
        return result

    def test_valid_signature(self):
        code, result = self.env.run("verifier")
        self.assertEqual((code, result["ok"], result["reason"]), (0, True, None))
        act = result["attestation"]
        self.assertEqual(act["purpose"], "verifier-attestation")
        self.assertEqual(act["signed_at"], NOW)
        self.assertEqual(act["sequence"], 1)
        self.assertEqual(self.env.verify(act), {act["key_id"]: 1})
        payload = act["payload"]
        self.assertIs(payload["execution_authorized"], False)
        self.assertEqual(set(payload), ed.PAYLOAD_FIELDS["verifier-attestation"])
        self.assertEqual(payload["results"], {n: "PASS" for n in verifier.CHECKS})
        self.assertEqual(payload["evidence_sha256"],
                         hashlib.sha256(self.env.evidence).hexdigest())
        self.assertEqual((payload["interval_start"], payload["interval_end"]),
                         (STARTED, COMPLETED))
        self.assertEqual(payload["verifier_identity"], IDENT["verifier"])
        self.assertEqual(self.env.state("verifier")["sequence"], 1)

    def test_signature_binds_the_act(self):
        _, result = self.env.run("verifier")
        act = result["attestation"]
        for mutate in (lambda a: a["payload"].update(correlation_id="other"),
                       lambda a: a.update(purpose="observer-attestation"),
                       lambda a: a.update(signed_at=a["signed_at"] - 1)):
            forged = json.loads(json.dumps(act))
            mutate(forged)
            with self.assertRaises(ed.Invalid):
                self.env.verify(forged)

    def test_honest_fail_is_attested_but_dishonest_pass_is_refused(self):
        # A failed install receipt: the truthful claim is FAIL on the facts
        # that depend on success, and the verifier signs exactly that.
        env = self.env
        env.receipt = install_receipt(state="failed")
        env.evidence = evidence_bytes(env.receipt)
        truth = {"correlation-bound": "FAIL", "interval-bound": "PASS",
                 "operation-bound": "PASS", "receipt-bound": "PASS",
                 "receipt-succeeded": "FAIL", "release-bound": "FAIL"}
        _, result = env.run("verifier", request=env.verifier_request(results=truth))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["attestation"]["payload"]["results"], truth)
        env.mem.s["nodes"].pop(posixpath.join(CUSTODY["verifier"], "state.json"))
        self.reject("results-mismatch",
                    ["correlation-bound", "receipt-succeeded", "release-bound"])

    def test_mismatching_facts_fail_closed_with_precise_reason(self):
        env = self.env
        cases = [
            ("receipt-sha256-mismatch",
             dict(request=env.verifier_request(receipt_sha256="0" * 64))),
            ("evidence-sha256-mismatch",
             dict(request=env.verifier_request(evidence_sha256="0" * 64))),
            ("results-mismatch",  # interval differs from the receipt window
             dict(request=env.verifier_request(interval_start=STARTED + 1)),
             ["interval-bound"]),
            ("results-mismatch",  # evidence bound to another receipt
             dict(evidence=evidence_bytes(env.receipt, receipt_sha256="8" * 64),
                  request=None), ["receipt-bound"]),
            ("results-mismatch",  # evidence about another operation
             dict(evidence=evidence_bytes(env.receipt, operation_id="b" * 64),
                  request=None), ["operation-bound"]),
            ("results-mismatch",  # evidence about another release
             dict(evidence=evidence_bytes(env.receipt, release_digest="b" * 64),
                  request=None), ["release-bound"]),
            ("results-mismatch",  # evidence about another correlation
             dict(evidence=evidence_bytes(env.receipt, correlation_id="other"),
                  request=None), ["correlation-bound"]),
            ("results-mismatch",  # claim about another correlation
             dict(request=env.verifier_request(correlation_id="other")),
             ["correlation-bound"]),
            ("receipt-invalid", dict(receipt=b'{"schema":"x"}')),
            ("receipt-noncanonical", dict(receipt=env.receipt.replace(b"{", b"{ ", 1))),
            ("evidence-invalid", dict(evidence=b'{"schema":"x"}')),
            ("results-names-invalid", dict(request=env.verifier_request(
                results={"receipt-succeeded": "PASS"}))),
            ("results-values-invalid", dict(request=env.verifier_request(
                results={n: "MAYBE" for n in verifier.CHECKS}))),
            ("request-invalid", dict(request=env.verifier_request(extra=1))),
            ("clock-before-receipt", dict(now=COMPLETED - 1)),
        ]
        for case in cases:
            reason, kwargs = case[0], dict(case[1])
            detail = case[2] if len(case) > 2 else None
            with self.subTest(reason=reason, detail=detail):
                if kwargs.get("request", 0) is None:
                    ev = kwargs["evidence"]
                    kwargs["request"] = json.dumps(
                        dict(json.loads(env.verifier_request()),
                             evidence_sha256=hashlib.sha256(ev).hexdigest()),
                        sort_keys=True, separators=(",", ":")).encode()
                self.reject(reason, detail, **kwargs)

    def test_verifier_must_differ_from_owner_and_executor(self):
        self.reject("verifier-not-independent",
                    roster=roster_bytes(verifier_identity=IDENT["owner"],
                                        owner_identity=IDENT["owner"]),
                    identity=IDENT["owner"])
        self.reject("verifier-not-independent",
                    roster=roster_bytes(verifier_identity=IDENT["host"]),
                    identity=IDENT["host"])
        self.reject("roster-identity-mismatch", identity="someone-else")

    def test_foreign_or_crossed_keys(self):
        env = self.env
        # Another purpose's key placed in the verifier custody, with its own pin.
        for name in ("observer", "owner", "host"):
            with self.subTest(key=name):
                env.set_custody("verifier", VERIFIER_UID, env.keys[name])
                self.reject("key-purpose-mismatch",
                            pin_of=pin(env.keys[name]))
        # The right key but the pin of a different service/key.
        env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"])
        self.reject("pinned-key-mismatch", pin_of=pin(env.keys["observer"]))
        # A key nobody registered, even with a matching pin.
        stranger = Ed25519PrivateKey.generate()
        env.set_custody("verifier", VERIFIER_UID, stranger)
        self.reject("key-not-registered", pin_of=pin(stranger))
        # Malformed key material and malformed pins.
        env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"],
                        key_raw=b"not-a-key\n")
        self.reject("signing-key-invalid")
        env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"])
        self.reject("pin-invalid", pin_of="XYZ")

    def test_revocation_and_validity_window(self):
        for revoke, reason in (
                ({"verifier": {"revoked_at": NOW - 10}}, "key-revoked-at-signed-at"),
                ({"verifier": {"revoked_at": NOW}}, "key-revoked-at-signed-at"),
                ({"verifier": {"not_after": NOW}}, "key-not-valid-at-signed-at"),
                ({"verifier": {"not_before": NOW + 1}}, "key-not-valid-at-signed-at")):
            with self.subTest(reason=reason, revoke=revoke):
                self.env = Env(revoke=revoke)
                self.reject(reason)
        self.env = Env(revoke={"verifier": {"revoked_at": NOW + 1000}})
        code, _ = self.env.run("verifier")
        self.assertEqual(code, 0)  # a future revocation does not reach NOW

    def test_registry_problems(self):
        self.reject("registry-invalid", registry=b"{}")
        newer = registry_bytes(json.loads(self.env.registry)["keys"],
                               updated_at=NOW + 3600)
        self.reject("registry-from-future", registry=newer)

    def test_replay_and_sequence(self):
        env = self.env
        self.assertEqual(env.run("verifier")[0], 0)
        before = env.state("verifier")
        self.reject("replay")  # same facts again, even much later
        self.assertEqual(env.state("verifier"), before)
        _, again = env.run("verifier", now=NOW + 500)
        self.assertEqual(again["reason"], "replay")
        # New facts are a new attestation with the next sequence number.
        env.evidence = evidence_bytes(env.receipt, collected_at=COLLECTED + 1)
        _, second = env.run("verifier")
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["attestation"]["sequence"], 2)
        self.assertEqual(env.state("verifier")["sequence"], 2)
        # The consumer's watermark also rejects re-presenting the first act.
        with self.assertRaisesRegex(ed.Invalid, "sequence-replay"):
            ed.verify_act(verifier.dump(second["attestation"]), env.registry,
                          watermark={second["attestation"]["key_id"]: 2}, now=NOW)

    def test_custody_state_tampering(self):
        env = self.env
        env.run("verifier")
        path = posixpath.join(CUSTODY["verifier"], "state.json")
        good = env.mem.s["nodes"][path]
        row = json.loads(good[1])
        for label, mutated, reason in (
                ("other key", dict(row, key_sha256="0" * 64), "custody-state-mismatch"),
                ("other service", dict(row, service="observer"), "custody-state-mismatch"),
                ("negative sequence", dict(row, sequence=-1), "custody-state-invalid"),
                ("duplicate seen", dict(row, seen=row["seen"] * 2), "custody-state-invalid"),
                ("bad seen", dict(row, seen=["zz"]), "custody-state-invalid"),
                ("extra field", dict(row, extra=1), "custody-state-invalid")):
            with self.subTest(label):
                env.mem.s["nodes"][path] = (good[0], verifier.dump(mutated))
                self.reject(reason)
        env.mem.s["nodes"][path] = (verifier.Stat("file", VERIFIER_UID, 0o644), good[1])
        self.reject("custody-file-unsafe")
        env.mem.s["nodes"][path] = (good[0], b"{")
        self.reject("custody-state-invalid")

    def test_concurrent_run_is_refused(self):
        self.env.mem.s["locks"].add(CUSTODY["verifier"])
        result = self.reject("custody-busy")
        self.assertIsNone(result["attestation"])


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()

    def reject(self, reason, **kw):
        before = list(self.env.mem.s["writes"])
        code, result = self.env.run("observer", **kw)
        self.assertEqual((code, result["ok"], result["reason"]), (2, False, reason),
                         result)
        self.assertEqual(self.env.mem.s["writes"], before)
        return result

    def test_valid_signature(self):
        code, result = self.env.run("observer")
        self.assertEqual((code, result["ok"]), (0, True), result)
        act = result["attestation"]
        self.assertEqual(act["purpose"], "observer-attestation")
        self.assertEqual(self.env.verify(act), {act["key_id"]: 1})
        payload = act["payload"]
        self.assertEqual(set(payload), ed.PAYLOAD_FIELDS["observer-attestation"])
        self.assertEqual(payload, {
            "correlation_id": CORRELATION, "operation_id": OPERATION,
            "receipt_sha256": hashlib.sha256(self.env.receipt).hexdigest(),
            "evidence_sha256": hashlib.sha256(self.env.evidence).hexdigest(),
            "observed_at": OBSERVED, "observer_identity": IDENT["observer"],
            "execution_authorized": False})
        ed.check_observer_independence(
            self.env.registry, act["key_id"], observer_identity=IDENT["observer"],
            owner_identity=IDENT["owner"], verifier_identity=IDENT["verifier"])

    def test_observed_at_before_install_is_refused(self):
        self.reject("observed-before-install", request=self.env.observer_request(
            observed_at=INSTALLED - 1))
        # The floor is the receipt's installed_at, not the requester's word.
        self.reject("observed-before-evidence", request=self.env.observer_request(
            observed_at=INSTALLED))
        self.reject("observed-in-future", request=self.env.observer_request(
            observed_at=NOW + 6))
        code, _ = self.env.run("observer", request=self.env.observer_request(
            observed_at=COLLECTED))
        self.assertEqual(code, 0)

    def test_reused_identity_is_refused(self):
        for label, roster, identity in (
                ("owner", roster_bytes(owner_identity=IDENT["observer"]), None),
                ("verifier", roster_bytes(verifier_identity=IDENT["observer"]), None),
                ("host-identity", roster_bytes(host_identity=IDENT["observer"]), None),
                ("executing host", None, "host-a1")):
            with self.subTest(label):
                self.reject("observer-not-independent", roster=roster,
                            identity=identity)

    def test_key_shared_across_purposes_is_refused(self):
        env = self.env
        shared = Env(extra=lambda keys: [entry("host-identity", keys["observer"])])
        result = shared.run("observer")[1]
        self.assertEqual((result["ok"], result["reason"], result["detail"]),
                         (False, "registry-invalid", ["reused-public-key"]))
        # The explicit independence rule also names the colliding purposes.
        raw = json.loads(env.registry)
        raw["keys"][3] = dict(raw["keys"][3], key_id=ed.key_id_for(
            "observer-attestation", raw["keys"][2]["public_key"]),
            public_key=raw["keys"][2]["public_key"])
        with self.assertRaisesRegex(ed.Invalid, "reused-public-key"):
            ed.Registry.from_document(registry_bytes(raw["keys"]))

    def test_foreign_or_crossed_keys(self):
        env = self.env
        for name in ("verifier", "owner", "host"):
            with self.subTest(key=name):
                env.set_custody("observer", OBSERVER_UID, env.keys[name])
                self.reject("key-purpose-mismatch", pin_of=pin(env.keys[name]))
        env.set_custody("observer", OBSERVER_UID, env.keys["observer"])
        self.reject("pinned-key-mismatch", pin_of=pin(env.keys["verifier"]))

    def test_revocation(self):
        self.env = Env(revoke={"observer": {"revoked_at": NOW - 1}})
        self.reject("key-revoked-at-signed-at")

    def test_replay_even_with_fresher_observed_at(self):
        env = self.env
        self.assertEqual(env.run("observer")[0], 0)
        self.reject("replay")
        self.reject("replay", request=env.observer_request(observed_at=OBSERVED + 5))
        self.assertEqual(env.state("observer")["sequence"], 1)
        env.evidence = evidence_bytes(env.receipt, collected_at=COLLECTED + 1)
        _, fresh = env.run("observer")
        self.assertEqual(fresh["attestation"]["sequence"], 2)

    def test_mismatching_facts(self):
        env = self.env
        cases = [
            ("receipt-sha256-mismatch",
             dict(request=env.observer_request(receipt_sha256="0" * 64))),
            ("evidence-sha256-mismatch",
             dict(request=env.observer_request(evidence_sha256="0" * 64))),
            ("operation-id-mismatch",
             dict(request=env.observer_request(operation_id="b" * 64))),
            ("correlation-id-mismatch",
             dict(request=env.observer_request(correlation_id="other"))),
            ("receipt-not-succeeded",
             dict(receipt=install_receipt(state="failed"),
                  request=env.observer_request(
                      receipt_sha256=hashlib.sha256(
                          install_receipt(state="failed")).hexdigest()))),
            ("receipt-invalid", dict(receipt=b"{}")),
            ("request-invalid", dict(request=env.observer_request(observed_at=-1))),
        ]
        for reason, kwargs in cases:
            with self.subTest(reason):
                self.reject(reason, **kwargs)
        # Evidence that does not bind this receipt / release / operation.
        for label, over in (("receipt", {"receipt_sha256": "8" * 64}),
                            ("operation", {"operation_id": "b" * 64}),
                            ("correlation", {"correlation_id": "other"}),
                            ("release", {"release_digest": "b" * 64})):
            with self.subTest(label):
                evidence = evidence_bytes(env.receipt, **over)
                self.reject("evidence-not-bound", evidence=evidence,
                            request=env.observer_request(
                                evidence_sha256=hashlib.sha256(evidence).hexdigest()))


class CustodyIsolationTests(unittest.TestCase):
    def setUp(self):
        self.env = Env()

    def reads_under(self, service):
        return [p for p in self.env.mem.s["reads"]
                if p.startswith(CUSTODY[service] + "/")]

    def test_one_service_cannot_read_the_others_custody(self):
        env = self.env
        # Observer user aimed at the verifier custody, and vice versa.
        for service, other in (("observer", "verifier"), ("verifier", "observer")):
            with self.subTest(service=service):
                code, result = env.run(service, custody=CUSTODY[other],
                                       pin_of=pin(env.keys[other]))
                self.assertEqual((code, result["reason"]), (2, "custody-not-owned"))
                self.assertEqual(self.reads_under(other), [])  # not one byte read
        self.assertEqual(env.mem.s["writes"], [])

    def test_os_denies_a_hostile_input_path_into_the_other_custody(self):
        env = self.env
        # Defence in depth: even if an operator mistake pointed an input
        # argument at the other service's key, the (simulated) OS refuses.
        for uid, other in ((VERIFIER_UID, "observer"), (OBSERVER_UID, "verifier")):
            reader = env.mem.as_user(uid)
            path = posixpath.join(CUSTODY[other], verifier.KEY_FILE)
            with self.assertRaises(verifier.Rejected) as caught:
                reader.read_input(path, verifier.MAX_INPUT)
            self.assertEqual(caught.exception.reason, "input-unreadable")
            with self.assertRaises(verifier.Rejected):
                reader.read_custody(CUSTODY[other], verifier.KEY_FILE, 128)
        own = env.mem.as_user(OBSERVER_UID)
        self.assertEqual(
            own.read_custody(CUSTODY["observer"], verifier.KEY_FILE, 128),
            seed_text(env.keys["observer"]))

    def test_custody_marker_names_the_service(self):
        env = self.env
        env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"], marker="observer")
        code, result = env.run("verifier")
        self.assertEqual(result["reason"], "custody-service-mismatch")
        self.assertEqual(self.reads_under("verifier"),
                         [posixpath.join(CUSTODY["verifier"], verifier.MARKER_FILE)])

    def test_custody_directory_and_file_hardening(self):
        env = self.env
        cases = [
            ("custody-missing", dict(custody="/srv/custody/none")),
            ("custody-path-invalid", dict(custody="relative/path")),
            ("custody-path-invalid", dict(custody="/srv/custody/../verifier")),
            ("custody-root-forbidden", dict(euid=0)),
        ]
        for reason, kwargs in cases:
            with self.subTest(reason=reason, kw=kwargs):
                self.assertEqual(env.run("verifier", **kwargs)[1]["reason"], reason)
        env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"], dir_mode=0o755)
        self.assertEqual(env.run("verifier")[1]["reason"], "custody-unsafe-mode")
        for label, kwargs in (("group-readable key", dict(key_mode=0o640)),
                              ("world-readable key", dict(key_mode=0o644)),
                              ("symlinked key", dict(key_kind="link")),
                              ("hardlinked key", dict(nlink=2)),
                              ("key owned by someone else", None)):
            with self.subTest(label):
                if kwargs is None:
                    env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"])
                    node = env.mem.s["nodes"][posixpath.join(
                        CUSTODY["verifier"], verifier.KEY_FILE)]
                    env.mem.s["nodes"][posixpath.join(
                        CUSTODY["verifier"], verifier.KEY_FILE)] = (
                        verifier.Stat("file", 4242, 0o600), node[1])
                else:
                    env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"],
                                    **kwargs)
                self.assertEqual(env.run("verifier")[1]["reason"],
                                 "custody-file-unsafe")
        env.set_custody("verifier", VERIFIER_UID, env.keys["verifier"])
        env.mem.s["real"][CUSTODY["verifier"]] = "/elsewhere/verifier"
        self.assertEqual(env.run("verifier")[1]["reason"], "custody-path-indirect")
        env.mem.s["real"].clear()
        self.assertEqual(env.run("verifier")[0], 0)

    def test_keys_are_only_ever_read_from_own_custody(self):
        env = self.env
        env.run("verifier")
        env.run("observer")
        key_reads = [p for p in env.mem.s["reads"] if p.endswith("/" + verifier.KEY_FILE)]
        self.assertEqual(sorted(key_reads), [
            posixpath.join(CUSTODY["observer"], verifier.KEY_FILE),
            posixpath.join(CUSTODY["verifier"], verifier.KEY_FILE)])
        self.assertNotEqual(pin(env.keys["verifier"]), pin(env.keys["observer"]))
        # Each service's state is bound to its own key and name.
        self.assertEqual(env.state("verifier")["key_sha256"], pin(env.keys["verifier"]))
        self.assertEqual(env.state("observer")["key_sha256"], pin(env.keys["observer"]))
        self.assertEqual((env.state("verifier")["service"],
                          env.state("observer")["service"]),
                         ("verifier", "observer"))


class ContainmentTests(unittest.TestCase):
    def test_writes_stay_inside_own_custody_and_no_network(self):
        env = Env()

        def refuse(*args, **kwargs):
            raise AssertionError("network used")

        with patch.object(socket, "socket", refuse), \
                patch.object(socket, "create_connection", refuse), \
                patch.object(socket, "getaddrinfo", refuse):
            self.assertEqual(env.run("verifier")[0], 0)
            self.assertEqual(env.run("observer")[0], 0)
        writes = env.mem.s["writes"] + env.mem.s["lock_writes"]
        self.assertEqual(len(env.mem.s["writes"]), 2)
        allowed = {posixpath.join(CUSTODY[s], n)
                   for s in CUSTODY for n in (verifier.STATE_FILE, verifier.LOCK_FILE)}
        self.assertLessEqual(set(writes), allowed)
        self.assertEqual(env.mem.s["locks"], set())  # lock always released

    def test_modules_import_no_network_or_process_apis(self):
        forbidden = {"socket", "ssl", "http", "urllib", "requests", "boto3",
                     "botocore", "subprocess", "asyncio", "ftplib", "smtplib",
                     "xmlrpc", "socketserver", "multiprocessing"}
        for name in ("host_agent_verifier.py", "host_agent_observer.py"):
            tree = ast.parse((ROOT / "infra/host-agent" / name).read_text(
                encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom):
                    imported.add((node.module or "").split(".")[0])
            self.assertFalse(imported & forbidden, (name, imported & forbidden))
            source = (ROOT / "infra/host-agent" / name).read_text(encoding="utf-8")
            for banned in ("os.system", "eval(", "exec(", "shell=True"):
                self.assertNotIn(banned, source)

    def test_output_is_closed_and_internal_errors_leak_nothing(self):
        env = Env()
        with patch.object(verifier, "parse_roster",
                          side_effect=RuntimeError("secret-seed-material")):
            code, result = env.run("verifier")
        self.assertEqual((code, result["reason"], result["detail"], result["ok"]),
                         (2, "internal-error", [], False))
        self.assertNotIn("secret", json.dumps(result))
        out = io.StringIO()
        code = verifier.main(["--bogus"], fs=env.mem, clock=lambda: NOW, out=out)
        self.assertEqual((code, json.loads(out.getvalue())["reason"]),
                         (2, "invalid-arguments"))

    def test_execution_is_never_authorized(self):
        env = Env()
        for service in ("verifier", "observer"):
            _, result = env.run(service)
            self.assertIs(result["execution_authorized"], False)
            self.assertIs(result["attestation"]["payload"]["execution_authorized"], False)
        # The act schema itself refuses a true value, so nothing could validate.
        forged = json.loads(json.dumps(result["attestation"]))
        forged["payload"]["execution_authorized"] = True
        with self.assertRaises(ed.Invalid):
            env.verify(forged)


class RealFilesystemTests(unittest.TestCase):
    """The real PosixFs: a full run on POSIX, a closed refusal elsewhere."""

    def test_real_posix_custody_or_closed_refusal(self):
        if os.name != "posix":
            with self.assertRaises(verifier.Rejected) as caught:
                verifier.PosixFs()
            self.assertEqual(caught.exception.reason, "custody-unsupported-platform")
            out = io.StringIO()
            self.assertEqual(verifier.main(["--bogus"], out=out), 2)
            return
        env = Env()
        root = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, root, True)
        custody, inputs = root / "custody", root / "in"
        custody.mkdir(mode=0o700)
        inputs.mkdir()
        os.chmod(custody, 0o700)
        for name, raw in ((verifier.MARKER_FILE, verifier.dump({
                "schema": verifier.CUSTODY_SCHEMA, "service": "verifier"})),
                (verifier.KEY_FILE, seed_text(env.keys["verifier"]))):
            (custody / name).write_bytes(raw)
            os.chmod(custody / name, 0o600)
        for name, raw in (("registry", env.registry), ("roster", roster_bytes()),
                          ("receipt", env.receipt), ("evidence", env.evidence),
                          ("request", env.verifier_request())):
            (inputs / name).write_bytes(raw)
        argv = ["--custody", str(custody), "--registry", str(inputs / "registry"),
                "--pin-sha256", pin(env.keys["verifier"]),
                "--verifier-identity", IDENT["verifier"],
                "--roster", str(inputs / "roster"), "--receipt", str(inputs / "receipt"),
                "--evidence", str(inputs / "evidence"),
                "--request", str(inputs / "request")]
        out = io.StringIO()
        code = verifier.main(argv, clock=lambda: NOW, out=out)
        result = json.loads(out.getvalue())
        if os.geteuid() == 0:
            self.assertEqual(result["reason"], "custody-root-forbidden")
            return
        self.assertEqual((code, result["ok"]), (0, True), result)
        self.assertEqual(sorted(p.name for p in custody.iterdir()),
                         sorted((verifier.MARKER_FILE, verifier.KEY_FILE,
                                 verifier.STATE_FILE)))
        self.assertEqual(sorted(p.name for p in inputs.iterdir()),
                         ["evidence", "receipt", "registry", "request", "roster"])
        out = io.StringIO()
        self.assertEqual(verifier.main(argv, clock=lambda: NOW, out=out), 2)
        self.assertEqual(json.loads(out.getvalue())["reason"], "replay")
        os.chmod(custody / verifier.KEY_FILE, 0o644)
        out = io.StringIO()
        verifier.main(argv, clock=lambda: NOW, out=out)
        self.assertEqual(json.loads(out.getvalue())["reason"], "custody-file-unsafe")


if __name__ == "__main__":
    unittest.main()
