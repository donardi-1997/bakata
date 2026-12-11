import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import bab
import dev_supervisor


def response(payload, returncode=0):
    return {"returncode": returncode, "stdout": json.dumps(payload), "stderr": ""}


class FakeCli:
    def __init__(self, sessions, active=None, prompt=None):
        self.sessions = sessions
        self.active = active or {}
        self.prompt = prompt
        self.calls = []

    def __call__(self, command, timeout=0):
        joined = " ".join(str(part) for part in command)
        self.calls.append(joined)
        if "session list" in joined:
            return response(self.sessions)
        if "session/active" in joined:
            return response({"data": self.active})
        if "api get /api/session/" in joined:
            return response({"data": {
                "model": {"providerID": "opencode", "id": "subq-savant-1.4-free"},
                "outcome": "succeeded",
                "location": {"directory": "C:/wt"},
            }})
        if "/prompt" in joined:
            if isinstance(self.prompt, Exception):
                raise self.prompt
            if callable(self.prompt):
                return self.prompt(command)
            if self.prompt is not None:
                return self.prompt
            return response({"data": {"id": "prompt"}})
        return {"returncode": 1, "stdout": "", "stderr": "unexpected: " + joined}


class SupervisorCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "supervisor"
        self.bus = self.base / "bus"
        bab.init_bus(self.bus)
        self.worktree = self.base / "worktree-a1"
        self.worktree.mkdir()
        self.session_id = "ses_testA1"
        self.sessions = [{
            "id": self.session_id, "title": "Agente 1 - Control",
            "directory": str(self.worktree), "updated": 1, "created": 1,
        }]

    def tearDown(self):
        self.temporary.cleanup()

    def register(self, consent=True, agent="A1"):
        return dev_supervisor.register(
            self.root, agent, self.session_id, self.worktree,
            consent=consent, title="Agente 1 - Control",
        )

    def write_config(self, **values):
        config = dict(dev_supervisor.DEFAULT_CONFIG)
        config.update(values)
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")


class CliDiscoveryTest(unittest.TestCase):
    def test_prefers_env_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            cli = Path(temporary) / "opencode-cli.exe"
            cli.write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {"OPENCODE_CLI": str(cli)}):
                self.assertEqual(dev_supervisor.find_cli(), str(cli))

    @unittest.skipUnless(os.name == "nt", "Windows APPDATA discovery")
    def test_globs_appdata_when_not_on_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            cli = Path(temporary) / "ai.opencode.desktop" / "cli" / "2.4.5-x64" / "opencode-cli.exe"
            cli.parent.mkdir(parents=True)
            cli.write_text("", encoding="utf-8")
            environment = {"APPDATA": temporary, "OPENCODE_CLI": ""}
            with mock.patch.dict(os.environ, environment, clear=False), \
                    mock.patch.object(dev_supervisor.shutil, "which", return_value=None):
                self.assertEqual(dev_supervisor.find_cli(), str(cli))

    def test_default_runner_uses_the_process_cwd(self):
        with mock.patch.object(dev_supervisor.common, "run_capture",
                               return_value={"returncode": 0, "stdout": "[]", "stderr": ""}) as capture:
            runner = dev_supervisor._runner(None)
            runner(["cmd"], timeout=5)
        capture.assert_called_once_with(["cmd"], timeout=5, cwd=Path.cwd())


class SessionParsingTest(unittest.TestCase):
    def test_invalid_session_rows_are_dropped(self):
        payload = [
            {"id": "ses_good1", "directory": "C:/x", "title": "ok"},
            {"id": "bad", "directory": "C:/x"},
            {"id": "ses_nodir"},
            "not-a-row",
        ]
        runner = FakeCli(payload)
        rows = dev_supervisor.discover_sessions("opencode", runner)
        self.assertEqual([row["id"] for row in rows], ["ses_good1"])

    def test_unexpected_payload_is_rejected(self):
        runner = FakeCli({"not": "a list"})
        with self.assertRaises(ValueError):
            dev_supervisor.discover_sessions("opencode", runner)


