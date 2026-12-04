#!/usr/bin/env python3
"""Offline canaries for BAO's OpenCode V1 adaptation and OMO model routing."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("bao_opencode_runtime.py")
SPEC = importlib.util.spec_from_file_location("bao_opencode_runtime", SCRIPT)
runtime = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(runtime)


def matches(pattern: str, value: str) -> bool:
    import re

    expression = "".join(
        ".*" if char == "*" else "." if char == "?" else re.escape(char)
        for char in pattern.replace("\\", "/").casefold()
    )
    return re.fullmatch(expression, value.replace("\\", "/").casefold()) is not None


def v2_decision(profile: dict, action: str, resource: str) -> str:
    result = "ask"
    for rule in profile["permissions"]:
        if matches(rule["action"], action) and matches(rule["resource"], resource):
            result = rule["effect"]
    return result


def v1_decision(profile: dict, action: str, resource: str) -> str:
    result = "allow"  # OpenCode V1's default; the translated '*' rule must deny it.
    for permission, rules in profile["permission"].items():
        if not matches(permission, action):
            continue
        if isinstance(rules, str):
            result = rules
            continue
        for pattern, effect in rules.items():
            if matches(pattern, resource):
                result = effect
    return result


class RuntimeConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = runtime.load_source()
        cls.config = runtime.build_opencode_config()
        cls.omo = runtime.build_omo_config()

    def test_thirteen_profiles_are_adapted_to_v1_fields(self):
        self.assertEqual(len(self.source), 13)
        self.assertEqual(set(self.config), {"$schema", "agent"})
        self.assertEqual(set(self.config["agent"]), set(self.source))
        self.assertNotIn("agents", self.config)
        for name, agent in self.config["agent"].items():
            self.assertEqual(agent["model"], "openai/gpt-6-luna", name)
            self.assertEqual(agent["variant"], "high", name)
            self.assertEqual(agent["reasoningEffort"], "high", name)
            self.assertIn("prompt", agent, name)
            self.assertIn("permission", agent, name)
            self.assertNotIn("system", agent, name)
            self.assertNotIn("permissions", agent, name)

    def test_v1_translation_preserves_each_permission_canary(self):
        resources = {
            "*",
            "AGENTS.md",
            "docs/synthetic.md",
            "wp-content/plugins/bakata-core/fake.php",
            "wp-content/themes/bakata/fake.php",
            ".env",
            "docs/.env.local",
            "docs/synthetic.pem",
            "docs/synthetic.key",
            "docs/auth.json",
            "docs/credentials-fixture",
            "docs/secrets-fixture",
            "docs/wp-config.php",
            "docs/synthetic.sql",
            "docs/synthetic.sql.gz",
            "wp-content/uploads/synthetic.txt",
            "qa/reports/synthetic.json",
            "docs/qa/reports/synthetic.json",
            ".git/config",
            "qa/synthetic-fixture.txt",
            "outside/synthetic.txt",
            "unlisted-agent",
            "bakata-qa",
        }
        actions = {
            "read",
            "edit",
            "write",
            "apply_patch",
            "glob",
            "grep",
            "list",
            "bash",
            "task",
            "skill",
            "lsp",
            "webfetch",
            "websearch",
            "mcp-google-drive_list_files",
            "call_omo_agent",
            "teammate",
            "team_create",
            "team_task_create",
            "team_send_message",
            "background_cancel",
            "external_directory",
        }
        for name, source in self.source.items():
            target = self.config["agent"][name]
            for action in actions:
                source_action = {"bash": "shell", "task": "subagent"}.get(action, action)
                for resource in resources:
                    self.assertEqual(
                        v1_decision(target, action, resource),
                        v2_decision(source, source_action, resource),
                        f"{name}: {action} {resource}",
                    )

    def test_no_shell_external_mcp_or_omo_tool_grants(self):
        for name, agent in self.config["agent"].items():
            for action in (
                "bash",
                "external_directory",
                "mcp-google-drive_list_files",
                "call_omo_agent",
                "teammate",
                "team_create",
                "team_task_create",
                "team_send_message",
            ):
                self.assertEqual(v1_decision(agent, action, "*"), "deny", name)
        director = self.config["agent"]["bakata-director"]
        for specialist in runtime.load_source():
            if specialist == "bakata-director":
                continue
            self.assertEqual(v1_decision(director, "task", specialist), "allow")
        self.assertEqual(v1_decision(director, "task", "unlisted-agent"), "deny")
        self.assertEqual(v1_decision(director, "task", "bakata-director"), "deny")
        for name in runtime.load_source():
            if name != "bakata-director":
                self.assertEqual(
                    v1_decision(self.config["agent"][name], "task", "bakata-qa"),
                    "deny",
                    name,
                )

    def test_secret_customer_and_qa_report_paths_remain_denied(self):
        canaries = (
            ".env",
            ".env.local",
            "docs/synthetic.pem",
            "wp-content/plugins/bakata-core/auth.json",
            "wp-content/plugins/bakata-core/credentials-fixture",
            "docs/secrets-fixture.json",
            "wp-config.php",
            "backup.sql.gz",
            "wp-content/uploads/synthetic.txt",
            "qa/reports/synthetic.json",
            "docs/qa/reports/synthetic.json",
            ".git/config",
        )
        for name, agent in self.config["agent"].items():
            for resource in canaries:
                for action in ("read", "edit"):
                    self.assertEqual(v1_decision(agent, action, resource), "deny")

    def test_root_and_unlisted_tool_access_are_denied_but_allowlisted_files_work(self):
        for name, agent in self.config["agent"].items():
            for root in ("", ".", ".."):
                self.assertEqual(v1_decision(agent, "read", root), "deny", name)
                self.assertEqual(v1_decision(agent, "edit", root), "deny", name)
            for action in (
                "glob",
                "grep",
                "list",
                "skill",
                "lsp",
                "write",
                "apply_patch",
                "webfetch",
                "websearch",
                "mcp-google-drive_list_files",
                "call_omo_agent",
                "teammate",
                "team_create",
                "team_task_create",
                "team_send_message",
                "background_cancel",
            ):
                self.assertEqual(v1_decision(agent, action, "*"), "deny", name)
            self.assertEqual(
                v1_decision(agent, "read", ".github/workflows/ci.yml"),
                "allow",
                name,
            )
            self.assertEqual(v1_decision(agent, "read", "docs/README.md"), "allow", name)

    def test_scoped_changes_still_ask_and_other_edits_deny(self):
        backend = self.config["agent"]["bakata-backend"]
        frontend = self.config["agent"]["bakata-frontend"]
        self.assertEqual(
            v1_decision(backend, "edit", "wp-content/plugins/bakata-core/src/fake.php"),
            "ask",
        )
        self.assertEqual(v1_decision(backend, "edit", "wp-content/themes/bakata/fake.php"), "deny")
        self.assertEqual(
            v1_decision(frontend, "edit", "wp-content/themes/bakata/fake.php"),
            "ask",
        )
        self.assertEqual(
            v1_decision(frontend, "edit", "wp-content/plugins/bakata-core/fake.php"),
            "deny",
        )
        self.assertEqual(
            v1_decision(self.config["agent"]["bakata-qa"], "edit", "qa/synthetic.txt"),
            "deny",
        )

    def test_omo_agent_and_category_routes_are_single_model_high_only(self):
        profile = self.omo["profiles"][runtime.OMO_PROFILE]
        plugin = profile["[opencode]"]
        self.assertFalse(plugin["model_fallback"])
        self.assertEqual(
            set(self.omo["_migrations"]), set(runtime.OMO_MIGRATION_MARKERS)
        )
        self.assertEqual(set(profile["agents"]), set(runtime.OMO_AGENTS))
        self.assertEqual(set(profile["categories"]), set(runtime.OMO_CATEGORIES))
        for name, route in profile["agents"].items():
            self.assertEqual(route["model"], "openai/gpt-6-luna", name)
            self.assertEqual(route["variant"], "high", name)
            self.assertEqual(len(route["models"]), 1, name)
            self.assertEqual(
                route["models"][0]["model"], "openai/gpt-6-luna:high", name
            )
            self.assertEqual(route["models"][0]["reasoning"], "high", name)
            self.assertNotIn("fallback_models", route, name)
        for name, route in profile["categories"].items():
            self.assertEqual(route["model"], "openai/gpt-6-luna", name)
            self.assertEqual(route["variant"], "high", name)
            self.assertEqual(
                route["models"],
                [{"model": "openai/gpt-6-luna", "reasoning": "high"}],
                name,
            )
            self.assertNotIn("fallback_models", route)

    def test_omo_background_worker_concurrency_is_two(self):
        profile = self.omo["profiles"][runtime.OMO_PROFILE]
        plugin = profile["[opencode]"]
        background = plugin["background_task"]
        self.assertEqual(background["defaultConcurrency"], 2)
        self.assertEqual(background["providerConcurrency"], {"openai": 2})
        self.assertEqual(
            background["modelConcurrency"], {"openai/gpt-6-luna": 2}
        )
        self.assertEqual(background["maxLiveDescendantsPerRoot"], 12)
        self.assertEqual(background["maxDepth"], 1)
        self.assertFalse(plugin["team_mode"]["enabled"])

    def test_bakata_director_is_primary_but_default_agent_is_unchanged(self):
        self.assertEqual(self.config["agent"]["bakata-director"]["mode"], "primary")
        self.assertNotIn("default_agent", self.config)
        self.assertNotIn("default_run_agent", self.omo)
        prompt = self.config["agent"]["bakata-director"]["prompt"]
        self.assertIn("una sola sesión raíz de director", prompt)
        self.assertIn("dos especialistas activos", prompt)
        self.assertIn("tres agentes en total", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
