import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

import bab

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(ROOT / "scripts" / "bab.py")]


def valid_message(**changes):
    payload = {
        "schema": bab.MESSAGE_SCHEMA,
        "id": str(uuid.uuid4()),
        "type": "request",
        "sender": "A1",
        "recipient": "A2",
        "timestamp": "2026-12-10T00:00:00Z",
        "priority": "normal",
        "subject": "hello",
        "content": "world",
        "references": [],
        "correlation_id": "corr-1",
    }
    payload.update(changes)
    return payload


class ValidateMessageTest(unittest.TestCase):
    def test_valid_message(self):
        self.assertEqual(bab.validate_message(valid_message())["type"], "request")

    def test_missing_and_extra_fields(self):
        payload = valid_message()
        del payload["subject"]
        payload["extra"] = 1
        with self.assertRaisesRegex(ValueError, "fields mismatch"):
            bab.validate_message(payload)

    def test_uuid_and_type_rules(self):
        for bad in ("not-a-uuid", "A" * 36, 7):
            with self.subTest(bad), self.assertRaises(ValueError):
                bab.validate_message(valid_message(id=bad))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(type="unknown"))

    def test_recipient_rules(self):
        bab.validate_message(valid_message(type="broadcast", recipient="*"))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(type="broadcast", recipient="A2"))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(recipient="*"))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(recipient="A1"))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(recipient="X9"))

    def test_timestamp_priority_and_bounds(self):
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(timestamp="2026-12-10 00:00"))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(priority="critical"))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(subject=""))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(content="x" * (bab.MAX_CONTENT + 1)))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(references=["x"] * (bab.MAX_REFERENCES + 1)))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(references=[1]))
        with self.assertRaises(ValueError):
            bab.validate_message(valid_message(correlation_id=""))

    def test_secret_like_content_is_rejected(self):
        for content in (
            "password=hunter2",
            "AKIA" + "A" * 16,
            "ghp_" + "a" * 24,
            "-----BEGIN RSA PRIVATE KEY-----",
        ):
            with self.subTest(content), self.assertRaisesRegex(ValueError, "secret-like"):
                bab.validate_message(valid_message(content=content))


class WslPathTest(unittest.TestCase):
    def test_windows_drive_mapping(self):
        self.assertEqual(bab.wsl_path_from_windows("C:\\Users\\example"),
                         "/mnt/c/Users/example")
        self.assertEqual(bab.wsl_path_from_windows("d:/data/"), "/mnt/d/data")
        self.assertIsNone(bab.wsl_path_from_windows("relative/path"))
        self.assertIsNone(bab.wsl_path_from_windows(None))


class RootTest(unittest.TestCase):
    def test_root_must_be_outside_a_git_worktree(self):
        with tempfile.TemporaryDirectory() as temporary:
            worktree = Path(temporary) / "repo"
            (worktree / ".git").mkdir(parents=True)
            nested = worktree / "some" / "dir"
            nested.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "independent of git worktrees"):
                bab.validate_root(nested)
            self.assertEqual(bab.validate_root(nested, allow_worktree=True), nested)
            plain = Path(temporary) / "plain"
            self.assertEqual(bab.validate_root(plain), plain)


class BusTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "Bakata-Agent-Bus"
        bab.init_bus(self.root)

    def tearDown(self):
        self.temporary.cleanup()

    def send(self, sender="A1", recipient="A2", message_type="request", **changes):
        payload = {
            "sender": sender, "recipient": recipient, "message_type": message_type,
            "subject": changes.pop("subject", f"{sender} to {recipient}"),
            "content": changes.pop("content", "payload"),
        }
        payload.update(changes)
        return bab.send_message(self.root, **payload)