class VerificationTest(SupervisorCase):
    def test_verify_entry_reports_every_problem(self):
        entry = {"session_id": "ses_missing", "worktree": "C:/other",
                 "consent": False, "enabled": False}
        reasons = dev_supervisor.verify_entry(entry, self.sessions)
        self.assertIn("session not found in the official session list", reasons)
        self.assertIn("no recorded consent", reasons)
        self.assertIn("disabled by the operator", reasons)

    def test_verify_entry_detects_worktree_mismatch(self):
        self.register()
        entry = dev_supervisor.load_registry(self.root)["sessions"][self.session_id]
        entry["worktree"] = str(self.base / "other")
        reasons = dev_supervisor.verify_entry(entry, self.sessions)
        self.assertIn("worktree does not match the session directory", reasons)

    def test_register_validates_ids_and_worktree(self):
        with self.assertRaises(ValueError):
            dev_supervisor.register(self.root, "A1", "bad-id", self.worktree)
        with self.assertRaises(ValueError):
            dev_supervisor.register(self.root, "A1", self.session_id, self.base / "absent")


class ConfigurableAgentTest(SupervisorCase):
    def test_a6_can_register_when_authorized(self):
        bab.add_agent(self.bus, "A6", "Payments & Checkout")
        entry = dev_supervisor.register(self.root, "A6", "ses_testA6", self.worktree,
                                       consent=True, bus_root=self.bus)
        self.assertEqual(entry["agent"], "A6")
        self.assertEqual(entry["session_id"], "ses_testA6")

    def test_unregistered_agent_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "authorized registry"):
            dev_supervisor.register(self.root, "A6", "ses_testA6", self.worktree,
                                    consent=True, bus_root=self.bus)


class GuardTest(SupervisorCase):
    def test_evaluate_applies_all_guards(self):
        self.register()
        runner = FakeCli(self.sessions, active={self.session_id: {"type": "idle"}})
        bab.send_message(self.bus, "A3", "A1", "request", "dependency", "please check")
        snapshot = dev_supervisor.evaluate(self.root, self.bus, "opencode", runner)
        self.assertTrue(snapshot["rows"][0]["eligible"])
        self.assertEqual(snapshot["rows"][0]["pending"], 1)

        busy = FakeCli(self.sessions, active={self.session_id: {"type": "running"}})
        self.assertIn("session is running",
                      dev_supervisor.evaluate(self.root, self.bus, "opencode", busy)["rows"][0]["reasons"])

        (self.root / "STOP").write_text("stop", encoding="utf-8")
        self.assertIn("global STOP is set",
                      dev_supervisor.evaluate(self.root, self.bus, "opencode", runner)["rows"][0]["reasons"])
        (self.root / "STOP").unlink()

        pending_ids = snapshot["rows"][0]["pending_ids"]
        state = dev_supervisor.load_state(self.root)
        state["sessions"][self.session_id] = {"last_pending_ids": pending_ids,
                                             "next_allowed_at": time.time() + 600}
        dev_supervisor.save_state(self.root, state)
        reasons = dev_supervisor.evaluate(self.root, self.bus, "opencode", runner)["rows"][0]["reasons"]
        self.assertTrue(any(reason.startswith("cooldown") for reason in reasons))
        self.assertIn("same pending set was already reactivated", reasons)

    def test_budget_exhaustion_blocks_reactivation(self):
        self.register()
        self.write_config(reactivation_budget=0)
        bab.send_message(self.bus, "A3", "A1", "request", "dependency", "check")
        runner = FakeCli(self.sessions, active={})
        reasons = dev_supervisor.evaluate(self.root, self.bus, "opencode", runner)["rows"][0]["reasons"]
        self.assertIn("reactivation budget exhausted", reasons)

    def test_no_consent_blocks(self):
        self.register(consent=False)
        runner = FakeCli(self.sessions, active={})
        reasons = dev_supervisor.evaluate(self.root, self.bus, "opencode", runner)["rows"][0]["reasons"]
        self.assertIn("no recorded consent", reasons)

    def test_model_guard_blocks_unlisted_models(self):
        self.register()
        self.write_config(allowed_models=["other/model"])
        bab.send_message(self.bus, "A3", "A1", "request", "dependency", "check")
        row = dev_supervisor.evaluate(
            self.root, self.bus, "opencode", FakeCli(self.sessions, active={}))["rows"][0]
        self.assertFalse(row["eligible"])
        self.assertTrue(any(reason.startswith("model not authorized") for reason in row["reasons"]))

    def test_model_guard_allows_the_authorized_free_model(self):
        self.register()
        self.write_config(allowed_models=["opencode/subq-savant-1.4-free"])
        bab.send_message(self.bus, "A3", "A1", "request", "dependency", "check")
        row = dev_supervisor.evaluate(
            self.root, self.bus, "opencode", FakeCli(self.sessions, active={}))["rows"][0]
        self.assertTrue(row["eligible"], row["reasons"])
        self.assertEqual(row["model"], "opencode/subq-savant-1.4-free")

    def test_per_agent_reactivation_limit_blocks(self):
        self.register()
        bab.send_message(self.bus, "A3", "A1", "request", "dependency", "check")
        state = dev_supervisor.load_state(self.root)
        state["sessions"][self.session_id] = {"agent": "A1", "reactivations": 2}
        dev_supervisor.save_state(self.root, state)
        row = dev_supervisor.evaluate(
            self.root, self.bus, "opencode", FakeCli(self.sessions, active={}))["rows"][0]
        self.assertIn("per-agent reactivation limit reached", row["reasons"])

    def test_no_pending_messages_blocks_reactivation(self):
        self.register()
        runner = FakeCli(self.sessions, active={})
        row = dev_supervisor.evaluate(self.root, self.bus, "opencode", runner)["rows"][0]
        self.assertFalse(row["eligible"])
        self.assertIn("no pending messages", row["reasons"])


