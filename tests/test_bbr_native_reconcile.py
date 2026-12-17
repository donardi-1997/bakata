import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab
import bab_native_reconcile as reconcile

class NativeReconcileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bab.init_bus(self.root)
        self.args = dict(sender="A1", recipient="A2", message_type="request",
                         subject="Synthetic", content="Synthetic content",
                         priority="normal", references=[], correlation_id=str(uuid.uuid4()),
                         message_id=str(uuid.uuid4()))

    def snapshot(self):
        return {str(p.relative_to(self.root)): (
            "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest())
            for p in self.root.rglob("*")}

    def inspect(self, expected):
        before = self.snapshot()
        raw = json.dumps(dict(schema="bab-native-writer-v1", operation="send",
                              args=self.args)).encode()
        result = reconcile.inspect(self.root, raw)
        self.assertEqual(result["status"], expected)
        self.assertFalse(result["replay_authorized"])
        self.assertFalse(result["agent_state_confirmed"])
        self.assertEqual(self.snapshot(), before)
        return result

    def publish(self):
        return bab.send_message(self.root, **self.args)

    def test_not_found(self):
        self.assertEqual(self.inspect("not-found")["count"], 0)

    def test_published(self):
        message, _ = self.publish()
        self.assertEqual(self.inspect("published")["message"], message)

    def test_guard_without_message(self):
        (self.root / ".messages.lock.mutex").mkdir()
        self.assertEqual(self.inspect("recovery-required")["count"], 0)

    def test_guard_with_message(self):
        self.publish()
        (self.root / ".messages.lock.mutex").mkdir()
        self.assertEqual(self.inspect("recovery-required")["count"], 1)

    def test_physical_duplicate(self):
        _, path = self.publish()
        (bab.inbox_dir(self.root, "A3") / path.name).write_bytes(path.read_bytes())
        self.assertEqual(self.inspect("conflict")["count"], 2)

    def test_changed_content(self):
        self.publish()
        self.args["content"] = "Different synthetic content"
        self.inspect("conflict")

    def test_invalid_record(self):
        (bab.inbox_dir(self.root, "A2") / "invalid.json").write_text("{")
        self.inspect("conflict")

    def test_broadcast(self):
        self.args.update(message_type="broadcast", recipient="*")
        self.publish()
        self.assertEqual(self.inspect("published")["count"], 1)

    def test_wrong_filename(self):
        _, path = self.publish()
        path.rename(path.with_name("wrong-" + path.name))
        self.inspect("conflict")
