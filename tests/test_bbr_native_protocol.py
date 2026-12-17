import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab_native_writer as writer
import bab_native_client as client

class NativeProtocolTests(unittest.TestCase):
    def setUp(self):
        self.args = dict(sender="A1", recipient="A2", message_type="request",
                         subject="Synthetic", content="Synthetic content", priority="normal",
                         references=[], correlation_id=str(uuid.uuid4()), message_id=str(uuid.uuid4()))
        self.request = dict(schema="bab-native-writer-v1", operation="send", args=self.args)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.exe = Path(self.temp.name) / "python.exe"
        self.exe.touch()
        self.options = dict(executable=self.exe, receiver=r"C:\\trusted\\bab_native_writer.py",
                            root=r"C:\\synthetic", args=self.args)

    def test_valid_request(self):
        self.assertEqual(writer.decode(json.dumps(self.request).encode()), self.args)

    def test_invalid_requests(self):
        for raw in (b"{", b"\xff", b" " * (writer.LIMIT + 1),
                    b'{"schema":1,"schema":2}', b"[]"):
            with self.subTest(raw=raw[:20]), self.assertRaises(ValueError):
                writer.decode(raw)
        for change in ({"operation":"shell"}, {"root":"other"}, {"args":[]},
                       {"args":dict(self.args, message_id=True)},
                       {"args":dict(self.args, subject=" " * 1000 + "x")},
                       {"args":dict(self.args, content="\ud800")},
                       {"args":dict(self.args, references="x")}):
            with self.subTest(change=repr(change)[:80]), self.assertRaises(ValueError):
                writer.decode(json.dumps(dict(self.request, **change)).encode())

    def response(self):
        message = dict(self.args)
        message["id"] = message.pop("message_id")
        message["type"] = message.pop("message_type")
        message.update(schema=writer.bab.MESSAGE_SCHEMA, timestamp=writer.bab.utc_now())
        return dict(status="published", id=message["id"], message=message,
                    path=r"C:\\synthetic\\inbox\\message.json")

    def test_valid_response(self):
        response = self.response()
        with patch.object(client.subprocess, "run", return_value=subprocess.CompletedProcess([],0,json.dumps(response).encode(),b"")) as run:
            self.assertEqual(client.send(**self.options), response)
            self.assertEqual(run.call_count, 1)

    def test_manipulated_responses(self):
        for change in ({"id":str(uuid.uuid4())}, {"status":"unconfirmed"},
                       {"path":r"C:\\outside\\message.json"},
                       {"message":dict(self.response()["message"], content="changed")}):
            response = dict(self.response(), **change)
            with patch.object(client.subprocess, "run", return_value=subprocess.CompletedProcess([],0,json.dumps(response).encode(),b"")) as run:
                with self.assertRaises(client.Unconfirmed):
                    client.send(**self.options)
                self.assertEqual(run.call_count, 1)

    def test_transport_failure_never_retries(self):
        for error in (subprocess.TimeoutExpired("synthetic",1), OSError("synthetic")):
            with patch.object(client.subprocess, "run", side_effect=error) as run:
                with self.assertRaises(client.Unconfirmed):
                    client.send(**self.options)
                self.assertEqual(run.call_count, 1)

    def test_nonzero_and_malformed_output(self):
        for code, raw in ((3,b"{}"), (0,b"null"), (0,b"{"), (0,b"x"*(writer.LIMIT*2+1))):
            with patch.object(client.subprocess, "run", return_value=subprocess.CompletedProcess([],code,raw,b"")) as run:
                with self.assertRaises(client.Unconfirmed):
                    client.send(**self.options)
                self.assertEqual(run.call_count, 1)
