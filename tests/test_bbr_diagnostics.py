"""Per-agent diagnostics over a synthetic bus: counts only, no content."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bab  # noqa: E402
import bbr_diagnostics  # noqa: E402

REQ = "11111111-1111-4111-8111-111111111111"
REQ2 = "22222222-2222-4222-8222-222222222222"
REP = "33333333-3333-4333-8333-333333333333"
ACK = "44444444-4444-4444-8444-444444444444"


def message(mid, sender, recipient, mtype, references=()):
    return {
        "schema": bab.MESSAGE_SCHEMA, "id": mid, "correlation_id": REQ,
        "sender": sender, "recipient": recipient,
        "timestamp": "2026-12-17T12:00:00Z", "type": mtype,
        "subject": "Synthetic", "content": "Synthetic", "priority": "normal",
        "references": list(references),
    }


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bab.init_bus(self.root, agents=["A0", "A2", "A4"])

    def deliver(self, msg):
        bab.validate_message(msg)
        bab.publish_json(
            bab.inbox_dir(self.root, msg["recipient"]) / bab.message_filename(msg), msg)

    def test_per_agent_counts_dispatches_and_exports(self):
        self.deliver(message(REQ, "A0", "A2", "request"))
        self.deliver(message(REP, "A2", "A0", "response", [REQ]))
        self.deliver(message(ACK, "A2", "A0", "ack", [REP]))
        dispatch = self.root / "bbr-dispatch"
        dispatch.mkdir()
        (dispatch / (REQ + ".json")).write_text(
            json.dumps({"id": REQ, "session": "s", "model": "m"}), encoding="utf-8")
        exports = self.root / "bbr-exports"
        exports.mkdir()
        intent = {"repository_id": 1, "issue_number": 2, "request_id": REQ,
                  "reply_id": REP, "publisher_id": 3, "sha256": "a" * 64,
                  "started_at": "2026-12-17T12:00:00Z"}
        (exports / (REP + ".json")).write_text(json.dumps(intent), encoding="utf-8")
        (exports / (REP + ".receipt")).write_text(
            json.dumps({**intent, "comment_id": 9}), encoding="utf-8")
        second = {**intent, "reply_id": ACK}
        (exports / (ACK + ".json")).write_text(json.dumps(second), encoding="utf-8")
        (self.root / "bbr.stop").touch()

        report = bbr_diagnostics.diagnose(self.root)
        self.assertEqual(report["schema"], "bakata-bbr-diagnostics-v1")
        self.assertTrue(report["stop"])
        a2 = report["agents"]["A2"]
        self.assertEqual(a2["requests"], 1)
        self.assertEqual(a2["responses"], 1)
        self.assertEqual(a2["acks"], 1)
        self.assertEqual(a2["dispatched"], 1)
        self.assertEqual(a2["export_intents"], 2)
        self.assertEqual(a2["export_receipts"], 1)
        self.assertEqual(a2["export_pending"], 1)
        self.assertEqual(report["agents"]["A4"], bbr_diagnostics._counter())
        self.assertEqual(report["totals"]["requests"], 1)
        self.assertEqual(report["totals"]["responses"], 1)

    def test_invalid_custody_files_are_ignored_not_counted(self):
        self.deliver(message(REQ, "A0", "A2", "request"))
        dispatch = self.root / "bbr-dispatch"
        dispatch.mkdir()
        (dispatch / (REQ + ".json")).write_text("not-json{", encoding="utf-8")
        exports = self.root / "bbr-exports"
        exports.mkdir()
        (exports / "broken.json").write_text("[1,2]", encoding="utf-8")
        report = bbr_diagnostics.diagnose(self.root)
        self.assertEqual(report["agents"]["A2"]["dispatched"], 0)
        self.assertEqual(report["totals"]["export_intents"], 0)
        self.assertEqual(report["unreadable_mailboxes"], [])

    def test_no_custody_directories_is_a_valid_empty_report(self):
        report = bbr_diagnostics.diagnose(self.root)
        self.assertFalse(report["stop"])
        self.assertEqual(report["totals"]["requests"], 0)
        self.assertEqual(set(report["agents"]), set(bbr_diagnostics.bbr.REMOTE_AGENTS))


if __name__ == "__main__":
    unittest.main()