class PromptTest(SupervisorCase):
    def test_prompt_id_is_deterministic_and_scoped(self):
        first = dev_supervisor.prompt_id("ses_a", ["m2", "m1"])
        self.assertTrue(first.startswith("msg_"))
        self.assertEqual(first, dev_supervisor.prompt_id("ses_a", ["m1", "m2"]))
        self.assertNotEqual(first, dev_supervisor.prompt_id("ses_b", ["m1", "m2"]))
        self.assertNotEqual(first, dev_supervisor.prompt_id("ses_a", ["m1"]))

    def test_fixed_instruction_never_contains_message_content(self):
        instruction = dev_supervisor.FIXED_INSTRUCTION.format(agent="A1", bus_root="C:/bus")
        self.assertIn("bab.py inbox --agent A1", instruction)
        self.assertIn("No ejecutes comandos", instruction)
        self.assertNotIn("dependency subject", instruction)


class ReactivationTest(SupervisorCase):
    def row(self):
        self.register()
        message, _ = bab.send_message(self.bus, "A3", "A1", "request", "dependency", "check")
        return {"session_id": self.session_id, "agent": "A1",
                "pending_ids": [message["id"]]}

    def test_success_records_state_and_uses_the_fixed_prompt(self):
        row = self.row()
        runner = FakeCli(self.sessions, prompt=response({"data": {"id": "prompt"}}))
        result = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, runner)
        self.assertEqual(result["status"], "reactivated")
        prompt_call = next(call for call in runner.calls if "/prompt" in call)
        payload = json.loads(prompt_call.split("--data ", 1)[1])
        self.assertEqual(payload["text"],
                         dev_supervisor.FIXED_INSTRUCTION.format(agent="A1", bus_root=self.bus))
        self.assertEqual(payload["id"], dev_supervisor.prompt_id(self.session_id, row["pending_ids"]))
        state = dev_supervisor.load_state(self.root)
        self.assertEqual(state["sessions"][self.session_id]["last_pending_ids"], row["pending_ids"])
        self.assertEqual(state["budget"]["used"], 1)
        again = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, runner)
        self.assertEqual(again["status"], "cooldown")

    def test_resume_timeout_is_forwarded_to_the_api_call(self):
        row = self.row()
        self.write_config(resume_timeout_seconds=7)
        seen = []

        def runner(command, timeout=0):
            seen.append(timeout)
            return response({"data": {"id": "prompt"}})

        result = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, runner)
        self.assertEqual(result["status"], "reactivated")
        self.assertEqual(seen, [7])

    def test_failure_applies_exponential_backoff(self):
        row = self.row()
        runner = FakeCli(self.sessions, prompt=RuntimeError("api down"))
        first = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, runner, now=1000)
        self.assertEqual(first["status"], "failed")
        self.assertEqual(first["backoff_seconds"], 60)
        state = dev_supervisor.load_state(self.root)
        state["sessions"][self.session_id]["next_allowed_at"] = 0
        dev_supervisor.save_state(self.root, state)
        second = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, runner, now=1000)
        self.assertEqual(second["backoff_seconds"], 120)

    def test_lock_is_respected(self):
        row = self.row()
        with mock.patch.object(dev_supervisor.bab, "file_lock", side_effect=TimeoutError("busy")):
            result = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, FakeCli(self.sessions))
        self.assertEqual(result["status"], "locked")

    def test_stop_file_prevents_reactivation(self):
        row = self.row()
        dev_supervisor.stop(self.root)
        result = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, FakeCli(self.sessions))
        self.assertEqual(result["status"], "stopped")

    def test_reactivate_refuses_when_the_agent_budget_is_exhausted(self):
        row = self.row()
        state = dev_supervisor.load_state(self.root)
        state["sessions"][self.session_id] = {"agent": "A1", "reactivations": 2}
        dev_supervisor.save_state(self.root, state)
        result = dev_supervisor.reactivate(self.root, self.bus, "opencode", row, FakeCli(self.sessions))
        self.assertEqual(result["status"], "agent-budget-exhausted")