class InitTest(BusTestCase):
    def test_structure_and_idempotence(self):
        self.assertTrue((self.root / "PROTOCOL.json").is_file())
        self.assertTrue((self.root / "PROTOCOL.md").is_file())
        self.assertTrue((self.root / "broadcasts").is_dir())
        for agent in bab.AGENTS:
            self.assertTrue((self.root / "agents" / agent / "inbox").is_dir())
            self.assertTrue((self.root / "agents" / agent / "state.json").is_file())

        protocol = self.root / "PROTOCOL.json"
        original = protocol.read_bytes()
        protocol.write_bytes(original + b"\n")
        custom = protocol.read_bytes()
        readme = self.root / "README.md"
        self.assertTrue(readme.is_file())
        readme.write_text("custom readme\n", encoding="utf-8")
        result = bab.init_bus(self.root)
        self.assertEqual(protocol.read_bytes(), custom)
        self.assertEqual(readme.read_text(encoding="utf-8"), "custom readme\n")
        self.assertEqual(result["created"], [])

    def test_stale_temp_files_are_repaired(self):
        inbox = self.root / "agents" / "A1" / "inbox"
        old = inbox / ".tmp-old"
        fresh = inbox / ".tmp-fresh"
        old.write_text("partial", encoding="utf-8")
        fresh.write_text("partial", encoding="utf-8")
        stale = time.time() - 7200
        os.utime(old, (stale, stale))
        repaired = bab.init_bus(self.root)["repaired"]
        self.assertIn(str(old), repaired)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())


class SendInboxAckTest(BusTestCase):
    def test_direct_message_ack_and_ack_notification(self):
        message, path = self.send(subject="review", content="please review")
        self.assertTrue(path.is_file())
        inbox, invalid = bab.read_inbox(self.root, "A2")
        self.assertEqual([item["id"] for item in inbox], [message["id"]])
        self.assertEqual(invalid, [])
        self.assertEqual(bab.read_inbox(self.root, "A1")[0], [])

        first = bab.ack_message(self.root, "A2", message["id"], note="looked")
        self.assertEqual(first["status"], "acked")
        second = bab.ack_message(self.root, "A2", message["id"])
        self.assertEqual(second["status"], "already-acked")
        self.assertEqual(bab.read_inbox(self.root, "A2")[0], [])
        self.assertEqual(len(bab.read_inbox(self.root, "A2", include_acked=True)[0]), 1)

        notifications = bab.read_inbox(self.root, "A1")[0]
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0]["type"], "ack")
        self.assertEqual(notifications[0]["references"], [message["id"]])
        self.assertEqual(notifications[0]["correlation_id"], message["correlation_id"])

    def test_ack_requires_an_existing_message(self):
        with self.assertRaises(bab.MessageNotFound):
            bab.ack_message(self.root, "A2", str(uuid.uuid4()))

    def test_broadcast_reaches_every_agent_and_acks_individually(self):
        message, _path = self.send(sender="A3", recipient="*", message_type="broadcast")
        for agent in bab.AGENTS:
            inbox = bab.read_inbox(self.root, agent)[0]
            self.assertEqual([item["id"] for item in inbox if item["id"] == message["id"]],
                             [message["id"]])
        bab.ack_message(self.root, "A1", message["id"])
        self.assertEqual([item for item in bab.read_inbox(self.root, "A1")[0]
                          if item["id"] == message["id"]], [])
        self.assertTrue([item for item in bab.read_inbox(self.root, "A2")[0]
                         if item["id"] == message["id"]])

    def test_duplicate_message_id_is_never_overwritten(self):
        fixed = str(uuid.uuid4())
        _message, path = self.send(message_id=fixed)
        original = path.read_bytes()
        with self.assertRaises(FileExistsError):
            self.send(content="different", message_id=fixed)
        self.assertEqual(path.read_bytes(), original)

    def test_message_is_immutable_json(self):
        message, path = self.send()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), message)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600 if os.name != "nt" else path.stat().st_mode & 0o777)


class TriageTest(BusTestCase):
    def test_open_request_is_action_and_answered_request_is_resolved(self):
        request, _path = bab.send_message(self.root, "A3", "A1", "request", "needs work", "x")
        rows = bab.triage(bab.read_inbox(self.root, "A1")[0],
                          bab.response_references(self.root))
        self.assertEqual(rows[0]["category"], "action")
        bab.send_message(self.root, "A2", "A1", "response", "answer", "y",
                         references=[request["id"]])
        rows = bab.triage(bab.read_inbox(self.root, "A1")[0],
                          bab.response_references(self.root))
        categories = {row["id"]: row["category"] for row in rows}
        self.assertEqual(categories[request["id"]], "resolved")
        snapshot = bab.metrics(self.root)
        self.assertEqual(snapshot["dependencies"]["resolved"], 1)
        self.assertEqual(snapshot["dependencies"]["open"], 0)

    def test_ordering_by_category_then_priority(self):
        bab.send_message(self.root, "A2", "A1", "ack", "ack", "x", priority="urgent")
        bab.send_message(self.root, "A2", "A1", "ack", "second ack", "y", priority="low")
        bab.send_message(self.root, "A3", "A1", "request", "action", "z", priority="normal")
        bab.send_message(self.root, "A2", "A1", "response", "answer", "w", priority="high")
        rows = bab.triage(bab.read_inbox(self.root, "A1")[0],
                          bab.response_references(self.root))
        self.assertEqual([row["category"] for row in rows],
                         ["action", "resolved", "informational", "informational"])
        self.assertEqual([row["priority"] for row in rows[2:]], ["urgent", "low"])
        self.assertEqual(bab.triage_summary(rows),
                         {"action": 1, "resolved": 1, "informational": 2})


