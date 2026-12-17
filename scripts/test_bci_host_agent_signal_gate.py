"""Signal authority comes from effective reads and durable terminal proofs."""
import io
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_bci_host_agent import (
    FakeClock, FakeS3, HOST, NOW, OP, StageHarness, claim, delivery, envelope,
    make_agent, operation, publish, slot, state)
import host_agent_poll_signal as poll_signal
import host_agent_signal_gate as gate


def _puts(s3, category):
    return sum("/" + category + "/" in call["Key"] for call in s3.puts)


def _start(root, s3, op, *, stage_executor=None, real_state=False):
    publish(s3, op)
    clock = FakeClock()
    agent, local, _, effects = make_agent(
        s3, root, clock=clock, stage_executor=stage_executor)
    if real_state:
        local = state.LocalState(root)
        agent.state = local
    signaler = poll_signal.PollSignaler(agent.slot, local, now=clock.now)
    assert signaler.signal_once()["signaled"] is True
    return agent, local, effects, signaler, local.local_signal()


class BareReading:
    """Simulate the old dictionary shortcut; the runtime cannot accredit it."""
    def __init__(self, original, position):
        self.original, self.position = original, position
        self.reads = 0

    def __call__(self, reader):
        self.reads += 1
        result = self.original(reader)
        return dict(result) if self.reads == self.position else result


