"""Offline worker integration contracts using synthetic transport and mailboxes."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bbr_worker


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.mock(bbr_worker.bab, "validate_root", self.root)
        self.mock(bbr_worker.bbr_identity, "load_policy", dict(
            repository="owner/bus", repository_id=1, author_id=2, publisher_id=2))
        self.mock(bbr_worker.bbr_discover, "discover", {
            "status": "scan-complete", "results": [
                {"status": "imported", "id": "request1", "issue": 1, "agent": "A2"},
                {"status": "already-imported", "id": "request2", "issue": 2, "agent": "A2"}]})
        self.inbox = self.mock(bbr_worker.bab, "read_inbox", ([], []))
        self.dispatch = self.mock(bbr_worker.bbr_opencode, "dispatch", {"status": "process-exited"})
        self.preview = self.mock(bbr_worker.bbr_publish, "preview", {"sha256": "a" * 64})
        self.publish = self.mock(bbr_worker.bbr_publish, "publish", {"status": "validated"})

    def mock(self, obj, name, result):
        return self.stack.enter_context(patch.object(obj, name, return_value=result))

    def cycle(self, **kwargs):
        return bbr_worker.cycle(self.root, cli="unused", session="ses_test",
                                model="opencode/test-free", apply=True, **kwargs)

    def test_one_launch_per_cycle(self):
        self.cycle(dispatch_enabled=True)
        self.dispatch.assert_called_once()
        self.assertTrue(self.dispatch.call_args.kwargs["apply"])

    def test_default_no_launch(self):
        self.cycle()
        self.assertEqual(self.dispatch.call_count, 2)
        self.assertTrue(all(not c.kwargs["apply"] for c in self.dispatch.call_args_list))

    def reply(self):
        self.inbox.return_value = ([dict(sender="A2", recipient="A0", type="response",
                                         references=["request1"], id="reply1")], [])

    def test_unapproved_reply_not_published(self):
        self.reply()
        self.cycle(publish_reviewed=True)
        self.publish.assert_called_once()
        self.assertFalse(self.publish.call_args.kwargs["apply"])
        self.assertTrue(self.publish.call_args.kwargs["full_text"])

    def test_approved_exact_digest(self):
        self.reply()
        directory = self.root / "bbr-approved"
        directory.mkdir()
        (directory / "reply1.sha256").write_text("a" * 64, encoding="ascii")
        self.cycle(publish_reviewed=True)
        self.assertTrue(self.publish.call_args.kwargs["apply"])

    def test_wrong_digest_not_published(self):
        self.reply()
        directory = self.root / "bbr-approved"
        directory.mkdir()
        (directory / "reply1.sha256").write_text("b" * 64, encoding="ascii")
        self.cycle(publish_reviewed=True)
        self.assertFalse(self.publish.call_args.kwargs["apply"])

    def test_structured_opt_in(self):
        self.reply()
        self.cycle(publish_structured=True)
        self.assertTrue(self.publish.call_args.kwargs["apply"])
        self.assertTrue(self.publish.call_args.kwargs["structured"])
        self.assertFalse(self.publish.call_args.kwargs["full_text"])

    def test_invalid_structured_requires_review(self):
        self.reply()
        self.preview.side_effect = [ValueError("invalid report"), {"sha256": "a" * 64}]
        self.cycle(publish_structured=True)
        self.assertFalse(self.publish.call_args.kwargs["apply"])
        self.assertTrue(self.publish.call_args.kwargs["full_text"])

    def test_existing_intent_never_reposted(self):
        self.reply()
        directory = self.root / "bbr-exports"
        directory.mkdir()
        (directory / "reply1.json").write_text("{}", encoding="ascii")
        self.cycle(publish_reviewed=True)
        self.publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
