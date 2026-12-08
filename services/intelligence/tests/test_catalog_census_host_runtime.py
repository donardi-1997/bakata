import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from intelligence import catalog_census_runtime as runtime
from intelligence.dropify_capture import policy
from test_research_live_pilot import LivePilotTests


class FakeSession:
    def __init__(self, *args, session_vars, **kwargs):
        self.vars = session_vars

    def create_client(self, service, **kwargs):
        self.client = (service, kwargs)
        return self.client


class FakeConfig:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class FakeAWS:
    def close(self):
        pass


class HostRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {
            "schema": "bakata-catalog-census-controller-v1",
            "controller_role_arn": "arn:aws:iam::765761474007:role/BakataIntelligenceCatalogCensusController",
            "controller_profile_arn": "arn:aws:rolesanywhere:us-east-1:765761474007:profile/00000000-0000-0000-0000-000000000001",
            "controller_anchor_arn": "arn:aws:rolesanywhere:us-east-1:765761474007:trust-anchor/00000000-0000-0000-0000-000000000002",
            "provider_ipv4": "18.119.227.107", "network_third_octet": 25,
            "images": {"worker": "sha256:"+"a"*64, "database": "sha256:"+"b"*64, "proxy": "sha256:"+"c"*64},
            "full_ci": 47952727733, "source_sha": "2a718230882b5437d9f2076a89998d151943079d",
        }
        self.claim = {
            "directory": "window-0002", "plan": policy("pilot-"+"a"*16, "1", 4, 13, 1795749000, "test", "a"*64),
            "predecessor_ledger": str(self.root/"seed.sqlite"), "policy_digest": "a"*64,
        }

    def write_config(self, data=None):
        path = self.root/"controller.json"
        path.write_text(json.dumps(self.config if data is None else data))
        path.chmod(0o600)
        info = path.lstat()
        if os.geteuid() != 0:
            fake = SimpleNamespace(st_uid=0, st_gid=0, st_nlink=1, st_mode=info.st_mode, st_size=info.st_size)
            original = Path.lstat
            metadata = patch.object(Path, "lstat", lambda p: fake if p == path else original(p))
            metadata.start()
            self.addCleanup(metadata.stop)
        return path

    def test_exact_controller_configuration_and_rejected_drift(self):
        path = self.write_config()
        self.assertEqual(runtime.controller_config(path), self.config)
        for key, value in (("controller_role_arn", "arn:aws:iam::765761474007:role/reader"),
                           ("network_third_octet", 0), ("provider_ipv4", "10.0.0.1"),
                           ("full_ci", None), ("source_sha", "latest")):
            changed = dict(self.config, **{key: value})
            self.write_config(changed)
            with self.subTest(key=key), self.assertRaises(ValueError):
                runtime.controller_config(path)
        self.assertFalse((self.root/"ledger.sqlite").exists())

    def test_explicit_sdk_clients_have_no_sso_chain_or_arbitrary_transport(self):
        with self.assertRaises(ValueError):
            runtime.service_client({"AccessKeyId": "test"}, "dropi")
        credentials = {"AccessKeyId": "test-access", "SecretAccessKey": "test-secret", "SessionToken": "test-token"}
        with patch.dict(__import__("sys").modules, {
                "botocore": SimpleNamespace(__path__=[]),
                "botocore.session": SimpleNamespace(Session=FakeSession),
                "botocore.config": SimpleNamespace(Config=FakeConfig)}):
            service, args = runtime.service_client(credentials, "rolesanywhere")
        self.assertEqual(service, "rolesanywhere")
        self.assertEqual(args["endpoint_url"], runtime.SERVICES["rolesanywhere"])
        self.assertEqual(args["region_name"], "us-east-1")
        self.assertEqual(args["aws_access_key_id"], "test-access")
        self.assertNotIn("profile", args)
        with self.assertRaises(FileNotFoundError):
            runtime.controller_config(self.root/"missing.json")

    def test_parent_process_budgets_supervises_and_records_closed_runtime(self):
        events = []
        with patch.object(runtime, "controller_config", return_value=self.config), \
             patch.dict(os.environ, {"PYTHONPATH": "/opt/bakata/research/services/intelligence:/opt/bakata/research/scripts"}), \
             patch.object(runtime, "prepare_window") as prepare, \
             patch.object(runtime, "materialize_window") as materialize, \
             patch.object(runtime, "PilotLedger", return_value=SimpleNamespace(close=lambda: None)), \
             patch.object(runtime.HostWindow, "close", autospec=True) as close, \
             patch.object(runtime, "x509_session", return_value={}), \
             patch.object(runtime, "service_client", side_effect=lambda *a, **k: FakeAWS()), \
             patch.object(runtime, "_reader_window") as reader_window, \
             patch.object(runtime, "DockerRuntime", side_effect=lambda b: b), \
             patch.object(runtime.subprocess, "Popen") as popen, \
             patch.object(runtime, "supervise") as supervise:
            def prepare_no_provider(window):
                events.append("prepare")
                window.root.mkdir(parents=True, mode=0o700)
                window.binding = SimpleNamespace(until=self.claim["plan"]["until"])
                window.egress = SimpleNamespace(grant=lambda **kw: events.append("grant"))
                window.verify_runtime = lambda: True
            prepare.side_effect = prepare_no_provider
            close.side_effect = lambda window: events.append("close") or True
            reader_window.return_value.__enter__.return_value = (
                lambda: True, {"state": "reader-disabled-verified", "policy_digest": "a"*64,
                               "run": "reader-"+"b"*16, "watchdog_at": "2026-12-08T01:06:00+00:00",
                               "deadline": self.claim["plan"]["until"]})
            child = SimpleNamespace(poll=lambda: 0)
            popen.return_value = child
            supervise.side_effect = lambda binding, got_child, until, egress: events.append("supervise") or {"state": "coordinator-exited-zero"}
            adapter = runtime.LiveCensusRuntime(config_path=self.root/"config.json")
            adapter.execute(root=self.root, claim=self.claim, archive=self.root/"bridge.sqlite", policy_path=self.root/"policy.json")
        self.assertEqual(events, ["prepare", "grant", "supervise", "close"])
        materialize.assert_called_once()
        args, kwargs = popen.call_args
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(kwargs["env"]["AWS_CONFIG_FILE"], "/dev/null")
        self.assertNotIn("AWS_PROFILE", kwargs["env"])
        self.assertNotIn("AWS_ACCESS_KEY_ID", kwargs["env"])
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", kwargs["env"])
        receipt = json.loads((self.root/"window-0002"/"runtime-receipt.json").read_text())
        self.assertEqual(receipt["reader_state"], "reader-disabled-verified")
        self.assertTrue(receipt["egress_closed"])

    def test_unopened_window_close_is_idempotent_without_credentials(self):
        window = runtime.HostWindow(root=self.root, claim=self.claim, config=self.config)
        with patch.object(runtime, "production_admission", return_value=True) as gate, \
             patch.object(runtime, "service_client") as client:
            self.assertTrue(window.close())
            self.assertTrue(window.close())
        self.assertEqual(gate.call_count, 1)
        client.assert_not_called()
        self.assertFalse((self.root/"ledger.sqlite").exists())

    def test_publication_projects_exact_page_and_readonly_mode(self):
        fixture = LivePilotTests(methodName="test_partial_stop_archive_and_no_replay")
        fixture.now = 1795748400
        scope = {"run": "pilot-ci", "store": "1", "page": 4}
        directory = self.root/"window"
        directory.mkdir()
        raw = fixture.raw(scope)
        (directory/"page-004.json").write_bytes(raw)
        import hashlib
        digest = hashlib.sha256(raw).hexdigest()
        adapter = runtime.LiveCensusRuntime(publisher=self.root/"publisher.php")
        adapter.publisher.write_text("<?php\n// offline fixture\n")
        answers = []
        def invoke(command, **kwargs):
            answers.append((command, kwargs))
            return SimpleNamespace(returncode=0, stdout=json.dumps({"state":"intelligence-verified", "products":10}).encode())
        original_lstat = Path.lstat
        def metadata(path):
            info = original_lstat(path)
            if path != adapter.publisher:
                return info
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode)
        with patch.object(Path, "lstat", metadata), patch.object(runtime.subprocess, "run", side_effect=invoke):
            self.assertEqual(adapter.publish(directory, [digest])["products"], 10)
            self.assertEqual(adapter.verify_publication(directory, [digest])["state"], "intelligence-verified")
        self.assertEqual([a[0][-1] for a in answers], ["publish", "verify"])
        payload = json.loads(answers[1][1]["input"])
        self.assertEqual(payload["pageHashes"], [digest])
        self.assertEqual(len(payload["pages"]), 1)
        self.assertTrue(all(row["store"] == "bakata.store" for row in payload["pages"][0]["rows"]))