class CycleTest(SupervisorCase):
    def test_dry_run_never_sends_a_prompt(self):
        self.register()
        bab.send_message(self.bus, "A3", "A1", "request", "dependency", "check")
        runner = FakeCli(self.sessions, active={})
        cycle = dev_supervisor.run_cycle(self.root, self.bus, "opencode", runner, apply=False)
        self.assertTrue(cycle["dry_run"])
        self.assertEqual(cycle["actions"][0]["status"], "would-reactivate")
        self.assertFalse(any("/prompt" in call for call in runner.calls))

    def test_real_dependency_resolves_through_simulated_reactivation(self):
        self.register()
        request, _ = bab.send_message(self.bus, "A3", "A1", "request",
                                      "B6 dependency", "verify and answer")

        def simulate(command):
            message = next(row for row in bab.read_inbox(self.bus, "A1")[0]
                           if row["id"] == request["id"])
            bab.ack_message(self.bus, "A1", message["id"])
            bab.send_message(self.bus, "A1", "A3", "response", "B6 done",
                             "verified", references=[message["id"]],
                             correlation_id=message["correlation_id"])
            return response({"data": {"id": "prompt"}})

        runner = FakeCli(self.sessions, active={}, prompt=simulate)
        cycle = dev_supervisor.run_cycle(self.root, self.bus, "opencode", runner, apply=True)
        self.assertEqual(cycle["actions"][0]["status"], "reactivated")
        metrics = bab.metrics(self.bus)
        self.assertEqual(metrics["dependencies"]["open"], 0)
        self.assertEqual(metrics["messages"]["by_type"]["response"], 1)
        second = dev_supervisor.run_cycle(self.root, self.bus, "opencode", runner, apply=True)
        self.assertEqual(second["eligible"], 0)


class StopTest(unittest.TestCase):
    def test_stop_and_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertTrue(dev_supervisor.stop(root)["stopped"])
            self.assertTrue((root / "STOP").exists())
            self.assertFalse(dev_supervisor.stop(root, enabled=False)["stopped"])
            self.assertFalse((root / "STOP").exists())


if __name__ == "__main__":
    unittest.main()
