#!/usr/bin/env python3
"""Static, non-activating permission checks for the BAO-04 V2 candidate."""
from __future__ import annotations

import fnmatch
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "docs" / "governance" / "opencode" / "agents.v2.json"
EXPECTED_SPECIALISTS = {
    "bakata-cto", "bakata-backend", "bakata-frontend", "bakata-qa",
    "bakata-devops", "bakata-cio", "bakata-cfo", "bakata-coo",
    "bakata-cmo", "bakata-creativo", "bakata-legal", "bakata-cx",
}
V2_AGENT_FIELDS = {
    "description", "model", "request", "system", "mode", "hidden",
    "color", "steps", "disabled", "permissions",
}
READ_ALLOWLIST = {
    "AGENTS.md", "README.md", "docs/**", "wp-content/themes/bakata/**",
    "wp-content/plugins/bakata-core/**", "qa/**", "scripts/**", "infra/**",
    ".github/workflows/**", "compose.yaml", "brand/**",
}
DEV_EDIT_ASKS = {
    "bakata-backend": {"wp-content/plugins/bakata-core/**", "qa/**"},
    "bakata-frontend": {"wp-content/themes/bakata/**", "qa/**"},
}


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def normalized(value: str) -> str:
    return value.replace("\\", "/").lower()


def effective(profile: dict, action: str, resource: str) -> str:
    """V2 ordered-rule evaluator for the simple wildcard patterns used in this file."""
    action, resource = normalized(action), normalized(resource)
    result = "ask"  # V2 asks when no explicit rule matches.
    for rule in profile.get("permissions", []):
        if fnmatch.fnmatchcase(action, normalized(rule["action"])) and fnmatch.fnmatchcase(
            resource, normalized(rule["resource"])
        ):
            result = rule["effect"]  # Official semantics: last matching rule wins.
    return result


def schema_errors(config: dict) -> list[str]:
    """Check the V2 agent/rule schema subset against the published config schema."""
    errors: list[str] = []
    if config.get("$schema") != "https://opencode.ai/config.json":
        errors.append("wrong $schema")
    if set(config) != {"$schema", "agents"}:
        errors.append("unexpected root field")
    agents = config.get("agents")
    if not isinstance(agents, dict):
        return errors + ["agents must be an object"]
    for name, profile in agents.items():
        if not isinstance(profile, dict):
            errors.append(f"{name}: profile must be an object")
            continue
        if set(profile) - V2_AGENT_FIELDS:
            errors.append(f"{name}: unsupported agent fields {sorted(set(profile)-V2_AGENT_FIELDS)}")
        if not isinstance(profile.get("description"), str) or not profile["description"]:
            errors.append(f"{name}: missing description")
        if profile.get("mode") not in {"primary", "subagent", "all"}:
            errors.append(f"{name}: invalid mode")
        steps = profile.get("steps")
        if not isinstance(steps, int) or isinstance(steps, bool) or steps < 1:
            errors.append(f"{name}: steps must be a positive integer")
        if not isinstance(profile.get("system"), str):
            errors.append(f"{name}: system must be a string")
        rules = profile.get("permissions")
        if not isinstance(rules, list) or not rules:
            errors.append(f"{name}: permissions must be a non-empty array")
            continue
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict) or set(rule) != {"action", "resource", "effect"}:
                errors.append(f"{name}: malformed permission rule {index}")
                continue
            if not all(isinstance(rule[key], str) for key in ("action", "resource", "effect")):
                errors.append(f"{name}: permission fields must be strings")
            if rule["effect"] not in {"allow", "deny", "ask"}:
                errors.append(f"{name}: invalid permission effect")
    return errors


class AgentProfileStaticChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = load_config()
        cls.agents = cls.config["agents"]

    def test_v2_schema_subset_and_version_boundary(self):
        self.assertEqual(schema_errors(self.config), [])
        self.assertNotIn("agent", self.config)  # V1's singular field is not this V2 file.
        self.assertTrue(all("permissions" in profile for profile in self.agents.values()))

    def test_exact_13_roles_and_single_director(self):
        self.assertEqual(len(self.agents), 13)
        self.assertEqual(set(self.agents), EXPECTED_SPECIALISTS | {"bakata-director"})
        self.assertEqual(self.agents["bakata-director"]["mode"], "primary")
        self.assertTrue(all(
            self.agents[name]["mode"] == "subagent" for name in EXPECTED_SPECIALISTS
        ))
        self.assertTrue(all(1 <= profile["steps"] <= 24 for profile in self.agents.values()))

    def test_inactive_profiles_do_not_pin_or_override_model(self):
        # Model selection is a separate operator-reviewed gate. Do not revive
        # the retired model-specific pin or silently select a fallback.
        for name, profile in self.agents.items():
            self.assertNotIn("model", profile, name)
            self.assertNotIn("request", profile, name)

    def test_default_deny_and_no_broad_or_external_allow(self):
        for name, profile in self.agents.items():
            self.assertEqual(
                profile["permissions"][0],
                {"action": "*", "resource": "*", "effect": "deny"},
                name,
            )
            for rule in profile["permissions"]:
                if rule["effect"] != "allow":
                    continue
                self.assertNotEqual(rule["action"], "*", name)
                self.assertNotEqual(rule["resource"], "*", name)
                self.assertNotIn(rule["action"], {
                    "shell", "external_directory", "execute", "webfetch", "websearch",
                }, name)
        for name, profile in self.agents.items():
            unexpected = [
                rule for rule in profile["permissions"]
                if rule["effect"] == "allow"
                and not (
                    rule["action"] == "read" and rule["resource"] in READ_ALLOWLIST
                )
                and not (
                    name == "bakata-director"
                    and rule["action"] == "subagent"
                    and rule["resource"] in EXPECTED_SPECIALISTS
                )
            ]
            self.assertEqual(unexpected, [], name)
            asks = {
                rule["resource"] for rule in profile["permissions"]
                if rule["action"] == "edit" and rule["effect"] == "ask"
            }
            self.assertEqual(asks, DEV_EDIT_ASKS.get(name, set()), name)

    def test_synthetic_secret_and_private_path_canaries_are_denied(self):
        canaries = [
            ".env",
            "docs/.env",
            "wp-content/plugins/bakata-core/.env.local",
            "wp-content/plugins/bakata-core/fake.pem",
            "docs/synthetic.key",
            "wp-content/plugins/bakata-core/auth.json",
            "wp-content/plugins/bakata-core/credentials-fixture",
            "docs/secrets-fixture.json",
            "wp-content/plugins/bakata-core/wp-config.php",
            "docs/synthetic.sql",
            "docs/synthetic.sql.gz",
            "wp-content/uploads/synthetic.txt",
            "qa/reports/synthetic.json",
            ".git/config",
        ]
        failures = []
        for name, profile in self.agents.items():
            for path in canaries:
                for action in ("read", "edit"):
                    if effective(profile, action, path) != "deny":
                        failures.append((name, action, path, effective(profile, action, path)))
            for action, resource in (
                ("shell", "python -c synthetic"),
                ("external_directory", "C:/synthetic/*"),
                ("mcp-google-drive_list_files", "*"),
                ("execute", "*"),
            ):
                if effective(profile, action, resource) != "deny":
                    failures.append((name, action, resource, effective(profile, action, resource)))
        self.assertEqual(failures, [])

    def test_director_can_only_launch_registered_specialists_without_recursion(self):
        director = self.agents["bakata-director"]
        granted = {
            rule["resource"] for rule in director["permissions"]
            if rule["action"] == "subagent" and rule["effect"] == "allow"
        }
        self.assertEqual(granted, EXPECTED_SPECIALISTS)
        self.assertEqual(effective(director, "subagent", "unregistered-fixture"), "deny")
        self.assertEqual(effective(director, "subagent", "bakata-director"), "deny")
        for name in EXPECTED_SPECIALISTS:
            self.assertEqual(effective(self.agents[name], "subagent", "bakata-qa"), "deny", name)

    def test_edit_requires_approval_only_in_scoped_dev_profiles(self):
        self.assertEqual(
            effective(self.agents["bakata-backend"], "edit", "wp-content/plugins/bakata-core/src/fake.php"),
            "ask",
        )
        self.assertEqual(
            effective(self.agents["bakata-backend"], "edit", "wp-content/themes/bakata/fake.php"),
            "deny",
        )
        self.assertEqual(
            effective(self.agents["bakata-frontend"], "edit", "wp-content/themes/bakata/fake.php"),
            "ask",
        )
        self.assertEqual(
            effective(self.agents["bakata-frontend"], "edit", "wp-content/plugins/bakata-core/fake.php"),
            "deny",
        )
        self.assertEqual(
            effective(self.agents["bakata-qa"], "edit", "wp-content/plugins/bakata-core/src/fake.php"),
            "deny",
        )
        self.assertEqual(
            effective(self.agents["bakata-qa"], "edit", "qa/synthetic-fixture.txt"),
            "deny",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
