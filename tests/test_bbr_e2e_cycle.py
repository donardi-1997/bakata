"""Chained A0 -> agent -> reply -> recovery cycle over a real local bus.

Only the remote HTTP transport is synthetic (as in the other offline
suites); BAB, custody receipts, publication intents and reconciliation are
the real implementations. Dispatch is covered separately by the MVP worker
integration tests, since it launches an external CLI.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bab  # noqa: E402
import bbr  # noqa: E402
import bbr_publish  # noqa: E402
import bbr_reconcile  # noqa: E402
import test_bbr_github  # noqa: E402


class EndToEndCycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bab.init_bus(self.root, agents=["A0", "A2", "A4"])
        self.fixture = test_bbr_github.TransportTests()
        self.fixture.setUp()
        self.remote = self.fixture.read()
        self.request = self.remote["message"]
        self.transport = {"repository_id": 123, "issue_number": 1, "author_id": 456}
        bbr.import_envelope(self.remote["raw"], root=self.root,
                            now=self.fixture.now, apply=True, transport=self.transport)
        self.comments = []
        self.posts = 0

    def get(self, endpoint):
        if "/comments?" in endpoint:
            return self.comments
        return self.fixture.get(endpoint)

    def post(self, endpoint, body):
        self.posts += 1
        comment = dict(id=900 + self.posts, body=body,
                       user={"id": 456, "type": "User"},
                       created_at=self.fixture.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                       updated_at=self.fixture.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                       issue_url="https://api.github.com/repos/example/bus/issues/1")
        self.comments.append(comment)
        return comment

    def reply(self, reply_id="12345678-1234-4234-8234-123456789abe", content="Synthetic reply"):
        message = dict(self.request, id=reply_id, sender="A2", recipient="A0",
                       type="response", references=[self.request["id"]],
                       content=content)
        bab.validate_message(message)
        bab.publish_json(bab.inbox_dir(self.root, "A0") / bab.message_filename(message), message)
        return message

    def publish(self, reply, **kwargs):
        review = bbr_publish.preview(self.root, self.request["id"], reply["id"])
        return bbr_publish.publish(
            self.root, repository="example/bus", repository_id=123, issue_number=1,
            author_id=456, request_id=self.request["id"], reply_id=reply["id"],
            approved_sha256=review["sha256"], now=self.fixture.now,
            apply=True, get=self.get, post=kwargs.pop("post", self.post), **kwargs)

    def test_import_reply_publish_replay_and_recover(self):
        # 1. The imported order is in the agent mailbox with its custody receipt.
        self.assertTrue((self.root / "bbr-receipts" / (self.request["id"] + ".json")).is_file())
        found = bab.find_message(self.root, "A2", self.request["id"])
        self.assertEqual(found["type"], "request")

        # 2. The agent replies, and the reply publishes once.
        first = self.reply()
        self.assertEqual(self.publish(first)["status"], "published")
        self.assertEqual(self.posts, 1)

        # 3. Replay is idempotent: no duplicate publication.
        self.assertEqual(self.publish(first)["status"], "already-published")
        self.assertEqual(self.posts, 1)

        # 4. Ambiguous POST (response lost): never retried automatically,
        #    reconciled against the remote comment list instead.
        second = self.reply(reply_id="12345678-1234-4234-8234-123456789abf")

        def interrupted(endpoint, body):
            self.post(endpoint, body)
            raise OSError("synthetic lost response")

        with self.assertRaises(OSError):
            self.publish(second, post=interrupted)
        self.assertEqual(self.publish(second)["status"], "reconciliation-required")
        self.assertEqual(self.posts, 2)
        preview = bbr_reconcile.reconcile(
            self.root, repository="example/bus", repository_id=123,
            reply_id=second["id"], publisher_id=456, get=self.get, now=self.fixture.now)
        self.assertEqual(preview["status"], "reconcilable")
        reconciled = bbr_reconcile.reconcile(
            self.root, repository="example/bus", repository_id=123,
            reply_id=second["id"], publisher_id=456, get=self.get, now=self.fixture.now, apply=True)
        self.assertEqual(reconciled["status"], "reconciled")
        self.assertEqual(self.publish(second)["status"], "already-published")
        self.assertEqual(self.posts, 2)

    def deliver_request(self, agent, request_id):
        message = {
            "schema": bab.MESSAGE_SCHEMA, "id": request_id,
            "correlation_id": request_id, "sender": "A0", "recipient": agent,
            "timestamp": "2026-12-17T12:00:00Z", "type": "request",
            "subject": "Synthetic", "content": "Synthetic",
            "priority": "normal", "references": [],
        }
        bab.validate_message(message)
        bab.publish_json(
            bab.inbox_dir(self.root, agent) / bab.message_filename(message), message)

    def test_multi_agent_cycle_with_partial_publication_and_isolated_errors(self):
        # Two agents have pending orders; one crashes (isolated), the other
        # dispatches. The reply chain then suffers a partial publication and
        # is recovered by reconciliation.
        import bbr_scheduler
        other = "99999999-9999-4999-8999-999999999999"
        self.deliver_request("A4", other)
        dispatched = []

        def launcher(agent, request_id):
            if agent == "A4":
                raise RuntimeError("synthetic A4 crash")
            dispatched.append((agent, request_id))
            return True

        scheduled = bbr_scheduler.serve_worker(
            self.root, launcher=launcher, stop=lambda: False, passes=1,
            sleep=lambda seconds: None)
        self.assertEqual([item["agent"] for item in scheduled["errors"]], ["A4"])
        self.assertEqual([item[0] for item in dispatched], ["A2"])
        self.assertEqual(scheduled["launched_count"], 1)

        # Partial publication: the POST reached GitHub but the response was
        # lost; nothing is retried automatically and reconciliation recovers.
        reply = self.reply()
        review = bbr_publish.preview(self.root, self.request["id"], reply["id"])

        def interrupted(endpoint, body):
            self.post(endpoint, body)
            raise OSError("synthetic lost response")

        with self.assertRaises(OSError):
            bbr_publish.publish(
                self.root, repository="example/bus", repository_id=123, issue_number=1,
                author_id=456, request_id=self.request["id"], reply_id=reply["id"],
                approved_sha256=review["sha256"], now=self.fixture.now,
                apply=True, get=self.get, post=interrupted)
        self.assertEqual(self.posts, 1)
        self.assertEqual(
            bbr_publish.publish(
                self.root, repository="example/bus", repository_id=123, issue_number=1,
                author_id=456, request_id=self.request["id"], reply_id=reply["id"],
                approved_sha256=review["sha256"], now=self.fixture.now,
                apply=True, get=self.get, post=self.post)["status"],
            "reconciliation-required")
        recovered = bbr_reconcile.reconcile(
            self.root, repository="example/bus", repository_id=123,
            reply_id=reply["id"], publisher_id=456, get=self.get,
            now=self.fixture.now, apply=True)
        self.assertEqual(recovered["status"], "reconciled")
        self.assertEqual(self.posts, 1)

    def test_scheduler_dispatch_then_reply_is_published_once(self):
        # Scheduler admission over the real mailbox, one isolated agent
        # crash retried next pass, then the reply custody/publication chain.
        import bbr_scheduler
        agent = self.request["recipient"]
        attempts = []

        def launcher(selected, request_id):
            attempts.append((selected, request_id))
            if len(attempts) == 1:
                raise RuntimeError("synthetic agent crash")
            return True

        result = bbr_scheduler.serve_worker(
            self.root, launcher=launcher, stop=lambda: False, passes=2,
            sleep=lambda seconds: None)
        self.assertEqual(result["errors"],
                         [{"agent": agent, "request_id": self.request["id"],
                           "error": "RuntimeError"}])
        self.assertEqual(result["launched_count"], 1)
        self.assertEqual([item[0] for item in attempts], [agent, agent])

        reply = self.reply()
        self.assertEqual(self.publish(reply)["status"], "published")
        self.assertEqual(self.publish(reply)["status"], "already-published")
        self.assertEqual(self.posts, 1)

    def test_multiple_replies_per_request_publish_independently(self):
        first = self.reply()
        second = self.reply(reply_id="12345678-1234-4234-8234-123456789abf",
                            content="Second synthetic reply")
        self.assertEqual(self.publish(first)["status"], "published")
        self.assertEqual(self.publish(second)["status"], "published")
        self.assertEqual(self.posts, 2)
        self.assertEqual(self.publish(first)["status"], "already-published")
        self.assertEqual(self.posts, 2)

    def test_duplicate_remote_comments_require_review(self):
        first = self.reply()
        self.publish(first)
        self.comments.append(dict(self.comments[0], id=999))
        reconciled = bbr_reconcile.reconcile(
            self.root, repository="example/bus", repository_id=123,
            reply_id=first["id"], publisher_id=456, get=self.get, now=self.fixture.now)
        self.assertEqual(reconciled["status"], "reconciliation-required")


if __name__ == "__main__":
    unittest.main()
