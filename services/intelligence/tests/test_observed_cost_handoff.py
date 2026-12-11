import json
import unittest

import test_observed_market as fixture
from intelligence.observed_cost_handoff import consume, MAX_PACKET, MAX_AGE, SCHEMA
from intelligence.observed_market import digest

NOW = fixture.NOW


def packet():
    snapshot = fixture.packet()
    review = fixture.ObservedEconomicsTests().review(snapshot)
    revision = "a"*64
    review.update(review_ref=revision, reviewer_ref="wp-user-1")
    payload = json.dumps(review, ensure_ascii=True, separators=(",", ":"))
    return dict(schema=SCHEMA, exported_at=NOW, snapshot=snapshot, revision_id=revision,
                review_payload=payload, review_payload_sha256=digest(payload),
                commercial_authorized=False, dispatch_authorized=False, spend_authorized=False)


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode("utf-8")


def change_review(data, **updates):
    review = json.loads(data["review_payload"])
    review.update(updates)
    data["review_payload"] = json.dumps(review, separators=(",", ":"))
    data["review_payload_sha256"] = digest(data["review_payload"])


class HandoffTests(unittest.TestCase):
    def test_calculation_and_no_claims(self):
        data = packet()
        raw = encode(data)
        result = consume(raw, now=NOW)
        self.assertEqual(result["unit"]["contribution_minor"], 5_440_500)
        self.assertEqual(result["revision_id"], data["revision_id"])
        self.assertEqual(result["handoff_sha256"], digest(raw.decode("utf-8")))
        self.assertNotIn("variant_ref", result["unit"])
        for key in ("transport_verified", "live_revision_verified", "commercial_authorized",
                    "dispatch_authorized", "spend_authorized"):
            self.assertIs(result[key], False)
        self.assertIs(result["unit"]["cost_evidence_authenticated"], False)
        self.assertEqual(consume(raw, now=NOW+MAX_AGE)["unit"]["status"], "scenario-prepared")

    def test_fail_closed(self):
        for key, value in (("schema", "unknown"), ("revision_id", "b"*64),
                           ("review_payload_sha256", "0"*64), ("review_payload", "{}"),
                           ("exported_at", NOW+1), ("exported_at", True),
                           ("commercial_authorized", True), ("dispatch_authorized", 0),
                           ("spend_authorized", None), ("metric", 99)):
            data = packet()
            data[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                consume(encode(data), now=NOW)
        with self.assertRaises(ValueError):
            consume(encode(packet()), now=NOW+MAX_AGE+1)
        for raw in (b"", b"x"*(MAX_PACKET+1), b'{"schema":1,"schema":2}', b'{"schema":NaN}'):
            with self.assertRaises(ValueError):
                consume(raw, now=NOW)
        data = packet()
        data["snapshot"]["payload"] = "{}"
        with self.assertRaises(ValueError):
            consume(encode(data), now=NOW)
        for updates in (dict(reviewer_ref="client-spoof"), dict(identity="b"*64),
                        dict(observation_digest="b"*64), dict(reviewed_at=NOW+1),
                        dict(valid_until=NOW), dict(review_ref="b"*64)):
            data = packet()
            change_review(data, **updates)
            with self.assertRaises(ValueError):
                consume(encode(data), now=NOW)

    def test_unknown_cost_stays_unknown(self):
        data = packet()
        review = json.loads(data["review_payload"])
        review["inputs"]["shipping_minor"] = dict(value=None, evidence_ref=None)
        change_review(data, inputs=review["inputs"])
        result = consume(encode(data), now=NOW)["unit"]
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["missing_inputs"], ["shipping_minor"])
        self.assertIsNone(result["contribution_minor"])
        self.assertIsNone(result["unit_break_even_ad_cost_minor"])


    def test_signed_return_is_calculated_and_scoped(self):
        import hashlib
        import hmac
        from intelligence.observed_cost_return import sign, DOMAIN
        key = bytes(range(32))
        result = sign(encode(packet()), now=NOW, key=key)
        self.assertEqual(set(result), {"payload", "mac"})
        self.assertEqual(result["mac"], hmac.new(key, DOMAIN+result["payload"].encode(), hashlib.sha256).hexdigest())
        v = json.loads(result["payload"])
        self.assertEqual(v["schema"], "bakata-observed-cost-return-v1")
        self.assertEqual(v["contribution_minor"], 5_440_500)
        self.assertEqual(v["revision_id"], "a"*64)
        self.assertNotIn("review_payload", v)
        self.assertNotIn("reviewer_ref", v)
        self.assertFalse(v["commercial_authorized"])
        self.assertFalse(v["dispatch_authorized"])
        self.assertFalse(v["spend_authorized"])
        for bad in (b"", b"short", "a"*32):
            with self.assertRaises(ValueError):
                sign(encode(packet()), now=NOW, key=bad)
        with self.assertRaises(ValueError):
            sign(encode(packet()), now=NOW+MAX_AGE+1, key=key)


    def test_signed_campaign_reuses_engine_and_preserves_risk_gate(self):
        import hashlib
        import hmac
        from intelligence.observed_campaign_return import sign, DOMAIN
        from intelligence.observed_campaign import SCHEMA, ALLOCATION, EVIDENCE
        from unittest.mock import patch
        key = bytes(range(32))
        data = packet()
        raw = encode(data)
        u = consume(raw, now=NOW)["unit"]
        assumptions = dict(schema=SCHEMA, identity=u["identity"], observed_at=u["observed_at"],
            observation_digest=u["observation_digest"], review_sha256=u["review_sha256"],
            currency="COP", unit="minor-100-per-peso", assumption_ref="cod-fixture", reviewer_ref="fixture",
            reviewed_at=NOW, valid_until=NOW+900, allocation=ALLOCATION,
            losses=dict(failed_delivery_loss_minor=1800000, return_loss_minor=3000000),
            plan=dict(placed_orders=20, ad_cpa_minor=2000000, fixed_test_cost_minor=10000000,
                      max_loss_minor=50000000, target_profit_per_placed_order_minor=100000),
            scenarios=dict(base=dict(retained_bps=8000,failed_delivery_bps=1500,returned_bps=500),
                           stress=dict(retained_bps=6500,failed_delivery_bps=2500,returned_bps=1000)),
            evidence_refs={k:"fixture-"+k for k in EVIDENCE})
        from intelligence.observed_campaign import prepare_campaign
        with patch("intelligence.observed_campaign_return.prepare_campaign", wraps=prepare_campaign) as engine:
            signed=sign(raw,assumptions,now=NOW,key=key)
            engine.assert_called_once()
        self.assertEqual(signed["mac"],hmac.new(key,DOMAIN+signed["payload"].encode(),hashlib.sha256).hexdigest())
        p=json.loads(signed["payload"])
        self.assertEqual(p["schema"],"bakata-observed-campaign-return-v1")
        self.assertEqual(p["assumption_sha256"],digest(p["assumptions_payload"]))
        self.assertEqual(p["campaign_status"],"blocked-by-assumptions")
        self.assertEqual(p["scenarios"]["base"]["expected_net_test_floor_minor"],33448000)
        self.assertEqual(p["scenarios"]["stress"]["expected_net_test_floor_minor"],9626500)
        self.assertEqual(p["scenarios"]["stress"]["max_orders_under_loss_cap"],8)
        self.assertEqual(p["scenarios"]["stress"]["worst_case_test_loss_minor"],110000000)
        self.assertFalse(p["spend_authorized"])
        self.assertFalse(p["commercial_authorized"])
        self.assertFalse(p["dispatch_authorized"])
        with self.assertRaises(ValueError):
            sign(raw,{**assumptions,"review_sha256":"0"*64},now=NOW,key=key)
        with self.assertRaises(ValueError):
            sign(raw,{**assumptions,"valid_until":NOW},now=NOW,key=key)
        with self.assertRaises(ValueError):
            sign(raw,{**assumptions,"scenarios":{"base":{},"stress":{}}},now=NOW,key=key)


    def test_executor_bound_single_import_and_no_retry(self):
        from intelligence.observed_cost_executor import execute, ExecutionRefused
        from unittest.mock import Mock
        data=packet()
        identity=data["snapshot"]["identity"]
        revision=data["revision_id"]
        transport=Mock()
        transport.project.return_value=encode(data)
        transport.accept.return_value=b'{"status":"saved"}'
        key=bytes(range(32))
        def run(**overrides):
            args=dict(identity=identity,revision=revision,actor=1,mode="unit",
                      assumptions=None,key=key,transport=transport,clock=lambda:NOW)
            return execute(**(args|overrides))
        self.assertEqual(run(),"saved")
        transport.project.assert_called_once_with(identity,revision,1,"unit")
        transport.accept.assert_called_once()
        signed=json.loads(transport.accept.call_args.args[4])
        self.assertEqual(json.loads(signed["payload"])["revision_id"],revision)
        transport.reset_mock()
        transport.project.return_value=b'{"status":"existing-result-no-write"}'
        self.assertEqual(run(),"existing-result-no-write")
        transport.accept.assert_not_called()
        transport.reset_mock()
        transport.project.return_value=encode(data)
        with self.assertRaises(ValueError):
            run(revision="b"*64)
        transport.accept.assert_not_called()
        with self.assertRaises(ValueError):
            run(mode="campaign")
        with self.assertRaises(ValueError):
            run(identity="not-a-digest")
        with self.assertRaises(ValueError):
            run(actor=True)
        transport.accept.side_effect=ExecutionRefused("fixture failure")
        with self.assertRaisesRegex(ExecutionRefused,"Import unconfirmed"):
            run()
        transport.accept.assert_called_once()

    def test_compose_transport_explicit_project_and_no_ambient_redirect(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from intelligence.observed_cost_executor import ComposeTransport, KEY_ENV
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compose.yaml").write_text("name: bakata\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                ComposeTransport(root, project="unrelated")
            with self.assertRaises(ValueError):
                ComposeTransport(root, project="bci-1-catalog-panel-extra")
            transport = ComposeTransport(root, project="bci-123-catalog-panel")
            def fake_run(command, **kwargs):
                self.assertEqual(command[command.index("-p")+1], "bci-123-catalog-panel")
                self.assertEqual(command[command.index("-f")+1], str(root.resolve() / "compose.yaml"))
                self.assertIn("--no-deps", command)
                self.assertEqual(command[command.index("--pull")+1], "never")
                for name in ("COMPOSE_FILE", "COMPOSE_PROJECT_NAME", KEY_ENV):
                    self.assertNotIn(name, kwargs["env"])
                self.assertNotIn("input", kwargs)
                self.assertEqual(kwargs["stdin"].read(), b"")
                kwargs["stdout"].write(b"{}")
                return type("Receipt", (), {"returncode": 0})()
            with patch.dict(os.environ, {"COMPOSE_FILE":"bad.yaml", "COMPOSE_PROJECT_NAME":"unrelated", KEY_ENV:"f"*64}):
                with patch("intelligence.observed_cost_executor.subprocess.run", side_effect=fake_run):
                    self.assertEqual(transport._wp(1, "fixture"), b"{}")
            default_transport = ComposeTransport(root)
            self.assertEqual(default_transport.project_name, "bakata")
            self.assertTrue(callable(default_transport.project))
            self.assertTrue(callable(transport.project))

    def test_cli_diagnostics_never_return_raw_stderr(self):
        from intelligence.observed_cost_executor import cli_failure_category
        self.assertEqual(cli_failure_category(b"PHP Fatal error: Operator required; private data"), "operator-refused")
        self.assertEqual(cli_failure_category(b"Error: unknown flag: --pull"), "compose-option")
        self.assertEqual(cli_failure_category(b"arbitrary private payload"), "unclassified")

    def test_validation_diagnostic_categories_are_static(self):
        from intelligence.observed_cost_executor import validation_category
        self.assertEqual(validation_category(ValueError("Handoff age")), "handoff-age")
        self.assertEqual(validation_category(ValueError("Review bytes")), "review-digest")
        self.assertEqual(validation_category(ValueError("Unexpected selected revision")), "revision-selection")
        self.assertEqual(validation_category(ValueError("private value 123")), "unclassified")
        self.assertEqual(validation_category(OSError("/private/path")), "local-io")

    def test_safe_error_location_excludes_private_paths_and_message(self):
        from intelligence.observed_cost_executor import safe_error_location
        try:
            raise ValueError("private message /secret/path")
        except ValueError as exc:
            self.assertEqual(safe_error_location(exc), "ValueError@unknown:0")

    def test_compose_transport_real_subprocess_binary_stdio(self):
        import os
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from intelligence.observed_cost_executor import ComposeTransport, ExecutionRefused, KEY_ENV
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compose.yaml").write_text("name: bakata\n", encoding="utf-8")
            # Local fixture only: no Docker daemon, network or real database.
            docker = root / "docker_fixture.py"
            docker.write_text("import json, os, sys\n"
                "raw=sys.stdin.buffer.read()\n"
                "if raw == b'fail':\n"
                "    sys.stderr.write('unknown flag: fixture-private-marker')\n"
                "    sys.exit(1)\n"
                "sys.stdout.write(json.dumps({'size':len(raw),'has_key':bool(os.getenv('BAKATA_COST_RETURN_KEY_HEX'))}))\n", encoding="utf-8")
            # /tmp is intentionally noexec in the isolated runtime. Execute the
            # installed interpreter, reading this fixture as data; never invoke Docker.
            real_run = subprocess.run
            def run_fixture(command, **kwargs):
                self.assertEqual(command[:2], ["docker", "compose"])
                self.assertEqual(command[command.index("-p")+1], "bci-123-catalog-panel")
                return real_run([sys.executable, str(docker), *command[1:]], **kwargs)
            with patch.dict(os.environ, {KEY_ENV:"f"*64}), \
                    patch("intelligence.observed_cost_executor.subprocess.run", side_effect=run_fixture):
                transport=ComposeTransport(root,project="bci-123-catalog-panel")
                self.assertEqual(json.loads(transport._wp(1,"fixture")), {"size":0,"has_key":False})
                # Exercise the public transport methods, not just the private subprocess helper.
                self.assertEqual(json.loads(transport.project("a"*64,"b"*64,1,"unit")),
                                 {"size":0,"has_key":False})
                self.assertEqual(json.loads(transport.project("a"*64,"b"*64,1,"campaign")),
                                 {"size":0,"has_key":False})
                self.assertEqual(json.loads(transport.accept("a"*64,"b"*64,1,"unit",b"fixture",b"x"*32)),
                                 {"size":7,"has_key":True})
                self.assertEqual(json.loads(transport._wp(1,"fixture",data=b"fixture",key=b"x"*32)), {"size":7,"has_key":True})
                with self.assertRaisesRegex(ExecutionRefused, r"Local CLI refused \[compose-option\]") as err:
                    transport._wp(1,"fixture",data=b"fail")
                self.assertNotIn("fixture-private-marker",str(err.exception))
                with self.assertRaises(ValueError):
                    transport._wp(1,"fixture",data=b"x"*32769)

    def test_private_key_file_initialization_rotation_and_lock(self):
        import os
        import tempfile
        from pathlib import Path
        from intelligence.observed_cost_key import change_key, open_key
        if os.name != "posix":
            self.skipTest("Linux host custody contract")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            root.chmod(0o700)
            path=root/"economic-return.key"
            with self.assertRaises(FileNotFoundError):
                with open_key(path):
                    pass
            change_key(path,rotate=False)
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            with open_key(path) as original:
                self.assertEqual(len(original),32)
                with self.assertRaises(OSError):
                    change_key(path,rotate=True)
            with self.assertRaises(ValueError):
                change_key(path,rotate=False)
            change_key(path,rotate=True)
            with open_key(path) as rotated:
                self.assertNotEqual(original,rotated)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                with open_key(path):
                    pass
            path.chmod(0o600)
            root.chmod(0o755)
            with self.assertRaises(ValueError):
                with open_key(path):
                    pass
            root.chmod(0o700)
            other=root/"other"
            path.rename(other)
            path.symlink_to(other)
            with self.assertRaises(OSError):
                with open_key(path):
                    pass
            path.unlink()
            os.link(other,path)
            with self.assertRaises(ValueError):
                with open_key(path):
                    pass
            path.unlink()
            other.rename(path)
            path.write_bytes(b"malformed")
            with self.assertRaises(ValueError):
                with open_key(path):
                    pass