class AgentRegistryTest(BusTestCase):
    def test_defaults_and_extension_preserve_existing_state(self):
        self.assertEqual(bab.load_agents(self.root), bab.DEFAULT_AGENTS)
        a1_state = (self.root / "agents" / "A1" / "state.json").read_bytes()
        result = bab.add_agent(self.root, "A6", "Payments & Checkout")
        self.assertTrue(result["added"])
        self.assertIn("A6", bab.load_agents(self.root))
        self.assertTrue((self.root / "agents" / "A6" / "inbox").is_dir())
        self.assertTrue((self.root / "agents" / "A6" / "state.json").is_file())
        self.assertEqual((self.root / "agents" / "A1" / "state.json").read_bytes(), a1_state)
        self.assertEqual(bab.agent_names(self.root)["A6"], "Payments & Checkout")
        self.assertFalse(bab.add_agent(self.root, "A6")["added"])

    def test_board_metrics_and_aggregate_include_a6(self):
        bab.add_agent(self.root, "A6", "Payments & Checkout")
        message, _path = bab.send_message(self.root, "A6", "A1", "request", "checkout", "check")
        self.assertEqual([row["agent"] for row in bab.board(self.root)][-1], "A6")
        self.assertEqual(bab.metrics(self.root)["messages"]["total"], 1)
        aggregate = bab.aggregate(self.root)
        self.assertEqual(len(aggregate["agents"]), 6)
        self.assertIn("A6", [row["id"] for row in aggregate["agents"]])
        self.assertEqual(bab.read_inbox(self.root, "A1")[0][0]["id"], message["id"])

    def test_remove_requires_an_empty_history(self):
        bab.add_agent(self.root, "A6")
        bab.remove_agent(self.root, "A6")
        self.assertNotIn("A6", bab.load_agents(self.root))
        bab.add_agent(self.root, "A6")
        bab.send_message(self.root, "A1", "A6", "request", "hi", "there")
        with self.assertRaisesRegex(ValueError, "history"):
            bab.remove_agent(self.root, "A6")

    def test_legacy_bus_without_registry_keeps_five(self):
        (self.root / "agents.json").unlink()
        self.assertEqual(bab.load_agents(self.root), bab.DEFAULT_AGENTS)
        self.assertEqual([row["agent"] for row in bab.board(self.root)],
                         list(bab.DEFAULT_AGENTS))

    def test_invalid_registries_are_rejected(self):
        path = self.root / "agents.json"
        too_many = [f"A{index}" for index in range(1, 34)]
        for payload in (
            {"schema": bab.AGENTS_SCHEMA, "agents": []},
            {"schema": bab.AGENTS_SCHEMA, "agents": ["A1", "A1"]},
            {"schema": bab.AGENTS_SCHEMA, "agents": ["bad"]},
            {"schema": "wrong", "agents": ["A1"]},
            {"schema": bab.AGENTS_SCHEMA, "agents": too_many},
        ):
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.subTest(payload), self.assertRaises(ValueError):
                bab.load_agents(self.root)


