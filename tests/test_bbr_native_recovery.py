import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bab
import bab_native_recovery as recovery

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        bab.init_bus(self.root)
        self.args = dict(sender="A1", recipient="A2", message_type="request",
                         subject="Synthetic", content="Synthetic", priority="normal",
                         references=[], correlation_id=str(uuid.uuid4()),
                         message_id=str(uuid.uuid4()))
        self.raw = json.dumps(dict(schema="bab-native-writer-v1",operation="send",
                                   args=self.args)).encode()
        self.path = bab.state_path(self.root,"A1")

    def publish(self):
        return bab.send_message(self.root, **self.args)

    def stale(self):
        state = bab.read_state(self.root,"A1")
        state.update(last_activity="2000-01-01T00:00:00Z",updated_at="2000-01-01T00:00:00Z")
        bab.write_json_atomic(self.path,state)
        return state

    def snapshot(self):
        return {str(p.relative_to(self.root)): None if p.is_dir() else
                hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob("*")}

    def check(self,status):
        before = self.snapshot()
        result = recovery.preview(self.root,self.raw)
        self.assertEqual(result["status"],status)
        for key in ("replay_authorized","mutation_authorized","agent_state_confirmed"):
            self.assertFalse(result[key])
        self.assertEqual(before,self.snapshot())
        return result

    def test_missing_message(self):
        self.check("blocked")

    def test_current_state(self):
        self.publish()
        self.check("no-repair-indicated")

    def test_stale_state(self):
        message,_ = self.publish()
        original = self.stale()
        result = self.check("review-required")
        plan = result["plan"]
        self.assertEqual(plan["proposed_state"],dict(original,last_activity=message["timestamp"],
                                                     updated_at=message["timestamp"]))
        self.assertEqual(plan["state_sha256"],hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(result["plan_sha256"],hashlib.sha256(recovery.canonical(plan)).hexdigest())
        self.assertEqual(result,self.check("review-required"))

    def test_newer_state(self):
        self.publish()
        state = bab.read_state(self.root,"A1")
        state.update(last_activity="2099-01-01T00:00:00Z",updated_at="2099-01-01T00:00:00Z")
        bab.write_json_atomic(self.path,state)
        self.check("no-repair-indicated")

    def test_guard(self):
        self.publish()
        self.stale()
        (self.root/".messages.lock.mutex").mkdir()
        self.check("blocked")

    def test_duplicate(self):
        _,path = self.publish()
        (bab.inbox_dir(self.root,"A3")/path.name).write_bytes(path.read_bytes())
        self.check("blocked")

    def test_missing_state(self):
        self.publish()
        self.path.unlink()
        self.check("blocked")

    def test_changed_observation(self):
        self.publish()
        self.stale()
        observed = recovery.reconcile.inspect(self.root,self.raw)
        with patch.object(recovery.reconcile,"inspect",side_effect=[observed,dict(observed,status="conflict")]):
            result = self.check("blocked")
        self.assertEqual(result["reason"],"observation-changed")


    def approved(self):
        self.publish()
        self.stale()
        return self.check("review-required")["plan_sha256"]

    def test_apply_without_authorization(self):
        digest = self.approved()
        before = self.snapshot()
        with self.assertRaises(ValueError):
            recovery.apply(self.root,self.raw,digest)
        self.assertEqual(before,self.snapshot())

    @unittest.skipUnless(sys.platform == "win32","native Windows required")
    def test_apply_success_and_no_replay(self):
        digest = self.approved()
        plan = recovery.preview(self.root,self.raw)["plan"]
        before = self.snapshot()
        result = recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(result["status"],"state-repaired")
        self.assertFalse(result["replay_authorized"])
        self.assertFalse(result["agent_state_confirmed"])
        self.assertEqual(bab.read_state(self.root,"A1"),plan["proposed_state"])
        after = self.snapshot()
        key = str(self.path.relative_to(self.root))
        self.assertNotEqual(before.pop(key),after.pop(key))
        self.assertEqual(before,after)
        snapshot = self.snapshot()
        with self.assertRaises(ValueError):
            recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(snapshot,self.snapshot())

    @unittest.skipUnless(sys.platform == "win32","native Windows required")
    def test_apply_wrong_digest(self):
        self.approved()
        before = self.snapshot()
        with self.assertRaises(ValueError):
            recovery.apply(self.root,self.raw,"0"*64,authorized=True)
        self.assertEqual(before,self.snapshot())

    @unittest.skipUnless(sys.platform == "win32","native Windows required")
    def test_apply_changed_state(self):
        digest = self.approved()
        state = bab.read_state(self.root,"A1")
        state["updated_at"] = "2001-01-01T00:00:00Z"
        bab.write_json_atomic(self.path,state)
        before = self.snapshot()
        with self.assertRaises(ValueError):
            recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(before,self.snapshot())

    @unittest.skipUnless(sys.platform == "win32","native Windows required")
    def test_apply_abandoned_guard(self):
        digest = self.approved()
        (self.root/".messages.lock.mutex").mkdir()
        before = self.snapshot()
        with self.assertRaises(ValueError):
            recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(before,self.snapshot())

    @unittest.skipIf(sys.platform == "win32","non-Windows rejection")
    def test_apply_non_windows(self):
        digest = self.approved()
        before = self.snapshot()
        with self.assertRaises(ValueError):
            recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(before,self.snapshot())


    @unittest.skipUnless(sys.platform == "win32","native Windows required")
    def test_apply_state_changed_under_locks(self):
        digest = self.approved()
        original = recovery._preview
        def changed(root, raw, inspect):
            if (root / ".messages.lock.mutex").exists():
                state = bab.read_state(root,"A1")
                state["updated_at"] = "2001-01-01T00:00:00Z"
                bab.write_json_atomic(self.path,state)
            return original(root,raw,inspect)
        with patch.object(recovery,"_preview",side_effect=changed):
            with self.assertRaises(ValueError):
                recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(bab.read_state(self.root,"A1")["updated_at"],"2001-01-01T00:00:00Z")
        self.assertFalse(list(self.root.rglob("*.mutex")))

    @unittest.skipUnless(sys.platform == "win32","native Windows required")
    def test_apply_message_changed_under_locks(self):
        digest = self.approved()
        original = recovery._preview
        path = next(bab.inbox_dir(self.root,"A2").glob("*.json"))
        before = self.path.read_bytes()
        def changed(root,raw,inspect):
            if (root / ".messages.lock.mutex").exists():
                message = json.loads(path.read_text())
                message["content"] = "Changed synthetic content"
                bab.write_json_atomic(path,message)
            return original(root,raw,inspect)
        with patch.object(recovery,"_preview",side_effect=changed):
            with self.assertRaises(ValueError):
                recovery.apply(self.root,self.raw,digest,authorized=True)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertFalse(list(self.root.rglob("*.mutex")))
