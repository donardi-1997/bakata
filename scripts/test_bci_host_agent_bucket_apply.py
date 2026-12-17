"""Full bucket-policy apply: private dossiers, HTTP wire and kill/reopen."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_bci_host_agent_bucket_guards import approved_guards, before_policy

import host_agent_bucket_apply as apply
import host_agent_policy_custody as custody
from host_agent_operator_session import boto_session


NOW = dt.datetime(2026, 12, 17, 12, tzinfo=dt.timezone.utc)
WRITER = "arn:aws:sts::" + apply.TARGET["account"] + ":assumed-role/ApprovedWriter/session"
IDENTITY = {"account": apply.TARGET["account"], "arn": WRITER,
            "user_id": "AROA0123456789ABCDEFG:session", "request_id": "sts-fixture"}
BEFORE = apply.json_bytes(dict(before_policy(), Id="preserve-this-id-ñ"))


class Fixture:
    def __init__(self, root):
        self.root = Path(root)
        self.attempts = self.root / "attempts"
        self.attestations = self.root / "attestations"
        self.attempts.mkdir(mode=0o700, exist_ok=True)
        self.attestations.mkdir(mode=0o700, exist_ok=True)
        self.lock = self.attempts / "policy.lock"
        self.lock.touch(mode=0o600, exist_ok=True)
        self.source = self.attestations / "freeze.json"
        self.target = self.attempts / "try-001"
        self.pins = apply.Request("a" * 40, self.target.name, "owner", "ticket", str(self.source), "")
        if not self.source.exists():
            row = self.pins.binding()
            del row["attestation_sha256"]
            self.source.write_bytes(apply.json_bytes(dict(
                row, schema=apply.ATTESTATION_SCHEMA, writer_arn=WRITER,
                window_start_utc=(NOW - dt.timedelta(minutes=1)).isoformat(),
                window_end_utc=(NOW + dt.timedelta(minutes=10)).isoformat(),
                freeze_iac_confirmed=True, freeze_other_writers_confirmed=True,
                freeze_record="ticket/freeze/1")))
            self.source.chmod(0o600)
        self.pins = self.request(attestation_sha256=apply.digest(self.source.read_bytes()))
        self.provision = apply.Provisioning(str(self.attempts), str(self.attestations))

    def request(self, **updates):
        return apply.Request(**(vars(self.pins) | updates))

    def apply(self, factory, *, now=lambda: NOW, pins=None, provision=None):
        return apply.Apply(pins or self.pins, provision or self.provision, factory,
                           now, lambda _: approved_guards(), monotonic=lambda: 0).run()


class Double:
    def __init__(self, root, *, barrier=lambda _name: None, put_status=200):
        self.remote = Path(root) / "remote.json"
        self.log = Path(root) / "puts"
        self.barrier = barrier
        self.status = put_status
        self.gets = 0
        self.calls = []

    def caller(self):
        self.calls.append("caller")
        return IDENTITY.copy()

    def get(self):
        self.gets += 1
        self.calls.append("get")
        self.barrier("get-" + str(self.gets))
        raw = self.remote.read_bytes() if self.remote.exists() else BEFORE
        if self.gets == 3:
            # S3 may reformat/reorder statements; the Id and multiset remain.
            row = apply.document(raw)
            row["Statement"].reverse()
            raw = json.dumps(row).encode("utf-8")
        return apply.Exchange(status=200, request_id="get-fixture", sends=1, success=True, policy=raw)

    def prepare_put(self, raw):
        def dispatch(freeze):
            self.barrier("after-intent")
            freeze()
            self.barrier("after-control")
            self.calls.append("put")
            with self.log.open("ab") as stream:
                stream.write(b"put\n")
                stream.flush()
                os.fsync(stream.fileno())
            self.remote.write_bytes(raw)
            self.barrier("after-send")
            return apply.Exchange(status=self.status,
                                  request_id=None if self.status is None else "put-fixture", sends=1,
                                  body_sha256=apply.digest(raw), success=self.status == 200,
                                  lost_ack=self.status is None)
        return dispatch


def _boto_transport(status, captured):
    from botocore.awsrequest import AWSResponse
    from botocore.credentials import ReadOnlyCredentials
    from botocore.exceptions import ReadTimeoutError

    class WireBody:
        def __init__(self, raw):
            self.raw = raw

        def stream(self, *args, **kwargs):
            yield self.raw

    policy = BEFORE

    def send(request):
        nonlocal policy
        captured.append(request)
        if request.method == "GET":
            return AWSResponse(request.url, 200, {"x-amz-request-id": "get-fixture"},
                               WireBody(policy))
        if request.method != "PUT":
            raise AssertionError("auxiliary HTTP request")
        policy = request.body
        if status is None:
            raise ReadTimeoutError(endpoint_url=request.url)
        headers = {"x-amz-request-id": "put-fixture"}
        if status == 307:
            headers["location"] = "https://another-region.invalid/?policy"
        return AWSResponse(request.url, status, headers,
                           WireBody(b"" if status == 200 else b"<Error><Code>FixtureError</Code></Error>"))

    session = boto_session(ReadOnlyCredentials("offline-access", "offline-signing-material", None))
    transport = apply.BucketTransport(session, intercept=send)
    xml = (
        "<GetCallerIdentityResponse><GetCallerIdentityResult>"
        f"<Arn>{WRITER}</Arn><Account>{IDENTITY['account']}</Account>"
        f"<UserId>{IDENTITY['user_id']}</UserId></GetCallerIdentityResult>"
        "<ResponseMetadata><RequestId>sts-fixture</RequestId></ResponseMetadata>"
        "</GetCallerIdentityResponse>").encode()

    def sts_send(request):
        captured.append(request)
        return AWSResponse(request.url, 200, {}, WireBody(xml))

    transport.sts._endpoint.http_session.send = sts_send
    return transport


class WireTests(unittest.TestCase):
    def test_real_botocore_http_and_closed_adapter(self):
        try:
            import boto3  # noqa: F401
        except ImportError:
            self.skipTest("boto3 unavailable in this Python")
        for status, ack in ((200, "normal"), (None, "ack-perdido"), (500, None), (307, None)):
            with self.subTest(status=status):
                wire = []
                client = _boto_transport(status, wire)
                self.assertEqual(client.s3.meta.config.retries["total_max_attempts"], 1)
                self.assertEqual(client.caller(), IDENTITY)
                self.assertEqual(client.get().policy, BEFORE)
                self.assertEqual(client.get().policy, BEFORE)
                raw = BEFORE + b"\n"
                dispatch = client.prepare_put(raw)
                put = dispatch(lambda: self.assertEqual([r.method for r in wire], ["POST", "GET", "GET"]))
                self.assertEqual(put.status, status)
                self.assertEqual(apply._ack(put.record(NOW), apply.digest(raw)), ack)
                self.assertEqual(put.sends, 1)
                self.assertEqual(wire[-1].body, raw)
                self.assertEqual(client.get().policy, raw)
                with self.assertRaises(ValueError):
                    client.prepare_put(raw)(lambda: self.fail("second freeze"))
                self.assertEqual([r.method for r in wire], ["POST", "GET", "GET", "PUT", "GET"])
                self.assertTrue(all(r.headers["x-amz-expected-bucket-owner"]
                                    == apply.TARGET["account"].encode() for r in wire[1:]))

    def test_invalid_cli_outputs_one_status_and_omits_supplied_text(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(apply.main(["apply", "--unrecognized=sensitive"]), 2)
        self.assertEqual(json.loads(output.getvalue())["state"], "ENTRADA_INVÁLIDA")
        self.assertNotIn("sensitive", output.getvalue())

    def test_documented_scripts_start_without_service_pythonpath(self):
        scripts = Path(apply.__file__).parent
        bad_apply = subprocess.run(
            [sys.executable, "-B", "-E", str(scripts / "host_agent_bucket_apply.py"),
             "apply", "--attempt", "missing-required-pins"],
            capture_output=True, timeout=15)
        self.assertEqual(bad_apply.returncode, 2, bad_apply.stderr)
        self.assertIsNone(json.loads(bad_apply.stdout)["ack"])
        a12_help = subprocess.run(
            [sys.executable, "-B", "-E", str(scripts / "host_agent_a12.py"), "--help"],
            capture_output=True, timeout=15)
        self.assertEqual(a12_help.returncode, 0, a12_help.stderr)
        self.assertIn(b"--t-mask", a12_help.stdout)


@unittest.skipUnless(sys.platform.startswith("linux"), "descriptor/mount/flock apply requires Linux")
class DossierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fixture = Fixture(self.temp.name)

    def verify(self, status=200):
        fixture = self.fixture
        transport = Double(fixture.root, put_status=status)
        answer = fixture.apply(lambda: transport)
        return answer, transport

    def test_readback_and_history_outside_window_without_live_origin(self):
        answer, transport = self.verify()
        self.assertEqual(answer, (0, "readback-acreditado", "normal"))
        self.assertEqual(transport.calls, ["caller", "get", "get", "put", "get"])
        self.assertEqual((self.fixture.target / "merged.json").read_bytes(), transport.remote.read_bytes())
        self.fixture.source.unlink()
        code, reason, ack = self.fixture.apply(
            lambda: self.fail("history contacted transport"), now=lambda: NOW + dt.timedelta(days=1))
        self.assertEqual((code, reason, ack), (0, "readback-historico-acreditado", "normal"))
        for path in self.fixture.target.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_complete_dossier_with_real_sdk_http_intercept(self):
        try:
            import boto3  # noqa: F401
        except ImportError:
            self.skipTest("boto3 unavailable in this Python")
        for status, code, ack in ((200, 0, "normal"), (None, 0, "ack-perdido"),
                                  (500, 4, None), (307, 4, None)):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as root:
                fixture = Fixture(root)
                wire = []
                result = fixture.apply(lambda: _boto_transport(status, wire))
                self.assertEqual((result[0], result[2]), (code, ack), result)
                self.assertEqual([r.method for r in wire], ["POST", "GET", "GET", "PUT", "GET"])
                self.assertEqual(wire[3].body, (fixture.target / "merged.json").read_bytes())
                self.assertEqual(wire[3].body, (fixture.target / "readback.json").read_bytes())
                record = apply.document((fixture.target / "put.http.json").read_bytes())
                self.assertEqual((record["status"], record["sends"]), (status, 1))

    def test_wrong_writer_and_unsafe_previous_policy_stop_with_durable_record(self):
        for wrong_writer in (True, False):
            with self.subTest(wrong_writer=wrong_writer), tempfile.TemporaryDirectory() as root:
                fixture = Fixture(root)
                transport = Double(root)
                if wrong_writer:
                    transport.caller = lambda: dict(IDENTITY, arn=WRITER + "-other")
                else:
                    transport.remote.write_bytes(BEFORE.replace(b'"Statement": [', b'"Statement":[],"Statement": ['))
                self.assertEqual(fixture.apply(lambda: transport)[0], 3)
                self.assertFalse(transport.log.exists())
                self.assertEqual(transport.gets, 0 if wrong_writer else 1)
                self.assertEqual(fixture.apply(lambda: self.fail("historic STOP made request"),
                                 now=lambda: NOW + dt.timedelta(days=1))[0], 3)

    def test_untrusted_paths_attestation_and_parent_fail_before_dossier(self):
        fixture = self.fixture
        for hostile in ("relative", "//var/tmp/x", str(fixture.source) + "/",
                        str(fixture.source.parent) + "/./freeze.json",
                        str(fixture.source.parent) + "/../freeze.json",
                        str(fixture.source) + "\n", str(fixture.source) + "\\x"):
            with self.subTest(hostile=hostile):
                self.assertEqual(fixture.apply(lambda: self.fail("transport"), pins=fixture.request(
                    attestation=hostile))[0], 2)
        self.assertEqual(fixture.apply(lambda: self.fail("transport"), pins=fixture.request(
            attestation_sha256="0" * 64))[0], 2)
        fixture.source.chmod(0o644)
        self.assertEqual(fixture.apply(lambda: self.fail("transport"))[0], 2)
        fixture.source.chmod(0o600)
        if os.geteuid() == 0:
            os.chown(fixture.source, 65534, 65534)
            self.assertEqual(fixture.apply(lambda: self.fail("foreign attestation"))[0], 2)
            os.chown(fixture.source, 0, 0)
        fixture.attempts.chmod(0o1777)
        self.assertEqual(fixture.apply(lambda: self.fail("sticky creation parent"))[0], 2)
        fixture.attempts.chmod(0o700)
        for marker in ((".git",), ("HEAD", "objects")):
            for name in marker:
                (fixture.attempts / name).touch()
            self.assertEqual(fixture.apply(lambda: self.fail("Git ancestor"))[0], 2)
            for name in marker:
                (fixture.attempts / name).unlink()
        original = fixture.source.with_suffix(".saved")
        fixture.source.rename(original)
        fixture.source.symlink_to(original)
        self.assertEqual(fixture.apply(lambda: self.fail("symlinked attestation"))[0], 2)
        self.assertFalse(fixture.target.exists())

    def test_existing_partial_and_tampered_historic_are_unknown(self):
        self.fixture.target.mkdir(mode=0o700)
        self.assertEqual(self.fixture.apply(lambda: self.fail("partial retried PUT"))[0], 4)
        self.fixture.target.rmdir()
        self.assertEqual(self.verify()[0][0], 0)
        path = self.fixture.target / "readback.json"
        # Even a matching updated copied hash cannot accredit changed bytes.
        path.write_bytes(BEFORE)
        path.with_suffix(".sha256").write_bytes(apply.hash_line(apply.digest(BEFORE)))
        self.assertEqual(self.fixture.apply(lambda: self.fail("historic invoked AWS"))[0], 4)

    def test_substitutions_at_creation_reservation_capture_and_readback(self):
        for phase in ("mkdir-open", "reserve", "before", "before-hash", "merged-inode",
                      "coordinated", "final-freeze", "readback", "readback-hash"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as root:
                fixture = Fixture(root)
                foreign = fixture.root / "foreign"
                foreign.mkdir(mode=0o700)
                sentinel = foreign / "sentinel"
                sentinel.write_text("unchanged")

                def barrier(name):
                    if phase == "before" and name == "get-1":
                        (fixture.target / "before.json").unlink()
                        (fixture.target / "before.json").symlink_to(sentinel)
                    if phase == "before-hash" and name == "get-2":
                        (fixture.target / "before.sha256").write_bytes(apply.hash_line("0" * 64))
                    if phase == "merged-inode" and name == "get-2":
                        file = fixture.target / "merged.json"
                        original = file.read_bytes()
                        file.rename(fixture.root / "detached")
                        file.write_bytes(original)
                        file.chmod(0o600)
                    if phase == "coordinated" and name == "get-2":
                        bad = BEFORE + b"\n"
                        (fixture.target / "merged.json").write_bytes(bad)
                        (fixture.target / "merged.sha256").write_bytes(apply.hash_line(apply.digest(bad)))
                    if phase == "final-freeze" and name == "after-intent":
                        fixture.source.rename(fixture.source.with_suffix(".old"))
                        fixture.source.write_bytes(fixture.source.with_suffix(".old").read_bytes())
                        fixture.source.chmod(0o600)
                    if phase in ("readback", "readback-hash") and name == "get-3":
                        target = fixture.target / ("readback.json" if phase == "readback"
                                                   else "readback.sha256")
                        target.unlink()
                        target.symlink_to(sentinel)

                mkdir = os.mkdir
                create = custody.File.__init__

                def swapped_mkdir(name, mode=0o777, *, dir_fd=None):
                    mkdir(name, mode, dir_fd=dir_fd)
                    if phase == "mkdir-open" and name == fixture.target.name:
                        fixture.target.rename(fixture.root / "detached")
                        fixture.target.symlink_to(foreign, target_is_directory=True)

                def swapped_reservation(file, parent, name, **kwargs):
                    if phase == "reserve" and name == "readback.json":
                        (fixture.target / name).symlink_to(sentinel)
                    create(file, parent, name, **kwargs)

                transport = Double(root, barrier=barrier)
                with patch.object(os, "mkdir", swapped_mkdir), \
                        patch.object(custody.File, "__init__", swapped_reservation):
                    self.assertEqual(fixture.apply(lambda: transport)[0], 4)
                self.assertEqual(sentinel.read_text(), "unchanged")
                self.assertEqual(transport.log.exists(), phase in ("readback", "readback-hash"))

    def test_plain_drift_stops_and_expiry_before_and_after_intent_are_closed(self):
        with tempfile.TemporaryDirectory() as root:
            fixture = Fixture(root)
            self.assertEqual(fixture.apply(lambda: self.fail("expired input reached transport"),
                                           now=lambda: NOW + dt.timedelta(days=1))[0], 2)
            self.assertFalse(fixture.target.exists())
            transport = Double(root)
            transport.barrier = lambda name: transport.remote.write_bytes(
                apply.json_bytes(dict(before_policy(), Id="drift"))) if name == "get-2" else None
            self.assertEqual(fixture.apply(lambda: transport)[0], 3)
            self.assertEqual(transport.gets, 2)
            self.assertFalse(transport.log.exists())
        current = [NOW]
        transport = Double(self.temp.name, barrier=lambda phase: current.__setitem__(
            0, NOW + dt.timedelta(minutes=10)) if phase == "after-intent" else None)
        self.assertEqual(self.fixture.apply(lambda: transport, now=lambda: current[0])[0], 4)
        self.assertFalse(transport.log.exists())
        self.assertTrue((self.fixture.target / "intention.json").read_bytes())

    def test_ancestors_use_no_follow_and_reject_mount_boundaries(self):
        fixture = self.fixture
        linked = fixture.root / "linked"
        linked.symlink_to(fixture.attempts, target_is_directory=True)
        self.assertEqual(fixture.apply(lambda: self.fail("symlinked parent"),
                         provision=apply.Provisioning(str(linked), str(fixture.attestations)))[0], 2)
        self.assertFalse(fixture.target.exists())
        # /proc is a separate mount on Linux and cannot serve as custody.
        with custody.resources() as stack, self.assertRaises(custody.CustodyError):
            custody.anchor(stack, "/proc")

    def test_window_expiring_after_send_cannot_pass(self):
        current = [NOW]
        transport = Double(self.temp.name, barrier=lambda phase: current.__setitem__(
            0, NOW + dt.timedelta(minutes=10)) if phase == "after-send" else None)
        self.assertEqual(self.fixture.apply(lambda: transport, now=lambda: current[0])[0], 4)
        self.assertEqual(transport.log.read_bytes(), b"put\n")

    def _worker(self, phase):
        child = subprocess.Popen([sys.executable, "-B", __file__, "--worker",
                                  str(self.fixture.root), phase],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._reap, child)
        return child

    @staticmethod
    def _reap(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
        for stream in (child.stdin, child.stdout, child.stderr):
            stream.close()

    def _line(self, child):
        ready, _, _ = select.select([child.stdout], [], [], 15)
        self.assertTrue(ready, "worker barrier timed out")
        return child.stdout.readline()

    def test_parallel_processes_single_put_then_sequential_history(self):
        a = self._worker("after-control")
        self.assertEqual(self._line(a), "BARRIER after-control\n")
        b = self._worker("lock")
        self.assertEqual(self._line(b), "LOCK\n")
        first = a.communicate(input="continue\n", timeout=10)
        second = b.communicate(timeout=10)
        self.assertEqual((a.returncode, b.returncode), (0, 0), (first, second))
        self.assertIn("readback-acreditado", first[0])
        self.assertIn("readback-historico-acreditado", second[0])
        c = self._worker("historical")
        out, err = c.communicate(timeout=10)
        self.assertEqual(c.returncode, 0, err)
        self.assertIn("readback-historico-acreditado", out)
        self.assertEqual((self.fixture.root / "puts").read_bytes(), b"put\n")

    def test_kill_real_process_by_phase_no_automatic_retry(self):
        for phase in ("after-intent", "after-control", "after-send", "after-readback"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as root:
                self.fixture = Fixture(root)
                a = self._worker(phase)
                self.assertEqual(self._line(a), f"BARRIER {phase}\n")
                os.kill(a.pid, signal.SIGKILL)
                self.assertEqual(a.wait(timeout=10), -signal.SIGKILL)
                b = self._worker("historical")
                stdout, stderr = b.communicate(timeout=10)
                self.assertEqual(b.returncode, 4, (stdout, stderr))
                puts = self.fixture.root / "puts"
                self.assertEqual(puts.read_bytes() if puts.exists() else b"",
                                 b"put\n" if phase in ("after-send", "after-readback") else b"")


def worker(root, phase):
    fixture = Fixture(root)

    def barrier(name):
        if name == phase:
            print("BARRIER " + name, flush=True)
            sys.stdin.readline()

    transport = Double(root, barrier=barrier)
    write = apply.Dossier.write
    lock = custody.exclusive

    def after_readback(self, name, raw):
        write(self, name, raw)
        if name == "readback.sha256":
            barrier("after-readback")

    def at_lock(*args):
        if phase == "lock":
            print("LOCK", flush=True)
        return lock(*args)

    def factory():
        if phase == "historical":
            raise AssertionError("history invoked transport")
        return transport

    with patch.object(apply.Dossier, "write", after_readback), patch.object(custody, "exclusive", at_lock):
        verdict = fixture.apply(factory, now=lambda: NOW + dt.timedelta(
            days=1 if phase == "historical" else 0))
    print(json.dumps(verdict), flush=True)
    return verdict[0]


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        raise SystemExit(worker(sys.argv[2], sys.argv[3]))
    unittest.main()
