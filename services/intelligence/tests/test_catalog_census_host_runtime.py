import json
import hashlib
import sys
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

    def test_pinned_record_rejects_drift_and_wrong_permissions(self):
        path = self.root/"preflight.py"
        raw = b"def daemon(): return 'reviewed'\n"
        path.write_bytes(raw)
        path.chmod(0o600)
        digest = hashlib.sha256(raw).hexdigest()
        # The shared protected_file helper verifies root metadata and ancestors.
        # Mock it here because temporary fixtures are not production paths.
        with patch.object(runtime, "protected_file", return_value=raw) as read:
            self.assertEqual(runtime._pinned_host_record(path, digest), raw)
            read.assert_called_once_with(path)
            with self.assertRaises(ValueError):
                runtime._pinned_host_record(path, "0"*64)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                runtime._pinned_host_record(path, digest)

    def test_stock_stop_checks_pins_and_live_guard(self):
        from unittest.mock import call
        with patch.object(runtime, "_pinned_host_record") as read, \
             patch.object(runtime, "load_intent", return_value="stock-boundary") as intent, \
             patch.object(runtime, "EmergencyStop") as stop:
            stop.return_value.verify.return_value = True
            runtime.verify_stock_stop()
            self.assertEqual(read.call_args_list, [
                call(runtime.STOCK_DROP, runtime.STOCK_DROP_SHA),
                call(runtime.STOCK_STOP/"current.json", runtime.STOCK_STOP_SHA),
                call(runtime.STOCK_STOP/"current.json", runtime.STOCK_STOP_SHA)])
            intent.assert_called_once_with(runtime.STOCK_STOP)
            stop.assert_called_once_with("stock-boundary")
            stop.return_value.verify.return_value = False
            with self.assertRaises(ValueError):
                runtime.verify_stock_stop()
        with patch.object(runtime, "_pinned_host_record", side_effect=ValueError("drift")), \
             patch.object(runtime, "EmergencyStop") as stop:
            with self.assertRaises(ValueError):
                runtime.verify_stock_stop()
            stop.assert_not_called()

    def test_production_admission_requires_corrective_stock_stop(self):
        receipt = {"docker": "docker", "commerce": "commerce"}
        with patch.object(runtime, "verify_boot_receipt", return_value=receipt), \
             patch.object(runtime, "docker_identity", return_value="docker"), \
             patch.object(runtime, "commerce_identity"), \
             patch.object(runtime, "no_pilot"), \
             patch.object(runtime, "load_intent"), patch.object(runtime, "EmergencyStop"), \
             patch.object(runtime, "historical_stops"), \
             patch.object(runtime, "verify_stock_stop", side_effect=ValueError("stock stop drift")), \
             patch.object(runtime, "verify_boot_stop") as boot, \
             patch.object(runtime, "recurring_stops") as recurring:
            with self.assertRaises(ValueError):
                runtime.production_admission()
            boot.assert_not_called()
            recurring.assert_not_called()

    def test_production_admission_rejects_absent_historical_pair(self):
        # D2b consumer regression: with every other guard passing, the real
        # verify-only historical reconciliation must fail when both pinned
        # intents are absent; production_admission() must not return True
        # (the restore-only tolerance never reaches admission).
        from intelligence.research_live_historical_stop import reconcile as historical_reconcile
        absent = [
            (self.root / "missing-0", "0" * 64, "pilot-" + "1" * 16, "bk-e" + "1" * 8),
            (self.root / "missing-1", "0" * 64, "pilot-" + "2" * 16, "bk-e" + "2" * 8),
        ]
        receipt = {"docker": "docker", "commerce": "commerce"}
        with patch.object(runtime, "verify_boot_receipt", return_value=receipt), \
             patch.object(runtime, "docker_identity", return_value="docker"), \
             patch.object(runtime, "commerce_identity"), \
             patch.object(runtime, "no_pilot"), \
             patch.object(runtime, "load_intent"), patch.object(runtime, "EmergencyStop"), \
             patch.object(runtime, "historical_stops",
                          side_effect=lambda: historical_reconcile(absent)) as historical, \
             patch.object(runtime, "verify_stock_stop") as stock, \
             patch.object(runtime, "verify_boot_stop") as boot, \
             patch.object(runtime, "recurring_stops") as recurring:
            with self.assertRaisesRegex(ValueError, "Historical stop intents absent"):
                runtime.production_admission()
            historical.assert_called_once_with()
            stock.assert_not_called()
            boot.assert_not_called()
            recurring.assert_not_called()

    def test_production_admission_rejects_docker_identity_drift(self):
        receipt = {"docker": {"MainPID": "1"}, "commerce": {}}
        with patch.object(runtime, "verify_boot_receipt", return_value=receipt), \
             patch.object(runtime, "docker_identity", return_value={"MainPID": "2"}), \
             patch.object(runtime, "commerce_identity") as commerce:
            with self.assertRaisesRegex(ValueError, "Docker identity changed"):
                runtime.production_admission()
            commerce.assert_not_called()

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
        binding = {"schema": runtime.reader.TRUST_SCHEMA, "generation": 2,
                   "account": runtime.reader.ACCOUNT, "region": runtime.reader.REGION,
                   "role_arn": runtime.reader.ROLE_ARN,
                   "anchor_arn": f"arn:aws:rolesanywhere:{runtime.reader.REGION}:{runtime.reader.ACCOUNT}:trust-anchor/11111111-1111-4111-8111-111111111111",
                   "profile_arn": f"arn:aws:rolesanywhere:{runtime.reader.REGION}:{runtime.reader.ACCOUNT}:profile/22222222-2222-4222-8222-222222222222",
                   "ca_sha256": "a" * 64, "expected_crl_number": 1}
        with patch.object(runtime, "controller_config", return_value=self.config), \
             patch.object(runtime.reader, "load_binding", return_value=binding), \
             patch.object(runtime.reader, "verify_local", return_value={"leaf_serial": "abc"}) as verify_local, \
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
                               "deadline": self.claim["plan"]["until"],
                               "reader_binding_sha256": runtime.reader.binding_digest(binding),
                               "reader_ca_sha256": binding["ca_sha256"]})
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
        self.assertEqual(verify_local.call_count, 1)
        admission = json.loads((self.root/"window-0002"/"window-admission.json").read_text())
        self.assertEqual(admission["schema"], runtime.ADMISSION_SCHEMA)
        self.assertEqual(admission["credential_ref"], runtime.binding_ref(runtime.SECRET))
        self.assertEqual(admission["credential_store"], runtime.SECRET.store)
        self.assertEqual(admission["plan"]["source_ref"], self.claim["plan"]["source_ref"])
        self.assertEqual(admission["reader_binding_sha256"], runtime.reader.binding_digest(binding))
        self.assertEqual(admission["reader_ca_sha256"], binding["ca_sha256"])
        self.assertEqual(admission["reader_leaf_serial"], "abc")
        self.assertEqual(reader_window.call_args.kwargs["binding"], binding)

    def _rec2_binding(self):
        return {"schema": runtime.reader.TRUST_SCHEMA, "generation": 2,
                "account": runtime.reader.ACCOUNT, "region": runtime.reader.REGION,
                "role_arn": runtime.reader.ROLE_ARN,
                "anchor_arn": f"arn:aws:rolesanywhere:{runtime.reader.REGION}:{runtime.reader.ACCOUNT}:trust-anchor/11111111-1111-4111-8111-111111111111",
                "profile_arn": f"arn:aws:rolesanywhere:{runtime.reader.REGION}:{runtime.reader.ACCOUNT}:profile/22222222-2222-4222-8222-222222222222",
                "ca_sha256": "a" * 64, "expected_crl_number": 1}

    @staticmethod
    def _demanding_verify(seen):
        def verify(*args, **kwargs):
            seen.append(kwargs.get("require_crl_readback"))
            if kwargs.get("require_crl_readback") is not True:
                raise AssertionError("readback fence not demanded")
            raise ValueError("Reader CRL readback receipt required")
        return verify

    def test_rec2_execute_blocks_on_missing_readback_before_prepare(self):
        binding = self._rec2_binding()
        seen = []
        with patch.object(runtime.reader, "load_binding", return_value=binding), \
             patch.object(runtime.reader, "verify_local",
                          side_effect=self._demanding_verify(seen)), \
             patch.object(runtime, "prepare_window") as prepare, \
             patch.object(runtime, "x509_session") as session, \
             patch.object(runtime.subprocess, "Popen") as popen:
            adapter = runtime.LiveCensusRuntime(config_path=self.root/"config.json")
            with self.assertRaisesRegex(ValueError, "readback"):
                adapter.execute(root=self.root, claim=self.claim,
                                archive=self.root/"bridge.sqlite",
                                policy_path=self.root/"policy.json")
        self.assertEqual(seen, [True])
        prepare.assert_not_called()
        session.assert_not_called()
        popen.assert_not_called()

    def test_rec2_prepare_window_blocks_before_provisioning(self):
        seen = []
        window = SimpleNamespace()
        with patch.object(runtime.reader, "load_binding",
                          return_value=self._rec2_binding()), \
             patch.object(runtime.reader, "verify_local",
                          side_effect=self._demanding_verify(seen)), \
             patch.object(runtime, "production_admission") as admission:
            with self.assertRaisesRegex(ValueError, "readback"):
                runtime.prepare_window(window)
        self.assertEqual(seen, [True])
        admission.assert_not_called()

    def test_rec2_capture_worker_blocks_before_any_session(self):
        binding = self._rec2_binding()
        directory = self.root / "window"
        directory.mkdir()
        plan = {"until": 4102444800, "first": 4, "last": 13,
                "store": runtime.SECRET.store}
        admission = {"schema": runtime.ADMISSION_SCHEMA,
                     "policy_digest": "a" * 64,
                     "watchdog_run": "reader-" + "b" * 16,
                     "watchdog_at": "2026-12-08T01:06:00+00:00",
                     "deadline": plan["until"], "plan": plan,
                     "credential_ref": runtime.binding_ref(runtime.SECRET),
                     "credential_store": runtime.SECRET.store,
                     "reader_binding_sha256": runtime.reader.binding_digest(binding),
                     "reader_generation": binding["generation"],
                     "reader_ca_sha256": binding["ca_sha256"],
                     "reader_anchor_arn": binding["anchor_arn"],
                     "reader_profile_arn": binding["profile_arn"],
                     "reader_leaf_serial": "abc"}
        (directory / "window-admission.json").write_text(json.dumps(admission))
        (directory / "run.json").write_text(json.dumps(plan))
        seen = []
        fake_ledger = SimpleNamespace(close=lambda: None)
        argv = ["capture_worker", str(directory), str(self.root/"bridge.sqlite"),
                str(self.root/"policy.json"), str(self.root/"config.json")]
        with patch.object(runtime, "load_binding",
                          return_value=SimpleNamespace(root=self.root)), \
             patch.object(runtime, "controller_config", return_value={}), \
             patch.object(runtime, "PilotLedger", return_value=fake_ledger), \
             patch.object(runtime, "_plan_from_ledger", return_value=plan), \
             patch.object(runtime.reader, "load_binding", return_value=binding), \
             patch.object(runtime.reader, "verify_local",
                          side_effect=self._demanding_verify(seen)), \
             patch.object(runtime, "x509_session") as session, \
             patch.object(runtime, "service_client") as client, \
             patch.object(sys, "argv", argv):
            with self.assertRaisesRegex(ValueError, "readback"):
                runtime.capture_worker()
        self.assertEqual(seen, [True])
        session.assert_not_called()
        client.assert_not_called()

    def test_unopened_window_close_is_idempotent_without_credentials(self):
        window = runtime.HostWindow(root=self.root, claim=self.claim, config=self.config)
        with patch.object(runtime, "production_admission", return_value=True) as gate, \
             patch.object(runtime, "service_client") as client:
            self.assertTrue(window.close())
            self.assertTrue(window.close())
        self.assertEqual(gate.call_count, 1)
        client.assert_not_called()
        self.assertFalse((self.root/"ledger.sqlite").exists())

    def _boot_receipt(self, release_root):
        return {"commerce": {"mode": "composite",
                             "release": Path(release_root).name,
                             "release_root": release_root,
                             "wp": {"id": "c" * 64}}}

    def _commerce_rows(self, wp_mounts, wp_network_id="primary-id",
                       wp_ip="172.19.0.3"):
        release_root = "/srv/bakata/releases/" + "a" * 40 + "-" + "b" * 64
        rows = {
            "w" * 64: {"Id": "w" * 64, "Name": "/bakata-cutover-wp",
                       "State": {"Running": True, "StartedAt": "t-wp"},
                       "Mounts": wp_mounts,
                       "NetworkSettings": {"Networks": {
                           "bakata-cutover-net-v1":
                           {"NetworkID": wp_network_id, "IPAddress": wp_ip}}}},
            "d" * 64: {"Id": "d" * 64, "Name": "/bakata-cutover-db",
                       "State": {"Running": True, "StartedAt": "t-db"},
                       "Mounts": [{"Destination": "/var/lib/mysql", "Type": "volume",
                                   "Name": "dbvol", "RW": True}],
                       "NetworkSettings": {"Networks": {
                           "bakata-cutover-net-v1":
                           {"NetworkID": "primary-id", "IPAddress": "172.19.0.2"}}}},
        }
        return rows, release_root

    def test_commerce_identity_requires_exact_bakata_core_bind(self):
        rows, release_root = self._commerce_rows([])
        core = {"Destination": "/var/www/html/wp-content/plugins/bakata-core",
                "Type": "bind", "RW": False,
                "Source": release_root + "/wp-content/plugins/bakata-core"}
        themes = {"Destination": "/var/www/html/wp-content/themes/bakata",
                  "Type": "bind", "RW": False,
                  "Source": release_root + "/wp-content/themes/bakata"}
        receipt = {"commerce": {
            "mode": "composite", "release": Path(release_root).name,
            "release_root": release_root, "network_id": "primary-id",
            "endpoints": {"bakata-cutover-net-v1": {"wp": "172.19.0.3", "db": "172.19.0.2"}},
            "wp": {"id": "w" * 64, "name": "/bakata-cutover-wp", "started_at": "t-wp"},
            "db": {"id": "d" * 64, "name": "/bakata-cutover-db", "started_at": "t-db"}}}

        def run_factory(wp_mounts, **kw):
            local, _ = self._commerce_rows(wp_mounts, **kw)
            return lambda args, **kwargs: json.dumps([local[args[-1]]]).encode()

        accepted = runtime.commerce_identity(
            receipt, run=run_factory([themes, core]))
        self.assertEqual(accepted["wp"]["id"], "w" * 64)
        for mounts, reason in (
                ([themes], "bakata-core"),
                ([{**core, "Source": release_root + "/wp-content/plugins/../plugins/bakata-core"}],
                 "bakata-core"),
                ([{**core, "Type": "volume"}], "code mount"),
                ([{**core, "RW": True}], "code mount")):
            with self.subTest(reason=reason, mounts=mounts):
                with self.assertRaisesRegex(ValueError, reason):
                    runtime.commerce_identity(receipt, run=run_factory(mounts))
        with self.assertRaisesRegex(ValueError, "network identity"):
            runtime.commerce_identity(
                receipt, run=run_factory([themes, core], wp_network_id="other-id"))
        # Legacy receipt shape (no release_root/network fields) still binds
        # the exact core mount by deriving the root from the release name.
        legacy = {"commerce": {k: v for k, v in receipt["commerce"].items()
                               if k not in ("release_root", "network_id", "endpoints")}}
        self.assertEqual(runtime.commerce_identity(
            legacy, run=run_factory([themes, core]))["release"], Path(release_root).name)

    def test_wordpress_container_expected_id_binds_receipt_container(self):
        release = "/srv/bakata/releases/" + "a" * 40 + "-" + "b" * 64
        manifest = release + "/runtime-manifest.json"

        def fake(command, **kwargs):
            if "ps" in command:
                return SimpleNamespace(stdout=b"aaa\nbbb\n", returncode=0)
            if "inspect" in command:
                ident = command[-1]
                mounts = ([{"Type": "bind",
                            "Source": release + "/wp-content/plugins/bakata-core",
                            "Destination": "/var/www/html/wp-content/plugins/bakata-core",
                            "RW": False}] if ident == "aaa" else [])
                return SimpleNamespace(stdout=json.dumps(mounts).encode(), returncode=0)
            raise AssertionError(command)

        with patch.object(runtime.subprocess, "run", side_effect=fake), \
             patch("intelligence.reader_admission.read",
                   return_value={"composite_runtime": {"manifest": manifest}}):
            self.assertEqual(runtime.wordpress_container(expected_id="aaa"), "aaa")
            with self.assertRaisesRegex(ValueError, "admitted receipt"):
                runtime.wordpress_container(expected_id="bbb")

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
        release_root = "/srv/bakata/releases/" + "a" * 40 + "-" + "b" * 64
        with patch.object(Path, "lstat", metadata), \
             patch.object(runtime, "wordpress_container", return_value="c"*64) as container, \
             patch.object(runtime, "verify_boot_receipt",
                          return_value=self._boot_receipt(release_root)), \
             patch("intelligence.reader_admission.read", return_value={
                 "composite_runtime": {"manifest": release_root + "/runtime-manifest.json"}}), \
             patch.object(runtime.subprocess, "run", side_effect=invoke):
            self.assertEqual(adapter.publish(directory, [digest])["products"], 10)
            self.assertEqual(adapter.verify_publication(directory, [digest])["state"], "intelligence-verified")
        # Point of use: docker exec targets the exact receipt-bound ID.
        self.assertEqual(container.call_count, 2)
        for call in container.call_args_list:
            self.assertEqual(call.kwargs["expected_id"], "c" * 64)
        self.assertEqual([a[0][-1] for a in answers], ["publish", "verify"])
        self.assertIn("c" * 64, answers[0][0])
        self.assertEqual(answers[0][0][answers[0][0].index("c" * 64) - 1], "-i")
        payload = json.loads(answers[1][1]["input"])
        self.assertEqual(payload["pageHashes"], [digest])
        self.assertEqual(len(payload["pages"]), 1)
        self.assertEqual(payload["pages"][0]["schema"], "bakata-dropify-visible-v2")
        self.assertTrue(all(row["store"] == "bakata.store" for row in payload["pages"][0]["rows"]))
        # The supplier store id comes from the archived bridge page, never a default.
        self.assertTrue(all(row["supplier_store_id"] == "1"
                            for row in payload["pages"][0]["rows"]))

    def test_status_publication_requires_exact_readback(self):
        adapter = runtime.LiveCensusRuntime(publisher=self.root/"publisher.php")
        adapter.publisher.write_text("<?php\n// offline fixture\n")
        status = {"schema": "bakata-catalog-capture-status-v1", "published_at": 1795748600}
        answers = []
        def invoke(command, **kwargs):
            answers.append((command, kwargs))
            return SimpleNamespace(returncode=0,
                stdout=json.dumps({"state":"status-recorded","published_at":1795748600}).encode())
        original_lstat = Path.lstat
        def metadata(path):
            info = original_lstat(path)
            if path != adapter.publisher:
                return info
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode)
        release_root = "/srv/bakata/releases/" + "a" * 40 + "-" + "b" * 64
        with patch.object(Path, "lstat", metadata), \
             patch.object(runtime, "wordpress_container", return_value="c"*64) as container, \
             patch.object(runtime, "verify_boot_receipt",
                          return_value=self._boot_receipt(release_root)), \
             patch("intelligence.reader_admission.read", return_value={
                 "composite_runtime": {"manifest": release_root + "/runtime-manifest.json"}}), \
             patch.object(runtime.subprocess, "run", side_effect=invoke):
            self.assertEqual(adapter.publish_status(status)["state"], "status-recorded")
        self.assertEqual(container.call_args.kwargs["expected_id"], "c" * 64)
        self.assertEqual(answers[0][0][-1], "status")
        self.assertEqual(json.loads(answers[0][1]["input"]), status)
        def stale(command, **kwargs):
            return SimpleNamespace(returncode=0,
                stdout=json.dumps({"state":"status-recorded","published_at":1}).encode())
        with patch.object(Path, "lstat", metadata), \
             patch.object(runtime, "wordpress_container", return_value="c"*64), \
             patch.object(runtime, "verify_boot_receipt",
                          return_value=self._boot_receipt(release_root)), \
             patch("intelligence.reader_admission.read", return_value={
                 "composite_runtime": {"manifest": release_root + "/runtime-manifest.json"}}), \
             patch.object(runtime.subprocess, "run", side_effect=stale):
            with self.assertRaisesRegex(ValueError, "readback"):
                adapter.publish_status(status)


if __name__ == "__main__":
    unittest.main()