class PolicyDocumentsTests(unittest.TestCase):
    def test_aws_template_has_no_secret_or_iam_mutation_and_examples_unapproved(self):
        base = Path(__file__).resolve().parents[3]/"infra/research-worker"
        document = json.loads((base/"catalog-census-controller.template.json").read_text())
        role = document["Resources"]["ControllerRole"]["Properties"]
        self.assertEqual(role["RoleName"], "BakataIntelligenceCatalogCensusController")
        statements = role["Policies"][0]["PolicyDocument"]["Statement"]
        actions = [a for statement in statements for a in (statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]])]
        self.assertTrue(all(a.startswith(("rolesanywhere:", "scheduler:", "iam:PassRole")) for a in actions))
        self.assertNotIn("iam:UpdateRole", actions)
        self.assertNotIn("scheduler:UpdateSchedule", actions)
        self.assertNotIn("scheduler:CreateScheduleGroup", actions)
        pass_role = [s for s in statements if s["Action"] == "iam:PassRole"][0]
        self.assertIn("StopRole", pass_role["Resource"])
        self.assertEqual(pass_role["Condition"]["StringEquals"]["iam:PassedToService"], "scheduler.amazonaws.com")
        self.assertEqual(document["Resources"]["ControllerProfile"]["Properties"]["DurationSeconds"], 900)
        self.assertFalse(document["Resources"]["ControllerProfile"]["Properties"]["Enabled"])
        self.assertFalse(document["Resources"]["ControllerAnchor"]["Properties"]["Enabled"])
        for mode in ("initial", "maintenance"):
            data = json.loads((base/f"catalog-census-policy.{mode}.example.json").read_text())
            self.assertFalse(data["approved"])
            self.assertIsNone(data["valid_until"])
            self.assertIsNone(data["approval_ref"])
        timer = (base/"systemd/bakata-catalog-census.timer").read_text()
        self.assertIn("OnUnitInactiveSec=5min", timer)
        self.assertIn("Persistent=false", timer)
        service = (base/"systemd/bakata-catalog-census.service").read_text()
        self.assertIn("intelligence.catalog_census_runtime", service)
        self.assertIn("--close-active", service)


if __name__ == "__main__":
    unittest.main()
