"""Offline BBR regression tests; run with unittest discovery."""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab
import bbr


class BbrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bab.init_bus(self.root, agents=["A0", "A2"])
        self.now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
        self.value = dict(schema=bbr.SCHEMA,
                          id="12345678-1234-4234-8234-123456789abc",
                          correlation_id="12345678-1234-4234-8234-123456789abd",
                          sender="A0", recipient="A2", type="request",
                          subject="Synthetic test", content="Offline fixture",
                          created_at="2026-12-17T11:00:00Z",
                          expires_at="2026-12-17T13:00:00Z")

    def raw(self):
        return json.dumps(self.value).encode()

    def receive(self, apply=True):
        return bbr.import_envelope(self.raw(), root=self.root,
                                   now=self.now, apply=apply)

    def test_dry_run(self):
        before = sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))
        self.assertEqual(self.receive(False)["status"], "validated")
        self.assertEqual(before, sorted(str(p.relative_to(self.root))
                                       for p in self.root.rglob("*")))

    def test_replay_and_conflict(self):
        self.assertEqual(self.receive()["status"], "imported")
        self.assertEqual(self.receive()["status"], "already-imported")
        self.value["content"] = "Different fixture"
        with self.assertRaises(ValueError):
            self.receive()
        self.assertEqual(len(bab.read_inbox(self.root, "A2")[0]), 1)

    def test_interruption_after_publish(self):
        original = bab.publish_json

        def fail_receipt(path, payload):
            if Path(path).parent.name == "bbr-receipts" and Path(path).suffix == ".json":
                raise OSError("synthetic interruption")
            return original(path, payload)

        with patch.object(bab, "publish_json", side_effect=fail_receipt):
            with self.assertRaises(OSError):
                self.receive()
        self.assertEqual(self.receive()["status"], "imported")
        self.assertEqual(len(bab.read_inbox(self.root, "A2")[0]), 1)

    def test_reject_invalid_fields(self):
        for key, value in [("sender", "A1"), ("recipient", "A6"),
                           ("id", "bad"), ("content", []),
                           ("expires_at", "2026-12-17T11:30:00Z"),
                           ("created_at", "2026-12-17T12:30:00Z"),
                           ("content", "password=synthetic")]:
            with self.subTest(key=key, value=value):
                old = self.value[key]
                self.value[key] = value
                try:
                    with self.assertRaises(ValueError):
                        self.receive(False)
                finally:
                    self.value[key] = old

    def test_multiagent_routes(self):
        for agent in ("A1", "A3", "A4", "A5"):
            with self.subTest(agent=agent):
                bab.add_agent(self.root, agent)
                self.value["recipient"] = agent
                import uuid
                self.value["id"] = str(uuid.uuid4())
                self.assertEqual(self.receive()["status"], "imported")
                self.assertEqual(len(bab.read_inbox(self.root, agent)[0]), 1)
        self.assertEqual(bab.read_inbox(self.root, "A2")[0], [])

    def test_concurrent_import(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(4)

        def worker():
            barrier.wait(timeout=10)
            return self.receive()["status"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: worker(), range(4)))
        self.assertEqual(results.count("imported"), 1)
        self.assertEqual(results.count("already-imported"), 3)
        self.assertEqual(len(bab.read_inbox(self.root, "A2")[0]), 1)

    def test_import_custody_changes_under_lock(self):
        import contextlib
        import os
        import bbr_fs
        original = bab.file_lock
        with tempfile.TemporaryDirectory() as outside:
            sentinel = Path(outside) / "sentinel"
            sentinel.write_bytes(b"unchanged")
            receipts = self.root / "bbr-receipts"
            receipts.mkdir()
            linked = receipts / "synthetic.json"

            @contextlib.contextmanager
            def substituted(path, *args, **kwargs):
                with original(path, *args, **kwargs):
                    if Path(path).name == ".messages.lock":
                        os.link(sentinel, linked)
                    yield

            try:
                with patch.object(bab, "file_lock", substituted):
                    with self.assertRaises(ValueError):
                        self.receive()
                self.assertEqual(sentinel.read_bytes(), b"unchanged")
                self.assertEqual(list(receipts.iterdir()), [linked])
                self.assertEqual(bab.read_inbox(self.root, "A2")[0], [])
            finally:
                if linked.exists():
                    linked.unlink()

    def test_import_late_pending_directory_substitution(self):
        from test_bbr_atomic import redirected_directory
        original = bab.publish_json
        receipts = self.root / "bbr-receipts"
        receipts.mkdir()
        with tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            sentinel = external / "sentinel"
            sentinel.write_bytes(b"unchanged")

            def substitute(path, payload):
                if Path(path).suffix == ".pending":
                    receipts.rmdir()
                    with redirected_directory(receipts, external):
                        return original(path, payload)
                return original(path, payload)

            with patch.object(bab, "publish_json", side_effect=substitute):
                with self.assertRaises((OSError, ValueError)):
                    self.receive()
            self.assertEqual(list(external.iterdir()), [sentinel])
            self.assertEqual(sentinel.read_bytes(), b"unchanged")
            self.assertEqual(bab.read_inbox(self.root, "A2")[0], [])
            self.assertFalse(receipts.exists())
            self.assertEqual(self.receive()["status"], "imported")

    def test_transport_conflict(self):
        identity = {"repository_id": 123, "issue_number": 1, "author_id": 456}
        bbr.import_envelope(self.raw(), root=self.root, now=self.now,
                            apply=True, transport=identity)
        with self.assertRaises(ValueError):
            bbr.import_envelope(self.raw(), root=self.root, now=self.now,
                                apply=True, transport=dict(identity, issue_number=2))

    def test_duplicate_keys(self):
        raw = self.raw()[:-1] + b', "sender": "A0"}'
        with self.assertRaises(ValueError):
            bbr.validate_envelope(raw, now=self.now)

    def test_oversize(self):
        with self.assertRaises(ValueError):
            bbr.validate_envelope(b"x" * (bbr.MAX_BYTES + 1), now=self.now)

    def test_raw_subject_limit(self):
        self.value["subject"] = " " * 201 + "S"
        with self.assertRaises(ValueError):
            self.receive()
        self.assertFalse((self.root / "bbr-receipts").exists())

    def test_surrogate_rejected_before_write(self):
        self.value["content"] = "\ud800"
        with self.assertRaises(ValueError):
            self.receive()
        self.assertFalse((self.root / "bbr-receipts").exists())

    def test_unknown_field(self):
        self.value["extra"] = "unexpected"
        with self.assertRaises(ValueError):
            self.receive(False)


if __name__ == "__main__":
    unittest.main()