class StateBoardTest(BusTestCase):
    def test_state_updates_and_board(self):
        state = bab.update_state(
            self.root, "A1", goal="ship BAB", task="tests", blockers=["CI pending"],
            checkpoint="step-1", worktree="C:/repo/agent1", responsibility="agent bus",
        )
        self.assertEqual(state["goal"], "ship BAB")
        self.assertEqual(state["blockers"], ["CI pending"])
        self.assertIsNotNone(state["last_activity"])
        self.send(sender="A2", recipient="A1")
        rows = {row["agent"]: row for row in bab.board(self.root)}
        self.assertEqual(rows["A1"]["unread"], 1)
        self.assertEqual(rows["A1"]["worktree"], "C:/repo/agent1")
        self.assertTrue(rows["A1"]["claimed"])
        self.assertFalse(rows["A2"]["claimed"])
        cleared = bab.update_state(self.root, "A1", clear_blockers=True)
        self.assertEqual(cleared["blockers"], [])

    def test_state_refuses_secret_like_content(self):
        with self.assertRaisesRegex(ValueError, "secret-like"):
            bab.update_state(self.root, "A1", goal="token=abcdef")


class ConcurrencyTest(BusTestCase):
    def test_five_agents_send_simultaneously_without_loss(self):
        recipients = ("A2", "A3", "A4", "A5", "A1")

        def send(index):
            sender = bab.AGENTS[index % 5]
            recipient = recipients[index % 5]
            return self.send(sender=sender, recipient=recipient,
                             subject=f"concurrent {index}")[0]["id"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            identifiers = list(pool.map(send, range(25)))
        self.assertEqual(len(set(identifiers)), 25)
        seen = set()
        for agent in bab.AGENTS:
            for message in bab.read_inbox(self.root, agent, include_acked=True)[0]:
                self.assertNotIn(message["id"], seen)
                seen.add(message["id"])
        self.assertEqual(len(seen), 25)

    def test_concurrent_ack_is_idempotent(self):
        message, _path = self.send()
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(
                lambda _index: bab.ack_message(self.root, "A2", message["id"]), range(5)))
        statuses = sorted(result["status"] for result in results)
        self.assertEqual(statuses, ["acked"] + ["already-acked"] * 4)
        ledger = bab.read_acks(self.root, "A2")
        self.assertEqual(list(ledger["acks"]), [message["id"]])
        notifications = [item for item in bab.read_inbox(self.root, "A1")[0]
                         if item["type"] == "ack"]
        self.assertEqual(len(notifications), 1)


class MetricsTest(BusTestCase):
    def test_b6_dependency_chain_resolves_without_a_human(self):
        correlation = "b6-correlation"
        requests = []
        for agent in ("A1", "A2"):
            message, _path = self.send(sender="A3", recipient=agent,
                                       correlation_id=correlation, subject=f"B6 {agent}")
            requests.append((agent, message))
        initial = bab.metrics(self.root)
        self.assertEqual(initial["dependencies"]["requests"], 2)
        self.assertEqual(initial["dependencies"]["open"], 2)
        for agent, request in requests:
            bab.ack_message(self.root, agent, request["id"])
            bab.send_message(
                self.root, sender=agent, recipient="A3", message_type="response",
                subject=f"B6 response {agent}", content="verified, activation=false",
                references=[request["id"]], correlation_id=correlation,
            )
        final = bab.metrics(self.root)
        self.assertEqual(final["dependencies"]["open"], 0)
        self.assertEqual(final["dependencies"]["acked_unanswered"], 0)
        self.assertEqual(final["dependencies"]["open_ids"], [])
        by_type = final["messages"]["by_type"]
        self.assertEqual((by_type["request"], by_type["response"], by_type["ack"]),
                         (2, 2, 2))
        self.assertEqual(final["messages"]["total"], 6)

    def test_acked_but_unanswered_request_is_visible(self):
        message, _path = self.send()
        bab.ack_message(self.root, "A2", message["id"])
        snapshot = bab.metrics(self.root)
        self.assertEqual(snapshot["dependencies"]["open"], 1)
        self.assertEqual(snapshot["dependencies"]["acked_unanswered"], 1)

    def test_broadcast_is_counted_once_across_mailboxes(self):
        self.send(sender="A3", recipient="*", message_type="broadcast")
        snapshot = bab.metrics(self.root)
        self.assertEqual(snapshot["messages"]["by_type"]["broadcast"], 1)
        self.assertEqual(snapshot["messages"]["total"], 1)
        self.assertEqual(snapshot["agents"][0]["unread"], 1)

    def test_blockers_and_handoffs_are_aggregated(self):
        bab.update_state(self.root, "A1", blockers=["waiting on CI"])
        self.send(sender="A2", recipient="A3", message_type="blocker", subject="blocked")
        self.send(sender="A2", recipient="A4", message_type="handoff", subject="take over")
        snapshot = bab.metrics(self.root)
        self.assertEqual(snapshot["blockers"], 1)
        self.assertEqual(snapshot["handoffs"], 1)
        self.assertEqual(snapshot["totals"]["blockers"], 1)

    def test_circular_dependencies_are_detected(self):
        first = valid_message(type="request", sender="A1", recipient="A2")
        second = valid_message(type="response", sender="A2", recipient="A1",
                               references=[first["id"]])
        first["references"] = [second["id"]]
        inbox = self.root / "agents" / "A2" / "inbox"
        for message in (first, second):
            bab.publish_json(inbox / bab.message_filename(message), message)
        snapshot = bab.metrics(self.root)
        self.assertEqual(len(snapshot["dependencies"]["cycles"]), 1)
        self.assertIn(first["id"], snapshot["dependencies"]["cycles"][0])

        chain_root = Path(self.temporary.name) / "chain"
        bab.init_bus(chain_root)
        origin, _ = bab.send_message(chain_root, "A1", "A2", "request", "origin", "x")
        bab.send_message(chain_root, "A2", "A3", "response", "reply", "y",
                         references=[origin["id"]])
        self.assertEqual(bab.metrics(chain_root)["dependencies"]["cycles"], [])

    def test_stale_state_is_detected(self):
        state = bab.update_state(self.root, "A1", goal="x")
        state["last_activity"] = "2020-01-01T00:00:00Z"
        bab.write_json_atomic(bab.state_path(self.root, "A1"), state)
        snapshot = bab.metrics(self.root, stale_seconds=60, now=time.time())
        self.assertEqual([row["agent"] for row in snapshot["stale"]["agents"]], ["A1"])
        self.assertGreater(snapshot["stale"]["agents"][0]["age_seconds"], 60)
        fresh = bab.metrics(self.root, stale_seconds=10 ** 12)
        self.assertEqual(fresh["stale"]["agents"], [])


