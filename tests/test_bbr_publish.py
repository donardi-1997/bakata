"""Offline publication and reconciliation regression tests."""
import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_bbr_github
import bab
import bbr
import bbr_publish
import bbr_reconcile


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bab.init_bus(self.root, agents=["A0", "A2"])
        self.fixture = test_bbr_github.TransportTests()
        self.fixture.setUp()
        self.remote = self.fixture.read()
        self.request = self.remote["message"]
        bbr.import_envelope(self.remote["raw"], root=self.root,
                            now=self.fixture.now, apply=True,
                            transport={"repository_id": 123, "issue_number": 1,
                                       "author_id": 456})
        self.reply = dict(self.request, id="12345678-1234-4234-8234-123456789abe",
                          sender="A2", recipient="A0", type="response",
                          references=[self.request["id"]], content="Synthetic reply")
        bab.validate_message(self.reply)
        bab.publish_json(bab.inbox_dir(self.root, "A0") /
                         bab.message_filename(self.reply), self.reply)
        self.review = bbr_publish.preview(self.root, self.request["id"], self.reply["id"])
        self.comments = []
        self.posts = 0

    def get(self, endpoint):
        if "/comments?" in endpoint:
            return self.comments
        return self.fixture.get(endpoint)

    def post(self, endpoint, body):
        self.posts += 1
        comment = dict(id=789, body=body, user={"id": 456, "type": "User"},
                       created_at="2026-12-17T12:00:00Z",
                       updated_at="2026-12-17T12:00:00Z",
                       issue_url="https://api.github.com/repos/example/bus/issues/1")
        self.comments.append(comment)
        return comment

    def publish(self, apply=True, post=None, digest=None):
        return bbr_publish.publish(
            self.root, repository="example/bus", repository_id=123,
            issue_number=1, author_id=456, request_id=self.request["id"],
            reply_id=self.reply["id"], approved_sha256=digest or self.review["sha256"],
            now=self.fixture.now, apply=apply, get=self.get, post=post or self.post)

    def reconcile(self, apply=False):
        return bbr_reconcile.reconcile(
            self.root, repository="example/bus", repository_id=123,
            reply_id=self.reply["id"], publisher_id=456, apply=apply, get=self.get, now=self.fixture.now)

    def test_dry_run_and_review_digest(self):
        self.assertEqual(self.publish(False)["status"], "validated")
        with self.assertRaises(ValueError):
            self.publish(digest="0" * 64)
        self.assertEqual(self.posts, 0)
        self.assertFalse((self.root / "bbr-exports").exists())

    def test_success_and_replay(self):
        self.assertEqual(self.publish()["status"], "published")
        self.assertEqual(self.publish()["status"], "already-published")
        self.assertEqual(self.posts, 1)

    def test_publication_waits_for_another_agent_lock(self):
        # Another agent holds the shared export lock: this publication must
        # wait for it instead of writing concurrently.
        import threading
        result = {}
        entered = threading.Event()

        def worker():
            entered.set()
            try:
                result["value"] = self.publish()
            except BaseException as exc:  # surfaced by the assertions below
                result["error"] = exc

        with bab.file_lock(self.root / ".bbr-export.lock"):
            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(entered.wait(5))
            thread.join(0.5)
            self.assertTrue(thread.is_alive(), "publish must wait while the lock is held")
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        self.assertEqual(result["value"]["status"], "published")
        self.assertEqual(self.posts, 1)

    def test_conflicting_export_intent_is_rejected(self):
        # A stale intent for the same reply with a different digest is never
        # overwritten: the publication stops for custody review.
        intent_dir = self.root / "bbr-exports"
        intent_dir.mkdir(exist_ok=True)
        bab.publish_json(intent_dir / (self.reply["id"] + ".json"), {
            "repository_id": 123, "issue_number": 1,
            "request_id": self.request["id"], "reply_id": self.reply["id"],
            "publisher_id": 456, "sha256": "0" * 64,
            "started_at": "2026-12-17T12:00:00Z",
        })
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.posts, 0)

    def test_expired_request_keeps_reply_custody(self):
        # The A0 envelope expired (2026-12-17T13:00Z) but the reply was still
        # owed: the historical read lets it be published exactly once.
        expired_now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
        self.fixture.now = expired_now
        stamp = expired_now.strftime("%Y-%m-%dT%H:%M:%SZ")

        def post(endpoint, body):
            self.posts += 1
            comment = dict(id=791, body=body, user={"id": 456, "type": "User"},
                           created_at=stamp, updated_at=stamp,
                           issue_url="https://api.github.com/repos/example/bus/issues/1")
            self.comments.append(comment)
            return comment

        self.assertEqual(self.publish(post=post)["status"], "published")
        self.assertEqual(self.publish(post=post)["status"], "already-published")
        self.assertEqual(self.posts, 1)

    def test_ambiguous_post(self):
        def interrupted(endpoint, body):
            self.post(endpoint, body)
            raise OSError("synthetic lost response")
        with self.assertRaises(OSError):
            self.publish(post=interrupted)
        self.assertEqual(self.publish()["status"], "reconciliation-required")
        self.assertEqual(self.reconcile()["status"], "reconcilable")
        self.assertEqual(self.reconcile(True)["status"], "reconciled")
        self.assertEqual(self.publish()["status"], "already-published")
        self.assertEqual(self.posts, 1)

    def test_duplicate_remote_comments(self):
        self.publish()
        self.comments.append(dict(self.comments[0], id=790))
        self.assertEqual(self.reconcile()["status"], "reconciliation-required")

    def test_invalid_post_id(self):
        def invalid(endpoint, body):
            return dict(self.post(endpoint, body), id=-2)
        with self.assertRaises(ValueError):
            self.publish(post=invalid)
        self.assertEqual(self.publish()["status"], "reconciliation-required")

    def test_null_post(self):
        with self.assertRaises(ValueError):
            self.publish(post=lambda endpoint, body: None)
        self.assertEqual(self.publish()["status"], "reconciliation-required")

    def test_wrong_publisher_custody(self):
        self.publish()
        with self.assertRaises(ValueError):
            bbr_reconcile.reconcile(
                self.root, repository="example/bus", repository_id=123,
                reply_id=self.reply["id"], publisher_id=999, get=self.get)

    def test_proven_pre_send_retry(self):
        def unavailable(endpoint, body):
            raise bbr_publish.PreSendFailure("synthetic")
        self.assertEqual(self.publish(post=unavailable)["status"], "pre-send-failed")
        self.assertEqual(self.posts, 0)
        self.assertEqual(len(list((self.root / "bbr-exports").glob("*.pre-send"))), 1)
        self.assertEqual(self.publish()["status"], "published")
        self.assertEqual(self.posts, 1)

    def test_local_pii_never_enters_remote_payload(self):
        private = "Jane Doe, 123 Main Street, synthetic customer record #ACCT-556677"
        self.reply["subject"] = "Jane Doe"
        self.reply["content"] = private
        path = bab.inbox_dir(self.root, "A0") / bab.message_filename(self.reply)
        bab.write_json_atomic(path, self.reply)
        self.review = bbr_publish.preview(self.root, self.request["id"], self.reply["id"])
        body = json.loads(self.review["body"])
        self.assertEqual(body["subject"], "Response available")
        self.assertEqual(body["content"], "Local response recorded")
        for fragment in ("Jane Doe", "123 Main Street", "ACCT-556677"):
            self.assertNotIn(fragment, self.review["body"])
        self.assertEqual(self.publish()["status"], "published")
        self.assertEqual(self.comments[0]["body"], self.review["body"])
        self.assertEqual(self.reconcile(True)["status"], "reconciled")
        self.assertEqual(bab.load_message(path)["content"], private)
        self.assertEqual(self.posts, 1)

    def test_spawn_permission_denied_is_pre_send(self):
        with patch.object(bbr_publish.subprocess, "run",
                          side_effect=PermissionError("synthetic spawn denial")):
            self.assertEqual(self.publish(post=bbr_publish._post)["status"],
                             "pre-send-failed")
        self.assertEqual(self.posts, 0)
        self.assertEqual(self.publish()["status"], "published")

    def test_sensitive_export(self):
        import bbr_export
        for value in ("synthetic.person@example.test", r"C:\Users\Synthetic\file",
                      "/mnt/c/Users/Synthetic/file"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bbr_export.validate_export_text(value)

    def test_publish_review_changes_under_lock(self):
        changed = dict(self.review, body="changed")
        with patch.object(bbr_publish, "preview", side_effect=[self.review, changed]):
            with self.assertRaisesRegex(ValueError, "review changed under lock"):
                self.publish()
        self.assertEqual(self.posts, 0)
        self.assertFalse((self.root / "bbr-exports").exists())

    def test_reconcile_review_changes_under_lock(self):
        self.publish()
        receipt = self.root / "bbr-exports" / (self.reply["id"] + ".receipt")
        receipt.unlink()
        changed = dict(self.review, body="changed")
        with patch.object(bbr_publish, "preview", side_effect=[self.review, changed]):
            with self.assertRaisesRegex(ValueError, "review changed under lock"):
                self.reconcile(True)
        self.assertFalse(receipt.exists())
        self.assertEqual(self.posts, 1)

    def test_old_comment_rejected(self):
        def old(endpoint, body):
            return dict(self.post(endpoint, body),
                        created_at="2026-12-17T10:00:00Z",
                        updated_at="2026-12-17T10:00:00Z")
        with self.assertRaisesRegex(ValueError, "outside intent"):
            self.publish(post=old)
        self.assertEqual(self.publish()["status"], "reconciliation-required")

    def test_future_comment_rejected_on_reconcile(self):
        self.publish()
        self.comments[0].update(created_at="2099-01-01T00:00:00Z",
                                updated_at="2099-01-01T00:00:00Z")
        with self.assertRaisesRegex(ValueError, "outside intent"):
            self.reconcile(True)

    def test_old_comment_rejected_on_reconcile(self):
        self.publish()
        self.comments[0].update(created_at="2026-12-17T10:00:00Z",
                                updated_at="2026-12-17T10:00:00Z")
        with self.assertRaisesRegex(ValueError, "outside intent"):
            self.reconcile(True)

    def test_legacy_intent_preserved(self):
        self.publish()
        intent = self.root / "bbr-exports" / (self.reply["id"] + ".json")
        record = json.loads(intent.read_text(encoding="utf-8"))
        del record["started_at"]
        intent.write_text(json.dumps(record), encoding="utf-8")
        receipt = intent.with_suffix(".receipt")
        before = (intent.read_bytes(), receipt.read_bytes())
        for operation in (self.publish, lambda: self.reconcile(True)):
            with self.assertRaisesRegex(ValueError, "manual custody review"):
                operation()
            self.assertEqual((intent.read_bytes(), receipt.read_bytes()), before)
            self.assertEqual(self.posts, 1)

    def test_wrong_remote_author(self):
        self.publish()
        self.comments[0]["user"]["id"] = 999
        with self.assertRaises(ValueError):
            self.reconcile()


if __name__ == "__main__":
    unittest.main()