class MatrixTests(unittest.TestCase):
    def _matrix_case(self, phase, case, *, consume, quarantine=0, effect=0):
        with tempfile.TemporaryDirectory() as root:
            harness = StageHarness(self)
            harness.publish()
            executor = harness.executor()
            s3 = harness.s3
            agent, local, observe_calls, signaler, snapshot = _start(
                root, s3, harness.operation(), stage_executor=executor)
            was_signal = local.signal_path.read_bytes()
            original = s3.get_object
            slot_reads = []
            prepared = []
            promoted = []
            discarded = []
            prepare, promote, discard = executor.prepare, executor.promote, executor.discard

            def record_prepare(op):
                prepared.append(op["operation_id"])
                return prepare(op)

            def record_promote(preparation):
                promoted.append(True)
                return promote(preparation)

            def record_discard(preparation):
                discarded.append(True)
                return discard(preparation)

            executor.prepare, executor.promote, executor.discard = (
                record_prepare, record_promote, record_discard)

            def get(**kwargs):
                row = original(**kwargs)
                if kwargs["Key"] != slot.slot_key(HOST):
                    return row
                slot_reads.append(kwargs)
                if len(slot_reads) != phase:
                    return row
                if case.startswith("different-"):
                    row["VersionId"] = "subsequent-slot-version"
                kind = case.removeprefix("different-").removeprefix("same-")
                if kind in ("idle", "suspended"):
                    raw = envelope.canonical({
                        "schema": envelope.SLOT_SCHEMA, "state": kind, "host_id": HOST,
                        "host_epoch": 1, "sequence": 2, "updated_at": NOW.isoformat()})
                    row.update(Body=io.BytesIO(raw), ContentLength=len(raw),
                               ChecksumSHA256=envelope.checksum(raw))
                elif kind == "invalid":
                    row["ChecksumSHA256"] = "incorrect-complete-content-checksum"
                elif kind == "etag":
                    row["ETag"] = '"' + "f" * 32 + '"'
                elif kind == "short":
                    row["Body"] = io.BytesIO(row["Body"].read()[:-1])
                elif kind == "excess":
                    row["Body"] = io.BytesIO(row["Body"].read() + b"x")
                elif kind == "delete-marker":
                    row["DeleteMarker"] = True
                elif kind == "invalid-version":
                    row["VersionId"] = "invalid\nversion"
                elif kind == "missing-length":
                    del row["ContentLength"]
                elif kind == "bool-length":
                    row["ContentLength"] = True
                elif kind == "nonbinary":
                    row["Body"] = io.StringIO("not bytes")
                elif kind in ("reset", "timeout"):
                    read = row["Body"]

                    class Interrupted:
                        def read(self, size):
                            if read.tell() == 0:
                                return read.read(min(size, 5))
                            if kind == "timeout":
                                raise TimeoutError()
                            raise ConnectionResetError()

                        def close(self):
                            read.close()

                    row["Body"] = Interrupted()
                return row

            s3.get_object = get
            poll = slot.poll_once
            reading = BareReading(poll, phase) if case.endswith("unsealed") else poll
            with patch.object(slot, "poll_once", reading):
                outcome = agent.process_signal(snapshot, slot.poll_once(agent.slot))
            self.assertEqual(local.signal_path.read_bytes(), was_signal)
            self.assertEqual(gate.consumes(outcome, snapshot), consume, outcome)
            self.assertEqual(local.signal_consumed(snapshot), consume, outcome)
            self.assertEqual((_puts(s3, "claims"), len(promoted), _puts(s3, "receipts"),
                              len(list((Path(root) / "quarantine").glob("*.json")))),
                             (effect, effect, effect, quarantine), outcome)
            self.assertEqual(observe_calls, [])
            self.assertEqual(len(prepared), int(phase == 3 or effect == 1), outcome)
            # StageExecutor.discard is also used by successful promote;
            # assert specifically that a never-promoted preparation was removed.
            if phase == 3 and not effect:
                self.assertEqual(discarded, [True], outcome)
            s3.get_object = original
            next_poll = signaler.signal_once()
            self.assertEqual(next_poll["rearmed"], not consume, next_poll)
            self.assertEqual(local.local_signal()["operation_id"], snapshot["operation_id"])

    def test_initial_guarded_and_post_prepare_identical_verdicts(self):
        cases = (
            ("same-ready", True, 0, 1),
            ("different-ready", True, 0, 0),
            ("different-idle", True, 0, 0),
            ("different-suspended", True, 0, 0),
            ("different-invalid", True, 0, 0),
            ("same-invalid", True, 1, 0),
            ("same-idle", False, 0, 0),
            ("same-suspended", False, 0, 0),
            ("same-etag", False, 0, 0),
            ("different-unsealed", False, 0, 0),
            ("same-unsealed", False, 0, 0),
            ("different-short", False, 0, 0),
            ("different-excess", False, 0, 0),
            ("different-missing-length", False, 0, 0),
            ("different-bool-length", False, 0, 0),
            ("different-reset", False, 0, 0),
            ("different-timeout", False, 0, 0),
            ("different-nonbinary", False, 0, 0),
            ("different-delete-marker", False, 0, 0),
            ("invalid-version", False, 0, 0),
        )
        for phase in (1, 2, 3):
            for case, consume, quarantine, effect in cases:
                with self.subTest(phase=phase, case=case):
                    self._matrix_case(phase, case, consume=consume,
                                      quarantine=quarantine, effect=effect)

    def test_no_result_dictionary_can_be_a_terminal_proof(self):
        with tempfile.TemporaryDirectory() as root:
            s3 = FakeS3()
            agent, local, effects, _, snapshot = _start(root, s3, operation())
            result = agent.process_signal(snapshot, slot.poll_once(agent.slot))
            self.assertTrue(gate.consumes(result, snapshot))
            for state_name in ("done", "quarantined", "succeeded", "failed", "replaced", "invalid"):
                self.assertFalse(gate.consumes(dict(result, state=state_name,
                                                    quarantined=True, receipt={}), snapshot))
            for field, value in (("host_epoch", True), ("sequence", False),
                                 ("etag", None), ("sha256", ""), ("version_id", "other-version")):
                self.assertFalse(gate.consumes(result, dict(snapshot, **{field: value})))
            self.assertIsNone(slot.accredited_read(dict(slot.poll_once(agent.slot))))
            self.assertEqual(len(effects), 1)
            self.assertTrue(local.signal_consumed(snapshot))

    def test_signal_identity_does_not_replace_the_provisioned_host_epoch(self):
        with tempfile.TemporaryDirectory() as root:
            s3 = FakeS3()
            agent, local, effects, _, snapshot = _start(root, s3, operation(epoch=2))
            result = agent.process_signal(snapshot, slot.poll_once(agent.slot))
            self.assertEqual(result["state"], "quarantined", result)
            self.assertEqual((_puts(s3, "claims"), len(effects), _puts(s3, "receipts")), (0, 0, 0))
            self.assertTrue(local.signal_consumed(snapshot))

    def test_pending_entry_or_wrong_quarantine_triple_cannot_close_same_invalid(self):
        for case in ("pending-entry", "receipt-triple", "tampered-slot-triple", "fsync"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                s3 = FakeS3()
                agent, local, effects, _, snapshot = _start(root, s3, operation())
                if case == "pending-entry":
                    agent.process(delivery(s3))
                    self.assertEqual(len(effects), 1)
                elif case == "receipt-triple":
                    local.quarantine("receipt-error", version_id=snapshot["version_id"],
                                     sha256=snapshot["sha256"], at=NOW, object_class="receipt")
                    # A writer which claims success without creating the
                    # slot triple is insufficient even with a receipt twin.
                    local.quarantine = lambda *args, **kwargs: True
                elif case == "tampered-slot-triple":
                    local.quarantine("slot-error", version_id=snapshot["version_id"],
                                     sha256=snapshot["sha256"], at=NOW, object_class="slot")
                    path, = (Path(root) / "quarantine").glob("*.json")
                    row = envelope.json_object(path.read_bytes())
                    path.write_bytes(envelope.canonical(dict(row, object_class="receipt")))
                else:
                    local._fsync_dir = lambda target: (_ for _ in ()).throw(OSError("fixture"))
                s3.objects[slot.slot_key(HOST)][-1]["ChecksumSHA256"] = "bad-checksum"
                result = agent.process_signal(snapshot, slot.poll_once(agent.slot))
                self.assertFalse(local.signal_consumed(snapshot), result)
                self.assertFalse(gate.consumes(result, snapshot))
                count = int(case == "pending-entry")
                self.assertEqual((_puts(s3, "claims"), len(effects), _puts(s3, "receipts")),
                                 (count, count, count))


class EntryCompatibilityTests(unittest.TestCase):
    def test_v1_upgrade_only_from_full_accredited_matching_claim(self):
        for case in ("matching", "missing", "etag", "pin", "unrecalculated-digest"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as root:
                s3 = FakeS3()
                agent, local, effects, signaler, snapshot = _start(root, s3, operation())
                first = agent.process(delivery(s3))
                self.assertEqual(first["state"], "succeeded")
                mark = local.read_consumed(OP)
                self.assertEqual(mark["schema"], state.ENTRY_SCHEMA)
                self.assertEqual(mark["slot_etag"], snapshot["etag"])
                legacy = dict(mark, schema=state.ENTRY_SCHEMA_V1)
                del legacy["slot_etag"]
                path = Path(root) / "consumed" / (OP + ".json")
                path.write_bytes(envelope.canonical(legacy))
                claim_key = slot.claim_key(HOST, OP)
                if case == "missing":
                    del s3.objects[claim_key]
                if case in ("etag", "pin"):
                    stored = claim.ClaimStore(s3, HOST).read(OP)["row"]
                    if case == "etag":
                        stored["slot_etag"] = '"' + "9" * 32 + '"'
                    else:
                        stored["approval_sha256"] = "9" * 64
                    s3.put_raw(claim_key, envelope.canonical(stored))
                if case == "unrecalculated-digest":
                    wrapped = claim.ClaimStore(s3, HOST).read(OP)
                    # Keep the wrapper digest from the legitimate claim
                    # while changing a validated but non-binding field.
                    changed = dict(wrapped["row"], execution_deadline=NOW.isoformat())
                    agent.claims.read = lambda _: dict(wrapped, row=changed)
                before = _puts(s3, "claims"), _puts(s3, "receipts")
                result = agent.process_signal(snapshot, slot.poll_once(agent.slot))
                self.assertEqual((_puts(s3, "claims"), _puts(s3, "receipts")), before)
                self.assertEqual(len(effects), 1)
                self.assertEqual(local.signal_consumed(snapshot), case == "matching", result)
                if case == "matching":
                    self.assertEqual(result["state"], "done")
                    self.assertEqual(local.read_consumed(OP), mark)
                else:
                    self.assertEqual(result["reason"], "legacy-entry-unverified")
                    self.assertEqual(local.read_consumed(OP), legacy)
                    self.assertTrue(signaler.signal_once()["rearmed"])

    def test_receipt_object_version_does_not_replace_slot_pin_or_claim(self):
        for with_mark, with_claim in ((False, True), (True, False), (False, False)):
            with self.subTest(mark=with_mark, claim=with_claim), tempfile.TemporaryDirectory() as root:
                s3 = FakeS3()
                agent, local, effects, _, snapshot = _start(root, s3, operation())
                agent.process(delivery(s3))
                stored = agent.receipts.read(OP)
                self.assertNotEqual(stored["version_id"], snapshot["version_id"])
                if not with_mark:
                    (Path(root) / "consumed" / (OP + ".json")).unlink()
                if not with_claim:
                    del s3.objects[slot.claim_key(HOST, OP)]
                outcome = agent.process_signal(snapshot, slot.poll_once(agent.slot))
                self.assertEqual(local.signal_consumed(snapshot), with_mark or with_claim, outcome)
                self.assertEqual(len(effects), 1)
                self.assertEqual(_puts(s3, "claims"), 1)


def _posix_executor(root, s3, snapshot, pipe, pause):
    agent, _, _, _ = make_agent(s3, root)
    local = state.LocalState(root)
    agent.state = local
    if pause:
        real = local._fsync_dir

        def stop_at_acceptance(path):
            real(path)
            if (Path(root) / "signal-acceptance.json").exists():
                pipe.send("private-acceptance-synced")
                pipe.recv()
        local._fsync_dir = stop_at_acceptance
    row = agent.process_signal(snapshot, slot.poll_once(agent.slot))
    pipe.send((row["state"], local.signal_consumed(snapshot)))


@unittest.skipUnless(sys.platform.startswith("linux"), "multiprocess Linux flock/descriptor evidence")
class PosixGateTests(unittest.TestCase):
    def _spawn(self, target, *args):
        ctx = multiprocessing.get_context("fork")
        parent, child = ctx.Pipe()
        process = ctx.Process(target=target, args=(*args, child))
        process.start()
        child.close()
        self.addCleanup(parent.close)
        self.addCleanup(self._reap, process)
        return process, parent

    @staticmethod
    def _reap(process):
        if process.is_alive():
            process.kill()
        process.join(timeout=10)
        process.close()

    def _read(self, channel):
        self.assertTrue(channel.poll(10), "process barrier timed out")
        return channel.recv()

    def test_two_readers_writer_kill_between_private_and_public_confirmation(self):
        def execute(root, s3, snapshot, pause, channel):
            _posix_executor(root, s3, snapshot, channel, pause)

        with tempfile.TemporaryDirectory() as root:
            s3 = FakeS3()
            _, local, _, _, snapshot = _start(root, s3, operation(), real_state=True)
            signal_bytes = local.signal_path.read_bytes()
            s3.put_raw(slot.slot_key(HOST), envelope.canonical(operation(sequence=2)))
            writer, barrier = self._spawn(execute, root, s3, snapshot, True)
            self.assertEqual(self._read(barrier), "private-acceptance-synced")
            readers = [self._spawn(execute, root, s3, snapshot, False) for _ in range(2)]
            for reader, channel in readers:
                self.assertEqual(self._read(channel), ("busy", False))
                reader.join(timeout=10)
                self.assertEqual(reader.exitcode, 0)
            os.kill(writer.pid, signal.SIGKILL)
            writer.join(timeout=10)
            self.assertEqual(writer.exitcode, -signal.SIGKILL)
            self.assertFalse(state.LocalState(root).signal_consumed(snapshot))
            reopened, channel = self._spawn(execute, root, s3, snapshot, False)
            self.assertEqual(self._read(channel), ("replaced", True))
            reopened.join(timeout=10)
            self.assertEqual(reopened.exitcode, 0)
            self.assertEqual(local.signal_path.read_bytes(), signal_bytes)

    def test_effect_file_or_directory_fsync_each_phase_blocks_partial_records(self):
        sync = os.fsync
        for failing in ("record-file", "record-dir", "confirmation-file",
                        "confirmation-dir", "acceptance-file", "acceptance-dir"):
            with self.subTest(failing=failing), tempfile.TemporaryDirectory() as root:
                local = state.LocalState(root)
                record = Path(root) / "consumed" / ("effect-" + OP + ".json")
                confirmation = record.with_suffix(".confirmed.json")
                counters = {"dir": 0}

                def fsync(fd):
                    name = os.readlink(f"/proc/self/fd/{fd}")
                    if name == str(record) and failing == "record-file":
                        raise OSError("record-file")
                    if name.endswith(".confirmed.json.new") and failing == "confirmation-file":
                        raise OSError("confirmation-file")
                    if name == str(record.with_name("." + record.name + ".new")) and failing == "acceptance-file":
                        raise OSError("acceptance-file")
                    if name == str(record.parent):
                        counters["dir"] += 1
                        if ((failing == "record-dir" and counters["dir"] == 1)
                                or (failing == "confirmation-dir" and counters["dir"] == 2)
                                or (failing == "acceptance-dir" and counters["dir"] == 3)):
                            raise OSError(failing)
                    return sync(fd)

                with local.guard(), patch.object(os, "fsync", fsync):
                    with self.assertRaises(state.StateInvalid):
                        local.record_effect(OP, NOW.isoformat())
                self.assertTrue(record.exists())
                if failing in ("confirmation-dir", "acceptance-file", "acceptance-dir"):
                    self.assertTrue(confirmation.exists())

                def read_effect(path, channel):
                    try:
                        verdict = state.LocalState(path).effect_recorded(OP)
                    except state.StateInvalid:
                        verdict = "unknown"
                    channel.send(verdict)

                children = [self._spawn(read_effect, root) for _ in range(2)]
                for reader, channel in children:
                    # After the last rename there is a complete pair:
                    # a different process must recotejar and sync both
                    # descriptors to acquire it. Earlier failures leave
                    # no registered acceptance for the reader to sync.
                    self.assertEqual(self._read(channel), True if failing == "acceptance-dir" else "unknown")
                    reader.join(timeout=10)
                    self.assertEqual(reader.exitcode, 0)

    def test_signal_confirmation_fsync_failures_before_publication_stay_pending(self):
        real_fsync = os.fsync
        for phase in ("acceptance-file", "acceptance-dir", "confirmation-file"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as root:
                s3 = FakeS3()
                agent, local, effects, signaler, snapshot = _start(
                    root, s3, operation(), real_state=True)
                signal_raw = local.signal_path.read_bytes()
                get = s3.get_object

                def replaced(**kwargs):
                    row = get(**kwargs)
                    if kwargs["Key"] == slot.slot_key(HOST):
                        row["VersionId"] = "replacement"
                    return row

                def fsync(fd):
                    target = os.readlink(f"/proc/self/fd/{fd}")
                    if ((phase == "acceptance-file" and target.endswith(".signal-acceptance.json.new"))
                            or (phase == "acceptance-dir" and target == root)
                            or (phase == "confirmation-file" and target.endswith(".consumed-signal.json.new"))):
                        raise OSError("fixture-fsync")
                    return real_fsync(fd)

                s3.get_object = replaced
                with patch.object(os, "fsync", fsync):
                    row = agent.process_signal(snapshot, slot.poll_once(agent.slot))
                self.assertEqual(row["reason"], "signal-confirmation-unavailable")
                self.assertIsNone(state.LocalState(root).consumed_signal())
                self.assertEqual(local.signal_path.read_bytes(), signal_raw)
                self.assertEqual((len(effects), _puts(s3, "claims"), _puts(s3, "receipts")), (0, 0, 0))
                s3.get_object = get
                self.assertTrue(signaler.signal_once()["rearmed"])