class AggregateTest(BusTestCase):
    AGENT_KEYS = {
        "id", "registered", "active_session", "responsibility", "goal", "task",
        "blockers", "pending_messages", "checkpoint", "last_activity",
    }
    FIELDS = {"schema", "generated_at", "source_digest", "agents", "counts"}
    COUNT_KEYS = {"registered", "active", "blockers", "pending_messages"}

    def control_consumer(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra/ops-control"))
        import bab_aggregate
        return bab_aggregate

    def test_contract_matches_the_strict_control_consumer(self):
        bab.update_state(self.root, "A1", goal="goal", task="task", blockers=["b"],
                         worktree="C:/wt", responsibility="role")
        self.send(sender="A3", recipient="A2", subject="CANARY-SUBJECT",
                  content="CANARY-CONTENT")
        payload = bab.aggregate(self.root)
        self.assertEqual(set(payload), self.FIELDS)
        self.assertIs(type(payload["generated_at"]), int)
        self.assertRegex(payload["source_digest"], r"^[a-f0-9]{64}$")
        self.assertEqual(set(payload["counts"]), self.COUNT_KEYS)
        self.assertEqual(len(payload["agents"]), len(bab.load_agents(self.root)))
        for row in payload["agents"]:
            self.assertEqual(set(row), self.AGENT_KEYS)
        serialized = json.dumps(payload)
        self.assertNotIn("CANARY-SUBJECT", serialized)
        self.assertNotIn("CANARY-CONTENT", serialized)
        first = next(row for row in payload["agents"] if row["id"] == "A1")
        self.assertTrue(first["registered"])
        self.assertEqual(first["active_session"], "unknown")
        view = self.control_consumer().aggregate(payload)
        self.assertEqual(view["state"], "fresh")
        self.assertEqual(view["counts"]["registered"],
                         sum(1 for row in payload["agents"] if row["registered"]))

    def test_active_session_is_unknown_not_inactive(self):
        payload = bab.aggregate(
            self.root, active_sessions={"A1": {"session_id": "ses_x", "active": True}})
        rows = {row["id"]: row for row in payload["agents"]}
        self.assertTrue(rows["A1"]["active_session"])
        self.assertEqual(rows["A2"]["active_session"], "unknown")
        self.assertEqual(payload["counts"]["active"], 1)
        invalid = bab.aggregate(self.root, active_sessions={"A1": "bad"})
        self.assertEqual(next(row for row in invalid["agents"]
                              if row["id"] == "A1")["active_session"], "unknown")
        self.assertEqual(invalid["counts"]["active"], 0)

    def test_digest_is_stable_and_changes_with_bus_state(self):
        first = bab.aggregate(self.root)["source_digest"]
        self.assertEqual(first, bab.aggregate(self.root)["source_digest"])
        self.send()
        self.assertNotEqual(first, bab.aggregate(self.root)["source_digest"])

    def test_invalid_messages_stay_visible_in_metrics(self):
        (self.root / "agents" / "A1" / "inbox" / "broken.json").write_text(
            "{not-json", encoding="utf-8")
        self.assertGreaterEqual(bab.metrics(self.root)["messages"]["invalid"], 1)
        view = self.control_consumer().aggregate(bab.aggregate(self.root))
        self.assertEqual(view["state"], "fresh")

    def test_extended_adds_triage_indicators(self):
        bab.send_message(self.root, "A2", "A1", "ack", "info", "x")
        payload = bab.aggregate(self.root, extended=True)
        row = next(item for item in payload["agents"] if item["id"] == "A1")
        self.assertEqual(row["pending_triage"],
                         {"action": 0, "resolved": 0, "informational": 1})
        self.assertIn("pending_action", payload["counts"])
        self.assertEqual(payload["counts"]["pending_informational"], 1)

    def test_text_is_single_line_bounded_and_path_redacted(self):
        self.assertEqual(bab.sanitize_text("a\nb  c"), "a b c")
        self.assertEqual(bab.sanitize_text("see C:\\Users\\x\\secret and /mnt/c/y"),
                         "see <path> and <path>")
        self.assertIsNone(bab.sanitize_text(""))
        self.assertEqual(len(bab.sanitize_text("x" * 500)), 200)


class CliTest(BusTestCase):
    def cli(self, *args, timeout=60):
        return subprocess.run(
            [*CLI, *[str(arg) for arg in args]], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )

    def test_full_cli_lifecycle(self):
        sent = self.cli("send", "--root", self.root, "--from", "A1", "--to", "A2",
                        "--type", "request", "--subject", "CLI hello",
                        "--content", "please ack", "--priority", "high")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        message_id = sent.stdout.split()[1]

        inbox = self.cli("inbox", "--root", self.root, "--agent", "A2", "--json")
        self.assertEqual(inbox.returncode, 0, inbox.stderr)
        payload = json.loads(inbox.stdout)
        self.assertEqual([item["id"] for item in payload["messages"]], [message_id])

        ack = self.cli("ack", "--root", self.root, "--agent", "A2", message_id)
        self.assertEqual(ack.returncode, 0, ack.stderr)
        self.assertEqual(json.loads(ack.stdout)["status"], "acked")
        again = self.cli("ack", "--root", self.root, "--agent", "A2", message_id)
        self.assertEqual(json.loads(again.stdout)["status"], "already-acked")

        status = self.cli("status", "--root", self.root, "--agent", "A1",
                          "--goal", "goal", "--task", "task", "--blocker", "waiting",
                          "--worktree", "C:/repo/agent1", "--responsibility", "bus", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["blockers"], ["waiting"])
        read = self.cli("status", "--root", self.root, "--agent", "A1", "--json")
        self.assertEqual(json.loads(read.stdout)["goal"], "goal")

        board = self.cli("board", "--root", self.root, "--json")
        self.assertEqual(board.returncode, 0, board.stderr)
        rows = {row["agent"]: row for row in json.loads(board.stdout)["agents"]}
        self.assertEqual(rows["A2"]["unread"], 0)
        self.assertEqual(rows["A1"]["unread"], 1)  # ACK notification

        metrics = self.cli("metrics", "--root", self.root, "--json")
        self.assertEqual(metrics.returncode, 0, metrics.stderr)
        self.assertEqual(json.loads(metrics.stdout)["schema"], "bakata-agent-bus-metrics-v1")

        broadcast = self.cli("broadcast", "--root", self.root, "--from", "A3",
                             "--subject", "all hands", "--content", "sync")
        self.assertEqual(broadcast.returncode, 0, broadcast.stderr)
        for agent in bab.AGENTS:
            inbox = json.loads(self.cli("inbox", "--root", self.root, "--agent", agent,
                                       "--json").stdout)
            self.assertTrue([item for item in inbox["messages"]
                             if item["type"] == "broadcast"])

    def test_cli_rejects_an_unauthorized_agent(self):
        result = self.cli("send", "--root", self.root, "--from", "A1", "--to", "A9",
                          "--subject", "x", "--content", "y")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not in the authorized registry", result.stderr)

    def test_cli_agents_add_and_list(self):
        added = self.cli("agents", "--root", self.root, "add", "A6",
                         "--name", "Payments & Checkout")
        self.assertEqual(added.returncode, 0, added.stderr)
        listed = json.loads(self.cli("agents", "--root", self.root, "list").stdout)
        self.assertIn("A6", listed["agents"])
        self.assertEqual(listed["names"]["A6"], "Payments & Checkout")

    def test_inbox_triage_and_bulk_informational_ack(self):
        request, _path = bab.send_message(self.root, "A3", "A1", "request", "action needed", "x")
        bab.send_message(self.root, "A2", "A1", "ack", "informational", "y")
        triaged = json.loads(self.cli("inbox", "--root", self.root, "--agent", "A1",
                                     "--triage", "--json").stdout)
        self.assertEqual(triaged["summary"], {"action": 1, "resolved": 0, "informational": 1})
        self.assertEqual(triaged["messages"][0]["category"], "action")
        acked = json.loads(self.cli("ack", "--root", self.root, "--agent", "A1",
                                   "--informational").stdout)
        self.assertEqual(acked["count"], 1)
        remaining = json.loads(self.cli("inbox", "--root", self.root, "--agent", "A1",
                                       "--json").stdout)["messages"]
        self.assertEqual([message["id"] for message in remaining], [request["id"]])

    def test_wait_actionable_ignores_informational_messages(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "bus"
            bab.init_bus(root)
            bab.send_message(root, "A2", "A1", "ack", "ack only", "x")
            timed = self.cli("wait", "--root", root, "--agent", "A1", "--timeout", "0.3",
                             "--actionable", "--json", timeout=30)
            self.assertEqual(timed.returncode, 3)
            request, _path = bab.send_message(root, "A3", "A1", "request", "real work", "y")
            got = self.cli("wait", "--root", root, "--agent", "A1", "--timeout", "10",
                           "--actionable", "--json", timeout=30)
            self.assertEqual(got.returncode, 0)
            self.assertEqual([message["id"] for message in json.loads(got.stdout)["messages"]],
                             [request["id"]])

    def test_wait_times_out_with_exit_code_three(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "bus"
            self.cli("init", "--root", root)
            started = time.perf_counter()
            result = self.cli("wait", "--root", root, "--agent", "A5",
                              "--timeout", 0.3, "--json", timeout=30)
            elapsed = time.perf_counter() - started
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["messages"], [])
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertLess(elapsed, 15)

    def test_five_agent_processes_send_simultaneously(self):
        processes = []
        for index in range(5):
            sender = bab.AGENTS[index]
            recipient = bab.AGENTS[(index + 1) % 5]
            processes.append(subprocess.Popen(
                [*CLI, "send", "--root", str(self.root), "--from", sender,
                 "--to", recipient, "--subject", f"process {index}",
                 "--content", "concurrent"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ))
        for process in processes:
            _out, error = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, error)
        total = sum(len(bab.read_inbox(self.root, agent, include_acked=True)[0])
                    for agent in bab.AGENTS)
        self.assertGreaterEqual(total, 5)


class WorktreeIsolationTest(BusTestCase):
    def test_messages_survive_worktree_removal(self):
        worktree = Path(self.temporary.name) / "agent-worktree"
        worktree.mkdir()
        (worktree / "file.txt").write_text("agent", encoding="utf-8")
        message, _path = self.send()
        import shutil
        shutil.rmtree(worktree)
        self.assertFalse(worktree.exists())
        inbox = bab.read_inbox(self.root, "A2")[0]
        self.assertEqual([item["id"] for item in inbox], [message["id"]])


if __name__ == "__main__":
    unittest.main()
